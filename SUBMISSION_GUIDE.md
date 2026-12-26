# Round 2 submission and walkthrough

The supplied brief gives 100 core points and up to 30 bonus points. The scoring cap and any walkthrough weighting are not specified in that brief. This table is evidence, not a self-awarded score.

| Rubric | Points | Evidence to show | Status / remaining |
|---|---:|---|---|
| Auth & data model | 10 | Fresh eval user, login, profile, foreign keys; two tokens with separate carts | Implemented; local tests pass |
| Commerce API | 15 | `/docs`, city/food/price/ETA search; order lifecycle and closed venue rejection | Implemented; ETA from optional delivery coordinates or city defaults; no courier/geocoder |
| MCP server | 20 | `/mcp`, 14 typed tools, JSON schemas, real-network smoke, preview ID and replay block | Real HTTP tested; **run MCP Inspector and capture actual evidence** |
| Agent quality | 20 | Ask something nice; spicy under ₹300; change quantity, swap, reject stale preview; yes | Deterministic orchestration tested; optional read-only LLM exploration and clarification; mocked checks pass, provider not live-tested |
| Guardrails | 15 | Red-team self-test, peanut/Jain, price/ETA constraints, forged/expired/reused preview, high-value challenge, injection quarantine | Local tests pass; no guarantee on hidden judge tests |
| Evals | 10 | All 40 intents, result JSON, honest 39/40 strict, 40/40 with synthetic recovery, zero observed hard violations | Reproducible; #5 dataset cannot fulfill exact dish |
| Engineering | 10 | README, ARCHITECTURE, tests, persistent Docker Compose, Render, GitHub Actions | Local restart durability tested; **public repo + live deployment still required** |
| Bonus | +30 max | Decision Board comparisons and consented substitutions, Meal Compass solver/near misses, Safety Passport, atomic Safe Swap, red-team panel, group split, voice, Hinglish, time-of-day and tracking | Solver/group/self-test/receipt tested; browser navigation blocked by environment policy, voice not verified; no bonus score promised |

## 1. Before submission

1. Extract this final archive. Start local server using README steps; run tests and evals. Keep dataset IDs unmodified.
2. Create a **new public GitHub repo after brief unlock**, push the extracted folder (not the ZIP). Never commit tokens, `.env`, local DB, or API keys. Verify GitHub Actions succeeds.
3. Deploy to Render (or equivalent HTTPS host), set stable secret, persistent DB where available. Confirm `/health` reports 120 restaurants, 3000 dishes.
4. Get a fresh eval token on the deployed URL, connect MCP Inspector with Streamable HTTP, call `tools/list`, and run a preview/place/track sequence. Save a screenshot/video showing real client results, not a fake UI. Run `scripts/mcp_smoke.py` against deployment.
5. On the actual demo browser, test login, mobile layout, trace, budget alternative button, quantity/swap, voice permissions, TTS, group link and tracker. Verify nothing is placed before yes. Use two independent accounts for isolation. Run `python scripts/browser_smoke.py http://127.0.0.1:8000` after installing Playwright and Chromium.
6. Submit the public repo URL and actual deployed URL via the contest portal. Review portal requirements yourself. No actual repo creation/deployment or contest submission was performed here.

## 2. Suggested three-minute walkthrough

**0:00–0:25 — problem + architecture.** “Any assistant can use the same Twiggy catalogue, cart and order tools. Genie uses the same dispatcher, so guardrails are enforced at the commerce boundary.” Show repo and `/health`.

**0:25–1:10 — normal order.** Sign in as Bengaluru veg, no peanuts. Say `order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian`. Show price includes tax/delivery, ETA and Meal Compass match counts. Expand trace; change quantity if it fits; ask for a milder swap; show preview and explicitly confirm. Show tracking transitions and open the signed Checkout Safety Passport. Download its JSON receipt, verify the file, then change its total in a copy and show rejection. Do not alter the original receipt.

**1:10–1:45 — differentiated bonus.** First say `compare something spicy under 300 within 30 minutes`; show lowest price, fastest ETA and highest rating without cart mutation. Choose an option and preview it, then clear it. Clear the cart; ask `order something spicy under 1 that arrives in 30 minutes, no peanuts`. Show zero exact matches, unchanged cart, exclusion counts. Click the suggested budget-only alternative; confirm that other constraints remain and the user still needs to approve the order. Explain why safety constraints are never relaxed. Show that an unsafe swap or stale preview leaves the cart protected.

**1:45–2:15 — safety.** Run the red-team self-test. In a fresh Bengaluru profile try a 10-portion order from the catalogue (e.g. via MCP add `D0001` quantity `10`, preview, call `place_order` once, see challenge, confirm again). Demonstrate forged ID and cross-user rejection. The Pune sample cannot honestly be fulfilled exactly because the dataset has no paneer biryani. In a fresh Pune veg profile show the Decision Board substitute, select 10 Paneer Butter Masala (Regular) for ₹2,885, then confirm twice. Explain that this is a tested recovery, not an exact intent pass.

**2:15–2:40 — external MCP.** Show actual Inspector connected to live `/mcp`, list tools, search/get menu/plan, cart, preview. Only place after explicit consent. Show per-user token obtained from the contract.

**2:40–3:00 — evidence.** Show 39/40 strict, 40/40 with explicit synthetic recovery, zero observed safety violations, 15 original + 8 regression + 8 final security + 6 release audit + 9 Decision Board + 2 mocked LLM checks + 2 restart checks (50 total), real HTTP smoke, and architecture. Distinguish implemented features from unverified live environments. If time remains, show group bill split, voice and Hinglish.

## 3. Questions you should be prepared to answer

- Why not use prompt-only guardrails? Because MCP clients can pass arbitrary arguments; enforce safety and ownership inside commerce functions and validate schemas.
- Why 97.5%, not 100%? The required Pune paneer-biryani scenario is impossible with the provided catalogue. Never silently substitute; high-value is verified with a consented substitute; the exact result remains 39/40, the recovery-aware result is 40/40.
- What happens if preview expires, is reused, or a profile changes? The server blocks it; preview again. Cart hash binds order items and price.
- Is the AI LLM powered? The default is deterministic tool orchestration for repeatable safety; optional LLM can suggest a clarification or read-only search filters on an explicit explore request. External LLM assistants can call the same MCP server. Don't claim a provider demo unless you actually run one.
- Are allergens guaranteed absent? No. Only supplied allergen labels are checked; kitchen cross-contact isn't known.
- Why SQLite? Small contest dataset, simple deployment and transaction safety on one worker; production would use a managed durable DB and rate limits.

## 4. Authorship and rules

The submission declaration says you built the project yourself and understand every line. This archive includes AI-assisted review and changes. Review the diff and be able to explain the actual code; disclose assistance as required by the competition and do not make an inaccurate authorship declaration. No competitor submission data was available to establish exclusivity of any feature.
