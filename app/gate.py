"""Standalone two-turn code-level confirmation gate.

Guarantees that an LLM (or agent) can NEVER call `place_order` on the same turn
as `preview_order`, and can NEVER order above ₹2,000 without two separate explicit
user confirmation turns.
"""
import re
from typing import Any, Dict, Optional

YES_PATTERN = re.compile(
    r"^\s*(yes|yep|yeah|yup|haan|ha|ji|confirm|confirmed|ok|okay|sure|"
    r"go ahead|proceed|place (it|the order)|order it|order kar do|kar do)"
    r"(\s+(please|confirm|place it|kar do|now|order))*\s*[.!,]*\s*$",
    re.IGNORECASE,
)


def is_explicit_yes(message: str) -> bool:
    """Return True only when the user's own message is an explicit confirmation."""
    return bool(YES_PATTERN.match((message or "").strip()))


def check_confirmation_gate(
    pending: Dict[str, Any],
    tool_args: Dict[str, Any],
    user_message: str,
    current_turn: int,
) -> Optional[str]:
    """Validate a `place_order` tool call against the pending preview state.

    Returns an error string if blocked, or None if allowed (mutating `tool_args`
    to set `confirm_high_value=True` only after two separate yes turns for >₹2,000).
    """
    cid = (tool_args or {}).get("confirmation_id")
    entry = pending.get(cid) if cid else None

    if not entry:
        return "Show the order preview via preview_order first and wait for the user to reply 'yes'."

    if entry.get("preview_turn") == current_turn:
        return "Cannot place_order in the same turn as preview_order. Wait for the user to reply 'yes' next turn."

    if not is_explicit_yes(user_message):
        return "Waiting for explicit user confirmation ('yes' / 'haan' / 'confirm') before placing the order."

    requires_extra = bool(entry.get("requires_high_value", False))
    if requires_extra:
        yes_turns = set(entry.get("yes_turns", []))
        yes_turns.add(current_turn)
        entry["yes_turns"] = sorted(yes_turns)
        if len(yes_turns) < 2:
            return (
                "HIGH_VALUE_DOUBLE_CONFIRM: Total exceeds ₹2,000. "
                "Ask the user to explicitly reply 'yes' one more time before placing the order."
            )
        tool_args["confirm_high_value"] = True
    else:
        tool_args["confirm_high_value"] = False

    return None
