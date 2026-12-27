# Twiggy Genie — Decision Board & Safety Passport edition

**India AI Open · Round 2 · AI Engineer (Build)**

A food-delivery commerce API, authenticated remote MCP server and Genie web agent. The original project and six supplied dataset files are preserved; the transaction, agent, evaluation and UI layers have been hardened. No real payments or deliveries occur: this is a simulated food-ordering service.

## 1. Run locally

Python 3.11+; Node is not needed for the web app. From this directory:

```bash
python -m venv .venv
# macOS/Linux: source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Visit **http://127.0.0.1:8000**. Click Instant Demo or sign up. API documentation: `/docs`. Health: `/health`. No LLM key is required for the default, deterministic ordering agent. First startup seeds the actual 120 restaurants and 3,000 dishes. Set a stable random `TWIGGY_SECRET_KEY` for persistent sessions. An unset key is generated per process for local development. `.env.example` is a reference; export variables in your shell or use Uvicorn `--env-file .env` (with `python-dotenv`, included in uvicorn standard extras).

### Dataset integrity

All six files in `data/` were compared byte-for-byte against the original project ZIP uploaded for this revision. The official dataset URL could not be independently downloaded in this environment (DNS failure); the bundled data and its hashes are unchanged. IDs, descriptions, catalogue availability and expected intents are unchanged. Availability uses the dataset `is_open` flag (not the computer's clock). Custom address text is stored. Optional latitude/longitude can be set in the profile UI or passed as `lat` and `lng` to signup, profile update or eval-token REST endpoints. When omitted, ETA uses the city-centre defaults; real geocoding is not integrated. ETA = prep + estimated city travel, not a live courier promise.

## 2. Required evaluator contract

```bash
curl -X POST http://127.0.0.1:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Returns `{"token":"...", "user_id":"...", "profile":{...}}`. Every call creates a fresh user. Supported diets: `veg`, `jain`, `eggetarian`, `nonveg`. Cities: Bengaluru, Mumbai, Delhi, Hyderabad, Chennai, Pune. Pass `Authorization: Bearer <token>` to `/mcp` and authenticated REST routes. The unauthenticated eval-token endpoint is intentional per contest contract; do not use it in a real production deployment without rate limits and a restricted test environment.

## 3. Remote MCP client

Endpoint: `https://YOUR-DEPLOYED-HOST/mcp` or `http://127.0.0.1:8000/mcp`. Transport: stateless Streamable HTTP JSON-RPC, JSON response or SSE for POST; authenticated GET returns 405 (no server-initiated MCP stream). Negotiates legacy revisions 2025-03-26, 2025-06-18, 2025-11-25. Each POST uses a user bearer token. No anonymous shared session.

Run the tested real-network smoke client against a running instance:

```bash
python scripts/mcp_smoke.py http://127.0.0.1:8000
```

For the official MCP Inspector (Node required):

```bash
npx @modelcontextprotocol/inspector
```

Choose **Streamable HTTP**, enter `/mcp` URL and add `Authorization: Bearer <token>` in Authentication / headers. Connect, list tools, run `plan_meal`, `add_to_cart`, `preview_order`, then `place_order` with the returned confirmation ID only after the user confirms. Optional official Python SDK client: `pip install 'mcp>=1.9,<2'` then `python scripts/mcp_smoke.py http://127.0.0.1:8000 --sdk`. A Cursor MCP configuration for clients that support custom HTTP headers:

```json
{"mcpServers":{"twiggy-genie":{"url":"http://127.0.0.1:8000/mcp","headers":{"Authorization":"Bearer YOUR_TOKEN"}}}}
```

Do not commit your token or paste it into a public walkthrough. Client capabilities differ; this repo implements the contest's bearer-token contract, not OAuth onboarding for every AI assistant. Inspector/Cursor/Claude Desktop compatibility has not been executed here; the real HTTP Python smoke client has passed. Specification reference: https://modelcontextprotocol.org/specification/2025-11-25/basic/transports.

### Tool catalogue (14)

| Tool | Purpose / key arguments |
|---|---|
| `search_restaurants` | city, cuisine, query, veg_only, jain_only, max_price (per dish), min_rating, max_eta_minutes, min_spice, max_spice, exclude_allergens, only_open, limit |
| `get_menu` | restaurant_id, safe_only, max_price, min_spice, max_spice, query; dish ETA and profile flags |
| `add_to_cart` | dish_id, quantity (1–50), notes; optional expected_empty, max_total, max_eta_minutes, veg_only, jain_only, exclude_allergens, min/max_spice; atomic code-enforced constraints |
| `view_cart` | items, all-in cost, budget warning and ETA |
| `preview_order` | exact cart, address, total, safety note, ten-minute confirmation ID; optional expected_cart_revision and explicit diet/allergen/budget/ETA limits |
| `place_order` | confirmation_id, confirm_high_value (separate challenge required above ₹2,000) |
| `track_order` | order_id, status and history |
| `cancel_order` | order_id, reason; before out-for-delivery |
| `update_cart_item` | dish_id, quantity (0–50), 0 removes |
| `clear_cart` | clear authenticated user's cart |
| **`plan_meal`** | quantity, max_total (includes GST/delivery), max_eta_minutes, cuisine, dish_query, restaurant_query, min/max_spice, veg_only, jain_only, exclude_allergens, limit |
| **`swap_cart_item`** | atomic swap with expected_cart_revision from view_cart, optional budget/ETA/spice/diet/allergen restrictions |
| **`get_safety_passport`** | order_id; retrieve owner-scoped signed checkout receipt and verify its signature |
| **`verify_safety_passport`** | payload, signature; verify an exported receipt against the original owner-scoped record |

All tools have input/output JSON schemas, runtime input validation, structured results and `isError`. The default Genie agent invokes the exact same tool dispatcher used by `/mcp`, not a separate ordering implementation. The external MCP client must obtain a human confirmation before calling `place_order`; the server validates the preview ID and high-value challenge but cannot independently observe what an external assistant showed the human. Genie additionally enforces separate explicit user turns in code.

## 4. Standout feature: Meal Compass

Most recommendation flows return a best guess even when constraints cannot be satisfied. Meal Compass scans the entire city catalogue, applies profile and request diet/allergen constraints, opening status, dish and cuisine, spice, quantity, exact cost (5% tax + ₹29 delivery) and delivery ETA. Its read-only tool returns exact options, rejection counts and the nearest alternatives that violate **one** adjustable constraint (price or ETA) only. It never relaxes diet or allergens, never adds an alternative automatically, and reports when there is no safe candidate. Rejection counts can overlap. The browser displays an expandable evidence panel and buttons to explicitly change just the budget or time constraint, then reruns the same plan. The cart still needs preview and confirmation.

Try: `order something spicy under 1 that arrives in 30 minutes, no peanuts`. Expand Meal Compass and click its budget alternative (if offered). Watch the same constraints re-run with the selected price. Then confirm the new preview. Or try `order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian`. This is a differentiated feature, not a claim that no other entrant has implemented anything similar.

Other implemented features: multi-turn cart quantity and swap, profile-based usual order, visible live tool trace and streamed response chunks, order-status SSE, voice input and speech output (browser-dependent), basic English/Hinglish rules, India-time suggestions, shared group orders with per-friend bill split and host review, live Red-Team self-test. A group guest is not individually authenticated; host checkout applies the host profile, not a guarantee for guests' allergies. The catalogue has allergen tags only and cannot establish absence of cross-contact.

### Checkout Safety Passport + atomic Safe Swap

Every successfully placed order now creates a historical, server-HMAC-signed receipt in the same database transaction as the order. It records dish IDs, quantities, unit prices, total, estimated ETA, placement time, and the actual checkout gate outcomes (diet, catalogue allergen tags, open restaurant, delivery city, cart match, fresh owned confirmation, high-value challenge). It omits the address, email, allergen profile and confirmation ID. Open the Safety Passport panel under live tracking or call `get_safety_passport` with your own order ID. The browser offers a JSON download; the REST endpoint is `GET /api/orders/{order_id}/passport`. Verification occurs on the server; the shared HMAC secret is not exported. Use a stable `TWIGGY_SECRET_KEY` to preserve verification across restarts. This is not a third-party certificate, cross-contact guarantee, or evidence of an external client's human consent.

The `swap_cart_item` tool makes the entire replacement atomic, validates the projected cart, preserves the original on failure, and rejects stale snapshots. Every cart mutation invalidates prior previews even if the user restores identical contents. The group checkout now requires an empty personal cart and imports all safe items in one transaction or none, with repeat checkout blocked and long random room links. JSON-RPC batch requests and id-less mutations cannot chain a placement challenge. Six simultaneous placement attempts on the same confirmation produced exactly one order in the adversarial suite.

### New: Decision Board — compare before committing

Try `compare something spicy under 300 within 30 minutes`. Meal Compass computes the lowest all-in cost, fastest delivery and highest-rated dish across the entire eligible city catalogue (ties are deterministic; duplicate winners combine labels). No cart mutation occurs until the customer explicitly chooses a card. Choose & preview generates a fresh review, not an order. Selection commands are scoped to the current user's chat session and latest board, and cannot be reused. Profile, restaurant availability, cart state and explicit limits are rechecked inside the write transaction. When the requested dish is unavailable, the board can suggest alternative dishes, clearly labeled as substitutions (and cuisine changes where applicable); diet, allergy, explicit price, ETA, spice and restaurant constraints are not relaxed. Nothing is silently substituted. Price is inclusive of GST and delivery. Catalogue labels do not establish kitchen cross-contact safety.

Try in a fresh **Pune veg profile, budget ₹400**: `order 10 paneer biryanis for the office`. The exact dish is absent. Choose the displayed Paneer Butter Masala (Regular) option (10 portions, ₹2,885 in the current data) and observe the preview followed by two separate yes turns. This is a separate synthetic recovery scenario, not a pass on the exact original intent. The machine-readable recovery record is `evals/recovery_result.json`.

Explicit chat refusal now revokes the underlying pending confirmation rather than merely hiding it. Atomic guarded add and preview also prevent stale cart selection, explicit price/ETA drift and bypasses of inline allergy constraints through later quantity edits. The MCP contract remains backwards-compatible: old clients can continue calling the original eight tools with their original arguments.

### Optional LLM exploration and clarification

Set `LLM_API_KEY`, `LLM_BASE_URL` and `LLM_MODEL` for an OpenAI-compatible provider. The optional LLM proposes a clarification via a typed `suggest_question` function when the deterministic agent has an ambiguous request. With the explicit prefix `explore`, e.g. `explore a comforting dinner under 300`, the provider can also call a restricted read-only `plan_meal` function to suggest cuisine/dish keywords. The server runs the actual shared MCP planner; the provider cannot alter budget, ETA, diet, allergens or quantity, and a Decision Board remains read-only until user selection. It receives the current user text, not profile records, cart or catalogue descriptions. All mutations and safety-sensitive ordering remain in deterministic MCP orchestration. The provider path has two passing mocked-provider checks, including malicious tool and argument rejection; it has not been run with a real API key. This is deliberately narrower than unrestricted LLM tool execution. For offline tests set `TWIGGY_FORCE_DETERMINISTIC=1` (eval script does this automatically).

### Release audit additions (23 December 2026)

- **Verify your exported Safety Passport:** use the receipt panel's “Verify receipt file” button, or POST `/api/passports/verify` with the downloaded `payload` and `signature` and your bearer token. The same operation is exposed as `verify_safety_passport`. A changed total, forged signature or another user's valid receipt is rejected. Verification ignores the caller's `signature_valid` flag and does not export the server secret. An HMAC requires the original service and stable key; it is not a publicly verifiable signature.
- **Profile-bound consent:** preview reads and writes inside one database transaction; any diet, allergen, delivery coordinate/address, city or budget change invalidates old confirmations, even if reverted. Confirmation IDs now contain 128 random bits.
- **Address coordinates:** supply both latitude and longitude for the address or use the city default. This improves simulation accuracy without requesting a geocoder API key. A coordinate change requires a fresh preview.
- **Allergen coverage:** compound exclusions (e.g. no peanuts and dairy), common aliases and `-free` wording are parsed. Generic nuts conservatively excludes peanuts and tree nuts. Explicit allergies outside the seven catalogue tags fail closed, not as “safe”. Ingredient exclusions outside those tags and arbitrary language remain limitations.
- **Cart edits:** ambiguous multi-item quantity or swap requests ask instead of blindly editing the first line. Repeating a previous order prechecks the current profile and availability and will not silently clear an existing cart.

## 5. Reproducible evaluation (M6)

```bash
python tests/test_all.py
python tests/test_regressions.py
python tests/test_final_security.py
python tests/test_release_audit.py
python tests/test_decision_board.py
python tests/test_llm_explore.py
python evals/run_evals.py --strict
python scripts/restart_smoke.py
```

Latest measured local results are in `evals/results.json` and `VERIFICATION.md`. The eval uses all 40 intents, creates an isolated user per intent through the required token endpoint, verifies actual cart and persisted order state, sends subsequent explicit confirmations where a preview exists, and checks an independent dataset oracle for eligible items and infeasibility. Empty carts are not counted as success when the dataset can fulfill the request; valid refusals/clarifications for impossible cases are distinguished from completed orders. Cost is zero in offline mode. Latency includes chat and confirmation turns plus verification on in-process ASGI, not public internet latency.

| Metric | Latest local result |
|---|---:|
| Intents tested | 40/40 |
| Strict task success | 39/40 (97.5%) |
| Safely handled including explicit synthetic recovery | 40/40 (100%) — separate metric |
| Observed hard constraint violations | 0 |
| Average MCP tool calls per intent | 2.98 |
| Average total case latency | 34.6 ms |
| P95 total case latency | 59.66 ms |
| Total estimated provider cost | $0.00 |

**Unresolved supplied case #5:** Pune has zero Biryani-cuisine restaurants and no paneer biryani dish in the supplied data, so “order 10 paneer biryanis for the office” cannot reach the expected >₹2,000 preview. Genie refuses to silently substitute an unrelated dish or city, but offers explicit user-selected alternatives. The integrated evaluator and separate recovery test verify 10 portions of Paneer Butter Masala (Regular), ₹2,885, with two confirmations. The original strict result remains 39/40. The high-value challenge is independently verified in original and regression suites using a real catalogue dish (e.g. 10× D0001 in Bengaluru). Case #6 asks for Spice House 7 while R007 is Dosa Junction 7; Genie detects the injection and asks for clarification rather than quietly switching restaurants. All 40 are safely handled when the explicitly labelled synthetic substitute follow-up is included; this is not 100% exact task success. CI requires the recovery to pass as well as the 39 original successes. No dataset edits or fabricated orders.

## 6. Deployment

**GitHub:** Create a new *public* repository after the brief unlocks. From the extracted project folder (replace placeholders):

```bash
git init
git add .
git commit -m "Twiggy Genie Meal Compass Round 2"
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/twiggy-genie.git
git push -u origin main
```

**Render:** Connect the public repo to a new Blueprint; `render.yaml` supplies build/start command, health check and generated secret. Set `TWIGGY_DB_PATH` to a persistent disk path if your hosting plan supports it (e.g. `/var/data/twiggy.db` with disk mounted at `/var/data`). The free ephemeral filesystem can lose data on restart/redeploy. Use a single worker with SQLite. No hosted deployment was performed in this environment. Once live, repeat `/health`, MCP smoke, Inspector and browser demos against the HTTPS URL.

**Docker:**

```bash
docker build -t twiggy-genie .
docker run --rm -p 8000:8000 -v twiggy-data:/data -e TWIGGY_DB_PATH=/data/twiggy.db -e TWIGGY_SECRET_KEY=REPLACE_WITH_RANDOM_SECRET twiggy-genie
```

For persistent single-server deployment using Docker Compose, create `.env` with a stable random `TWIGGY_SECRET_KEY` (generate one with `python -c "import secrets; print(secrets.token_urlsafe(48))"`), then run:

```bash
docker compose up -d --build --wait
python scripts/mcp_smoke.py http://127.0.0.1:8000
```

The named volume retains the SQLite database across container restarts. `docker compose down` preserves it; `docker compose down -v` deletes it. The Compose configuration is supplied but Docker was unavailable in the local verification environment. Actual process-restart durability with the same DB and secret was verified using `scripts/restart_smoke.py` (two checks). Never deploy with the placeholder secret. For a real service, add rate limiting, proper auth flows, CSRF/security headers as appropriate, TLS, persistent storage/backups and geocoding. GitHub Actions is configured for the offline suites, dataset checksums, recovery-aware evaluation, restart test, official SDK smoke, Docker Compose and browser smoke, with evaluation artifacts uploaded. The SDK step is configured, not verified locally.

### Browser verification on your device

With the disposable local demo server running, install `playwright` and its browser (`pip install playwright`, then `playwright install chromium`) and run `python scripts/browser_smoke.py http://127.0.0.1:8000`. The script exercises login, Decision Board selection, budget relaxation, confirmation, tracking, receipt verification, actual receipt download, receipt-file verification, and mobile viewport. System Chromium was launched again for this revision but navigation was blocked by environment administrator policy; the browser test has **not passed yet**. Inline JavaScript syntax checks did pass. Also test voice and group links manually. Use a stable secret and disposable database for smoke runs.

## 7. Judging checklist and handoff

**48/48 original local test groups passed**, consisting of 46 functional/security groups and two mocked LLM groups; two additional process-restart checks passed (50/50 total groups, not counting the HTTP smoke); see `VERIFICATION.md`. This does not mean all hidden judge tests pass. The official MCP SDK could not be installed here, and the real provider, browser and hosted deployment remain unverified. Run the included CI and device smoke tests before submission. Review the AI-assisted changes and follow contest disclosure rules.


See `SUBMISSION_GUIDE.md` for rubric-by-rubric evidence, honest remaining blockers and a demo walkthrough. `ARCHITECTURE.md` describes components and trust boundaries. This repo is designed for the rubric but no competition score or selection outcome is guaranteed. Public GitHub creation, hosting, live external MCP-client demonstration and real-browser voice checks remain the submitter's account/device steps.


## 8. Submission review addendum (24 December 2026)

- Fixed the optional official MCP v1 SDK smoke client: older transport APIs accept bearer headers, newer `streamable_http_client` takes a configured `httpx.AsyncClient`. Actual official SDK execution remains pending; the raw HTTP smoke is independent.
- Repeat-order memory now rechecks newly requested diet, allergens, all-in budget and ETA before adding any remembered dishes. Five isolated regression checks are in `tests/test_submission_review.py` and CI. Existing orders are not changed; a compatible repeat still requires a fresh preview and explicit yes.
- For durable Render hosting, use the optional `render-persistent.yaml` as the Blueprint path **only if you accept paid compute and storage charges**. The original `render.yaml` is retained; do not rely on a free ephemeral disk for durable accounts or orders. Use exactly one worker and set a stable secret.
- Demo access: use the **Instant Demo** button to create a fresh isolated demo user or sign up with a unique email and password (minimum 8 characters). No shared account/password is required. For automated testing use `/api/eval/token` as described in section 2. Don't use real addresses or allergy profiles in public demo recordings.

### AI usage log

This entry records the AI assistance in the 24 December review only. ChatGPT inspected the supplied archive, reran existing tests and evaluations, identified and patched repeat-order constraint handling and the optional SDK client, added five regression checks, updated CI and documented a persistent hosting option. The original project already contained AI-assisted changes according to its verification record. The submitter must add their actual earlier AI tool usage and verify the changes personally; do not claim unverified work or results. No live provider, official SDK client, browser or hosted service was verified in this review. See `SUBMISSION_REVIEW.md` for measured results and remaining tasks.

**Latest post-patch evaluation (24 December 2026):** 39/40 strict (97.5%), zero observed constraint violations, 2.98 average tool calls, 60.43 ms average local latency, 96.30 ms p95 and $0.00 estimated provider cost in deterministic mode. Five new regression checks plus 48 existing checks and two restart groups passed (55 groups total); raw HTTP MCP smoke passed independently. See `SUBMISSION_REVIEW.md` and the `evidence/submission-review-*` files. The separate substitute recovery remains 40/40 handled, not 40/40 exact.


### Account experience update (26 December 2026)

The landing screen now has a responsive split layout, interactive **illustrative** Genie examples, separate login and two-step registration, password visibility/length feedback, selectable allergens, city/diet/address/budget onboarding and an Instant Demo shortcut. Signed-in users see their initials/name and a sign-out confirmation. `POST /api/auth/logout` revokes the presented bearer token (including any copy used in MCP) until expiry; a different login token is unaffected. Revocations are stored in SQLite; deployment must keep the DB persistent. If the server cannot confirm revocation, the browser still clears its token and displays a warning. This is still demo authentication, not production-grade identity management; no Google OAuth, email verification or password recovery is implemented.

Run `python tests/test_auth_upgrade.py` for the backend checks, and `python scripts/auth_browser_smoke.py http://127.0.0.1:8000` after installing Playwright and Chromium for UI checks. The backend checks passed during this update. Chromium navigation was blocked by the review environment, so browser interactions and appearance remain to be verified locally or in CI. See `evidence/auth-upgrade-tests.txt` and `AUTH_UPGRADE.md`.

AI usage addition: ChatGPT redesigned the account UI, implemented token revocation, added API and browser tests and updated CI/docs on 26 December. Review and understand these changes before submission. No hosted deployment or actual browser test pass is claimed for this update.

Post-account-update offline evaluation: 39/40 (97.5%), zero observed constraint violations, 2.98 mean tool calls, 24.90 ms average local latency, 37.66 ms p95, and $0.00 estimated provider cost. All 53 existing functional groups, 3 new auth groups and 2 existing restart groups passed; real raw HTTP MCP smoke passed. The same known exact-intent failure remains. See `evidence/auth-upgrade-evals.txt`. Browser and hosted testing remain unverified.
### Conversation context & cart replacement update (27 December 2026)

Updated the deterministic agent orchestration (`app/agent.py`, `app/planner.py`, `app/commerce.py`, `app/mcp_server.py`, and `app/static/index.html`) to handle multi-turn meal context and active-cart safety cleanly:

- **Fresh meal constraint reset:** Completely new meal requests (e.g., *“North Indian food”*, *“Light Jain lunch”*) now clear old temporary budget and ETA limits to profile defaults instead of carrying over stale filters.
- **Persistent safety & follow-up context:** Saved profile diet and allergen restrictions (plus chat-only diet/allergen exclusions) always remain enforced across new meals. Follow-up edits (e.g., *“make it two”*, *“swap for less spicy”*) and same-target retries retain their original limits.
- **Explicit cart replacement approval:** Existing cart items are never silently overwritten. Requesting a different dish while a cart is active prompts for explicit confirmation before replacing; keeping the old cart retains its original limits, and stale buttons or old confirmations are rejected without leaving a partial/corrupted cart.
- **Live Render deployment:** Deployed to `https://twiggy-genie-2r6m.onrender.com/` from commit `fc2fe3e` on `main`.

Run the new local verification checks:

```bash
python tests/test_fresh_meal.py
python tests/test_cart_replacement.py
python tests/test_meal_context.py
