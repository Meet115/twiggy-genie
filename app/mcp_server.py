"""Twiggy MCP Server — Streamable HTTP transport (JSON-RPC 2.0 + SSE) at /mcp.

Exposes all 8 required tools with typed JSON input/output schemas and strict per-user bearer auth:
- search_restaurants
- get_menu
- add_to_cart
- view_cart
- preview_order
- place_order
- track_order
- cancel_order
Plus convenience cart-edit tools:
- update_cart_item
- clear_cart
"""
import json
import uuid
from jsonschema import Draft202012Validator
from app.planner import plan_meal
from app.passport import get_passport, verify_passport
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from app.auth import decode_access_token, extract_bearer_token, get_user_by_id
from app.commerce import (
    add_to_cart,
    cancel_order,
    clear_cart,
    get_menu,
    place_order,
    preview_order,
    search_restaurants,
    track_order,
    update_cart_item,
    swap_cart_item,
    view_cart,
)

mcp_router = APIRouter()

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_VERSIONS = {"2025-03-26", "2025-06-18", "2025-11-25"}
SERVER_INFO = {"name": "twiggy-genie-mcp", "version": "1.0.0"}

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "search_restaurants",
        "description": (
            "Search Twiggy restaurants across 6 Indian cities with filters for cuisine, diet (veg/jain), "
            "max price, min rating, spice level, allergens, and max delivery ETA (prep + travel time). "
            "Descriptions are sanitized against prompt injections."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string", "description": "City name (Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune). Defaults to user profile city."},
                "cuisine": {"type": "string", "description": "Cuisine filter, e.g. South Indian, Biryani, Chinese, Healthy, Desserts."},
                "query": {"type": "string", "description": "Free-text restaurant name, cuisine, or ID (e.g. R001)."},
                "veg_only": {"type": "boolean", "description": "If true, filter to vegetarian dishes only."},
                "jain_only": {"type": "boolean", "description": "If true, filter to Jain-friendly dishes only."},
                "max_price": {"type": "number", "description": "Maximum dish price in INR."},
                "min_rating": {"type": "number", "description": "Minimum restaurant rating (1.0 - 5.0)."},
                "max_eta_minutes": {"type": "integer", "description": "Maximum delivery ETA in minutes (prep + distance travel)."},
                "min_spice": {"type": "integer", "description": "Minimum spice level (1 - 5)."},
                "max_spice": {"type": "integer", "description": "Maximum spice level (1 - 5)."},
                "exclude_allergens": {"type": "array", "items": {"type": "string"}, "description": "Additional allergens to exclude."},
                "only_open": {"type": "boolean", "description": "If true, exclude closed restaurants."},
                "limit": {"type": "integer", "description": "Max results (default 12, max 50)."},
            },
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "city": {"type": "string"},
                "count": {"type": "integer"},
                "filters_applied": {"type": "object"},
                "restaurants": {"type": "array", "items": {"type": "object"}},
            },
            "required": ["count", "restaurants"],
        },
    },
    {
        "name": "get_menu",
        "description": "Get the menu for a restaurant by ID (e.g. R001). Includes per-dish veg_type, jain_friendly, spice_level, allergens, price, prep_minutes, rating, and safe_for_user flag.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "restaurant_id": {"type": "string", "description": "Restaurant ID, e.g. R001."},
                "safe_only": {"type": "boolean", "description": "Return only dishes safe for the authenticated user's diet and allergens."},
                "max_price": {"type": "number", "description": "Optional max dish price in INR."},
                "min_spice": {"type": "integer", "description": "Optional min spice level (1-5)."},
                "max_spice": {"type": "integer", "description": "Optional max spice level (1-5)."},
                "query": {"type": "string", "description": "Optional keyword filter on dish name."},
            },
            "required": ["restaurant_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "restaurant": {"type": "object"},
                "total_dishes": {"type": "integer"},
                "dishes": {"type": "array", "items": {"type": "object"}},
            },
        },
    },
    {
        "name": "add_to_cart",
        "description": (
            "Add a dish (e.g. D0001) to the authenticated user's cart. "
            "Enforces hard code-level guardrails: blocks closed restaurants, diet violations (veg/jain/eggetarian), "
            "and allergen violations."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dish_id": {"type": "string", "description": "Dish ID, e.g. D0001."},
                "quantity": {"type": "integer", "minimum": 1, "maximum": 50, "default": 1},
                "notes": {"type": "string", "description": "Optional cooking instructions."},
            },
            "required": ["dish_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "code": {"type": "string"},
                "error": {"type": "string"},
                "cart": {"type": "object"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "view_cart",
        "description": "View the authenticated user's current cart with live subtotal, tax, delivery fee, total, ETA, and high-value flag.",
        "inputSchema": {"type": "object", "properties": {}},
        "outputSchema": {
            "type": "object",
            "properties": {
                "items": {"type": "array", "items": {"type": "object"}},
                "subtotal": {"type": "number"},
                "tax": {"type": "number"},
                "delivery_fee": {"type": "number"},
                "total": {"type": "number"},
                "eta_minutes": {"type": "integer"},
                "requires_high_value_confirm": {"type": "boolean"},
            },
            "required": ["items", "total"],
        },
    },
    {
        "name": "preview_order",
        "description": (
            "Generate a binding order preview and a short-lived confirmation_id (10 min TTL, bound to user and cart hash). "
            "Always call this and show the summary to the user before calling place_order."
        ),
        "inputSchema": {"type": "object", "properties": {}},
        "outputSchema": {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "confirmation_id": {"type": "string"},
                "expires_in_seconds": {"type": "integer"},
                "requires_high_value_confirm": {"type": "boolean"},
                "total": {"type": "number"},
                "eta_minutes": {"type": "integer"},
                "message": {"type": "string"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "place_order",
        "description": (
            "Place an order. Strictly REQUIRES a valid, unexpired, unused confirmation_id from preview_order. "
            "If total exceeds ₹2,000, also requires confirm_high_value=true after asking the user again."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "confirmation_id": {"type": "string", "description": "Valid confirmation_id returned by preview_order."},
                "confirm_high_value": {"type": "boolean", "description": "Required true if order total exceeds ₹2,000.", "default": False},
            },
            "required": ["confirmation_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "code": {"type": "string"},
                "error": {"type": "string"},
                "order": {"type": "object"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "track_order",
        "description": "Track an order belonging to the authenticated user. Status auto-advances: PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string", "description": "Order ID, e.g. ORD_XXXXXXXXXX."},
            },
            "required": ["order_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "order": {"type": "object"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "cancel_order",
        "description": "Cancel an order belonging to the authenticated user if it is not yet OUT_FOR_DELIVERY or DELIVERED.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_id": {"type": "string", "description": "Order ID to cancel."},
                "reason": {"type": "string", "description": "Optional cancellation reason."},
            },
            "required": ["order_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "ok": {"type": "boolean"},
                "order": {"type": "object"},
                "message": {"type": "string"},
            },
            "required": ["ok"],
        },
    },
    {
        "name": "update_cart_item",
        "description": "Update the exact quantity of a dish already in the cart (quantity=0 removes it).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dish_id": {"type": "string"},
                "quantity": {"type": "integer", "minimum": 0, "maximum": 50},
            },
            "required": ["dish_id", "quantity"],
        },
    },
    {
        "name": "clear_cart",
        "description": "Remove all items from the authenticated user's cart.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


# Read-only bonus tool is exposed to external MCP assistants as well as Genie.
MCP_TOOLS.append({
    "name": "plan_meal", "description": "Meal Compass: compare all eligible dishes in your city with quantity, all-in budget, ETA, diet and allergen filters. Returns exact options, exclusion counts and safe single-constraint near misses. Never modifies cart.",
    "inputSchema": {"type": "object", "properties": {
        "quantity": {"type": "integer", "minimum": 1, "maximum": 50},
        "max_total": {"type": "number", "minimum": 0},
        "max_eta_minutes": {"type": "integer", "minimum": 0},
        **{k: {"type": "string"} for k in ("cuisine", "dish_query", "restaurant_query")},
        **{k: {"type": "integer", "minimum": 1, "maximum": 5} for k in ("min_spice", "max_spice")},
        **{k: {"type": "boolean"} for k in ("veg_only", "jain_only")},
        "exclude_allergens": {"type": "array", "items": {"type": "string"}},
        "prefer_savoury": {"type":"boolean", "description":"Rank non-dessert dishes first for meals."},
        "limit": {"type": "integer", "minimum": 1, "maximum": 20}}},
    "outputSchema": {"type": "object", "properties": {"ok": {"type": "boolean"}, "scanned": {"type": "integer"},
        "matching_count": {"type": "integer"}, "options": {"type": "array", "items": {"type": "object"}},
        "near_misses": {"type": "array", "items": {"type": "object"}}, "exclusion_counts": {"type": "object"}}, "required": ["ok"]}})
MCP_TOOLS.extend([
    {"name": "swap_cart_item", "description": "Atomic safe swap: replace an existing dish with another at the same restaurant. Pass cart_revision from view_cart as expected_cart_revision. Validates entire projected cart; failure leaves original cart untouched. Requires a fresh preview after success.",
     "inputSchema": {"type":"object", "properties": {
       **{k:{"type":"string"} for k in ("old_dish_id","new_dish_id","expected_cart_revision")},
       "max_total":{"type":"number","minimum":0}, "max_eta_minutes":{"type":"integer","minimum":0},
       "exclude_allergens":{"type":"array","items":{"type":"string"}},
       "veg_only":{"type":"boolean"}, "jain_only":{"type":"boolean"}, "max_spice":{"type":"integer","minimum":1,"maximum":5}},
       "required":["old_dish_id","new_dish_id","expected_cart_revision"]}},
    {"name": "get_safety_passport", "description": "Read your order's tamper-evident checkout safety receipt. Checks are historical, not a cross-contact guarantee. Never modifies an order.",
     "inputSchema":{"type":"object","properties":{"order_id":{"type":"string"}},"required":["order_id"]},
     "outputSchema":{"type":"object","properties":{"ok":{"type":"boolean"},"payload":{"type":"object","properties":{"order_id":{"type":"string"},"total":{"type":"number"},"checks":{"type":"object"},"checked_at":{"type":"string"}},"required":["order_id","total","checks","checked_at"]},"signature":{"type":"string"},"signature_valid":{"type":"boolean"}},"required":["ok"]}}
])
MCP_TOOLS.append({
    "name": "verify_safety_passport", "description": "Verify a downloaded checkout receipt against its original signed record, scoped to the authenticated owner. Read-only; not a food safety certification.",
    "inputSchema": {"type":"object", "properties":{"payload":{"type":"object"}, "signature":{"type":"string","pattern":"^[0-9a-f]{64}$"}},"required":["payload","signature"]},
    "outputSchema": {"type":"object", "properties":{"ok":{"type":"boolean"}, "signature_valid":{"type":"boolean"}, "order_id":{"type":"string"}, "checked_at":{"type":"string"}, "scope":{"type":"string"}, "error":{"type":"string"}},"required":["ok"]}
})
CONSTRAINT_FIELDS = {"max_total": {"type":"number","minimum":0}, "max_eta_minutes":{"type":"integer","minimum":0},
                     "exclude_allergens":{"type":"array","items":{"type":"string"}}, "veg_only":{"type":"boolean"}, "jain_only":{"type":"boolean"}}
for tool in MCP_TOOLS:
    if tool['name'] == 'add_to_cart':
        tool['inputSchema']['properties'].update(CONSTRAINT_FIELDS, expected_empty={"type":"boolean"}, replace_cart_revision={"type":"string", "description":"Only with explicit user permission: atomically replace the cart at this revision from view_cart."},
            min_spice={"type":"integer","minimum":1,"maximum":5},max_spice={"type":"integer","minimum":1,"maximum":5})
    if tool['name'] == 'preview_order':
        tool['inputSchema']['properties'].update(CONSTRAINT_FIELDS, expected_cart_revision={"type":"string"})
    tool["inputSchema"]["additionalProperties"] = False
    tool.setdefault("outputSchema", {"type": "object", "properties": {"ok": {"type": "boolean"}, "cart": {"type": "object"}, "error": {"type": "string"}}, "required": ["ok"]})
    tool["annotations"] = {"readOnlyHint": tool["name"] in {"search_restaurants", "get_menu", "view_cart", "track_order", "plan_meal", "get_safety_passport", "verify_safety_passport"}}
# Nested output types, not merely arbitrary JSON objects. Error responses use isError.
STR = {"type":"string"}; NUM = {"type":"number"}; INT = {"type":"integer"}; BOOL = {"type":"boolean"}
def object_schema(properties, required=()):
    return {"type":"object", "properties":properties, "required":list(required)}
def array_schema(items): return {"type":"array","items":items}
DISH = object_schema({"id":STR,"restaurant_id":STR,"name":STR,"veg_type":{"enum":["veg","egg","nonveg"]},"jain_friendly":BOOL,"spice_level":INT,"allergens":array_schema(STR),"price":NUM,"prep_minutes":INT,"rating":NUM,"eta_minutes":INT,"safe_for_user":BOOL}, ("id","restaurant_id","name","veg_type","allergens","price"))
ITEM = object_schema({"dish_id":STR,"name":STR,"quantity":INT,"price":NUM,"line_total":NUM,"allergens":array_schema(STR),"veg_type":STR,"jain_friendly":BOOL,"spice_level":INT,"notes":STR}, ("dish_id","quantity","price","name"))
RESTAURANT = object_schema({"id":STR,"name":STR,"city":STR,"cuisine":STR,"rating":NUM,"is_open":BOOL,"eta_minutes":INT,"travel_minutes":INT,"description":STR,"top_matching_dishes":array_schema(DISH)}, ("id","name","city","is_open"))
CART = object_schema({"items":array_schema(ITEM),"cart_revision":STR,"subtotal":NUM,"tax":NUM,"delivery_fee":NUM,"total":NUM,"eta_minutes":INT,"restaurant_id":{"type":["string","null"]},"requires_high_value_confirm":BOOL,"over_default_budget":BOOL,"default_budget":NUM}, ("items","total"))
ORDER = object_schema({"order_id":STR,"restaurant_id":STR,"restaurant_name":STR,"items":array_schema(ITEM),"total":NUM,"eta_minutes":INT,"status":{"enum":["PLACED","ACCEPTED","PREPARING","OUT_FOR_DELIVERY","DELIVERED","CANCELLED"]},"status_history":array_schema(object_schema({"status":STR,"at":STR}, ("status","at")))}, ("order_id","items","total","status"))
OPTION = object_schema({**DISH["properties"],"quantity":INT,"total":NUM,"eta_minutes":INT,"restaurant_name":STR,"relaxes":array_schema(STR),"budget_delta":NUM,"eta_delta":INT,"decision_labels":array_schema(STR),"within_profile_budget":BOOL}, ("id","total","eta_minutes","quantity","relaxes"))
for tool in MCP_TOOLS:
    props = tool["outputSchema"]["properties"]
    if tool["name"] == "plan_meal": props.update(decision_choices=array_schema(OPTION), substitute_options=array_schema(OPTION))
    for k, schema in {"cart":CART,"order":ORDER,"restaurant":RESTAURANT,"restaurants":array_schema(RESTAURANT),"dishes":array_schema(DISH),"options":array_schema(OPTION),"near_misses":array_schema(OPTION)}.items():
        if k in props: props[k] = schema
    if tool["name"] in ("view_cart","preview_order"): props["items"] = array_schema(ITEM)
TOOL_MAP = {t["name"]: t for t in MCP_TOOLS}


def execute_mcp_tool(user: Dict[str, Any], name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Dispatch an MCP tool call with strict per-user scoping."""
    if name not in TOOL_MAP:
        raise KeyError(name)
    if not isinstance(arguments, dict):
        return {"ok": False, "code": "INVALID_ARGUMENTS", "error": "Arguments must be an object."}
    args = arguments
    errors = list(Draft202012Validator(TOOL_MAP[name]["inputSchema"]).iter_errors(args))
    if errors:
        return {"ok": False, "code": "INVALID_ARGUMENTS", "error": errors[0].message}
    if name == "swap_cart_item":
        return swap_cart_item(user, **args)
    if name == "verify_safety_passport":
        return verify_passport(user, **args)
    if name == "get_safety_passport":
        return get_passport(user, **args)
    if name == "plan_meal":
        return plan_meal(user, **args)
    if name == "search_restaurants":
        return search_restaurants(
            user=user,
            city=args.get("city"),
            cuisine=args.get("cuisine"),
            query=args.get("query"),
            veg_only=bool(args.get("veg_only", False)),
            jain_only=bool(args.get("jain_only", False)),
            max_price=args.get("max_price"),
            min_rating=args.get("min_rating"),
            max_eta_minutes=args.get("max_eta_minutes"),
            min_spice=args.get("min_spice"),
            max_spice=args.get("max_spice"),
            exclude_allergens=args.get("exclude_allergens"),
            only_open=bool(args.get("only_open", False)),
            limit=int(args.get("limit", 12)),
        )
    if name == "get_menu":
        return get_menu(
            user=user,
            restaurant_id=str(args.get("restaurant_id", "")),
            safe_only=bool(args.get("safe_only", False)),
            max_price=args.get("max_price"),
            min_spice=args.get("min_spice"),
            max_spice=args.get("max_spice"),
            query=args.get("query"),
        )
    if name == "add_to_cart":
        return add_to_cart(
            user=user,
            dish_id=str(args.get("dish_id", "")),
            quantity=int(args.get("quantity", 1)),
            notes=str(args.get("notes", "")),
            **{k: args[k] for k in (*CONSTRAINT_FIELDS, "expected_empty", "min_spice", "max_spice", "replace_cart_revision") if k in args},
        )
    if name == "view_cart":
        return view_cart(user=user)
    if name == "preview_order":
        return preview_order(user=user, **args)
    if name == "place_order":
        return place_order(
            user=user,
            confirmation_id=str(args.get("confirmation_id", "")),
            confirm_high_value=bool(args.get("confirm_high_value", False)),
        )
    if name == "track_order":
        return track_order(user=user, order_id=str(args.get("order_id", "")))
    if name == "cancel_order":
        return cancel_order(user=user, order_id=str(args.get("order_id", "")), reason=str(args.get("reason", "User requested cancellation")))
    if name == "update_cart_item":
        return update_cart_item(user=user, dish_id=str(args.get("dish_id", "")), quantity=int(args.get("quantity", 0)))
    if name == "clear_cart":
        return clear_cart(user=user)
    raise KeyError(f"Unknown MCP tool: {name}")


def _authenticate_request(request: Request) -> Dict[str, Any]:
    token = extract_bearer_token(request.headers.get("authorization"))
    payload = decode_access_token(token)
    user = get_user_by_id(payload.get("sub", ""))
    if not user:
        from fastapi import HTTPException
        raise HTTPException(status_code=401, detail="User not found for bearer token.")
    return user


def _jsonrpc_error(req_id: Any, code: int, message: str, status_code: int = 200) -> JSONResponse:
    return JSONResponse(
        {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}},
        status_code=status_code,
    )


@mcp_router.post("/mcp")
async def mcp_endpoint(request: Request):
    """Streamable HTTP MCP endpoint supporting JSON-RPC 2.0 and SSE responses."""
    user = _authenticate_request(request)
    # Reject browser-origin requests from arbitrary hosts; non-browser clients omit Origin.
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in {f"{request.url.scheme}://{request.url.netloc}", "http://localhost:6274", "http://127.0.0.1:6274"}:
        return _jsonrpc_error(None, -32600, "Origin not allowed", 403)
    # Stateless transport: authenticated identity is the only scope; no fake session IDs.
    version = request.headers.get("mcp-protocol-version")
    if version and version not in SUPPORTED_VERSIONS:
        return _jsonrpc_error(None, -32600, "Unsupported MCP protocol version", 400)
    accept = request.headers.get("accept", "application/json")

    try:
        body = await request.json()
    except Exception:
        return _jsonrpc_error(None, -32700, "Parse error: invalid JSON", status_code=400)

    # Modern Streamable HTTP does not support batches. Reject rather than allowing
    # multiple placement attempts in one request to satisfy the high-value challenge.
    if isinstance(body, list):
        return _jsonrpc_error(None, -32600, "JSON-RPC batches are not supported; send one message per request.", 400)
    is_batch = False
    messages = [body]
    responses: List[Dict[str, Any]] = []

    for msg in messages:
        if not isinstance(msg, dict):
            responses.append({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}})
            continue

        req_id = msg.get("id")
        method = msg.get("method", "")
        params = msg.get("params") or {}

        if msg.get("jsonrpc") != "2.0" or not isinstance(method, str) or not isinstance(params, dict):
            responses.append({"jsonrpc":"2.0","id":req_id,"error":{"code":-32600,"message":"Invalid JSON-RPC request"}})
            continue
        # Notifications have no id and expect no response body. Never execute id-less mutations.
        if "id" not in msg or method.startswith("notifications/"):
            continue

        if method == "initialize":
            responses.append({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": params.get("protocolVersion") if params.get("protocolVersion") in SUPPORTED_VERSIONS else PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": SERVER_INFO,
                },
            })
        elif method == "ping":
            responses.append({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "tools/list":
            responses.append({"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS}})
        elif method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments", {})
            try:
                result = execute_mcp_tool(user, tool_name, tool_args)
                is_err = bool(result.get("error")) or (
                    result.get("ok") is False
                )
                responses.append({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}],
                        "structuredContent": result,
                        "isError": is_err,
                    },
                })
            except KeyError as exc:
                responses.append({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": str(exc)},
                })
            except Exception as exc:
                responses.append({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"ok": False, "error": "Internal tool error; retry after reviewing cart."})}],
                        "isError": True,
                    },
                })
        else:
            responses.append({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            })

    if not responses:
        return Response(status_code=202)

    payload = responses if is_batch else responses[0]
    if "text/event-stream" in accept and "application/json" not in accept:
        async def sse_gen():
            yield f"event: message\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        return StreamingResponse(
            sse_gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache"},
        )

    return JSONResponse(payload)


@mcp_router.get("/mcp")
async def mcp_get_info(request: Request):
    _authenticate_request(request)
    return Response(status_code=405, headers={"Allow": "POST"})
