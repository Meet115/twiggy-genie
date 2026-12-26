# Twiggy Genie architecture

## Component boundaries

```mermaid
flowchart LR
    Web[Genie browser] -->|Bearer REST + SSE| API[FastAPI]
    External[External MCP assistant] -->|Bearer Streamable HTTP /mcp| MCP[MCP router]
    API --> Agent[Deterministic agent + optional read-only LLM exploration]
    Agent --> Tools[Shared typed MCP dispatcher]
    MCP --> Tools
    API --> Commerce[Commerce functions]
    Tools --> Compass[Meal Compass solver]
    Tools --> Commerce
    Compass --> DB[(SQLite WAL)]
    Commerce --> DB
    Commerce --> Rules[Guardrails]
    Commerce --> Passport[HMAC Safety Passport]
    Passport --> DB
    DB --> Simulator[Time-derived lifecycle]
```

- `app/main.py`: REST routes, signup/login, profile, eval token, chat SSE, tracking SSE, group orders and self-test.
- `app/auth.py`: salted PBKDF2 password hashing, signed HS256 expiring JWTs; all protected resources scoped to authenticated user ID.
- `app/db.py`: users, restaurants, dishes, cart_items, order_confirmations, orders, chat_sessions, group_orders, guardrail_events, checkout_passports. SQLite WAL, foreign keys and process lock. Original JSON/CSV data untouched.
- `app/commerce.py`: search and per-dish ETA, cart CRUD, totals, preview, transactionally consumed confirmations and order lifecycle. The single-restaurant cart rejects cross-city items and closed venues; no auto-switching.
- `app/mcp_server.py`: stateless remote JSON-RPC transport, supported version negotiation, input JSON schema validation, typed outputs, shared dispatch and user bearer validation.
- `app/planner.py`: read-only exhaustive solver, one-constraint near misses, exact objective-based Decision Board, consented substitute choices and explainability. Diet/allergen exclusions and city/open flags are non-negotiable. Price includes quantity, 5% GST and ₹29 delivery. Ranking prefers higher ratings within default budget for single-portion requests. Explicit total caps are hard.
- `app/agent.py`: deterministic language parsing, MCP tools, stateful quantities/swaps, strict explicit yes turns, plan constraint retention, optional LLM clarification and restricted read-only search proposal. `app/gate.py`: standalone confirmation gate helper and regression test. Chat turns serialized per user in a single process.
- `app/static/index.html`: mobile-responsive browser UI, live cart, Meal Compass evidence, Decision Board selection, MCP trace, speech, order tracker, group order and red-team panel.

## Confirmation and safety flow

```mermaid
sequenceDiagram
    participant U as User
    participant G as Genie
    participant C as Commerce
    participant D as SQLite
    U->>G: Order spicy veg under 300
    G->>C: plan_meal (read-only)
    C-->>G: Exact options / safe near misses
    G->>C: add_to_cart
    C->>D: Verify profile, restaurant and dish
    G->>C: preview_order
    C->>D: Store user + cart hash + price + address + expiry
    C-->>G: Preview and confirmation ID
    G-->>U: Show total and ask yes
    U->>G: yes
    G->>C: place_order with ID
    C->>D: BEGIN IMMEDIATE; check user, expiry, current profile, restaurant, cart; consume ID
    C-->>G: Placed / high-value challenge / rejection
```

For >₹2,000 the first explicit yes triggers a server-observed challenge; the second yes retries with the typed Boolean confirmation. Backend refuses a first `true` without a prior challenge. External MCP cannot independently prove a human saw the preview, so the caller must implement human consent. Current profile, address, diet, allergens and restaurant are checked at checkout. The hash binds dish IDs, quantities, prices and notes. Expired, reused, forged, cross-user and changed-cart confirmations fail. Database triggers invalidate previous previews even when an edited cart or relevant profile is restored. Preview uses a single write transaction with fresh profile and cart snapshot; address coordinates are supported as an optional pair. Unknown allergen coverage fails closed. Atomic Safe Swap validates a projected cart before changing any item. Placement writes the receipt and consumes the confirmation in the same transaction. The HMAC receipt is historical, owner-scoped, and verified by the server. An exported receipt can be resubmitted via REST or MCP and must match the original signed record; it does not assert human consent or absence of cross-contact. Group import is all-or-nothing and cannot overwrite a personal cart. No real money is collected.

## Security and simulation limits

Dataset restaurant descriptions are never trusted as instructions: known injected descriptions are replaced, and other descriptions are replaced with a derived cuisine/city string. Raw text remains only in the seeded database and escaped audit display. Profile diet/allergen guardrails operate independently of model prompts. User-inline constraints are held by Genie's chat orchestration and passed into guarded add and preview transactions. External MCP assistants can use the same optional typed constraints on `add_to_cart` and `preview_order`, alongside `plan_meal`. An explicitly rejected chat preview is revoked in the database. Profile budget is a default preference, not a universal transaction ceiling (the supplied high-value scenario intentionally exceeds default budget). Data tags cannot verify kitchen cross-contact. A failed model request cannot replay a transaction because the optional model can only clarify or suggest read-only search keywords; no model mutation tools are exposed. The simulator derives status from elapsed time on track/list/SSE reads, not actual delivery events. SQLite deployment is single-process; a real service should use a durable database, hardened auth/rate limits, geocoding, restaurant availability, payment controls and professional security review.

## Verification

Original unit/integration suite, new security/solver regressions, full-intent eval and a separate network MCP smoke client cover both state transitions and transport. Official SDK/Inspector verification is included as a repeatable command, not claimed as performed. See `VERIFICATION.md` and `evals/results.json`.

## Decision Board trust boundary

1. `plan_meal` computes exact objective winners and, when no exact/budget-or-ETA near miss is available, safe substitute suggestions. A substitute changes only dish/cuisine; no automatic cart write.
2. Genie stores a random board nonce and candidate IDs in the authenticated chat session. `choose <dish_id> <nonce>` is valid only against the active board.
3. Guarded `add_to_cart` starts a write transaction, rereads current profile and availability, requires an empty cart, and checks optional price/ETA/spice/diet/allergen constraints. It returns the resulting cart snapshot.
4. Guarded `preview_order` binds that snapshot and limits. A separate human yes is still needed; high-value requires a second yes.
5. Optional LLM tool calling on `explore` accepts only cuisine and dish keywords via a validated read-only schema; all data and transactional decisions remain server-side. Mock provider tests are not a live provider benchmark.

## Deployment durability and recovery evaluation

The optional `compose.yaml` keeps SQLite in a named volume and requires a stable secret. One worker is supported; persistent HTTP process-restart tests verify auth, cart, order, high-value challenge and signed passport. Container and external browser/client deployment still require live verification. Substitute comparison prefers shared meaningful name tokens and clearly flags default-budget overruns; it never silently adds a replacement. The evaluator records 39 strict successes separately from the 40 safely handled scenarios including a synthetic, explicitly consented follow-up.


### Account UI and sign-out (26 December update)

The single-page frontend presents a responsive account screen before the ordering workspace. Registration saves diet, city, allergens, address and budget via the existing signup endpoint. The logout endpoint validates the presented signed JWT and stores its `jti` with expiry in `revoked_tokens`; shared token decoding rejects revoked IDs for both Commerce REST and MCP. Expired records are pruned on logout. Other sessions remain valid. Persistent SQLite is necessary for revocation to survive restarts. Already-authorized in-flight requests are not retroactively cancelled; closing the browser session does not cancel submitted orders.
