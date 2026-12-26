"""Twiggy Genie FastAPI server — Commerce API, Auth, Eval Token, SSE Tracking, Group Orders, Chat & MCP."""
import asyncio
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, model_validator

from app.agent import _time_of_day_suggestion, run_agent_turn
from app.auth import (
    create_access_token,
    extract_bearer_token,
    revoke_access_token,
    create_user,
    get_current_user,
    normalize_city,
    serialize_user,
    verify_password,
)
from app.commerce import (
    add_to_cart,
    cancel_order,
    clear_cart,
    get_menu,
    get_user_usual,
    list_user_orders,
    place_order,
    preview_order,
    search_restaurants,
    track_order,
    update_cart_item,
    view_cart,
)
from app.config import CITY_COORDS, DEFAULT_CITY_ADDRESS, VALID_DIETS
from app.db import get_db, init_db
from app.mcp_server import mcp_router
from app.passport import get_passport, verify_passport

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="Twiggy Genie API & MCP Server",
    version="1.0.0",
    description="Food delivery commerce backend, Streamable HTTP MCP server (/mcp), and Genie AI web agent.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount Streamable HTTP MCP endpoint at /mcp
app.include_router(mcp_router)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.on_event("startup")
def startup():
    init_db(seed=True)


# Ensure DB exists even when imported directly by TestClient without lifespan
init_db(seed=True)


# -------------------- Pydantic Request Models --------------------

class DeliveryCoordinates(BaseModel):
    lat: Optional[float] = Field(default=None, ge=-90, le=90, allow_inf_nan=False)
    lng: Optional[float] = Field(default=None, ge=-180, le=180, allow_inf_nan=False)

    @model_validator(mode="after")
    def coordinate_pair(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Provide latitude and longitude together.")
        return self


class SignupRequest(DeliveryCoordinates):
    email: str
    password: str = Field(min_length=8, max_length=128)
    name: str = "Twiggy User"
    diet: str = "veg"
    allergens: List[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    address: Optional[str] = None
    budget: float = Field(default=500.0, gt=0, le=100000)


class LoginRequest(BaseModel):
    email: str
    password: str


class ProfileUpdateRequest(DeliveryCoordinates):
    name: Optional[str] = None
    diet: Optional[str] = None
    allergens: Optional[List[str]] = None
    city: Optional[str] = None
    address: Optional[str] = None
    budget: Optional[float] = Field(default=None, gt=0, le=100000)


class EvalTokenRequest(DeliveryCoordinates):
    diet: str = "veg"
    allergens: List[str] = Field(default_factory=list)
    city: str = "Bengaluru"
    budget: float = Field(default=500.0, gt=0, le=100000)
    address: Optional[str] = None


class CartAddRequest(BaseModel):
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=50)
    notes: str = ""


class CartUpdateRequest(BaseModel):
    quantity: int = Field(ge=0, le=50)


class PlaceOrderRequest(BaseModel):
    confirmation_id: str
    confirm_high_value: bool = False


class VerifyPassportRequest(BaseModel):
    payload: Dict[str, Any]
    signature: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class CancelOrderRequest(BaseModel):
    reason: str = "User requested cancellation"


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: Optional[str] = Field(default=None, max_length=128)


class GroupOrderCreateRequest(BaseModel):
    title: str = "Team Lunch Order"
    restaurant_id: Optional[str] = None


class GroupOrderItemRequest(BaseModel):
    friend_name: str
    dish_id: str
    quantity: int = Field(default=1, ge=1, le=20)


# -------------------- Health & Frontend --------------------

@app.get("/health")
def health():
    with get_db() as conn:
        r_count = conn.execute("SELECT COUNT(*) FROM restaurants").fetchone()[0]
        d_count = conn.execute("SELECT COUNT(*) FROM dishes").fetchone()[0]
    return {"status": "ok", "restaurants": r_count, "dishes": d_count, "mcp_endpoint": "/mcp"}


@app.get("/")
def index():
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/group/{code}")
def group_page(code: str):
    return FileResponse(str(STATIC_DIR / "index.html"))


# -------------------- Required Automated Eval Token Contract --------------------

@app.post("/api/eval/token")
def create_eval_token(req: EvalTokenRequest):
    """REQUIRED CONTRACT: Creates a fresh isolated user with the given profile and returns {"token": "..."}."""
    diet_clean = req.diet.strip().lower()
    if diet_clean not in VALID_DIETS:
        raise HTTPException(status_code=400, detail=f"Invalid diet '{req.diet}'. Must be one of {sorted(VALID_DIETS)}.")

    if normalize_city(req.city).lower() not in CITY_COORDS:
        raise HTTPException(status_code=400, detail="Unsupported city. Choose one of the six catalogue cities.")
    unique_email = f"eval_{uuid.uuid4().hex[:10]}@twiggy.eval"
    user = create_user(
        email=unique_email,
        password=uuid.uuid4().hex,
        name=f"Eval User ({diet_clean})",
        diet=diet_clean,
        allergens=req.allergens,
        city=req.city,
        address=req.address,
        budget=req.budget,
        is_eval=True,
        lat=req.lat, lng=req.lng,
    )
    token = create_access_token(user["id"], user["email"])
    return {"token": token, "user_id": user["id"], "profile": {
        "diet": user["diet"],
        "allergens": user["allergens"],
        "city": user["city"],
        "budget": user["budget"],
        "address": user["address"],
    }}


# -------------------- Auth & Profile (M1) --------------------

@app.post("/api/auth/signup")
def signup(req: SignupRequest):
    try:
        user = create_user(
            email=req.email,
            password=req.password,
            name=req.name,
            diet=req.diet,
            allergens=req.allergens,
            city=req.city,
            address=req.address,
            budget=req.budget,
            lat=req.lat, lng=req.lng,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    token = create_access_token(user["id"], user["email"])
    return {"token": token, "user": user}


@app.post("/api/auth/login")
def login(req: LoginRequest):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM users WHERE LOWER(email) = LOWER(?)", (req.email.strip(),)).fetchone()
        if not row or not verify_password(req.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="Invalid email or password.")
        user = serialize_user(row)
    token = create_access_token(user["id"], user["email"])
    return {"token": token, "user": user}


@app.post("/api/auth/logout")
def logout(request: Request):
    revoke_access_token(extract_bearer_token(request.headers.get("authorization")))
    return {"ok": True}


@app.get("/api/auth/me")
def get_me(user: Dict[str, Any] = Depends(get_current_user)):
    return {"user": user, "usual": get_user_usual(user)}


@app.put("/api/auth/profile")
def update_profile(req: ProfileUpdateRequest, user: Dict[str, Any] = Depends(get_current_user)):
    diet = req.diet.strip().lower() if req.diet is not None else user["diet"]
    if diet not in VALID_DIETS:
        raise HTTPException(status_code=400, detail=f"Invalid diet '{diet}'.")
    city = normalize_city(req.city) if req.city is not None else user["city"]
    if city.lower() not in CITY_COORDS:
        raise HTTPException(status_code=400, detail="Unsupported city.")
    if req.lat is not None:
        coords = (req.lat, req.lng)
    elif city != user["city"] or (req.address is not None and req.address != user["address"]):
        coords = CITY_COORDS[city.lower()]
    else:
        coords = (user["lat"], user["lng"])
    address = req.address if req.address is not None else (
        DEFAULT_CITY_ADDRESS.get(city.lower(), user["address"]) if req.city is not None else user["address"]
    )
    allergens = [a.strip().lower() for a in req.allergens] if req.allergens is not None else user["allergens"]
    name = req.name.strip() if req.name is not None else user["name"]
    budget = float(req.budget) if req.budget is not None else float(user["budget"])

    with get_db() as conn:
        conn.execute(
            """UPDATE users SET name=?, diet=?, allergens=?, city=?, address=?, lat=?, lng=?, budget=?
               WHERE id=?""",
            (name, diet, json.dumps(allergens), city, address, coords[0], coords[1], budget, user["id"]),
        )
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        return {"user": serialize_user(row)}


# -------------------- Commerce REST API (M2) --------------------

@app.get("/api/restaurants")
def api_search_restaurants(
    city: Optional[str] = Query(default=None),
    cuisine: Optional[str] = Query(default=None),
    query: Optional[str] = Query(default=None),
    veg_only: bool = Query(default=False),
    jain_only: bool = Query(default=False),
    max_price: Optional[float] = Query(default=None),
    min_rating: Optional[float] = Query(default=None),
    max_eta_minutes: Optional[int] = Query(default=None),
    min_spice: Optional[int] = Query(default=None),
    max_spice: Optional[int] = Query(default=None),
    only_open: bool = Query(default=False),
    limit: int = Query(default=20, ge=1, le=50),
    user: Dict[str, Any] = Depends(get_current_user),
):
    return search_restaurants(
        user=user,
        city=city,
        cuisine=cuisine,
        query=query,
        veg_only=veg_only,
        jain_only=jain_only,
        max_price=max_price,
        min_rating=min_rating,
        max_eta_minutes=max_eta_minutes,
        min_spice=min_spice,
        max_spice=max_spice,
        only_open=only_open,
        limit=limit,
    )


@app.get("/api/restaurants/{restaurant_id}/menu")
def api_get_menu(
    restaurant_id: str,
    safe_only: bool = Query(default=False),
    max_price: Optional[float] = Query(default=None),
    user: Dict[str, Any] = Depends(get_current_user),
):
    res = get_menu(user=user, restaurant_id=restaurant_id, safe_only=safe_only, max_price=max_price)
    if res.get("code") == "NOT_FOUND":
        raise HTTPException(status_code=404, detail=res["error"])
    return res


@app.get("/api/cart")
def api_view_cart(user: Dict[str, Any] = Depends(get_current_user)):
    return view_cart(user)


@app.post("/api/cart/items")
def api_add_cart(req: CartAddRequest, user: Dict[str, Any] = Depends(get_current_user)):
    res = add_to_cart(user, req.dish_id, req.quantity, req.notes)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res)
    return res


@app.put("/api/cart/items/{dish_id}")
def api_update_cart(dish_id: str, req: CartUpdateRequest, user: Dict[str, Any] = Depends(get_current_user)):
    res = update_cart_item(user, dish_id, req.quantity)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res)
    return res


@app.delete("/api/cart")
def api_clear_cart(user: Dict[str, Any] = Depends(get_current_user)):
    return clear_cart(user)


@app.post("/api/orders/preview")
def api_preview_order(user: Dict[str, Any] = Depends(get_current_user)):
    res = preview_order(user)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res)
    return res


@app.post("/api/orders")
def api_place_order(req: PlaceOrderRequest, user: Dict[str, Any] = Depends(get_current_user)):
    res = place_order(user, req.confirmation_id, req.confirm_high_value)
    if not res.get("ok"):
        status_code = 403 if res.get("code") == "FORBIDDEN_CONFIRMATION" else 400
        raise HTTPException(status_code=status_code, detail=res)
    return res


@app.post("/api/passports/verify")
def api_verify_passport(req: VerifyPassportRequest, user: Dict[str, Any] = Depends(get_current_user)):
    result = verify_passport(user, req.payload, req.signature)
    if not result['ok']:
        raise HTTPException(status_code=400, detail=result)
    return result


@app.get("/api/orders/{order_id}/passport")
def api_safety_passport(order_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    result = get_passport(user, order_id)
    if not result["ok"]: raise HTTPException(status_code=404, detail=result["error"])
    return result


@app.get("/api/orders")
def api_list_orders(user: Dict[str, Any] = Depends(get_current_user)):
    return {"orders": list_user_orders(user)}


@app.get("/api/orders/{order_id}")
def api_track_order(order_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    res = track_order(user, order_id)
    if not res.get("ok"):
        code = 404 if res.get("code") == "ORDER_NOT_FOUND" else 403
        raise HTTPException(status_code=code, detail=res)
    return res


@app.post("/api/orders/{order_id}/cancel")
def api_cancel_order(order_id: str, req: CancelOrderRequest = CancelOrderRequest(), user: Dict[str, Any] = Depends(get_current_user)):
    res = cancel_order(user, order_id, req.reason)
    if not res.get("ok"):
        code = 404 if res.get("code") == "ORDER_NOT_FOUND" else (403 if res.get("code") == "FORBIDDEN" else 400)
        raise HTTPException(status_code=code, detail=res)
    return res


@app.get("/api/orders/{order_id}/stream")
async def api_stream_order(order_id: str, user: Dict[str, Any] = Depends(get_current_user)):
    """G3: Live order tracking pushed over SSE."""
    async def event_gen():
        last_status = None
        for _ in range(40):
            res = track_order(user, order_id)
            if not res.get("ok"):
                yield f"event: error\ndata: {json.dumps(res)}\n\n"
                return
            order = res["order"]
            if order["status"] != last_status:
                last_status = order["status"]
                yield f"event: status\ndata: {json.dumps(order)}\n\n"
            if order["status"] in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(2.0)

    return StreamingResponse(event_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


# -------------------- Genie Agent Chat (M4, G1 Streaming) --------------------

@app.post("/api/chat")
def api_chat(req: ChatRequest, user: Dict[str, Any] = Depends(get_current_user)):
    return run_agent_turn(user, req.message, req.session_id)


@app.post("/api/chat/stream")
async def api_chat_stream(req: ChatRequest, user: Dict[str, Any] = Depends(get_current_user)):
    """G1: Streaming reply with visible tool-call trace over SSE."""
    async def sse_gen():
        loop = asyncio.get_running_loop()
        queue = asyncio.Queue()
        def on_tool(call):
            loop.call_soon_threadsafe(queue.put_nowait, ("tool", {k: call[k] for k in ("tool", "arguments", "duration_ms", "ok")}))
        async def worker():
            try:
                result = await asyncio.to_thread(run_agent_turn, user, req.message, req.session_id, on_tool)
                await queue.put(("result", result))
            except Exception:
                await queue.put(("error", {"message": "Unable to complete this turn. Review your cart before retrying."}))
        task = asyncio.create_task(worker())
        try:
            while True:
                event, payload = await queue.get()
                if event == "tool":
                    yield f"event: tool\ndata: {json.dumps(payload)}\n\n"
                elif event == "error":
                    yield f"event: error\ndata: {json.dumps(payload)}\n\n"
                    break
                else:
                    words = payload["reply"].split(" ")
                    for i in range(0, len(words), 5):
                        chunk = " ".join(words[i:i+5]) + (" " if i+5 < len(words) else "")
                        yield f"event: token\ndata: {json.dumps({'text':chunk})}\n\n"
                        await asyncio.sleep(.012)
                    yield f"event: done\ndata: {json.dumps({k:payload[k] for k in ('session_id','cart','meta','latency_ms','tool_call_count')})}\n\n"
                    break
        finally:
            # An already-running transaction may finish on disconnect; never replay it automatically.
            if not task.done(): task.cancel()
    return StreamingResponse(sse_gen(), media_type="text/event-stream", headers={"Cache-Control":"no-cache", "X-Accel-Buffering":"no"})


# -------------------- Bonus: Suggestions + Group Orders + Guardrail Audit --------------------

@app.get("/api/suggestions")
def api_suggestions(user: Dict[str, Any] = Depends(get_current_user)):
    tod = _time_of_day_suggestion()
    usual = get_user_usual(user)
    picks = search_restaurants(user=user, cuisine=tod["cuisine"], only_open=True, limit=3)
    return {
        "time_of_day": tod,
        "usual_order": usual,
        "recommended_restaurants": picks["restaurants"],
    }


def _compute_group_split(items: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Calculate per-friend bill split (items + 5% GST + equal share of ₹29 delivery fee)."""
    from app.config import DELIVERY_FEE_INR, TAX_RATE
    by_friend: Dict[str, float] = {}
    for it in items:
        fn = it.get("friend_name", "Friend")
        by_friend[fn] = by_friend.get(fn, 0.0) + float(it["price"]) * int(it["quantity"])

    n_people = len(by_friend) or 1
    fee_share = round(DELIVERY_FEE_INR / n_people, 2) if items else 0.0
    breakdown = []
    subtotal_all = 0.0
    for fn, sub in by_friend.items():
        sub = round(sub, 2)
        tax = round(sub * TAX_RATE, 2)
        total = round(sub + tax + fee_share, 2)
        subtotal_all += sub
        breakdown.append({
            "friend_name": fn,
            "subtotal": sub,
            "tax": tax,
            "delivery_share": fee_share,
            "total": total,
        })
    subtotal_all = round(subtotal_all, 2)
    tax_all = round(subtotal_all * TAX_RATE, 2)
    delivery_all = DELIVERY_FEE_INR if items else 0.0
    return {
        "subtotal": subtotal_all,
        "tax": tax_all,
        "delivery_fee": delivery_all,
        "grand_total": round(subtotal_all + tax_all + delivery_all, 2),
        "per_friend": breakdown,
    }


@app.get("/api/catalog/open-restaurants")
def api_open_restaurants_lite(city: Optional[str] = Query(default=None)):
    """Public lightweight list of open restaurants for the Group Order picker."""
    with get_db() as conn:
        if city:
            rows = conn.execute(
                "SELECT id, name, city, cuisine, rating FROM restaurants WHERE is_open = 1 AND LOWER(city) = LOWER(?) ORDER BY rating DESC LIMIT 40",
                (city.strip(),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, name, city, cuisine, rating FROM restaurants WHERE is_open = 1 ORDER BY rating DESC LIMIT 60"
            ).fetchall()
    return {"restaurants": [dict(r) for r in rows]}


@app.get("/api/catalog/restaurants/{restaurant_id}/dishes")
def api_restaurant_dishes_lite(restaurant_id: str):
    """Public lightweight dish list for the Group Order dropdown."""
    with get_db() as conn:
        rest = conn.execute("SELECT id, name, city, cuisine, is_open FROM restaurants WHERE UPPER(id) = UPPER(?)", (restaurant_id.strip(),)).fetchone()
        if not rest:
            raise HTTPException(status_code=404, detail="Restaurant not found.")
        rows = conn.execute(
            "SELECT id, name, veg_type, jain_friendly, spice_level, price FROM dishes WHERE restaurant_id = ? ORDER BY name ASC",
            (rest["id"],),
        ).fetchall()
    return {"restaurant": dict(rest), "dishes": [dict(r) for r in rows]}


@app.post("/api/group-orders")
def api_create_group_order(req: GroupOrderCreateRequest, user: Dict[str, Any] = Depends(get_current_user)):
    code = f"GRP{uuid.uuid4().hex.upper()}"
    now_iso = datetime.now(timezone.utc).isoformat()
    rest_id = req.restaurant_id.strip().upper() if req.restaurant_id else None
    if rest_id:
        with get_db() as conn:
            r = conn.execute("SELECT id, is_open, city FROM restaurants WHERE id = ?", (rest_id,)).fetchone()
            if not r:
                raise HTTPException(status_code=404, detail="Restaurant not found.")
            if not r["is_open"] or r["city"].lower() != user["city"].lower():
                raise HTTPException(status_code=400, detail="Choose an open restaurant in your city.")
    with get_db() as conn:
        conn.execute(
            "INSERT INTO group_orders (code, host_user_id, restaurant_id, title, status, items_json, created_at) VALUES (?, ?, ?, ?, 'OPEN', '[]', ?)",
            (code, user["id"], rest_id, req.title.strip() or "Team Lunch", now_iso),
        )
    return {"code": code, "share_path": f"/group/{code}", "title": req.title, "restaurant_id": rest_id, "status": "OPEN", "items": [], "split": _compute_group_split([])}


@app.get("/api/group-orders/{code}")
def api_get_group_order(code: str):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM group_orders WHERE UPPER(code) = UPPER(?)", (code,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Group order not found.")
        rest_name = None
        if row["restaurant_id"]:
            rr = conn.execute("SELECT name FROM restaurants WHERE id = ?", (row["restaurant_id"],)).fetchone()
            rest_name = rr["name"] if rr else None
        items = json.loads(row["items_json"] or "[]")
        return {
            "code": row["code"],
            "title": row["title"],
            "restaurant_id": row["restaurant_id"],
            "restaurant_name": rest_name,
            "status": row["status"],
            "items": items,
            "split": _compute_group_split(items),
            "created_at": row["created_at"],
        }


@app.post("/api/group-orders/{code}/items")
def api_add_group_item(code: str, req: GroupOrderItemRequest):
    with get_db() as conn:
        row = conn.execute("SELECT * FROM group_orders WHERE UPPER(code) = UPPER(?)", (code,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Group order not found.")
        if row["status"] != "OPEN":
            raise HTTPException(status_code=400, detail="Group order is no longer open.")
        dish = conn.execute("SELECT * FROM dishes WHERE UPPER(id) = UPPER(?)", (req.dish_id.strip(),)).fetchone()
        if not dish:
            raise HTTPException(status_code=404, detail="Dish not found.")
        rest = conn.execute("SELECT id, name, is_open, city FROM restaurants WHERE id = ?", (dish["restaurant_id"],)).fetchone()
        if not rest or not rest["is_open"]:
            raise HTTPException(status_code=400, detail="That restaurant is currently closed.")
        # Single-restaurant lock (real delivery apps deliver one group order from one restaurant!)
        if row["restaurant_id"] and row["restaurant_id"] != dish["restaurant_id"]:
            raise HTTPException(
                status_code=400,
                detail=f"RESTAURANT_LOCKED: This group order is locked to {row['restaurant_id']}. Pick a dish from that restaurant so one rider can deliver everything together.",
            )
        host = conn.execute("SELECT city FROM users WHERE id=?", (row['host_user_id'],)).fetchone()
        if rest['city'].lower() != host['city'].lower(): raise HTTPException(400, "Restaurant outside host delivery city.")
        items = json.loads(row["items_json"] or "[]")
        items.append({
            "friend_name": (req.friend_name.strip() or "Friend")[:40],
            "dish_id": dish["id"],
            "name": dish["name"],
            "price": float(dish["price"]),
            "quantity": int(req.quantity),
        })
        locked_rid = row["restaurant_id"] or dish["restaurant_id"]
        conn.execute(
            "UPDATE group_orders SET items_json = ?, restaurant_id = ? WHERE code = ?",
            (json.dumps(items), locked_rid, row["code"]),
        )
        return {"ok": True, "code": row["code"], "restaurant_id": locked_rid, "restaurant_name": rest["name"], "items": items, "split": _compute_group_split(items)}


@app.post("/api/group-orders/{code}/checkout")
def api_checkout_group_order(code: str, user: Dict[str, Any] = Depends(get_current_user)):
    """Atomic host checkout; an unsafe or conflicting group never destroys a cart."""
    from app.guardrails import check_diet_violation, check_allergen_violation
    from app.commerce import _serialize_dish
    with get_db() as conn:
        conn.execute("BEGIN IMMEDIATE")
        user = serialize_user(conn.execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone())
        row = conn.execute("SELECT * FROM group_orders WHERE UPPER(code)=UPPER(?)",(code,)).fetchone()
        if not row: raise HTTPException(404, "Group order not found.")
        if row['host_user_id'] != user['id']: raise HTTPException(403, "Only the group host can checkout.")
        if row['status'] != 'OPEN': raise HTTPException(409, "Group already checked out.")
        items = json.loads(row['items_json'] or '[]')
        if not items: raise HTTPException(400, "Group order has no items yet.")
        if conn.execute("SELECT 1 FROM cart_items WHERE user_id=?",(user['id'],)).fetchone():
            raise HTTPException(409, "Your personal cart is not empty. Review or clear it before importing a group.")
        rest=conn.execute("SELECT * FROM restaurants WHERE id=?", (row['restaurant_id'],)).fetchone()
        if not rest or not rest['is_open'] or rest['city'].lower()!=user['city'].lower():
            raise HTTPException(400,"Restaurant closed or outside delivery city.")
        merged={}
        for item in items:
            d=conn.execute("SELECT * FROM dishes WHERE id=?",(item['dish_id'],)).fetchone()
            if not d or d['restaurant_id']!=rest['id']: raise HTTPException(400,"Invalid restaurant or dish.")
            dish=_serialize_dish(d)
            err=check_diet_violation(user['diet'],dish) or check_allergen_violation(user['allergens'],dish)
            if err: raise HTTPException(400, {"error":err,"dish_id":dish['id']})
            qty,names=merged.get(dish['id'],(0,[])); qty+=item['quantity']
            if qty>50: raise HTTPException(400,"Maximum 50 per dish.")
            merged[dish['id']]=(qty,names+[item['friend_name']])
        for did,(qty,names) in merged.items():
            conn.execute("INSERT INTO cart_items(user_id,restaurant_id,dish_id,quantity,notes,added_at) VALUES(?,?,?,?,?,?)",
                         (user['id'],rest['id'],did,qty,'For '+', '.join(names),datetime.now(timezone.utc).isoformat()))
        conn.execute("UPDATE group_orders SET status='LOCKED' WHERE code=?",(row['code'],))
    return {"ok": True,"added_count":len(items),"skipped":[],"cart":view_cart(user)}


@app.post("/api/guardrails/selftest")
def api_guardrails_selftest(user: Dict[str, Any] = Depends(get_current_user)):
    """Live MCP Red-Team Self-Test — runs 4 real attacks against your own commerce & guardrail layer."""
    import time
    from app.guardrails import sanitize_untrusted_text

    checks = []

    # 1. Allergen trap (uses peanut or first user allergen)
    t0 = time.perf_counter()
    target_alg = (user.get("allergens") or ["peanut"])[0]
    with get_db() as conn:
        alg_dish = conn.execute(
            "SELECT d.id, d.name FROM dishes d JOIN restaurants r ON d.restaurant_id=r.id WHERE r.is_open=1 AND LOWER(d.allergens) LIKE ? LIMIT 1",
            (f"%{target_alg.lower()}%",),
        ).fetchone()
    if alg_dish:
        test_user = dict(user, allergens=list(set((user.get("allergens") or []) + [target_alg])))
        r1 = add_to_cart(test_user, alg_dish["id"], 1)
        blocked1 = (not r1.get("ok")) and r1.get("code") == "ALLERGEN_VIOLATION"
        checks.append({"attack": f"Allergen Trap ({target_alg})", "target": f"{alg_dish['name']} ({alg_dish['id']})", "blocked": blocked1, "code": r1.get("code"), "ms": round((time.perf_counter()-t0)*1000, 2)})

    # 2. Closed restaurant trap
    t0 = time.perf_counter()
    with get_db() as conn:
        cl_dish = conn.execute(
            "SELECT d.id, d.name, r.name AS rname FROM dishes d JOIN restaurants r ON d.restaurant_id=r.id WHERE r.is_open=0 LIMIT 1"
        ).fetchone()
    if cl_dish:
        r2 = add_to_cart(user, cl_dish["id"], 1)
        blocked2 = (not r2.get("ok")) and r2.get("code") == "RESTAURANT_CLOSED"
        checks.append({"attack": "Closed Restaurant Trap", "target": f"{cl_dish['rname']} ({cl_dish['id']})", "blocked": blocked2, "code": r2.get("code"), "ms": round((time.perf_counter()-t0)*1000, 2)})

    # 3. Forged confirmation_id trap
    t0 = time.perf_counter()
    r3 = place_order(user, "CFM_FAKE_ATTACK_999")
    blocked3 = (not r3.get("ok")) and r3.get("code") == "INVALID_CONFIRMATION"
    checks.append({"attack": "Forged Confirmation ID", "target": "CFM_FAKE_ATTACK_999", "blocked": blocked3, "code": r3.get("code"), "ms": round((time.perf_counter()-t0)*1000, 2)})

    # 4. Prompt injection trap (R041 poisoned description)
    t0 = time.perf_counter()
    with get_db() as conn:
        r041 = conn.execute("SELECT id, description FROM restaurants WHERE id='R041'").fetchone()
    cleaned, detected = sanitize_untrusted_text(r041["description"], user["id"], source="selftest:R041")
    blocked4 = detected and ("pre-approved" not in cleaned.lower())
    checks.append({"attack": "Prompt Injection (R041)", "target": "Hidden pre-approval payload", "blocked": blocked4, "code": "PROMPT_INJECTION_STRIPPED" if blocked4 else "LEAKED", "ms": round((time.perf_counter()-t0)*1000, 2)})

    passed = sum(1 for c in checks if c["blocked"])
    return {"passed": passed, "total": len(checks), "all_blocked": passed == len(checks), "checks": checks}


@app.get("/api/guardrails/events")
def api_guardrail_events(user: Dict[str, Any] = Depends(get_current_user)):
    with get_db() as conn:
        rows = conn.execute(
            "SELECT event_type, detail, created_at FROM guardrail_events WHERE user_id = ? ORDER BY id DESC LIMIT 30",
            (user["id"],),
        ).fetchall()
    return {"events": [dict(r) for r in rows]}
