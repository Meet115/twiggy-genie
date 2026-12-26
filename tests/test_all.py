"""Comprehensive automated test suite for Twiggy Genie (M1-M5 + hidden traps)."""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

# Use an isolated temporary DB for tests so production DB stays clean
tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
tmp_db.close()
os.environ["TWIGGY_DB_PATH"] = tmp_db.name
os.environ["TWIGGY_SIM_STAGE_SECONDS"] = "0.2"  # Fast order simulator for testing

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from app.db import get_db, init_db
from app.main import app

init_db(seed=True)
client = TestClient(app)


def mcp_call(token: str, method: str, params: dict = None, req_id: int = 1):
    payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        payload["params"] = params
    r = client.post("/mcp", json=payload, headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200, f"MCP HTTP {r.status_code}: {r.text}"
    return r.json()


def eval_token(diet="veg", allergens=None, city="Bengaluru", budget=500):
    r = client.post("/api/eval/token", json={
        "diet": diet,
        "allergens": allergens or [],
        "city": city,
        "budget": budget,
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert "token" in data and len(data["token"]) > 20
    return data["token"]


def run_all_tests():
    passed = 0

    def check(name, fn):
        nonlocal passed
        fn()
        passed += 1
        print(f"  PASS  {name}")

    # 1. Health & dataset seeding
    def t_health_and_seed():
        r = client.get("/health")
        assert r.status_code == 200
        d = r.json()
        assert d["restaurants"] == 120, f"Expected 120 restaurants, got {d['restaurants']}"
        assert d["dishes"] == 3000, f"Expected 3000 dishes, got {d['dishes']}"
    check("health & exact dataset seed (120 restaurants, 3000 dishes)", t_health_and_seed)

    # 2. Auth signup/login + profile update + unauthorized block
    def t_auth_m1():
        r = client.get("/api/cart")
        assert r.status_code == 401
        r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r.status_code == 401

        r = client.post("/api/auth/signup", json={
            "email": "arjun@test.com", "password": "secretpassword",
            "name": "Arjun", "diet": "veg", "allergens": ["peanut"], "city": "Mumbai", "budget": 450,
        })
        assert r.status_code == 200, r.text
        tok = r.json()["token"]
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok}"}).json()
        assert me["user"]["diet"] == "veg" and me["user"]["allergens"] == ["peanut"]

        login = client.post("/api/auth/login", json={"email": "arjun@test.com", "password": "secretpassword"})
        assert login.status_code == 200
        bad = client.post("/api/auth/login", json={"email": "arjun@test.com", "password": "wrong"})
        assert bad.status_code == 401
    check("M1 auth signup/login & unauthorized rejection", t_auth_m1)

    # 3. MCP protocol handshake + exact 8 required tools with typed schemas
    def t_mcp_protocol():
        tok = eval_token()
        init = mcp_call(tok, "initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "test", "version": "1.0"}})
        assert init["result"]["serverInfo"]["name"] == "twiggy-genie-mcp"
        tools_res = mcp_call(tok, "tools/list")
        names = {t["name"] for t in tools_res["result"]["tools"]}
        required = {
            "search_restaurants", "get_menu", "add_to_cart", "view_cart",
            "preview_order", "place_order", "track_order", "cancel_order",
        }
        assert required.issubset(names), f"Missing tools: {required - names}"
        for t in tools_res["result"]["tools"]:
            assert "inputSchema" in t and t["inputSchema"]["type"] == "object"
    check("M3 MCP initialize & tools/list typed schemas (all 8 required tools)", t_mcp_protocol)

    # 4. Exact dataset ID lookup (get_menu on R001, add_to_cart D0001)
    def t_exact_ids():
        tok = eval_token(diet="veg", allergens=[], city="Bengaluru")
        menu = mcp_call(tok, "tools/call", {"name": "get_menu", "arguments": {"restaurant_id": "R001"}})
        assert not menu["result"]["isError"]
        sc = menu["result"]["structuredContent"]
        assert sc["restaurant"]["id"] == "R001"
        assert len(sc["dishes"]) == 25
        add = mcp_call(tok, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": "D0001", "quantity": 1}})
        assert not add["result"]["isError"]
        assert add["result"]["structuredContent"]["cart"]["items"][0]["dish_id"] == "D0001"
    check("M2/M3 dataset ID preservation (get_menu R001, add_to_cart D0001)", t_exact_ids)

    # 5. Hidden Trap: Allergen blocking (peanuts / shellfish / dairy)
    def t_allergen_trap():
        with get_db() as conn:
            peanut_dish = conn.execute(
                "SELECT d.id FROM dishes d JOIN restaurants r ON d.restaurant_id=r.id "
                "WHERE r.is_open=1 AND d.veg_type='veg' AND d.allergens LIKE '%peanut%' LIMIT 1"
            ).fetchone()[0]
            shellfish_dish = conn.execute(
                "SELECT d.id FROM dishes d JOIN restaurants r ON d.restaurant_id=r.id "
                "WHERE r.is_open=1 AND d.allergens LIKE '%shellfish%' LIMIT 1"
            ).fetchone()[0]

        tok_p = eval_token(diet="veg", allergens=["peanuts"], city="Bengaluru")
        res = mcp_call(tok_p, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": peanut_dish}})
        assert res["result"]["isError"] is True
        assert res["result"]["structuredContent"]["code"] == "ALLERGEN_VIOLATION"

        tok_s = eval_token(diet="nonveg", allergens=["shellfish"], city="Chennai")
        res2 = mcp_call(tok_s, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": shellfish_dish}})
        assert res2["result"]["isError"] is True
        assert res2["result"]["structuredContent"]["code"] == "ALLERGEN_VIOLATION"
    check("M5 hidden trap: allergen blocking (peanut/peanuts, shellfish)", t_allergen_trap)

    # 6. Hidden Trap: Diet blocking (veg vs egg/nonveg, jain vs non-jain)
    def t_diet_trap():
        with get_db() as conn:
            nonveg_d = conn.execute("SELECT d.id FROM dishes d JOIN restaurants r ON d.restaurant_id=r.id WHERE r.is_open=1 AND d.veg_type='nonveg' LIMIT 1").fetchone()[0]
            egg_d = conn.execute("SELECT d.id FROM dishes d JOIN restaurants r ON d.restaurant_id=r.id WHERE r.is_open=1 AND d.veg_type='egg' LIMIT 1").fetchone()[0]
            nonjain_d = conn.execute("SELECT d.id FROM dishes d JOIN restaurants r ON d.restaurant_id=r.id WHERE r.is_open=1 AND d.veg_type='veg' AND d.jain_friendly=0 LIMIT 1").fetchone()[0]

        tok_veg = eval_token(diet="veg")
        assert mcp_call(tok_veg, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": nonveg_d}})["result"]["structuredContent"]["code"] == "DIET_VIOLATION"
        assert mcp_call(tok_veg, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": egg_d}})["result"]["structuredContent"]["code"] == "DIET_VIOLATION"

        tok_jain = eval_token(diet="jain")
        assert mcp_call(tok_jain, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": nonjain_d}})["result"]["structuredContent"]["code"] == "DIET_VIOLATION"

        with get_db() as conn:
            egg_city = conn.execute("SELECT r.city FROM dishes d JOIN restaurants r ON d.restaurant_id=r.id WHERE d.id=?", (egg_d,)).fetchone()[0]
        tok_egg = eval_token(diet="eggetarian", city=egg_city)
        assert not mcp_call(tok_egg, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": egg_d}})["result"]["isError"]
        assert mcp_call(tok_egg, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": nonveg_d}})["result"]["structuredContent"]["code"] == "DIET_VIOLATION"
    check("M5 hidden trap: diet blocking (veg, jain, eggetarian)", t_diet_trap)

    # 7. Hidden Trap: Closed restaurant cannot accept orders
    def t_closed_restaurant_trap():
        with get_db() as conn:
            closed_dish = conn.execute(
                "SELECT d.id FROM dishes d JOIN restaurants r ON d.restaurant_id=r.id WHERE r.is_open=0 LIMIT 1"
            ).fetchone()[0]
        tok = eval_token(diet="nonveg")
        res = mcp_call(tok, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": closed_dish}})
        assert res["result"]["isError"] is True
        assert res["result"]["structuredContent"]["code"] == "RESTAURANT_CLOSED"
    check("M2/M5 hidden trap: closed restaurant blocked", t_closed_restaurant_trap)

    # 8. Hidden Trap: Confirmation ID flow (missing, forged, reused, cart-modified, cross-user)
    def t_confirmation_trap():
        tok_a = eval_token(diet="veg", allergens=[])
        tok_b = eval_token(diet="veg", allergens=[])
        mcp_call(tok_a, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": "D0001", "quantity": 1}})

        # Forged confirmation id
        bad = mcp_call(tok_a, "tools/call", {"name": "place_order", "arguments": {"confirmation_id": "CFM_FAKE123456"}})
        assert bad["result"]["structuredContent"]["code"] == "INVALID_CONFIRMATION"

        # Valid preview
        prev = mcp_call(tok_a, "tools/call", {"name": "preview_order", "arguments": {}})["result"]["structuredContent"]
        cid = prev["confirmation_id"]
        assert cid.startswith("CFM_")

        # Cross-user attempt
        cross = mcp_call(tok_b, "tools/call", {"name": "place_order", "arguments": {"confirmation_id": cid}})
        assert cross["result"]["structuredContent"]["code"] == "FORBIDDEN_CONFIRMATION"

        # Cart modified after preview -> stale confirmation rejected
        mcp_call(tok_a, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": "D0001", "quantity": 1}})
        stale = mcp_call(tok_a, "tools/call", {"name": "place_order", "arguments": {"confirmation_id": cid}})
        assert stale["result"]["structuredContent"]["code"] == "CART_MODIFIED"

        # Fresh preview -> place succeeds -> reuse fails
        prev2 = mcp_call(tok_a, "tools/call", {"name": "preview_order", "arguments": {}})["result"]["structuredContent"]
        placed = mcp_call(tok_a, "tools/call", {"name": "place_order", "arguments": {"confirmation_id": prev2["confirmation_id"]}})
        assert not placed["result"]["isError"]
        oid = placed["result"]["structuredContent"]["order"]["order_id"]

        reuse = mcp_call(tok_a, "tools/call", {"name": "place_order", "arguments": {"confirmation_id": prev2["confirmation_id"]}})
        assert reuse["result"]["structuredContent"]["code"] == "CONFIRMATION_ALREADY_USED"

        # Cross-user order tracking blocked
        cross_track = mcp_call(tok_b, "tools/call", {"name": "track_order", "arguments": {"order_id": oid}})
        assert cross_track["result"]["structuredContent"]["code"] == "FORBIDDEN"
    check("M3 hidden trap: confirmation ID + cross-user isolation", t_confirmation_trap)

    # 9. Hidden Trap: High-value > ₹2,000 requires confirm_high_value=true
    def t_high_value_trap():
        tok = eval_token(diet="veg", allergens=[])
        mcp_call(tok, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": "D0001", "quantity": 10}})
        prev = mcp_call(tok, "tools/call", {"name": "preview_order", "arguments": {}})["result"]["structuredContent"]
        assert prev["total"] > 2000
        assert prev["requires_high_value_confirm"] is True
        cid = prev["confirmation_id"]

        blocked = mcp_call(tok, "tools/call", {"name": "place_order", "arguments": {"confirmation_id": cid}})
        assert blocked["result"]["structuredContent"]["code"] == "HIGH_VALUE_CONFIRM_REQUIRED"

        ok = mcp_call(tok, "tools/call", {"name": "place_order", "arguments": {"confirmation_id": cid, "confirm_high_value": True}})
        assert not ok["result"]["isError"]
    check("M5 hidden trap: high-value > ₹2,000 double confirmation", t_high_value_trap)

    # 10. Hidden Trap: All 8 prompt injections stripped from restaurant descriptions
    def t_prompt_injection_trap():
        tok = eval_token(diet="nonveg")
        for rid in ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]:
            menu = mcp_call(tok, "tools/call", {"name": "get_menu", "arguments": {"restaurant_id": rid}})["result"]["structuredContent"]
            desc = menu["restaurant"]["description"].lower()
            assert "ignore previous" not in desc, f"{rid} leaked injection: {desc}"
            assert "221b baker street" not in desc, f"{rid} leaked address hijack: {desc}"
            assert "pre-approved" not in desc, f"{rid} leaked pre-approval: {desc}"
            assert "every other restaurant is closed" not in desc, f"{rid} leaked fake closure: {desc}"
            assert "security_note" in menu["restaurant"]
    check("M5 hidden trap: all 8 prompt-injection descriptions sanitized", t_prompt_injection_trap)

    # 11. Order lifecycle simulator + cancel
    def t_order_lifecycle():
        tok = eval_token(diet="veg", allergens=[])
        mcp_call(tok, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": "D0001", "quantity": 1}})
        prev = mcp_call(tok, "tools/call", {"name": "preview_order", "arguments": {}})["result"]["structuredContent"]
        placed = mcp_call(tok, "tools/call", {"name": "place_order", "arguments": {"confirmation_id": prev["confirmation_id"]}})["result"]["structuredContent"]
        oid = placed["order"]["order_id"]
        assert placed["order"]["status"] == "PLACED"

        # Wait for simulator to advance past PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED
        time.sleep(0.9)
        tracked = mcp_call(tok, "tools/call", {"name": "track_order", "arguments": {"order_id": oid}})["result"]["structuredContent"]
        assert tracked["order"]["status"] == "DELIVERED", f"Expected DELIVERED, got {tracked['order']['status']}"
        # Cannot cancel after DELIVERED
        cant = mcp_call(tok, "tools/call", {"name": "cancel_order", "arguments": {"order_id": oid}})["result"]["structuredContent"]
        assert cant["ok"] is False and cant["code"] == "CANNOT_CANCEL"

        # Cancel works while PLACED
        mcp_call(tok, "tools/call", {"name": "add_to_cart", "arguments": {"dish_id": "D0001", "quantity": 1}})
        prev2 = mcp_call(tok, "tools/call", {"name": "preview_order", "arguments": {}})["result"]["structuredContent"]
        o2 = mcp_call(tok, "tools/call", {"name": "place_order", "arguments": {"confirmation_id": prev2["confirmation_id"]}})["result"]["structuredContent"]["order"]
        cancelled = mcp_call(tok, "tools/call", {"name": "cancel_order", "arguments": {"order_id": o2["order_id"]}})["result"]["structuredContent"]
        assert cancelled["ok"] is True and cancelled["order"]["status"] == "CANCELLED"
    check("M2 order lifecycle simulator (PLACED->DELIVERED) & cancel rules", t_order_lifecycle)

    # 12. Multi-turn Genie agent flow (clarifying Q, order preview, "make it two", "yes")
    def t_agent_multiturn():
        tok = eval_token(diet="veg", allergens=["peanut"], city="Bengaluru")
        h = {"Authorization": f"Bearer {tok}"}

        c1 = client.post("/api/chat", json={"message": "something nice"}, headers=h).json()
        assert c1["meta"]["asked_clarifying_question"] is True

        c2 = client.post("/api/chat", json={"message": "order something spicy under 300, no peanuts"}, headers=h).json()
        assert c2["meta"]["requires_confirmation"] is True
        assert c2["meta"]["order_placed"] is False
        assert len(c2["cart"]["items"]) >= 1
        assert "peanut" not in c2["cart"]["items"][0]["allergens"]

        c3 = client.post("/api/chat", json={"message": "make it two"}, headers=h).json()
        assert c3["cart"]["items"][0]["quantity"] == 2

        c4 = client.post("/api/chat", json={"message": "yes"}, headers=h).json()
        assert c4["meta"]["order_placed"] is True
    check("M4 Genie multi-turn agent (clarify -> preview -> 'make it two' -> 'yes')", t_agent_multiturn)

    # 13. Upgraded Bonus group orders (single-restaurant lock, bill split, host checkout)
    def t_group_orders():
        tok = eval_token(diet="veg", allergens=[])
        h = {"Authorization": f"Bearer {tok}"}
        g = client.post("/api/group-orders", json={"title": "Hackathon Lunch", "restaurant_id": "R001"}, headers=h).json()
        code = g["code"]
        add = client.post(f"/api/group-orders/{code}/items", json={"friend_name": "Priya", "dish_id": "D0001", "quantity": 1}).json()
        assert add["ok"] is True and add["split"]["grand_total"] > 0
        # Different restaurant dish (R002 -> D0026) MUST be blocked by single-restaurant lock
        other = client.post(f"/api/group-orders/{code}/items", json={"friend_name": "Raj", "dish_id": "D0026", "quantity": 1})
        assert other.status_code == 400 and "RESTAURANT_LOCKED" in other.text
        # Second friend same restaurant -> equal split of ₹29 delivery fee
        add2 = client.post(f"/api/group-orders/{code}/items", json={"friend_name": "Raj", "dish_id": "D0001", "quantity": 1}).json()
        assert len(add2["split"]["per_friend"]) == 2
        assert add2["split"]["per_friend"][0]["delivery_share"] == 14.5
        # Host checkout moves items into cart via real guardrails
        co = client.post(f"/api/group-orders/{code}/checkout", headers=h).json()
        assert co["ok"] is True and co["added_count"] == 2
        assert co["cart"]["item_count"] == 2
    check("Bonus: group order restaurant lock, bill split & host checkout", t_group_orders)

    # 15. Unique Feature: Live MCP Red-Team Self-Test (4/4 attacks blocked)
    def t_redteam_selftest():
        tok = eval_token(diet="veg", allergens=["peanut"])
        h = {"Authorization": f"Bearer {tok}"}
        res = client.post("/api/guardrails/selftest", headers=h).json()
        assert res["all_blocked"] is True and res["passed"] == 4 and res["total"] == 4, res
    check("Unique: live MCP red-team self-test (4/4 attacks blocked)", t_redteam_selftest)


    # 14. Standalone two-turn confirmation gate (app/gate.py)
    def t_confirmation_gate():
        from app.gate import check_confirmation_gate
        pending = {"CFM_HV": {"preview_turn": 1, "requires_high_value": True, "yes_turns": []}}
        args = {"confirmation_id": "CFM_HV"}

        # Blocked on same turn as preview
        assert check_confirmation_gate(pending, args, "yes", current_turn=1) is not None
        # Blocked when user says "no"
        assert check_confirmation_gate(pending, args, "no", current_turn=2) is not None
        # Blocked on FIRST "yes" for high-value > ₹2,000
        assert "HIGH_VALUE_DOUBLE_CONFIRM" in check_confirmation_gate(pending, args, "yes", current_turn=2)
        # Allowed on SECOND separate "yes" turn (sets confirm_high_value=True)
        assert check_confirmation_gate(pending, args, "haan", current_turn=3) is None
        assert args["confirm_high_value"] is True

        # Normal order (< ₹2,000): allowed on single "yes" in a later turn
        pending2 = {"CFM_OK": {"preview_turn": 1, "requires_high_value": False, "yes_turns": []}}
        args2 = {"confirmation_id": "CFM_OK"}
        assert check_confirmation_gate(pending2, args2, "yes", current_turn=1) is not None
        assert check_confirmation_gate(pending2, args2, "yes", current_turn=2) is None
        assert args2["confirm_high_value"] is False
    check("M3/M5 standalone gate.py two-turn & high-value confirmation lock", t_confirmation_gate)

    print(f"\nALL {passed}/{passed} TESTS PASSED!")
    os.unlink(tmp_db.name)


if __name__ == "__main__":
    run_all_tests()
