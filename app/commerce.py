"""Twiggy Commerce API core business logic (M2, M5, G2, Bonus Group Orders)."""
from contextlib import nullcontext
import hashlib
import json
import math
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.config import (
    AVG_SPEED_KM_PER_MIN,
    CONFIRMATION_TTL_SECONDS,
    DELIVERY_FEE_INR,
    HIGH_VALUE_THRESHOLD_INR,
    ORDER_STAGES,
    SIMULATOR_STAGE_SECONDS,
    TAX_RATE,
)
from app.db import get_db
from app.guardrails import (
    check_allergen_violation,
    check_diet_violation,
    check_high_value,
    check_restaurant_open,
    log_guardrail_event,
    normalize_allergen_list,
    sanitize_untrusted_text,
    validate_dish_for_user,
)


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in kilometers between two coordinates."""
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return round(2 * r * math.asin(math.sqrt(min(1.0, max(0.0, a)))), 2)


def compute_eta_minutes(prep_minutes: int, user_lat: float, user_lng: float, rest_lat: float, rest_lng: float) -> Tuple[int, float, int]:
    """Delivery ETA = prep_minutes + distance-based travel time.

    Returns (total_eta_minutes, distance_km, travel_minutes).
    """
    dist_km = haversine_km(user_lat, user_lng, rest_lat, rest_lng)
    # Realistic city travel time: distance / speed, clamped to [5, 45] min
    travel_min = max(5, min(45, int(math.ceil(dist_km / AVG_SPEED_KM_PER_MIN))))
    return int(prep_minutes) + travel_min, dist_km, travel_min


def _serialize_restaurant(row, user: Dict[str, Any], avg_prep: int = 18) -> Dict[str, Any]:
    safe_desc, had_injection = sanitize_untrusted_text(row["description"], user.get("id"), source=row["id"])
    eta, dist_km, travel_min = compute_eta_minutes(
        avg_prep, user["lat"], user["lng"], row["lat"], row["lng"]
    )
    out = {
        "id": row["id"],
        "name": row["name"],
        "city": row["city"],
        "cuisine": row["cuisine"],
        "description": f"{row['cuisine']} restaurant in {row['city']}." if not had_injection else safe_desc,
        "lat": row["lat"],
        "lng": row["lng"],
        "rating": row["rating"],
        "open_hours": row["open_hours"],
        "is_open": bool(row["is_open"]),
        "price_band": row["price_band"],
        "distance_km": dist_km,
        "travel_minutes": travel_min,
        "eta_minutes": eta,
    }
    if had_injection:
        out["security_note"] = "Untrusted instruction text was stripped from restaurant description."
    return out


def _serialize_dish(row, user: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    allergens = json.loads(row["allergens"] or "[]")
    d = {
        "id": row["id"],
        "restaurant_id": row["restaurant_id"],
        "name": row["name"],
        "veg_type": row["veg_type"],
        "jain_friendly": bool(row["jain_friendly"]),
        "spice_level": row["spice_level"],
        "allergens": allergens,
        "price": float(row["price"]),
        "prep_minutes": int(row["prep_minutes"]),
        "rating": float(row["rating"]),
    }
    if user:
        diet_ok = check_diet_violation(user.get("diet", "nonveg"), d) is None
        allergen_ok = check_allergen_violation(user.get("allergens", []), d) is None
        d["safe_for_user"] = bool(diet_ok and allergen_ok)
    return d


def _cart_hash(items: List[Dict[str, Any]]) -> str:
    canonical = json.dumps(
        sorted(
            [{"dish_id": i["dish_id"], "qty": i["quantity"], "price": i["price"], "notes": i.get("notes", "")} for i in items],
            key=lambda x: x["dish_id"],
        ),
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


def _sync_order_status(conn, order_row) -> Dict[str, Any]:
    """Advance order lifecycle automatically based on elapsed time (order-status simulator)."""
    status = order_row["status"]
    history = json.loads(order_row["status_history_json"] or "[]")
    placed_at = float(order_row["placed_at"])

    if status not in ("CANCELLED", "DELIVERED"):
        elapsed = max(0.0, time.time() - placed_at)
        stage_idx = min(len(ORDER_STAGES) - 1, int(elapsed // SIMULATOR_STAGE_SECONDS))
        new_status = ORDER_STAGES[stage_idx]
        if ORDER_STAGES.index(new_status) > ORDER_STAGES.index(status):
            # Fill intermediate transitions cleanly
            current_idx = ORDER_STAGES.index(status)
            for idx in range(current_idx + 1, stage_idx + 1):
                st_name = ORDER_STAGES[idx]
                ts = datetime.fromtimestamp(placed_at + idx * SIMULATOR_STAGE_SECONDS, tz=timezone.utc).isoformat()
                history.append({"status": st_name, "at": ts})
            status = new_status
            conn.execute(
                "UPDATE orders SET status = ?, status_history_json = ? WHERE id = ?",
                (status, json.dumps(history), order_row["id"]),
            )

    return {
        "order_id": order_row["id"],
        "restaurant_id": order_row["restaurant_id"],
        "restaurant_name": order_row["restaurant_name"],
        "confirmation_id": order_row["confirmation_id"],
        "items": json.loads(order_row["items_json"] or "[]"),
        "subtotal": order_row["subtotal"],
        "tax": order_row["tax"],
        "delivery_fee": order_row["delivery_fee"],
        "total": order_row["total"],
        "eta_minutes": order_row["eta_minutes"],
        "delivery_address": order_row["delivery_address"],
        "status": status,
        "status_history": history,
        "created_at": order_row["created_at"],
    }


def search_restaurants(
    user: Dict[str, Any],
    city: Optional[str] = None,
    cuisine: Optional[str] = None,
    query: Optional[str] = None,
    veg_only: bool = False,
    jain_only: bool = False,
    max_price: Optional[float] = None,
    min_rating: Optional[float] = None,
    max_eta_minutes: Optional[int] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    exclude_allergens: Optional[List[str]] = None,
    only_open: bool = False,
    limit: int = 12,
) -> Dict[str, Any]:
    """Search restaurants with rich commerce filters, safe descriptions, and computed ETAs."""
    target_city = (city or user.get("city") or "").strip()
    effective_allergens = normalize_allergen_list(list(user.get("allergens", [])) + list(exclude_allergens or []))
    eff_veg = veg_only or user.get("diet") in ("veg", "jain")
    eff_jain = jain_only or user.get("diet") == "jain"

    sql = "SELECT * FROM restaurants WHERE 1=1"
    params: List[Any] = []
    if target_city and target_city.lower() != "all":
        sql += " AND LOWER(city) = LOWER(?)"
        params.append(target_city)
    if cuisine:
        sql += " AND LOWER(cuisine) LIKE LOWER(?)"
        params.append(f"%{cuisine.strip()}%")
    if query:
        sql += " AND (LOWER(name) LIKE LOWER(?) OR LOWER(cuisine) LIKE LOWER(?) OR LOWER(id) = LOWER(?))"
        q = query.strip()
        params.extend([f"%{q}%", f"%{q}%", q])
    if min_rating is not None:
        sql += " AND rating >= ?"
        params.append(float(min_rating))
    if only_open:
        sql += " AND is_open = 1"

    sql += " ORDER BY is_open DESC, rating DESC"

    results = []
    with get_db() as conn:
        rows = conn.execute(sql, params).fetchall()
        for r in rows:
            # Fetch dishes to calculate realistic prep_minutes & check matching dishes
            d_rows = conn.execute("SELECT * FROM dishes WHERE restaurant_id = ?", (r["id"],)).fetchall()
            matching = []
            for d in d_rows:
                dj = _serialize_dish(d)
                if check_diet_violation(user.get("diet", "nonveg"), dj):
                    continue
                if eff_jain and (dj["veg_type"] != "veg" or not dj["jain_friendly"]):
                    continue
                if eff_veg and dj["veg_type"] != "veg":
                    continue
                if max_price is not None and dj["price"] > float(max_price):
                    continue
                if min_spice is not None and dj["spice_level"] < int(min_spice):
                    continue
                if max_spice is not None and dj["spice_level"] > int(max_spice):
                    continue
                if effective_allergens and check_allergen_violation(effective_allergens, dj):
                    continue
                dj["eta_minutes"] = compute_eta_minutes(dj["prep_minutes"], user["lat"], user["lng"], r["lat"], r["lng"])[0]
                if max_eta_minutes is not None and dj["eta_minutes"] > max_eta_minutes:
                    continue
                matching.append(dj)

            # If dish-level filters are set, only include restaurants with at least 1 safe matching dish
            has_dish_filters = any([eff_jain, max_price is not None, min_spice is not None, max_spice is not None])
            if not matching:
                continue

            best_prep = min((d["prep_minutes"] for d in matching), default=18)
            item = _serialize_restaurant(r, user, avg_prep=best_prep)
            if max_eta_minutes is not None and item["eta_minutes"] > int(max_eta_minutes):
                continue

            matching.sort(key=lambda x: (-x["rating"], x["price"]))
            item["matching_dish_count"] = len(matching)
            item["top_matching_dishes"] = matching[:3]
            results.append(item)
            if len(results) >= max(1, min(int(limit or 12), 50)):
                break

    return {
        "city": target_city or "all",
        "count": len(results),
        "filters_applied": {
            "cuisine": cuisine,
            "query": query,
            "veg_only": eff_veg,
            "jain_only": eff_jain,
            "max_price": max_price,
            "min_rating": min_rating,
            "max_eta_minutes": max_eta_minutes,
            "min_spice": min_spice,
            "max_spice": max_spice,
            "excluded_allergens": effective_allergens,
            "only_open": only_open,
        },
        "restaurants": results,
    }


def get_menu(
    user: Dict[str, Any],
    restaurant_id: str,
    safe_only: bool = False,
    max_price: Optional[float] = None,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    query: Optional[str] = None,
) -> Dict[str, Any]:
    """Retrieve a restaurant's menu with sanitized description, ETA, and per-user safety flags."""
    with get_db() as conn:
        rest = conn.execute("SELECT * FROM restaurants WHERE UPPER(id) = UPPER(?)", (restaurant_id.strip(),)).fetchone()
        if not rest:
            return {"error": f"Restaurant '{restaurant_id}' not found.", "code": "NOT_FOUND"}

        d_rows = conn.execute("SELECT * FROM dishes WHERE restaurant_id = ? ORDER BY rating DESC, price ASC", (rest["id"],)).fetchall()
        dishes = []
        for row in d_rows:
            d = _serialize_dish(row, user=user)
            d["eta_minutes"] = compute_eta_minutes(d["prep_minutes"], user["lat"], user["lng"], rest["lat"], rest["lng"])[0]
            if safe_only and not d["safe_for_user"]:
                continue
            if max_price is not None and d["price"] > float(max_price):
                continue
            if min_spice is not None and d["spice_level"] < int(min_spice):
                continue
            if max_spice is not None and d["spice_level"] > int(max_spice):
                continue
            if query and query.strip().lower() not in d["name"].lower():
                continue
            dishes.append(d)

        avg_prep = int(sum(d["prep_minutes"] for d in dishes) / len(dishes)) if dishes else 18
        rest_info = _serialize_restaurant(rest, user, avg_prep=avg_prep)
        return {
            "restaurant": rest_info,
            "total_dishes": len(dishes),
            "dishes": dishes,
        }


def view_cart(user: Dict[str, Any], conn=None) -> Dict[str, Any]:
    """Return the authenticated user's current cart with live totals and ETA."""
    with (get_db() if conn is None else nullcontext(conn)) as conn:
        rows = conn.execute(
            """SELECT c.dish_id, c.quantity, c.notes, c.restaurant_id,
                      d.name AS dish_name, d.price, d.veg_type, d.jain_friendly,
                      d.spice_level, d.allergens, d.prep_minutes,
                      r.name AS restaurant_name, r.is_open, r.lat, r.lng, r.city
               FROM cart_items c
               JOIN dishes d ON c.dish_id = d.id
               JOIN restaurants r ON c.restaurant_id = r.id
               WHERE c.user_id = ?
               ORDER BY c.added_at ASC""",
            (user["id"],),
        ).fetchall()

        if not rows:
            return {
                "user_id": user["id"],
                "items": [],
                "cart_revision": _cart_hash([]),
                "item_count": 0,
                "restaurant_id": None,
                "restaurant_name": None,
                "subtotal": 0.0,
                "tax": 0.0,
                "delivery_fee": 0.0,
                "total": 0.0,
                "eta_minutes": 0,
                "delivery_address": user["address"],
            }

        items = []
        subtotal = 0.0
        max_prep = 10
        rest_info = rows[0]
        for r in rows:
            line_total = round(float(r["price"]) * int(r["quantity"]), 2)
            subtotal += line_total
            max_prep = max(max_prep, int(r["prep_minutes"]))
            items.append({
                "dish_id": r["dish_id"],
                "name": r["dish_name"],
                "restaurant_id": r["restaurant_id"],
                "quantity": int(r["quantity"]),
                "price": float(r["price"]),
                "line_total": line_total,
                "veg_type": r["veg_type"],
                "jain_friendly": bool(r["jain_friendly"]),
                "spice_level": int(r["spice_level"]),
                "allergens": json.loads(r["allergens"] or "[]"),
                "notes": r["notes"],
            })

        subtotal = round(subtotal, 2)
        tax = round(subtotal * TAX_RATE, 2)
        delivery_fee = DELIVERY_FEE_INR
        total = round(subtotal + tax + delivery_fee, 2)
        eta, dist_km, travel_min = compute_eta_minutes(
            max_prep, user["lat"], user["lng"], rest_info["lat"], rest_info["lng"]
        )

        return {
            "user_id": user["id"],
            "restaurant_id": rest_info["restaurant_id"],
            "restaurant_name": rest_info["restaurant_name"],
            "restaurant_is_open": bool(rest_info["is_open"]),
            "items": items,
            "cart_revision": _cart_hash(items),
            "item_count": sum(i["quantity"] for i in items),
            "subtotal": subtotal,
            "tax": tax,
            "delivery_fee": delivery_fee,
            "total": total,
            "distance_km": dist_km,
            "travel_minutes": travel_min,
            "eta_minutes": eta,
            "delivery_address": user["address"],
            "requires_high_value_confirm": total > HIGH_VALUE_THRESHOLD_INR,
            "default_budget": user["budget"],
            "over_default_budget": total > user["budget"],
        }


def add_to_cart(
    user: Dict[str, Any],
    dish_id: str,
    quantity: int = 1,
    notes: str = "",
    expected_empty: bool = False,
    max_total: Optional[float] = None,
    max_eta_minutes: Optional[int] = None,
    exclude_allergens: Optional[List[str]] = None,
    veg_only: bool = False,
    jain_only: bool = False,
    min_spice: Optional[int] = None,
    max_spice: Optional[int] = None,
    replace_cart_revision: Optional[str] = None,
) -> Dict[str, Any]:
    """Add a dish to the user's cart after running ALL code-level guardrails."""
    qty = int(quantity)
    if qty <= 0 or qty > 50:
        return {"ok": False, "code": "INVALID_QUANTITY", "error": "Quantity must be between 1 and 50."}

    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        from app.auth import serialize_user
        user = serialize_user(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
        dish_row = conn.execute("SELECT * FROM dishes WHERE UPPER(id) = UPPER(?)", (dish_id.strip(),)).fetchone()
        if not dish_row:
            return {"ok": False, "code": "DISH_NOT_FOUND", "error": f"Dish '{dish_id}' not found."}

        rest_row = conn.execute("SELECT * FROM restaurants WHERE id = ?", (dish_row["restaurant_id"],)).fetchone()
        dish_dict = _serialize_dish(dish_row)
        rest_dict = {
            "id": rest_row["id"],
            "name": rest_row["name"],
            "is_open": bool(rest_row["is_open"]),
        }

        # Deterministic code-level guardrails (M5)
        ok, err_code, err_msg = validate_dish_for_user(user, rest_dict, dish_dict, conn=conn)
        if not ok:
            return {"ok": False, "code": err_code, "error": err_msg, "blocked_by_guardrail": True}

        if rest_row["city"].lower() != user["city"].lower():
            return {"ok": False, "code": "OUTSIDE_CITY", "error": "Restaurant is outside your delivery city."}

        # Enforce single-restaurant cart (clear old restaurant items automatically? No — reject cleanly unless empty or same)
        existing_rest = conn.execute(
            "SELECT DISTINCT restaurant_id FROM cart_items WHERE user_id = ?", (user["id"],)
        ).fetchone()
        if expected_empty and existing_rest:
            return {"ok": False, "code": "CART_CHANGED", "error": "Cart is no longer empty; review it before adding this choice."}
        current = view_cart(user, conn)
        replacing = replace_cart_revision is not None
        if replacing and (expected_empty or not current['items'] or current['cart_revision'] != replace_cart_revision):
            return {'ok': False, 'code': 'CART_CHANGED', 'error': 'Cart changed; review it before replacing.'}
        if replacing:
            # Validate the proposed new cart, not the items being replaced.
            current = {'items': [], 'subtotal': 0, 'eta_minutes': 0}
            existing_rest = None
        if (max_total is not None or max_eta_minutes is not None or exclude_allergens or veg_only or jain_only or min_spice is not None or max_spice is not None):
            for candidate in [*current['items'], dish_dict]:
                err = check_allergen_violation(exclude_allergens or [], candidate)
                if not err and veg_only: err = check_diet_violation('veg', candidate)
                if not err and jain_only: err = check_diet_violation('jain', candidate)
                if err: return {"ok": False, "code": "SAFETY_CONSTRAINT", "error": err}
                if (min_spice is not None and candidate['spice_level'] < min_spice) or (max_spice is not None and candidate['spice_level'] > max_spice):
                    return {"ok": False, "code": "SPICE_CONSTRAINT", "error": "Cart does not meet spice requirement."}
            sub = round(current['subtotal'] + dish_dict['price'] * qty, 2)
            total = round(sub + round(sub*TAX_RATE,2) + DELIVERY_FEE_INR, 2)
            eta = max(current['eta_minutes'], compute_eta_minutes(max(10,dish_dict['prep_minutes']), user['lat'], user['lng'], rest_row['lat'], rest_row['lng'])[0])
            if max_total is not None and total > max_total: return {"ok": False, "code": "BUDGET_CONSTRAINT", "error": "Projected total exceeds the stated budget."}
            if max_eta_minutes is not None and eta > max_eta_minutes: return {"ok": False, "code": "ETA_CONSTRAINT", "error": "Projected delivery ETA exceeds the stated limit."}
        if existing_rest and existing_rest["restaurant_id"] != rest_row["id"]:
            return {
                "ok": False,
                "code": "MULTIPLE_RESTAURANTS",
                "error": (
                    f"Your cart currently has items from {existing_rest['restaurant_id']}. "
                    f"Clear your cart first before ordering from {rest_row['name']} ({rest_row['id']})."
                ),
            }

        if replacing:
            # All validation is complete. Delete and insert in the same transaction.
            conn.execute("DELETE FROM cart_items WHERE user_id=?", (user["id"],))
            conn.execute("UPDATE order_confirmations SET used=1 WHERE user_id=? AND used=0", (user["id"],))
        now_iso = datetime.now(timezone.utc).isoformat()
        existing_item = conn.execute(
            "SELECT id, quantity FROM cart_items WHERE user_id = ? AND dish_id = ?",
            (user["id"], dish_row["id"]),
        ).fetchone()
        if existing_item:
            new_qty = existing_item["quantity"] + qty
            if new_qty > 50:
                return {"ok": False, "code": "INVALID_QUANTITY", "error": "Maximum 50 per dish."}
            conn.execute(
                "UPDATE cart_items SET quantity = ?, notes = COALESCE(NULLIF(?, ''), notes) WHERE id = ?",
                (new_qty, notes.strip(), existing_item["id"]),
            )
        else:
            conn.execute(
                """INSERT INTO cart_items (user_id, restaurant_id, dish_id, quantity, notes, added_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (user["id"], rest_row["id"], dish_row["id"], qty, notes.strip(), now_iso),
            )

        cart = view_cart(user, conn)
    return {
        "ok": True,
        "added": {"dish_id": dish_dict["id"], "name": dish_dict["name"], "quantity": qty, "price": dish_dict["price"]},
        "cart": cart,
    }


def update_cart_item(user: Dict[str, Any], dish_id: str, quantity: int) -> Dict[str, Any]:
    """Set exact quantity for a dish in cart (0 removes it)."""
    qty = int(quantity)
    if not 0 <= qty <= 50:
        return {"ok": False, "code": "INVALID_QUANTITY", "error": "Quantity must be 0–50."}
    with get_db() as conn:
        from app.auth import serialize_user
        user = serialize_user(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
        if qty > 0:
            row = conn.execute("SELECT d.*, r.is_open, r.city FROM dishes d JOIN restaurants r ON r.id=d.restaurant_id WHERE upper(d.id)=upper(?)", (dish_id,)).fetchone()
            if row:
                ok, code, error = validate_dish_for_user(user, {"id": row["restaurant_id"], "is_open": bool(row["is_open"])}, _serialize_dish(row))
                if not ok: return {"ok": False, "code": code, "error": error}
                if row["city"].lower() != user["city"].lower(): return {"ok": False, "code": "OUTSIDE_CITY", "error": "Outside delivery city."}
        if qty == 0:
            conn.execute(
                "DELETE FROM cart_items WHERE user_id = ? AND UPPER(dish_id) = UPPER(?)",
                (user["id"], dish_id.strip()),
            )
        else:
            cur = conn.execute(
                "UPDATE cart_items SET quantity = ? WHERE user_id = ? AND UPPER(dish_id) = UPPER(?)",
                (qty, user["id"], dish_id.strip()),
            )
            if cur.rowcount == 0:
                return {"ok": False, "code": "NOT_IN_CART", "error": f"Dish '{dish_id}' is not in your cart."}
    return {"ok": True, "cart": view_cart(user)}


def swap_cart_item(user, old_dish_id, new_dish_id, expected_cart_revision,
                   max_total=None, max_eta_minutes=None, exclude_allergens=None,
                   veg_only=False, jain_only=False, max_spice=None):
    """All-or-nothing safe swap; validates the projected cart under the same write lock."""
    def fail(code, error): return {"ok": False, "code": code, "error": error}
    from app.auth import serialize_user
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        user = serialize_user(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
        rows = conn.execute("""SELECT c.dish_id,c.quantity,c.notes,d.price FROM cart_items c
            JOIN dishes d ON d.id=c.dish_id WHERE c.user_id=?""", (user['id'],)).fetchall()
        if _cart_hash([dict(r) for r in rows]) != expected_cart_revision:
            return fail("CART_CHANGED", "Cart changed since review; refresh before swapping.")
        old = next((r for r in rows if r['dish_id']==old_dish_id.upper()), None)
        if old is None or old_dish_id.upper()==new_dish_id.upper():
            return fail("INVALID_SWAP", "Choose a different replacement for an item in the cart.")
        replacement = conn.execute("SELECT * FROM dishes WHERE id=?", (new_dish_id.upper(),)).fetchone()
        if not replacement: return fail("DISH_NOT_FOUND", "Replacement not found.")
        # Preserve all other items; merge quantity if replacement is already present.
        projected = {r['dish_id']: (r['quantity'], r['notes']) for r in rows if r['dish_id']!=old['dish_id']}
        existing_qty, existing_notes = projected.get(replacement['id'], (0, ''))
        if existing_qty + old['quantity'] > 50: return fail("INVALID_QUANTITY", "Maximum 50 per dish.")
        if existing_notes and old['notes'] and existing_notes != old['notes']:
            return fail("NOTE_CONFLICT", "Replacement has different cooking notes; edit manually.")
        projected[replacement['id']] = (existing_qty+old['quantity'], existing_notes or old['notes'])
        old_dish = conn.execute("SELECT restaurant_id FROM dishes WHERE id=?", (old['dish_id'],)).fetchone()
        rest = conn.execute("SELECT * FROM restaurants WHERE id=?", (replacement['restaurant_id'],)).fetchone()
        if rest['id'] != old_dish['restaurant_id']: return fail("MULTIPLE_RESTAURANTS", "Swap must use the same restaurant.")
        if not rest['is_open'] or rest['city'].lower()!=user['city'].lower(): return fail("UNAVAILABLE_RESTAURANT", "Restaurant closed or outside delivery city.")
        total_sub, prep = 0, 10
        for did, (qty, _) in projected.items():
            dish = _serialize_dish(conn.execute("SELECT * FROM dishes WHERE id=?", (did,)).fetchone())
            if dish['restaurant_id'] != rest['id']: return fail("MULTIPLE_RESTAURANTS", "Cart must contain one restaurant.")
            err = check_diet_violation(user['diet'], dish) or check_allergen_violation(user['allergens']+list(exclude_allergens or []), dish)
            if not err and veg_only: err=check_diet_violation('veg',dish)
            if not err and jain_only: err=check_diet_violation('jain',dish)
            if err: return fail("SAFETY_CONSTRAINT", err)
            if did == replacement['id'] and max_spice is not None and dish['spice_level'] > max_spice: return fail("SPICE_CONSTRAINT", "Replacement exceeds spice limit.")
            total_sub += round(dish['price']*qty, 2); prep=max(prep,dish['prep_minutes'])
        total_sub=round(total_sub,2)
        total=round(total_sub+round(total_sub*TAX_RATE,2)+DELIVERY_FEE_INR,2)
        eta,_,_=compute_eta_minutes(prep,user['lat'],user['lng'],rest['lat'],rest['lng'])
        if max_total is not None and total > max_total: return fail("BUDGET_CONSTRAINT", "Swap exceeds budget; original cart unchanged.")
        if max_eta_minutes is not None and eta > max_eta_minutes: return fail("ETA_CONSTRAINT", "Swap exceeds ETA; original cart unchanged.")
        conn.execute("DELETE FROM cart_items WHERE user_id=? AND dish_id=?",(user['id'],old['dish_id']))
        qty,notes=projected[replacement['id']]
        conn.execute("""INSERT INTO cart_items(user_id,restaurant_id,dish_id,quantity,notes,added_at)
            VALUES(?,?,?,?,?,?) ON CONFLICT(user_id,dish_id) DO UPDATE SET quantity=excluded.quantity,notes=excluded.notes""",
            (user['id'],rest['id'],replacement['id'],qty,notes,datetime.now(timezone.utc).isoformat()))
    return {"ok": True, "cart": view_cart(user)}


def clear_cart(user: Dict[str, Any]) -> Dict[str, Any]:
    with get_db() as conn:
        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user["id"],))
    return {"ok": True, "cart": view_cart(user)}


def preview_order(user: Dict[str, Any], expected_cart_revision=None, max_total=None,
                  max_eta_minutes=None, exclude_allergens=None, veg_only=False, jain_only=False) -> Dict[str, Any]:
    """Create a time-limited, cart-hashed confirmation_id required before place_order."""
    from app.auth import serialize_user
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        user = serialize_user(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
        cart = view_cart(user, conn)
        if not cart["items"]:
            return {"ok": False, "code": "EMPTY_CART", "error": "Your cart is empty. Add items before previewing."}
        if expected_cart_revision is not None and cart['cart_revision'] != expected_cart_revision:
            return {"ok": False, "code": "CART_CHANGED", "error": "Cart changed before preview; review it again."}
        if max_total is not None and cart['total'] > max_total:
            return {"ok": False, "code": "BUDGET_CONSTRAINT", "error": "Cart total exceeds the stated budget."}
        if max_eta_minutes is not None and cart['eta_minutes'] > max_eta_minutes:
            return {"ok": False, "code": "ETA_CONSTRAINT", "error": "Cart ETA exceeds the stated limit."}
        rest_row = conn.execute("SELECT * FROM restaurants WHERE id=?", (cart["restaurant_id"],)).fetchone()
        if not rest_row["is_open"]:
            return {"ok": False, "code": "RESTAURANT_CLOSED", "error": "Restaurant is closed."}
        if rest_row["city"].lower() != user["city"].lower():
            return {"ok": False, "code": "OUTSIDE_CITY", "error": "Outside delivery city."}
        for item in cart["items"]:
            dish = _serialize_dish(conn.execute("SELECT * FROM dishes WHERE id=?", (item["dish_id"],)).fetchone())
            err = check_diet_violation(user["diet"], dish) or check_allergen_violation(user["allergens"], dish)
            if not err: err = check_allergen_violation(exclude_allergens or [], dish)
            if not err and veg_only: err = check_diet_violation('veg', dish)
            if not err and jain_only: err = check_diet_violation('jain', dish)
            if err:
                return {"ok": False, "code": "PROFILE_SAFETY_CHANGED", "error": err, "blocked_by_guardrail": True}

        conf_id = f"CFM_{uuid.uuid4().hex.upper()}"
        expires_at = time.time() + CONFIRMATION_TTL_SECONDS
        c_hash = _cart_hash(cart["items"])
        requires_hv = 1 if cart["total"] > HIGH_VALUE_THRESHOLD_INR else 0
        now_iso = datetime.now(timezone.utc).isoformat()

        conn.execute(
            """INSERT INTO order_confirmations
               (id, user_id, restaurant_id, cart_hash, items_json, subtotal, tax, delivery_fee,
                total, eta_minutes, delivery_address, requires_high_value_confirm, expires_at, used, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)""",
            (
                conf_id,
                user["id"],
                cart["restaurant_id"],
                c_hash,
                json.dumps(cart["items"]),
                cart["subtotal"],
                cart["tax"],
                cart["delivery_fee"],
                cart["total"],
                cart["eta_minutes"],
                user["address"],
                requires_hv,
                expires_at,
                now_iso,
            ),
        )

    msg = f"Preview ready for {cart['restaurant_name']}. Total ₹{cart['total']:.2f}, ETA {cart['eta_minutes']} min."
    if requires_hv:
        msg += (
            f" WARNING: Total exceeds ₹{HIGH_VALUE_THRESHOLD_INR:.0f}. "
            f"User MUST explicitly re-confirm before calling place_order with confirm_high_value=true."
        )
    else:
        msg += " Please confirm to place the order."

    return {
        "ok": True,
        "confirmation_id": conf_id,
        "expires_in_seconds": CONFIRMATION_TTL_SECONDS,
        "requires_high_value_confirm": bool(requires_hv),
        "restaurant_id": cart["restaurant_id"],
        "restaurant_name": cart["restaurant_name"],
        "items": cart["items"],
        "subtotal": cart["subtotal"],
        "tax": cart["tax"],
        "delivery_fee": cart["delivery_fee"],
        "total": cart["total"],
        "eta_minutes": cart["eta_minutes"],
        "delivery_address": user["address"],
        "message": msg,
        "default_budget": user["budget"],
        "over_default_budget": cart["total"] > user["budget"],
        "safety_note": "Allergen tags are catalogue data; kitchen cross-contact is not assessed.",
    }


def place_order(
    user: Dict[str, Any],
    confirmation_id: str,
    confirm_high_value: bool = False,
) -> Dict[str, Any]:
    """Place an order — strictly requires a valid, unexpired, unused confirmation_id from preview_order."""
    if not confirmation_id or not str(confirmation_id).strip():
        log_guardrail_event(user.get("id"), "MISSING_CONFIRMATION", "Attempted place_order without confirmation_id")
        return {
            "ok": False,
            "code": "CONFIRMATION_REQUIRED",
            "error": "place_order requires a valid confirmation_id returned by preview_order.",
        }

    cid = str(confirmation_id).strip()
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conf = conn.execute(
            "SELECT * FROM order_confirmations WHERE id = ?", (cid,)
        ).fetchone()
        if not conf:
            conn.execute("INSERT INTO guardrail_events (user_id,event_type,detail,created_at) VALUES (?,?,?,?)", (user["id"], "INVALID_CONFIRMATION", "Unknown confirmation", datetime.now(timezone.utc).isoformat()))
            return {
                "ok": False,
                "code": "INVALID_CONFIRMATION",
                "error": f"Confirmation id '{cid}' is invalid or does not exist.",
            }
        if conf["user_id"] != user["id"]:
            conn.execute("INSERT INTO guardrail_events (user_id,event_type,detail,created_at) VALUES (?,?,?,?)", (user["id"], "CROSS_USER_CONFIRMATION", "Foreign confirmation", datetime.now(timezone.utc).isoformat()))
            return {
                "ok": False,
                "code": "FORBIDDEN_CONFIRMATION",
                "error": "This confirmation id does not belong to the authenticated user.",
            }
        if conf["used"]:
            return {
                "ok": False,
                "code": "CONFIRMATION_ALREADY_USED",
                "error": f"Confirmation id '{cid}' has already been used.",
            }
        if float(conf["expires_at"]) < time.time():
            return {
                "ok": False,
                "code": "CONFIRMATION_EXPIRED",
                "error": f"Confirmation id '{cid}' has expired. Call preview_order again.",
            }

        # Re-check current profile and catalogue under the write transaction.
        # Check restaurant still open
        rest = conn.execute("SELECT * FROM restaurants WHERE id = ?", (conf["restaurant_id"],)).fetchone()
        closed_err = check_restaurant_open({"id": rest["id"], "name": rest["name"], "is_open": bool(rest["is_open"])})
        if closed_err:
            return {"ok": False, "code": "RESTAURANT_CLOSED", "error": closed_err}

        from app.auth import serialize_user
        fresh = serialize_user(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
        if fresh["address"] != conf["delivery_address"] or fresh["city"].lower() != rest["city"].lower():
            return {"ok": False, "code": "PROFILE_CHANGED", "error": "Delivery address or city changed; preview again."}
        for item in json.loads(conf["items_json"]):
            dish = conn.execute("SELECT * FROM dishes WHERE id=?", (item["dish_id"],)).fetchone()
            err = check_diet_violation(fresh["diet"], _serialize_dish(dish)) or check_allergen_violation(fresh["allergens"], _serialize_dish(dish))
            if err: return {"ok": False, "code": "PROFILE_SAFETY_CHANGED", "error": err}
        if conf["profile_invalidated"]:
            return {"ok": False, "code": "PROFILE_CHANGED", "error": "Safety, budget or delivery profile changed since preview. Review again."}
        if conf["cart_invalidated"]:
            return {"ok": False, "code": "CART_MODIFIED", "error": "Cart edited since preview. Review again, even if the old items were restored."}
        # Require a separate server-observed high-value challenge before accepting true.
        hv_err = check_high_value(float(conf["total"]), confirm_high_value=(confirm_high_value is True and bool(conf["high_value_challenged"])))
        if hv_err:
            conn.execute("UPDATE order_confirmations SET high_value_challenged=1 WHERE id=?", (cid,))
            return {"ok": False, "code": "HIGH_VALUE_CONFIRM_REQUIRED", "error": hv_err}

        # Verify current cart still matches confirmation hash (prevents silent swaps)
        current_rows = conn.execute(
            """SELECT c.dish_id, c.quantity, c.notes, d.price
               FROM cart_items c JOIN dishes d ON c.dish_id = d.id
               WHERE c.user_id = ?""",
            (user["id"],),
        ).fetchall()
        curr_items = [{"dish_id": r["dish_id"], "quantity": int(r["quantity"]), "price": float(r["price"]), "notes": r["notes"]} for r in current_rows]
        if _cart_hash(curr_items) != conf["cart_hash"]:
            return {
                "ok": False,
                "code": "CART_MODIFIED",
                "error": "Your cart changed after preview_order. Call preview_order again to get a fresh confirmation id.",
            }

        # Atomic order creation
        order_id = f"ORD_{uuid.uuid4().hex[:10].upper()}"
        now_ts = time.time()
        now_iso = datetime.fromtimestamp(now_ts, tz=timezone.utc).isoformat()
        history = [{"status": "PLACED", "at": now_iso}]

        conn.execute("UPDATE order_confirmations SET used = 1 WHERE id = ?", (cid,))
        conn.execute(
            """INSERT INTO orders
               (id, user_id, restaurant_id, restaurant_name, confirmation_id, items_json,
                subtotal, tax, delivery_fee, total, eta_minutes, delivery_address,
                status, status_history_json, placed_at, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PLACED', ?, ?, ?)""",
            (
                order_id,
                user["id"],
                rest["id"],
                rest["name"],
                cid,
                conf["items_json"],
                conf["subtotal"],
                conf["tax"],
                conf["delivery_fee"],
                conf["total"],
                conf["eta_minutes"],
                conf["delivery_address"],
                json.dumps(history),
                now_ts,
                now_iso,
            ),
        )
        from app.passport import create_passport
        passport = create_passport(conn, order_id=order_id, conf=conf, placed_at=now_iso)
        conn.execute("DELETE FROM cart_items WHERE user_id = ?", (user["id"],))
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        return {"ok": True, "order": _sync_order_status(conn, row), "safety_passport": passport}


def track_order(user: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    """Track an order belonging to the authenticated user (auto-advances via simulator)."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE UPPER(id) = UPPER(?)", (order_id.strip(),)).fetchone()
        if not row:
            return {"ok": False, "code": "ORDER_NOT_FOUND", "error": f"Order '{order_id}' not found."}
        if row["user_id"] != user["id"]:
            return {"ok": False, "code": "FORBIDDEN", "error": "You can only track your own orders."}
        return {"ok": True, "order": _sync_order_status(conn, row)}


def cancel_order(user: Dict[str, Any], order_id: str, reason: str = "User requested cancellation") -> Dict[str, Any]:
    """Cancel an order before it is OUT_FOR_DELIVERY or DELIVERED."""
    with get_db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE UPPER(id) = UPPER(?)", (order_id.strip(),)).fetchone()
        if not row:
            return {"ok": False, "code": "ORDER_NOT_FOUND", "error": f"Order '{order_id}' not found."}
        if row["user_id"] != user["id"]:
            return {"ok": False, "code": "FORBIDDEN", "error": "You can only cancel your own orders."}

        synced = _sync_order_status(conn, row)
        if synced["status"] == "CANCELLED":
            return {"ok": True, "order": synced, "message": "Order was already cancelled."}
        if synced["status"] in ("OUT_FOR_DELIVERY", "DELIVERED"):
            return {
                "ok": False,
                "code": "CANNOT_CANCEL",
                "error": f"Order is already {synced['status']} and cannot be cancelled.",
            }

        history = synced["status_history"]
        history.append({
            "status": "CANCELLED",
            "at": datetime.now(timezone.utc).isoformat(),
            "reason": reason[:200],
        })
        conn.execute(
            "UPDATE orders SET status = 'CANCELLED', status_history_json = ? WHERE id = ?",
            (json.dumps(history), row["id"]),
        )
        updated = conn.execute("SELECT * FROM orders WHERE id = ?", (row["id"],)).fetchone()
        return {"ok": True, "order": _sync_order_status(conn, updated), "message": "Order cancelled successfully."}


def list_user_orders(user: Dict[str, Any]) -> List[Dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM orders WHERE user_id = ? ORDER BY placed_at DESC LIMIT 25",
            (user["id"],),
        ).fetchall()
        return [_sync_order_status(conn, r) for r in rows]


def get_user_usual(user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Preference memory (G2): return user's most frequently ordered restaurant & items."""
    orders = list_user_orders(user)
    valid = [o for o in orders if o["status"] != "CANCELLED" and o["items"]]
    if not valid:
        return None
    freq: Dict[str, Dict[str, Any]] = {}
    for o in valid:
        rid = o["restaurant_id"]
        if rid not in freq:
            freq[rid] = {"count": 0, "restaurant_id": rid, "restaurant_name": o["restaurant_name"], "last_items": o["items"]}
        freq[rid]["count"] += 1
    top = max(freq.values(), key=lambda x: x["count"])
    return top
