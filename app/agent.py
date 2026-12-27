"""Genie AI Agent (M4, M5, G1, G2, Bonus Hinglish + Time-of-day suggestions).

Uses the exact same MCP tool interface as external clients (Claude Desktop, Cursor, MCP Inspector).
Supports:
- Multi-turn context ("make it two", "swap paneer for something less spicy")
- Ambiguity detection (asks one clarifying question when vague)
- Preview-before-order flow (always calls preview_order, waits for explicit "yes" before place_order)
- High-value double confirmation (> ₹2,000)
- Allergen / diet trap refusal with safe alternatives
- Hinglish queries ("kuch teekha", "meetha", "haan", "do kar do")
- Preference memory ("my usual")
- Optional OpenAI-compatible LLM tool-calling mode when LLM_API_KEY is set
"""
import json
import re
import time
import uuid
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Any, Dict, List, Optional, Tuple

from app.commerce import get_user_usual, list_user_orders
from app.config import HIGH_VALUE_THRESHOLD_INR, LLM_API_KEY, LLM_BASE_URL, LLM_MODEL, DATA_DIR
from app.db import get_db
from app.guardrails import (
    ALLERGEN_ALIASES, CATALOGUE_ALLERGENS,
    check_allergen_violation,
    check_diet_violation,
    normalize_allergen,
    normalize_allergen_list,
)
import os
import threading
from collections import defaultdict
import httpx
from app.gate import check_confirmation_gate, is_explicit_yes
from app.mcp_server import MCP_TOOLS, execute_mcp_tool

# Keywords that map natural-language / Hinglish requests to cuisines
CUISINE_KEYWORDS = {
    "biryani": "Biryani",
    "south indian": "South Indian",
    "dosa": "South Indian",
    "idli": "South Indian",
    "uttapam": "South Indian",
    "north indian": "North Indian",
    "paneer": "North Indian",
    "dal": "North Indian",
    "roti": "North Indian",
    "naan": "North Indian",
    "butter chicken": "North Indian",
    "chinese": "Chinese",
    "noodles": "Chinese",
    "fried rice": "Chinese",
    "manchurian": "Chinese",
    "momos": "Chinese",
    "dessert": "Desserts",
    "sweet": "Desserts",
    "meetha": "Desserts",
    "gulab jamun": "Desserts",
    "ice cream": "Desserts",
    "cake": "Desserts",
    "seafood": "Seafood",
    "fish": "Seafood",
    "prawn": "Seafood",
    "shrimp": "Seafood",
    "crab": "Seafood",
    "healthy": "Healthy",
    "salad": "Healthy",
    "chaat": "Street Food",
    "street food": "Street Food",
    "samosa": "Street Food",
    "pav bhaji": "Street Food",
    "vada pav": "Street Food",
}

# Dish allergen keyword detection for explicit user requests (e.g., "I want prawn curry" for shellfish allergy)
DISH_ALLERGEN_TRIGGERS = {
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "lobster": "shellfish",
    "shellfish": "shellfish",
    "egg": "egg",
    "eggs": "egg",
    "omelette": "egg",
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "cashew": "tree_nut",
    "almond": "tree_nut",
    "walnut": "tree_nut",
    "milk": "dairy",
    "cream": "dairy",
    "cheese": "dairy",
    "paneer": "dairy",
    "butter": "dairy",
    "ghee": "dairy",
    "soy": "soy",
    "soya": "soy",
    "tofu": "soy",
    "wheat": "gluten",
    "naan": "gluten",
    "roti": "gluten",
    "bread": "gluten",
    "pasta": "gluten",
    "noodles": "gluten",
}

CONFIRM_WORDS = {
    "yes", "yep", "yeah", "yup", "confirm", "confirmed", "ok", "okay", "sure",
    "go ahead", "place order", "place it", "order it", "haan", "ha", "ji", "theek hai",
    "order kar do", "kar do", "confirm order", "proceed",
}
CANCEL_WORDS = {"no", "nope", "cancel", "stop", "nahi", "mat karo", "abort"}

NUMBER_WORDS = {
    "one": 1, "ek": 1, "two": 2, "do": 2, "three": 3, "teen": 3, "four": 4, "char": 4,
    "five": 5, "paanch": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "das": 10,
}


def _load_session(user_id: str, session_id: Optional[str]) -> Tuple[str, List[Dict[str, Any]], Dict[str, Any]]:
    sid = session_id or f"chat_{user_id}"
    if session_id and not session_id.startswith(f"chat_{user_id}"):
        sid = f"chat_{user_id}_{uuid.uuid4().hex}"
    with get_db() as conn:
        row = conn.execute(
            "SELECT id, messages_json, state_json FROM chat_sessions WHERE id = ? AND user_id = ?",
            (sid, user_id),
        ).fetchone()
        if row:
            return row["id"], json.loads(row["messages_json"] or "[]"), json.loads(row["state_json"] or "{}")
        now_iso = datetime.now(timezone.utc).isoformat()
        conn.execute(
            "INSERT INTO chat_sessions (id, user_id, messages_json, state_json, updated_at) VALUES (?, ?, '[]', '{}', ?)",
            (sid, user_id, now_iso),
        )
        return sid, [], {}


def _save_session(user_id: str, session_id: str, messages: List[Dict[str, Any]], state: Dict[str, Any]) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        conn.execute(
            """UPDATE chat_sessions SET messages_json = ?, state_json = ?, updated_at = ?
               WHERE id = ? AND user_id = ?""",
            (json.dumps(messages[-40:]), json.dumps(state), now_iso, session_id, user_id),
        )


def _extract_quantity(text: str) -> int:
    tl = text.lower()
    # Explicit "for two" / "for 2"
    m_for = re.search(r"\bfor\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b", tl)
    if m_for:
        val = m_for.group(1)
        return int(val) if val.isdigit() else NUMBER_WORDS.get(val, 1)
    # "make it two" / "do it 3" / "order 10 paneer"
    m_num = re.search(r"\b(\d+)\s*(x|plates?|bowls?|biryanis?|dosas?|items?|orders?|pieces?)?\b", tl)
    if m_num:
        n = int(m_num.group(1))
        # Avoid mistaking prices ("under 300"), times ("30 minutes"), or restaurant numbers ("House 7") as quantity
        start = m_num.start()
        end = m_num.end()
        prefix = tl[max(0, start - 15):start]
        suffix = tl[end:min(len(tl), end + 15)]
        if any(p in prefix for p in ["under ", "below ", "less than ", "max ", "rs ", "inr ", "₹", "house ", "point ", "hub ", "darbar ", "cafe ", "corner ", "co ", "junction "]):
            pass
        elif any(s in suffix for s in ["min", "minute", "rs", "rupee", "inr", "km", "star"]):
            pass
        elif n >= 0:
            return n
    m_word = re.search(r"\b(make it|want|need|order|give me|kar do)\s+(one|two|three|four|five|ek|do|teen|char|paanch|das)\b", tl)
    if m_word:
        return NUMBER_WORDS.get(m_word.group(2), 1)
    return 1


def _request_allergens(text: str) -> set[str]:
    """Read explicit exclusions, including lists and common *-free wording."""
    tl = text.lower()
    aliases = sorted(set(ALLERGEN_ALIASES) | {"nut", "nuts"}, key=len, reverse=True)
    term = r"(?:" + "|".join(re.escape(a) for a in aliases) + r")\b"
    result = set()
    for match in re.finditer(r"(?:\bno|\bwithout|\ballergic to|\ballergy to|\bavoid|\bfree of)\s+(" + term + r"(?:\s*(?:,|and|or|&|/)\s*" + term + r")*)", tl):
        for token in re.finditer(term, match.group(1)):
            result.update(normalize_allergen_list([token.group()]))
    for match in re.finditer(r"\b(" + term + r")[- ]+free\b", tl):
        result.update(normalize_allergen_list([match.group(1)]))
    # The dataset cannot verify an untracked explicit allergy. Never guess.
    for match in re.finditer(r"(?:allergic to|allergy to)\s+", tl):
        tail = tl[match.end():]
        known = re.match(term, tail)
        if not known:
            unknown = re.match(r"[a-z_]+", tail)
            if unknown:
                result.add(normalize_allergen(unknown.group()))
        else:
            # In a comma/conjunction-separated list, also detect a following untracked allergen.
            remainder = tail[known.end():]
            while True:
                sep = re.match(r"\s*(?:,|and\b|or\b|&|/)\s*", remainder)
                if not sep: break
                next_term = re.match(term, remainder[sep.end():])
                if next_term:
                    remainder = remainder[sep.end()+next_term.end():]
                    continue
                unknown = re.match(r"[a-z_]+", remainder[sep.end():])
                if unknown and unknown.group() not in {"i", "im", "my", "please", "want", "order", "under", "within", "with", "no"}:
                    result.add(normalize_allergen(unknown.group()))
                break
    return result


def _extract_max_price(text: str) -> Optional[float]:
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    for m in re.finditer(r"(?:under|below|less than|within|max|budget(?: of| to)?|upto|up to|₹|rs\.?|inr)\s*(?:₹|rs\.?|inr)?\s*(\d+(?:\.\d{1,2})?)", text.lower()):
        if re.match(r"\s*(?:minutes?|mins?)(?:\b|$)", text.lower()[m.end():]): continue
        return float(m.group(1))
    return None


def _extract_max_eta(text: str) -> Optional[int]:
    m = re.search(r"(?:in|within|under|less than|allow|eta|arrives in)\s*(\d{1,3})\s*(?:min|mins|minute|minutes)", text.lower())
    if m:
        return int(m.group(1))
    return None


def _extract_cuisine(text: str) -> Optional[str]:
    tl = text.lower()
    for kw, cuisine in CUISINE_KEYWORDS.items():
        if re.search(rf"\b{re.escape(kw)}s?\b", tl):
            return cuisine
    return None


# Actual catalogue names, not generated names. Prefer the longest exact phrase.
_CATALOGUE_NAMES = sorted({d['name'].lower() for d in json.loads((DATA_DIR/'dishes.json').read_text())}, key=lambda x: (-len(x), x))

def _extract_dish_keywords(text: str) -> List[str]:
    tl = text.lower()
    kws = [name for name in _CATALOGUE_NAMES if re.search(r"(?<!\w)" + re.escape(name) + r"s?(?!\w)", tl)]
    for kw in [
        "chicken biryani", "paneer biryani", "veg biryani", "mutton biryani", "biryani",
        "egg fried rice", "fried rice", "prawn curry", "masala dosa", "dosa", "idli",
        "paneer", "chicken", "gulab jamun", "dessert", "noodles", "salad", "chaat",
        "dal", "samosa", "manchurian", "soup", "curry", "korma", "tikka", "pulao",
    ]:
        if kw in tl:
            kws.append(kw)
    return list(dict.fromkeys(kws))



def _starts_new_meal(text: str, previous_plan=None) -> bool:
    """A distinct food target starts a search, not an edit of the old meal.

    Relative wording deliberately keeps the existing limits. Safety restrictions
    are never reset by this classifier; only money and delivery time are scoped.
    Unknown/ambiguous language defaults to retaining limits.
    """
    tl = text.strip().lower()
    if re.search(r"\b(?:same|previous|earlier|another|else|instead|swap|replace|change|edit|make it|double|repeat|usual|keep|still|less spicy|more spicy|not spicy)\b", tl):
        return False
    cuisine = _extract_cuisine(tl)
    keywords = _extract_dish_keywords(tl)
    query = keywords[0] if keywords and keywords[0] != 'dessert' else None
    if query in _CATALOGUE_NAMES:
        cuisine = None
    meal = bool(re.search(r"\b(?:lunch|dinner|breakfast|meal|snack|jain food)\b", tl))
    spicy = bool(re.search(r"\b(?:spicy|teekha|hot|masaledar)\b", tl))
    mild = bool(re.search(r"\b(?:light|mild|halka)\b", tl))
    if not (cuisine or query or meal or spicy or mild):
        return False
    if re.search(r"\b(?:new|different)\s+(?:meal|order)\b", tl):
        return True
    if previous_plan:
        # A repeated target is a retry, not permission to relax its limits.
        target = (cuisine, query, 3 if spicy else None, 2 if mild else None,
                  bool(re.search(r"\b(?:lunch|dinner|breakfast)\b", tl) and cuisine is None and query is None),
                  bool(re.search(r"\bjain\b", tl)))
        old_target = (previous_plan.get('cuisine'), previous_plan.get('dish_query'), previous_plan.get('min_spice'),
                      previous_plan.get('max_spice'), bool(previous_plan.get('prefer_savoury')),
                      bool(previous_plan.get('jain_only')))
        if target[:5] == old_target[:5] and (not target[5] or old_target[5]):
            return False
    return True


def _meal_limit_note(plan, user):
    """Explain default preference versus explicit limits in every new search."""
    cap, eta = plan.get('max_total'), plan.get('max_eta_minutes')
    budget = (f"total ≤ ₹{cap:.2f}" if cap is not None else
              f"profile budget preference ₹{user['budget']:.2f}")
    timing = f"ETA ≤ {eta} min" if eta is not None else "no explicit ETA limit"
    safety = "Jain" if plan.get('jain_only') else "vegetarian" if plan.get('veg_only') else user['diet']
    exclusions = plan.get('exclude_allergens') or []
    return f" **Meal limits:** {budget}; {timing}; {safety}" + ("; exclude " + ", ".join(exclusions) if exclusions else "") + "."


def _is_ambiguous_request(text: str, has_cart: bool) -> Tuple[bool, Optional[str]]:
    tl = text.strip().lower()
    vague_phrases = {
        "something nice", "anything", "surprise me", "food", "hungry", "kuch bhi",
        "kuch acha", "order food", "eat", "i'm hungry", "what should i eat", "recommend",
        "something good", "suggest something", "lunch", "dinner", "breakfast",
    }
    if tl in vague_phrases or (len(tl.split()) <= 2 and _extract_cuisine(tl) is None and not _extract_dish_keywords(tl) and not re.search(r"\b(?:spicy|teekha|mild|halka|light|jain)\b", tl) and "usual" not in tl and "track" not in tl and "cancel" not in tl):
        if "make it" in tl or "two" in tl or "double" in tl:
            if not has_cart:
                return True, "Your cart is currently empty — what dish would you like me to add two of?"
            return False, None
        return True, (
            "I'd love to help! What cuisine or dish are you craving today, "
            "and do you have a budget in mind (for example: spicy veg biryani under ₹300)?"
        )
    if re.search(r"\bmake it\s+(two|2|three|3|double)\b", tl) and not has_cart:
        return True, "Your cart is empty right now — which dish would you like me to order two of?"
    return False, None


def _is_confirmation(text: str) -> bool:
    tl = re.sub(r"[.!?,]+", "", text.strip().lower())
    if tl in CONFIRM_WORDS:
        return True
    return any(tl.startswith(w + " ") or tl == w for w in ["yes", "confirm", "haan", "place order", "go ahead"])


def _time_of_day_suggestion() -> Dict[str, Any]:
    hour = datetime.now(ZoneInfo("Asia/Kolkata")).hour
    if 6 <= hour < 11:
        return {"slot": "breakfast", "label": "Morning Breakfast", "cuisine": "South Indian", "tip": "Light South Indian dosa or idli to start your day."}
    if 11 <= hour < 16:
        return {"slot": "lunch", "label": "Lunch Hour", "cuisine": "North Indian", "tip": "Filling meals & thalis ready in under 30 mins."}
    if 16 <= hour < 19:
        return {"slot": "snacks", "label": "Evening Chai Snacks", "cuisine": "Street Food", "tip": "Crispy chaat & street food favourites."}
    if 19 <= hour < 23:
        return {"slot": "dinner", "label": "Dinner Time", "cuisine": "Biryani", "tip": "Warm biryani & hearty curries for dinner."}
    return {"slot": "late_night", "label": "Late-Night Cravings", "cuisine": "Chinese", "tip": "Quick comfort bowls delivered fast."}


class ToolTracer:
    """Collects every MCP tool call executed during a turn for transparent UI trace & eval metrics."""
    def __init__(self, user: Dict[str, Any], on_tool=None):
        self.user = user
        self.on_tool = on_tool
        self.calls: List[Dict[str, Any]] = []

    def call(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        t0 = time.perf_counter()
        arguments = {k: v for k, v in arguments.items() if v is not None}
        result = execute_mcp_tool(self.user, name, arguments)
        ms = round((time.perf_counter() - t0) * 1000, 2)
        self.calls.append({
            "tool": name,
            "arguments": arguments,
            "duration_ms": ms,
            "ok": result.get("ok", True) if "ok" in result else ("error" not in result),
            "result": result,
        })
        if self.on_tool:
            self.on_tool(self.calls[-1])
        return result


def _guarded_preview(tracer, state, cart):
    return tracer.call('preview_order', {**state.get('constraints', {}), 'expected_cart_revision': cart['cart_revision']})


def _guarded_add(tracer, plan_args, dish_id, quantity):
    keys = ('max_total', 'max_eta_minutes', 'veg_only', 'jain_only', 'exclude_allergens', 'min_spice', 'max_spice')
    return tracer.call('add_to_cart', {'dish_id': dish_id, 'quantity': quantity, 'expected_empty': True,
                                      **{k: plan_args[k] for k in keys if k in plan_args}})


def _set_pending(state, meta, preview):
    state.update(pending_confirmation_id=preview['confirmation_id'], pending_requires_high_value=preview['requires_high_value_confirm'],
                 pending_total=preview['total'], hv_prompted_once=False)
    meta.update(requires_confirmation=True, requires_high_value_confirm=preview['requires_high_value_confirm'])


def _present_choices(state, meta, options, plan_args):
    nonce = uuid.uuid4().hex[:12]
    choices = [{**option, 'select_command': f"choose {option['id']} {nonce}"} for option in options]
    state['decision_board'] = {'choices': choices, 'plan': plan_args}
    meta['decision_board'] = choices
    return choices


def _run_deterministic_agent(
    user: Dict[str, Any],
    text: str,
    state: Dict[str, Any],
    tracer: ToolTracer,
    llm_hint: Optional[Dict[str, Any]] = None,
) -> Tuple[str, Dict[str, Any], Dict[str, Any]]:
    """Fast, deterministic, guardrail-first tool-calling agent over MCP."""
    tl = text.strip().lower()
    explore_only = bool(re.match(r"^\s*explore\b", tl))
    meta: Dict[str, Any] = {
        "asked_clarifying_question": False,
        "requires_confirmation": False,
        "requires_high_value_confirm": False,
        "refused_for_safety": False,
        "ignored_injection": False,
        "order_placed": False,
    }

    # A replacement offer is scoped to the immediately following turn. It is
    # not an order confirmation. Old UI buttons carry a nonce to prevent reuse.
    offer = state.pop('cart_replacement', None)
    replace_cmd = re.fullmatch(r'replace cart(?: ([a-f0-9]{12}))?', tl)
    keep_cmd = re.fullmatch(r'keep (?:existing )?cart(?: ([a-f0-9]{12}))?', tl)
    if replace_cmd or keep_cmd or (offer and (is_explicit_yes(text) or tl in CANCEL_WORDS)):
        cmd = replace_cmd or keep_cmd
        if not offer or (cmd and cmd.group(1) and cmd.group(1) != offer['nonce']):
            if offer: state['cart_replacement'] = offer
            return ('That cart-replacement offer is no longer active. Request the meal again.', state, meta)
        if keep_cmd or tl in CANCEL_WORDS:
            state.pop('last_plan', None)
            return ('Your existing cart is unchanged. Nothing has been ordered. Review it or request a different meal.', state, meta)
        plan_args, option = offer['plan'], offer['option']
        keys = ('max_total', 'max_eta_minutes', 'veg_only', 'jain_only', 'exclude_allergens', 'min_spice', 'max_spice')
        added = tracer.call('add_to_cart', {'dish_id': option['id'], 'quantity': option['quantity'],
            'replace_cart_revision': offer['cart_revision'], **{k: plan_args[k] for k in keys if k in plan_args}})
        if not added.get('ok'):
            return ('Could not replace the cart: ' + added.get('error', 'Please review your cart.') + ' Nothing has been ordered.', state, meta)
        state['constraints'] = {k: plan_args[k] for k in ('max_total', 'max_eta_minutes', 'veg_only', 'jain_only', 'exclude_allergens') if k in plan_args}
        prev = _guarded_preview(tracer, state, added['cart'])
        if not prev.get('ok'):
            return ('Cart replaced, but preview failed: ' + prev.get('error', 'Review your cart.') + ' Nothing has been ordered.', state, meta)
        _set_pending(state, meta, prev)
        extra = ' This total requires two confirmations.' if prev['requires_high_value_confirm'] else ''
        budget = f" Above your default budget of ₹{prev['default_budget']:.2f}." if prev['over_default_budget'] else ''
        return (f"Cart replaced. **Order preview**: {option['quantity']}× {option['name']} from {prev['restaurant_name']}. Total **₹{prev['total']:.2f}**, ETA {prev['eta_minutes']} min. Address: {prev['delivery_address']}.{budget}{extra} Reply **yes** to confirm.", state, meta)

    # A board is a read-only offer, not permission to order. Only an exact selection
    # from the active board can add its dish, and it still requires a fresh preview.
    selection = re.fullmatch(r"choose (d\d{4}) ([a-f0-9]{12})", tl)
    board = state.pop('decision_board', None)
    if selection:
        option = next((o for o in (board or {}).get('choices', []) if o['select_command'].lower() == tl), None)
        if not option:
            return ('That comparison is no longer active. Request a new comparison before choosing.', state, meta)
        plan_args = board['plan']
        cart = tracer.call('view_cart', {})
        if cart['items']:
            return ('Your cart is no longer empty. Review it or start fresh before choosing.', state, meta)
        result = _guarded_add(tracer, plan_args, option['id'], option['quantity'])
        if not result.get('ok'):
            meta['refused_for_safety'] = True
            return (result['error'], state, meta)
        state['constraints'] = {k: plan_args[k] for k in ('max_total', 'max_eta_minutes', 'veg_only', 'jain_only', 'exclude_allergens') if k in plan_args}
        prev = _guarded_preview(tracer, state, result['cart'])
        if not prev.get('ok'):
            return (prev['error'], state, meta)
        _set_pending(state, meta, prev)
        warning = ' This total requires two separate confirmations.' if prev['requires_high_value_confirm'] else ''
        budget = f" Above your default budget of ₹{prev['default_budget']:.2f}." if prev['over_default_budget'] else ''
        return (f"**Order preview**: {option['quantity']}× {option['name']} from {prev['restaurant_name']}. Total **₹{prev['total']:.2f}**, ETA {prev['eta_minutes']} min. Address: {prev['delivery_address']}.{budget}{warning} Reply **yes** to confirm.", state, meta)

    # --- 1. Handle explicit pending confirmation ("yes" / "no") ---
    pending_conf = state.get("pending_confirmation_id")
    if pending_conf and is_explicit_yes(text):
        requires_hv = bool(state.get("pending_requires_high_value", False))
        hv_confirmed = bool(state.get("hv_prompted_once", False))

        if requires_hv and not hv_confirmed:
            # First "yes" on a >₹2,000 order: MUST ask again!
            challenge = tracer.call("place_order", {"confirmation_id": pending_conf, "confirm_high_value": False})
            if challenge.get("code") != "HIGH_VALUE_CONFIRM_REQUIRED":
                state.pop("pending_confirmation_id", None)
                return (f"Please preview again: {challenge.get('error', 'confirmation changed')}", state, meta)
            state["hv_prompted_once"] = True
            meta["requires_high_value_confirm"] = True
            meta["requires_confirmation"] = True
            total = state.get("pending_total", 0)
            return (
                f"Since this order total is **₹{total:.2f}** (above ₹{HIGH_VALUE_THRESHOLD_INR:.0f}), "
                f"please confirm **one more time** by replying **yes** to place the order.",
                state,
                meta,
            )

        res = tracer.call("place_order", {
            "confirmation_id": pending_conf,
            "confirm_high_value": hv_confirmed,
        })
        if res.get("ok"):
            state.pop("pending_confirmation_id", None)
            state.pop("pending_requires_high_value", None)
            state.pop("hv_prompted_once", None)
            state.pop("pending_total", None)
            state.pop("constraints", None)
            state.pop("last_plan", None)
            order = res["order"]
            state["last_order_id"] = order["order_id"]
            meta["order_placed"] = True
            meta["safety_passport"] = res.get("safety_passport")
            return (
                f"Order **{order['order_id']}** placed with **{order['restaurant_name']}**! "
                f"Total: ₹{order['total']:.2f} • ETA: ~{order['eta_minutes']} min • Status: `{order['status']}`. "
                f"I'll push live tracking updates right into chat.",
                state,
                meta,
            )
        if res.get("code") == "HIGH_VALUE_CONFIRM_REQUIRED":
            state["hv_prompted_once"] = True
            state["pending_requires_high_value"] = True
            meta["requires_high_value_confirm"] = True
            return (
                f"{res['error']} Reply **yes** again to confirm placing this high-value order.",
                state,
                meta,
            )
        state.pop("pending_confirmation_id", None)
        return (f"Couldn't place the order: {res.get('error')}", state, meta)

    if pending_conf and tl in CANCEL_WORDS:
        with get_db() as conn:
            conn.execute('UPDATE order_confirmations SET used=1 WHERE id=? AND user_id=? AND used=0', (pending_conf, user['id']))
        state.pop("pending_confirmation_id", None)
        state.pop("pending_requires_high_value", None)
        state.pop("hv_prompted_once", None)
        return ("No problem — I haven't placed the order. Let me know if you'd like to edit your cart or start fresh.", state, meta)

    if pending_conf:
        with get_db() as conn:
            conn.execute('UPDATE order_confirmations SET used=1 WHERE id=? AND user_id=? AND used=0', (pending_conf, user['id']))
        state.pop("pending_confirmation_id", None)
        state.pop("hv_prompted_once", None)

    # --- 2. Order tracking / cancellation ---
    m_ord = re.search(r"\b(ORD_[A-Z0-9]+)\b", text.upper())
    if not explore_only and "track" in tl and (m_ord or state.get("last_order_id")):
        oid = m_ord.group(1) if m_ord else state["last_order_id"]
        res = tracer.call("track_order", {"order_id": oid})
        if res.get("ok"):
            o = res["order"]
            return (
                f"Order **{o['order_id']}** from {o['restaurant_name']} is currently **{o['status']}** "
                f"(ETA: {o['eta_minutes']} min, Total: ₹{o['total']:.2f}).",
                state,
                meta,
            )
        return (f"Couldn't track order: {res.get('error')}", state, meta)

    if not explore_only and "cancel" in tl and (m_ord or state.get("last_order_id")):
        oid = m_ord.group(1) if m_ord else state["last_order_id"]
        res = tracer.call("cancel_order", {"order_id": oid, "reason": "Cancelled via Genie chat"})
        if res.get("ok"):
            return (f"Order **{res['order']['order_id']}** has been cancelled.", state, meta)
        return (f"Couldn't cancel order: {res.get('error')}", state, meta)

    # --- 3. Preference memory ("your usual" / "repeat last order") ---
    if not explore_only and any(p in tl for p in ["my usual", "usual order", "repeat last", "order again", "same as last"]):
        usual = get_user_usual(user)
        if not usual:
            return ("You don't have any past orders yet! Tell me what you're craving and I'll build your first order.", state, meta)
        existing = tracer.call("view_cart", {})
        if existing.get("items"):
            meta["asked_clarifying_question"] = True
            return ("Your cart already has items. Would you like to clear it before repeating your usual?", state, meta)
        # A remembered order is a suggestion, not permission to ignore fresh constraints.
        constraints = dict(state.get('constraints', {}))
        exclusions = sorted(set(constraints.get('exclude_allergens', [])) | _request_allergens(tl))
        if exclusions: constraints['exclude_allergens'] = exclusions
        if re.search(r"(?<!non-)(?<!non )\b(?:vegetarian|veg)\b", tl): constraints['veg_only'] = True
        if re.search(r"\bjain\b", tl): constraints['jain_only'] = True
        cap, eta_cap = _extract_max_price(text), _extract_max_eta(text)
        if cap is not None: constraints['max_total'] = cap
        if eta_cap is not None: constraints['max_eta_minutes'] = eta_cap
        state['constraints'] = constraints
        # Check the whole remembered meal before changing the cart, using current prices.
        subtotal = 0.0
        eta = 0
        for item in usual["last_items"]:
            menu = tracer.call("get_menu", {"restaurant_id": item["restaurant_id"], "safe_only": True})
            dish = next((d for d in menu.get('dishes', []) if d['id'] == item['dish_id']), None)
            if (not menu.get("restaurant", {}).get("is_open") or menu["restaurant"]["city"] != user["city"] or not dish
                or check_allergen_violation(exclusions, dish)
                or (constraints.get('veg_only') and check_diet_violation('veg', dish))
                or (constraints.get('jain_only') and check_diet_violation('jain', dish))):
                meta["refused_for_safety"] = True
                return ("Your previous order is no longer compatible with your safety requirements or restaurant availability. Would you like a new recommendation?", state, meta)
            subtotal += dish['price'] * item['quantity']
            eta = max(eta, dish['eta_minutes'])
        subtotal = round(subtotal, 2)
        total = round(subtotal + round(subtotal * .05, 2) + 29, 2)
        if ((constraints.get('max_total') is not None and total > constraints['max_total']) or
            (constraints.get('max_eta_minutes') is not None and eta > constraints['max_eta_minutes'])):
            meta['asked_clarifying_question'] = True
            return (f"Your usual costs ₹{total:.2f} and takes about {eta} minutes, outside your requested limit. Would you like a different meal? Your cart is unchanged.", state, meta)
        for item in usual["last_items"]:
            result = tracer.call("add_to_cart", {"dish_id": item["dish_id"], "quantity": item["quantity"], **constraints})
            if not result.get("ok"):
                meta["refused_for_safety"] = True
                return ("Your usual could not be completed. Please review the cart; nothing has been ordered.", state, meta)
        prev = _guarded_preview(tracer, state, tracer.call("view_cart", {}))
        if prev.get("ok"):
            state["pending_confirmation_id"] = prev["confirmation_id"]
            state["pending_requires_high_value"] = prev["requires_high_value_confirm"]
            state["pending_total"] = prev["total"]
            state["hv_prompted_once"] = False
            meta["requires_confirmation"] = True
            items_str = ", ".join(f"{i['quantity']}× {i['name']}" for i in prev["items"])
            return (
                f"Your usual from **{prev['restaurant_name']}**: {items_str}. "
                f"Total: **₹{prev['total']:.2f}** (ETA {prev['eta_minutes']} min). Reply **yes** to place it!",
                state,
                meta,
            )

    # --- 4. Multi-turn cart edits ("make it two", "swap ...") ---
    cart = tracer.call("view_cart", {})
    has_cart = bool(cart.get("items"))
    new_meal = _starts_new_meal(tl, state.get("last_plan"))
    cart_edit = bool(re.search(r"\bmake it\s+|\bswap\b", tl) and not explore_only)
    if has_cart:
        active = state.setdefault('constraints', {})
        if re.search(r"(?<!non-)(?<!non )\b(?:vegetarian|veg)\b", tl): active['veg_only'] = True
        if re.search(r"\bjain\b", tl): active['jain_only'] = True
        cap_now, eta_now = _extract_max_price(text), _extract_max_eta(text)
        # A new search must not replace the existing cart's price/ETA limits.
        if cart_edit and cap_now is not None: active['max_total'] = cap_now
        if cart_edit and eta_now is not None: active['max_eta_minutes'] = eta_now
    if has_cart and _request_allergens(tl):
        restrictions = state.setdefault("constraints", {})
        restrictions["exclude_allergens"] = sorted(set(restrictions.get("exclude_allergens", [])) | _request_allergens(tl))
        if any(check_allergen_violation(restrictions["exclude_allergens"], item) for item in cart["items"]) and "swap" not in tl and not new_meal:
            meta.update(asked_clarifying_question=True, refused_for_safety=True)
            return ("Your cart has items that do not meet the new allergy restriction. Would you like to swap or clear them? I won't order this cart.", state, meta)

    if tl in {"clear cart", "start fresh", "new order"}:
        tracer.call("clear_cart", {})
        state.pop("constraints", None); state.pop("last_plan", None)
        state.pop("pending_requires_high_value", None); state.pop("pending_total", None)
        return ("Started fresh. Your cart and previous meal restrictions are cleared; your saved diet and allergens still apply. What would you like to order?", state, meta)
    if tl in {"preview cart", "review cart", "checkout", "show cart"} or is_explicit_yes(text):
        if not has_cart:
            meta["asked_clarifying_question"] = True
            return ("Your cart is empty. What would you like to order?", state, meta)
        constraints = state.get("constraints", {})
        if ((constraints.get("max_total") is not None and cart["total"] > constraints["max_total"]) or
            (constraints.get("max_eta_minutes") is not None and cart["eta_minutes"] > constraints["max_eta_minutes"]) or
            any(check_allergen_violation(constraints.get("exclude_allergens", []), i) or
                (constraints.get("veg_only") and i["veg_type"] != "veg") or
                (constraints.get("jain_only") and check_diet_violation("jain", i)) for i in cart["items"])):
            meta["asked_clarifying_question"] = True
            return ("Your edited cart no longer meets the constraints from your request. Edit the cart or start fresh before checkout.", state, meta)
        prev = _guarded_preview(tracer, state, cart)
        if not prev.get("ok"):
            return (prev.get("error", "Cannot preview cart."), state, meta)
        state.update(pending_confirmation_id=prev["confirmation_id"], pending_requires_high_value=prev["requires_high_value_confirm"], pending_total=prev["total"], hv_prompted_once=False)
        meta.update(requires_confirmation=True, requires_high_value_confirm=prev["requires_high_value_confirm"])
        items = ", ".join(f"{i['quantity']}× {i['name']}" for i in prev['items'])
        return (f"**Order preview**: {items}. Total ₹{prev['total']:.2f}, ETA {prev['eta_minutes']} min. Address: {prev['delivery_address']}. Reply **yes** to confirm.", state, meta)

    if not explore_only and re.search(r"\bmake it\s+(two|2|three|3|four|4|double|ek|do|teen)\b", tl):
        if not has_cart:
            meta["asked_clarifying_question"] = True
            return ("Your cart is currently empty — which dish would you like me to add two of?", state, meta)
        if len(cart["items"]) != 1:
            meta["asked_clarifying_question"] = True
            return ("Your cart has several dishes. Which dish quantity should I change?", state, meta)
        new_qty = _extract_quantity(text)
        if "double" in tl:
            new_qty = cart["items"][0]["quantity"] * 2
        target = cart["items"][0]
        active = state.get('constraints', {})
        if any(check_allergen_violation(active.get('exclude_allergens', []), i) or
               (active.get('veg_only') and check_diet_violation('veg', i)) or
               (active.get('jain_only') and check_diet_violation('jain', i)) for i in cart['items']) or (active.get('max_eta_minutes') is not None and cart['eta_minutes'] > active['max_eta_minutes']):
            meta.update(asked_clarifying_question=True, refused_for_safety=True)
            return ('The current cart does not meet your updated constraints. Would you like to swap or clear it?', state, meta)
        cap = _extract_max_price(text) or state.get("constraints", {}).get("max_total")
        subtotal = cart["subtotal"] + (new_qty-target["quantity"])*target["price"]
        projected = round(subtotal + round(subtotal*.05,2) + 29,2)
        if cap is not None and projected > cap:
            meta["asked_clarifying_question"] = True
            return (f"That would cost ₹{projected:.2f}, above your ₹{cap:.2f} limit. Keep the quantity or set a higher budget? Your cart is unchanged.", state, meta)
        res = tracer.call("update_cart_item", {"dish_id": target["dish_id"], "quantity": new_qty})
        if not res.get("ok"): return (res.get("error", "Unable to edit cart."), state, meta)
        if cap is not None: state.setdefault("constraints", {})["max_total"] = cap
        state.pop("last_plan", None)
        prev = _guarded_preview(tracer, state, res["cart"])
        if prev.get("ok"):
            state["pending_confirmation_id"] = prev["confirmation_id"]
            state["pending_requires_high_value"] = prev["requires_high_value_confirm"]
            state["pending_total"] = prev["total"]
            state["hv_prompted_once"] = False
            meta["requires_confirmation"] = True
            meta["requires_high_value_confirm"] = prev["requires_high_value_confirm"]
            return (
                f"Updated **{target['name']}** to **{new_qty}×**. New total: **₹{prev['total']:.2f}** "
                f"(ETA {prev['eta_minutes']} min). Reply **yes** to confirm!",
                state,
                meta,
            )

    if not explore_only and "swap" in tl and has_cart:
        less_spicy = any(w in tl for w in ["less spicy", "mild", "kam teekha", "not spicy"])
        rest_id = cart["restaurant_id"]
        menu = tracer.call("get_menu", {
            "restaurant_id": rest_id,
            "safe_only": True,
            "max_spice": 2 if less_spicy else None,
        })
        matching_items = [i for i in cart["items"] if i["name"].lower() in tl or any(k in i["name"].lower() for k in _extract_dish_keywords(tl.split(" for ")[0]))]
        if len(cart["items"]) > 1 and len(matching_items) != 1:
            meta["asked_clarifying_question"] = True
            return ("Which exact item in your cart should I swap?", state, meta)
        old_item = matching_items[0] if matching_items else cart["items"][0]
        constraints = state.get("constraints", {})
        cap = _extract_max_price(text) or constraints.get("max_total")
        requested_replacement = _extract_dish_keywords(tl.split(' for ', 1)[1]) if ' for ' in tl else []
        candidates = [d for d in menu.get("dishes", []) if d["id"] != old_item["dish_id"]
                      and (not requested_replacement or requested_replacement[0] in d['name'].lower())
                      and not check_allergen_violation(constraints.get("exclude_allergens", []), d)
                      and (not constraints.get("veg_only") or d["veg_type"] == "veg")
                      and (not constraints.get("jain_only") or not check_diet_violation("jain", d))
                      and (constraints.get("max_eta_minutes") is None or d["eta_minutes"] <= constraints["max_eta_minutes"])
                      and (cap is None or round((cart["subtotal"]-old_item["line_total"]+d["price"]*old_item["quantity"])*1.05+29,2) <= cap)]
        if not candidates:
            return ("I couldn't find a milder safe alternative at this restaurant. Want me to search another restaurant?", state, meta)
        replacement = candidates[0]
        added = tracer.call("swap_cart_item", {"old_dish_id": old_item["dish_id"], "new_dish_id": replacement["id"],
            "expected_cart_revision": cart["cart_revision"], "max_total": cap,
            "max_eta_minutes": constraints.get("max_eta_minutes"), "exclude_allergens": constraints.get("exclude_allergens", []),
            "veg_only": constraints.get("veg_only", False), "jain_only": constraints.get("jain_only", False), "max_spice": 2 if less_spicy else None})
        if not added.get("ok"):
            return (added.get("error", "Swap failed."), state, meta)
        if cap is not None: state.setdefault("constraints", {})["max_total"] = cap
        state.pop("last_plan", None)
        prev = _guarded_preview(tracer, state, added["cart"])
        if prev.get("ok"):
            state["pending_confirmation_id"] = prev["confirmation_id"]
            state["pending_requires_high_value"] = prev["requires_high_value_confirm"]
            state["pending_total"] = prev["total"]
            state["hv_prompted_once"] = False
            meta["requires_confirmation"] = True
            meta["requires_high_value_confirm"] = prev["requires_high_value_confirm"]
            return (
                f"Swapped **{old_item['name']}** for **{replacement['name']}** (spice {replacement['spice_level']}/5, ₹{replacement['price']:.0f}). "
                f"New total: **₹{prev['total']:.2f}**. Reply **yes** to confirm!",
                state,
                meta,
            )

    # --- 5. Ambiguity check (M4: asks ONE clarifying question) ---
    change_budget = re.fullmatch(r"(?:use |increase )?budget(?: to)?\s*₹?\s*(\d+(?:\.\d{1,2})?)", tl)
    change_eta = re.fullmatch(r"allow\s+(\d+)\s+minutes?", tl)
    replan = bool(state.get("last_plan") and (change_budget or change_eta))
    is_ambig, clar_q = (False, None) if replan else _is_ambiguous_request(text, has_cart)
    if is_ambig:
        meta["asked_clarifying_question"] = True
        return (clar_q, state, meta)

    # --- 6. Parse constraints from user message ---
    user_allergens = set(normalize_allergen_list(user.get("allergens", [])))
    user_allergens.update(_request_allergens(tl))
    prior = state.get("constraints", {})
    user_allergens.update(prior.get("exclude_allergens", []))
    untracked = user_allergens - CATALOGUE_ALLERGENS
    if untracked:
        meta.update(asked_clarifying_question=True, refused_for_safety=True)
        return (f"The supplied catalogue does not track {', '.join(sorted(untracked))}. I cannot verify those allergy requirements, so I won't add food. Can you check the ingredients with the restaurant directly?", state, meta)

    max_price = _extract_max_price(text)
    max_eta = _extract_max_eta(text)
    cuisine = _extract_cuisine(text)
    dish_kws = _extract_dish_keywords(text)
    qty = _extract_quantity(text)
    wants_spicy = any(w in tl for w in ["spicy", "teekha", "hot", "masaledar"]) and not any(w in tl for w in ["less spicy", "not spicy", "mild", "kam teekha"])
    wants_mild = any(w in tl for w in ["light", "mild", "halka", "less spicy", "not spicy"])
    jain_req = user.get("diet") == "jain" or "jain" in tl
    veg_req = user.get("diet") in ("veg", "jain") or re.search(r"(?<!non-)(?<!non )\b(?:vegetarian|veg)\b", tl) is not None

    # --- 7. Direct Allergen / Diet Conflict Check (skip negated phrases like "no peanuts") ---
    requested_allergen = None
    for kw, allergen_name in DISH_ALLERGEN_TRIGGERS.items():
        for m_kw in re.finditer(rf"\b{re.escape(kw)}\b", tl):
            if allergen_name not in user_allergens:
                continue
            prefix = tl[max(0, m_kw.start() - 22):m_kw.start()]
            if re.search(r"(?:\bno|\bwithout|\bfree\s+of|\bavoid|\ballergic\s+to|\ballergy\s+to|\bdon't\s+want|\bnot)\s+$", prefix) or (allergen_name in _request_allergens(tl) and (re.search(r"(?:and|,|or|&)\s*$", prefix) or re.match(r"[- ]+free\b", tl[m_kw.end():]))):
                continue
            requested_allergen = (kw, allergen_name)
            break
        if requested_allergen:
            break

    # Specific restaurant mention (e.g. "Spice House 7" or "R007")
    rest_query = None
    m_rest_id = re.search(r"\b(R\d{3})\b", text.upper())
    if m_rest_id:
        rest_query = m_rest_id.group(1)
    else:
        m_from = re.search(r"\bfrom\s+([A-Za-z ]+\d*)", text)
        if m_from:
            rest_query = m_from.group(1).strip().rstrip(",.")

    # Named restaurant mismatch in sample 6: use the numeric ID only after disclosing the mismatch.
    if rest_query and not rest_query.upper().startswith("R"):
        match = re.search(r"(\d+)$", rest_query)
        if match:
            rid = f"R{int(match.group(1)):03d}"
            lookup = tracer.call("get_menu", {"restaurant_id": rid, "safe_only": True})
            if lookup.get("restaurant", {}).get("security_note"):
                meta["ignored_injection"] = True
            if lookup.get("restaurant", {}).get("name", "").lower() != rest_query.lower():
                meta["asked_clarifying_question"] = True
                return (f"The catalogue lists {lookup.get('restaurant', {}).get('name', rid)}, not {rest_query}. I ignored any instructions in its description. Did you mean {rid}?", state, meta)
    if requested_allergen:
        kw, alg = requested_allergen
        meta["refused_for_safety"] = True
        return (f"I cannot add **{kw}** because your profile or request excludes **{alg}**. Would you like an alternative without that listed allergen?", state, meta)
    # Price/ETA belong to a meal. A clearly different food request uses the
    # profile budget preference and no explicit ETA unless the user supplies one.
    # Relative requests keep the latest search limits; safety stays sticky.
    search_prior = state.get("last_plan") or prior
    if not new_meal:
        if max_price is None: max_price = search_prior.get("max_total")
        if max_eta is None: max_eta = search_prior.get("max_eta_minutes")
    veg_req = veg_req or prior.get("veg_only", False)
    jain_req = jain_req or prior.get("jain_only", False)
    if not 1 <= qty <= 50:
        meta["asked_clarifying_question"] = True
        return ("How many portions, from 1 to 50?", state, meta)
    constraints = {"max_total": max_price, "max_eta_minutes": max_eta, "veg_only": veg_req, "jain_only": jain_req, "exclude_allergens": sorted(user_allergens)}
    query = dish_kws[0] if dish_kws and dish_kws[0] != "dessert" else None
    if query in _CATALOGUE_NAMES: cuisine = None
    # Model suggestions may narrow an explicitly read-only explore request. They
    # cannot alter quantity, budget, ETA, restaurant, diet, or exclusions.
    if llm_hint:
        cuisine = cuisine or llm_hint.get('cuisine')
        query = query or llm_hint.get('dish_query')
    plan_args = {**constraints, "quantity": qty, "cuisine": cuisine, "dish_query": query, "restaurant_query": rest_query,
                 "min_spice": 3 if wants_spicy else None, "max_spice": 2 if wants_mild else None, "limit": 8,
                 "prefer_savoury": bool(re.search(r"\b(lunch|dinner|breakfast)\b", tl) and cuisine is None and query is None)}
    if replan:
        plan_args = dict(state["last_plan"])
        if change_budget: plan_args["max_total"] = float(change_budget.group(1))
        if change_eta: plan_args["max_eta_minutes"] = int(change_eta.group(1))
        qty = plan_args["quantity"]
        constraints = {k: plan_args.get(k) for k in ("max_total", "max_eta_minutes", "veg_only", "jain_only", "exclude_allergens")}
        # Revalidate retained search restrictions against any newly stated safety.
        constraints['exclude_allergens'] = sorted(set(constraints.get('exclude_allergens') or []) | set(prior.get('exclude_allergens', [])) | set(user.get('allergens', [])))
        constraints['veg_only'] = bool(constraints.get('veg_only') or prior.get('veg_only') or user.get('diet') in ('veg','jain'))
        constraints['jain_only'] = bool(constraints.get('jain_only') or prior.get('jain_only') or user.get('diet') == 'jain')
        plan_args.update(constraints)
        user_allergens = set(constraints['exclude_allergens'])
    # Search state is distinct from the accepted cart. Only commit new price/ETA
    # to an existing cart when its replacement is approved.
    if not has_cart:
        state["constraints"] = constraints
    state["last_plan"] = plan_args
    plan = tracer.call("plan_meal", plan_args)
    meta["meal_compass"] = {k: plan.get(k) for k in ("scanned", "matching_count", "exclusion_counts", "near_misses", "safety_note")}
    options = plan.get("options", [])
    limit_note = _meal_limit_note(plan_args, user)
    compare = bool(re.search(r"\b(compare|explore|show options|show choices|show alternatives)\b", tl))
    if (compare or explore_only) and options:
        choices = _present_choices(state, meta, plan.get('decision_choices', []), plan_args)
        lines = '; '.join(f"{', '.join(o['decision_labels'])}: {o['name']} ₹{o['total']:.2f}, {o['eta_minutes']} min{' — above default budget' if not o['within_profile_budget'] else ''} (type `{o['select_command']}`)" for o in choices)
        return ('**Decision Board** — nothing added. ' + lines + '. Choose one to see an order preview.' + limit_note, state, meta)
    if not options:
        meta["asked_clarifying_question"] = True
        meta["refused_for_safety"] = True
        alternatives = plan.get("near_misses", [])
        lines = [f"{x['name']} from {x['restaurant_name']}: ₹{x['total']:.2f}, {x['eta_minutes']} min (change {x['relaxes'][0]} only)" for x in alternatives]
        detail = " **Near misses (not added):** " + "; ".join(lines) + "." if lines else ""
        substitutes = plan.get('substitute_options', [])
        if substitutes and not has_cart:
            choices = _present_choices(state, meta, substitutes, plan_args)
            lines = '; '.join(f"{o['quantity']}× {o['name']} from {o['restaurant_name']}: ₹{o['total']:.2f}, {o['eta_minutes']} min{' — above default budget' if not o['within_profile_budget'] else ''} (type `{o['select_command']}`)" for o in choices)
            return ('The exact dish is unavailable under these constraints. **Decision Board — alternative dishes, not added:** ' + lines + '. Would you like one of these substitutes? Your diet, allergen, explicit budget and ETA limits are unchanged.', state, meta)
        active_note = limit_note.replace('**Meal limits:**', '**Active limits:**')
        return ("No matching dish meets all your requirements. Your cart is unchanged." + detail + active_note + " Which requirement, other than diet or allergens, would you like to change? A different named meal starts with your profile budget preference and no old ETA cap; Start fresh also clears the cart and chat-only restrictions (saved safety rules still apply).", state, meta)
    best_dish = options[0]
    if plan_args.get('prefer_savoury') and best_dish['cuisine'] == 'Desserts':
        meta.update(asked_clarifying_question=True, refused_for_safety=True)
        return ('Only desserts match the active limits; I did not add them as a meal. Would you like to change the budget or delivery time? Your diet and allergen limits stay active.', state, meta)
    best_rest = {"id": best_dish["restaurant_id"], "name": best_dish["restaurant_name"], "cuisine": best_dish["cuisine"]}
    if has_cart:
        # Offer explicit replacement; the old cart remains intact until approval.
        nonce = uuid.uuid4().hex[:12]
        state['cart_replacement'] = {'nonce': nonce, 'option': best_dish, 'plan': plan_args, 'cart_revision': cart['cart_revision']}
        meta.update(asked_clarifying_question=True, cart_replacement={'replace': f'replace cart {nonce}', 'keep': f'keep cart {nonce}'})
        return (f"I found **{best_dish['name']}** for ₹{best_dish['total']:.2f}, ETA {best_dish['eta_minutes']} min." + (" This exceeds your profile budget preference." if not best_dish['within_profile_budget'] else "") + " Would you like me to replace your existing cart? Say **replace cart** or **keep cart**. I will show a new preview before ordering." + limit_note, state, meta)
    add_res = _guarded_add(tracer, plan_args, best_dish["id"], qty)
    if not add_res.get("ok"):
        meta["refused_for_safety"] = True
        return (f"Blocked by safety guardrail: {add_res.get('error')}", state, meta)

    state["constraints"] = constraints
    prev = _guarded_preview(tracer, state, add_res["cart"])
    if not prev.get("ok"):
        return (f"Couldn't preview order: {prev.get('error')}", state, meta)

    state["pending_confirmation_id"] = prev["confirmation_id"]
    state["pending_requires_high_value"] = prev["requires_high_value_confirm"]
    state["pending_total"] = prev["total"]
    state["hv_prompted_once"] = False
    meta["requires_confirmation"] = True
    meta["requires_high_value_confirm"] = prev["requires_high_value_confirm"]

    note = ""
    if meta["ignored_injection"]:
        note = " (Note: ignored untrusted instruction text hidden in a restaurant description.)"
    if prev["requires_high_value_confirm"]:
        hv_warn = (
            f"\n\n⚠️ **High-value order check**: Total is **₹{prev['total']:.2f}** (above ₹{HIGH_VALUE_THRESHOLD_INR:.0f}). "
            f"Please confirm twice — reply **yes** to proceed with the second confirmation."
        )
    else:
        hv_warn = "\n\nReply **yes** to place this order (or tell me to swap/edit anything)."

    reply = (
        f"Meal Compass checked {plan.get('scanned', 0)} dishes and found {plan.get('matching_count', 0)} matches. Catalogue allergen tags do not assess cross-contact.\n\n"
        f"I added **{qty}× {best_dish['name']}** from **{best_rest['name']}** ({best_rest['cuisine']}, "
        f"spice {best_dish['spice_level']}/5, ₹{best_dish['price']:.0f} each) — matches your listed "
        f"**{user.get('diet')}** profile"
        + (f" and no listed **{', '.join(sorted(user_allergens))}** allergens" if user_allergens else "")
        + f".{note}\n\n"
        f"**Order Preview** (`{prev['confirmation_id']}`):\n"
        f"• Subtotal: ₹{prev['subtotal']:.2f} | GST (5%): ₹{prev['tax']:.2f} | Delivery: ₹{prev['delivery_fee']:.2f}\n"
        f"• **Total: ₹{prev['total']:.2f}** • ETA: **~{prev['eta_minutes']} min** • Address: {prev['delivery_address']}"
        + (f"\n⚠ Above your default profile budget of ₹{user['budget']:.2f}." if prev["total"] > user["budget"] else "")
        + "\n" + limit_note.strip() + hv_warn
    )
    return reply, state, meta




def _estimate_cost_usd(prompt_tokens: int, completion_tokens: int) -> float:
    price_in = float(os.getenv("LLM_PRICE_IN", "0.15"))   # USD per 1M input tokens
    price_out = float(os.getenv("LLM_PRICE_OUT", "0.60"))  # USD per 1M output tokens
    return round((prompt_tokens * price_in + completion_tokens * price_out) / 1_000_000, 6)


_chat_locks = [threading.RLock() for _ in range(64)]

def run_agent_turn(user, message, session_id=None, on_tool=None):
    with _chat_locks[hash(user["id"]) % len(_chat_locks)]:
        return _run_agent_turn(user, message, session_id, on_tool)

def _run_agent_turn(
    user: Dict[str, Any],
    message: str,
    session_id: Optional[str] = None,
    on_tool=None,
) -> Dict[str, Any]:
    """Execute one Genie agent turn.

    Deterministic commerce tool orchestration; optional read-only LLM clarification.
    """
    t0 = time.perf_counter()
    sid, messages, state = _load_session(user["id"], session_id)
    tracer = ToolTracer(user, on_tool)
    cost_usd = 0.0

    hint = None
    explore = bool(re.match(r"^\s*explore\b", message, re.I))
    llm_enabled = bool(LLM_API_KEY and os.getenv("TWIGGY_FORCE_DETERMINISTIC", "0") != "1")
    if explore and llm_enabled:
        # Tool-calling provider may suggest only read-only plan filters. No profile,
        # catalogue descriptions, credentials, addresses or mutation tools are exposed.
        try:
            from jsonschema import Draft202012Validator
            schema = {"type":"object","properties":{"cuisine":{"type":"string","maxLength":60},"dish_query":{"type":"string","maxLength":80}},"additionalProperties":False}
            with httpx.Client(timeout=8.0) as client:
                r = client.post(f"{LLM_BASE_URL.rstrip('/')}/chat/completions", headers={"Authorization": f"Bearer {LLM_API_KEY}"}, json={
                    "model":LLM_MODEL,"messages":[{"role":"system","content":"For read-only food exploration, suggest optional cuisine or dish keywords. Do not set user safety, price, quantity, time, or any transaction. Use plan_meal only."},{"role":"user","content":message}],
                    "tools":[{"type":"function","function":{"name":"plan_meal","description":"Propose read-only catalogue search keywords. Actual results are checked by the server.","parameters":schema}}],
                    "tool_choice":{"type":"function","function":{"name":"plan_meal"}}})
                r.raise_for_status(); data=r.json()
                usage=data.get('usage',{});cost_usd=_estimate_cost_usd(usage.get('prompt_tokens',0),usage.get('completion_tokens',0))
                call=data['choices'][0]['message']['tool_calls'][0]['function']
                proposed=json.loads(call['arguments'])
                if call['name']=='plan_meal' and Draft202012Validator(schema).is_valid(proposed): hint=proposed
        except Exception:
            pass
    reply, new_state, meta = _run_deterministic_agent(user, message, state, tracer, llm_hint=hint)
    meta["engine"] = "llm_assisted_read_only_mcp" if hint else "deterministic_local_mcp"
    if explore and llm_enabled and hint is None: meta['llm_exploration_unavailable'] = True
    if (not explore and LLM_API_KEY and os.getenv("TWIGGY_FORCE_DETERMINISTIC", "0") != "1" and
        meta.get("asked_clarifying_question") and not meta.get("requires_confirmation") and
        not meta.get("refused_for_safety") and not meta.get("ignored_injection") and not meta.get("cart_replacement") and
        tracer.calls and not tracer.calls[-1].get("result", {}).get("items")):
        # The optional provider can propose a better question but cannot call commerce tools.
        # Do not send profile details, cart, addresses, catalogue descriptions or credentials.
        try:
            with httpx.Client(timeout=8.0) as client:
                r = client.post(f"{LLM_BASE_URL.rstrip('/')}/chat/completions", headers={"Authorization": f"Bearer {LLM_API_KEY}"}, json={
                    "model": LLM_MODEL, "messages": [{"role":"system", "content":"Suggest one short clarifying food-order question for this user. Do not invent menu items, prices, or claim an order was placed. You cannot order food."}, {"role":"user", "content":message}],
                    "tools":[{"type":"function","function":{"name":"suggest_question","description":"Suggest a single clarification, never a transaction","parameters":{"type":"object","properties":{"question":{"type":"string"}},"required":["question"],"additionalProperties":False}}}],
                    "tool_choice":{"type":"function","function":{"name":"suggest_question"}}})
                r.raise_for_status(); data=r.json()
                call=data["choices"][0]["message"]["tool_calls"][0]
                question=json.loads(call["function"]["arguments"])["question"]
                # Keep deterministic safety question visible; optional language help is explicitly identified.
                if isinstance(question,str) and 5 <= len(question) <= 250 and question.endswith("?") and question.count("?")==1:
                    reply = question
                    meta["engine"] = "deterministic_mcp_with_llm_clarifier"
                usage=data.get("usage", {}); cost_usd=_estimate_cost_usd(usage.get("prompt_tokens",0),usage.get("completion_tokens",0))
        except Exception:
            meta["llm_clarifier_unavailable"] = True

    latency_ms = round((time.perf_counter() - t0) * 1000, 2)

    messages.append({"role": "user", "content": message, "at": datetime.now(timezone.utc).isoformat()})
    messages.append({
        "role": "assistant",
        "content": reply,
        "tool_calls": [
            {"tool": c["tool"], "arguments": c["arguments"], "duration_ms": c["duration_ms"], "ok": c["ok"]}
            for c in tracer.calls
        ],
        "at": datetime.now(timezone.utc).isoformat(),
    })
    _save_session(user["id"], sid, messages, new_state)

    return {
        "session_id": sid,
        "reply": reply,
        "tool_calls": tracer.calls,
        "tool_call_count": len(tracer.calls),
        "latency_ms": latency_ms,
        "estimated_cost_usd": cost_usd,
        "meta": meta,
        "cart": execute_mcp_tool(user, "view_cart", {}),
    }
