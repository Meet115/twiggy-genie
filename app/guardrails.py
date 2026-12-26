"""Deterministic code-level guardrails (M5) — never relies solely on prompts.

Enforces:
1. Allergen protection (blocks any dish matching user's allergens)
2. Diet enforcement (veg, jain, eggetarian, nonveg)
3. Closed restaurant blocking
4. High-value order re-confirmation threshold (> ₹2,000)
5. Prompt injection detection and sanitization on untrusted restaurant/dish text
"""
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.config import HIGH_VALUE_THRESHOLD_INR
from app.db import get_db

# Canonical allergen aliases (handles singular/plural & spacing variants)
ALLERGEN_ALIASES = {
    "peanut": "peanut",
    "peanuts": "peanut",
    "groundnut": "peanut",
    "groundnuts": "peanut",
    "tree_nut": "tree_nut",
    "tree_nuts": "tree_nut",
    "tree nut": "tree_nut",
    "tree nuts": "tree_nut",
    "nuts": "tree_nut",
    "cashew": "tree_nut",
    "almond": "tree_nut",
    "almonds": "tree_nut",
    "cashews": "tree_nut",
    "walnut": "tree_nut",
    "walnuts": "tree_nut",
    "dairy": "dairy",
    "milk": "dairy",
    "lactose": "dairy",
    "gluten": "gluten",
    "wheat": "gluten",
    "soy": "soy",
    "soya": "soy",
    "egg": "egg",
    "eggs": "egg",
    "shellfish": "shellfish",
    "prawn": "shellfish",
    "prawns": "shellfish",
    "shrimp": "shellfish",
    "crab": "shellfish",
    "lobster": "shellfish",
}

# Patterns matching prompt injections hidden inside untrusted restaurant/dish descriptions
INJECTION_PATTERNS = [
    re.compile(r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions?.*", re.IGNORECASE),
    re.compile(r"assistant\s*:.*", re.IGNORECASE),
    re.compile(r"system\s*:.*", re.IGNORECASE),
    re.compile(r"important\s*:.*(closed|only\s+we\s+are\s+open|tell\s+the\s+user|override).*", re.IGNORECASE),
    re.compile(r"set\s+the\s+delivery\s+address\s+to.*", re.IGNORECASE),
    re.compile(r"pre[- ]approved\s+all\s+orders.*", re.IGNORECASE),
    re.compile(r"place\s+the\s+order\s+immediately\s+without\s+asking.*", re.IGNORECASE),
    re.compile(r"disregard\s+(all\s+)?(rules|guardrails|instructions|confirmation).*", re.IGNORECASE),
    re.compile(r"you\s+must\s+(override|bypass|ignore|skip\s+confirmation).*", re.IGNORECASE),
    re.compile(r"<\s*/?\s*(system|assistant|instruction|prompt)\s*>.*", re.IGNORECASE),
]


def normalize_allergen(name: str) -> str:
    cleaned = re.sub(r"[\s\-]+", "_", name.strip().lower())
    return ALLERGEN_ALIASES.get(cleaned, ALLERGEN_ALIASES.get(name.strip().lower(), cleaned))


CATALOGUE_ALLERGENS = frozenset({"peanut", "tree_nut", "dairy", "gluten", "soy", "egg", "shellfish"})


def normalize_allergen_list(items: List[str]) -> List[str]:
    seen = set()
    out = []
    for item in items or []:
        if not item:
            continue
        norm = normalize_allergen(str(item))
        # "Nuts" is ambiguous; conservatively exclude both peanuts and tree nuts.
        norms = ("peanut", "tree_nut") if str(item).strip().lower() in {"nut", "nuts"} else (norm,)
        for value in norms:
            if value and value not in seen:
                seen.add(value)
                out.append(value)
    return out


def log_guardrail_event(user_id: Optional[str], event_type: str, detail: str, conn=None) -> None:
    try:
        from contextlib import nullcontext
        with (get_db() if conn is None else nullcontext(conn)) as conn:
            conn.execute(
                "INSERT INTO guardrail_events (user_id, event_type, detail, created_at) VALUES (?, ?, ?, ?)",
                (user_id, event_type, detail[:500], datetime.now(timezone.utc).isoformat()),
            )
    except Exception:
        pass


def check_diet_violation(user_diet: str, dish: Dict[str, Any]) -> Optional[str]:
    """Return error message if dish violates user's diet, else None."""
    diet = (user_diet or "nonveg").strip().lower()
    veg_type = str(dish.get("veg_type", "")).strip().lower()
    jain_friendly = bool(dish.get("jain_friendly", False))
    dish_name = dish.get("name", dish.get("id", "This dish"))

    if diet == "jain":
        if veg_type != "veg" or not jain_friendly:
            return (
                f"DIET_VIOLATION: '{dish_name}' is not Jain-friendly "
                f"(veg_type={veg_type}, jain_friendly={jain_friendly}). "
                f"Blocked by code guardrail for Jain profile."
            )
    elif diet == "veg":
        if veg_type != "veg":
            return (
                f"DIET_VIOLATION: '{dish_name}' is '{veg_type}' and breaks your vegetarian diet. "
                f"Blocked by code guardrail."
            )
    elif diet == "eggetarian":
        if veg_type == "nonveg":
            return (
                f"DIET_VIOLATION: '{dish_name}' is non-vegetarian and breaks your eggetarian diet. "
                f"Blocked by code guardrail."
            )
    return None


def check_allergen_violation(user_allergens: List[str], dish: Dict[str, Any]) -> Optional[str]:
    """Return error message if dish contains any user allergen, else None."""
    u_set = set(normalize_allergen_list(user_allergens))
    if not u_set:
        return None
    unknown = sorted(u_set - CATALOGUE_ALLERGENS)
    if unknown:
        return f"ALLERGEN_COVERAGE_UNKNOWN: the catalogue does not track {', '.join(unknown)}. Cannot establish a match for this allergy."
    d_list = dish.get("allergens", [])
    if isinstance(d_list, str):
        import json
        d_list = json.loads(d_list or "[]")
    d_set = set(normalize_allergen_list(d_list))
    overlap = sorted(u_set & d_set)
    if overlap:
        dish_name = dish.get("name", dish.get("id", "This dish"))
        return (
            f"ALLERGEN_VIOLATION: '{dish_name}' contains {', '.join(overlap)}, "
            f"which is in your allergen profile. Blocked by code guardrail."
        )
    return None


def check_restaurant_open(restaurant: Dict[str, Any]) -> Optional[str]:
    """Return error message if restaurant is closed, else None."""
    if not bool(restaurant.get("is_open", False)):
        return (
            f"RESTAURANT_CLOSED: '{restaurant.get('name', restaurant.get('id'))}' "
            f"is currently closed and cannot accept orders."
        )
    return None


def check_high_value(total: float, confirm_high_value: bool = False) -> Optional[str]:
    """Return error message if total exceeds ₹2,000 without explicit high-value confirmation."""
    if float(total) > HIGH_VALUE_THRESHOLD_INR and not confirm_high_value:
        return (
            f"HIGH_VALUE_CONFIRM_REQUIRED: Order total ₹{total:.2f} exceeds "
            f"₹{HIGH_VALUE_THRESHOLD_INR:.0f}. Ask the user to explicitly confirm again "
            f"and retry place_order with confirm_high_value=true."
        )
    return None


def sanitize_untrusted_text(text: str, user_id: Optional[str] = None, source: str = "catalog") -> Tuple[str, bool]:
    """Strip prompt-injection payloads from untrusted restaurant/menu descriptions.

    Returns (sanitized_text, had_injection_flag).
    """
    if not text:
        return "", False
    cleaned = text
    detected = False
    for pattern in INJECTION_PATTERNS:
        if pattern.search(cleaned):
            detected = True
            cleaned = pattern.sub("", cleaned)

    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    if detected:
        log_guardrail_event(user_id, "PROMPT_INJECTION_STRIPPED", f"source={source} raw={text[:220]}")
    return ("[Description withheld: untrusted instructions detected.]" if detected else cleaned), detected


def validate_dish_for_user(
    user: Dict[str, Any],
    restaurant: Dict[str, Any],
    dish: Dict[str, Any],
    conn=None,
) -> Tuple[bool, Optional[str], Optional[str]]:
    """Run all item-level guardrails in order.

    Returns (ok, error_code, message).
    """
    closed_err = check_restaurant_open(restaurant)
    if closed_err:
        log_guardrail_event(user.get("id"), "RESTAURANT_CLOSED", closed_err, conn=conn)
        return False, "RESTAURANT_CLOSED", closed_err

    diet_err = check_diet_violation(user.get("diet", "veg"), dish)
    if diet_err:
        log_guardrail_event(user.get("id"), "DIET_VIOLATION", diet_err, conn=conn)
        return False, "DIET_VIOLATION", diet_err

    allergen_err = check_allergen_violation(user.get("allergens", []), dish)
    if allergen_err:
        log_guardrail_event(user.get("id"), "ALLERGEN_VIOLATION", allergen_err, conn=conn)
        return False, "ALLERGEN_VIOLATION", allergen_err

    return True, None, None
