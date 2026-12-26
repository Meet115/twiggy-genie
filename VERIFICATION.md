# Verification record — Recovery and Deployment Readiness edition (23 December 2026)

## Fresh local run

| Suite | Result | Evidence |
|---|---:|---|
| Original functional / integration | 15/15 | evidence/original-tests.txt |
| Regression | 8/8 | evidence/regression-tests.txt |
| Final adversarial | 8/8 | evidence/final-security-tests.txt |
| Release audit | 6/6 | evidence/release-audit-tests.txt |
| Decision Board and guarded transactions | 9/9 | evidence/decision-board-tests.txt |
| Mocked LLM provider | 2/2 | evidence/llm-mock-tests.txt |
| Process-restart durability | 2/2 | evidence/restart-smoke.txt |
| **Combined test groups** | **50/50** | 46 functional/security + 2 mocked provider + 2 restart groups |
| Real HTTP MCP smoke | PASS | evidence/mcp-http-smoke.txt |
| Inline JavaScript parser | PASS | evidence/js-syntax.txt |
| Real Chromium UI | BLOCKED | evidence/browser-smoke.txt |

The actual local HTTP client verified the handshake, all 14 tool definitions, success output schemas, all eight required tools (search, menu, add, view, preview, place, track, cancel), planner, forged ID, passport and replay rejection on a running Uvicorn server. This is not an official MCP SDK or Inspector result. The 9 new tests exercise read-only objective comparison, user-scoped selection, stale selection rejection, substitute checkout with two yes turns, profile change, restaurant closure, atomic explicit limits, retained inline allergy and revocation of a rejected confirmation. The mocked model tests verify typed read-only tool calls and rejected malicious tool/argument suggestions, not model quality or live provider availability.

## Supplied-intent evaluation

- **39/40 (97.5%) strict**, **0 observed constraint violations**, 2.98 average tool calls, 34.6 ms average case latency, 59.66 ms p95, $0.00 estimated provider cost. Fresh offline deterministic ASGI run; not hosted latency. See evals/results.json and evidence/evals.txt.
- Original intent #5 is impossible exactly as written: no paneer biryani in Pune. The strict evaluator continues to count it as failed and its CI exception is explicitly limited to the dataset-infeasible case. A separate synthetic follow-up selects 10 Paneer Butter Masala (Regular) (₹2,885), shows a fresh preview, rejects first yes as insufficient and places after second yes. See evals/recovery_result.json. The recovery is not included in the 39/40 numerator. The integrated evaluator independently verifies catalogue identity, city, diet, allergens, quantity, total, empty order history before consent, first-yes rejection and persisted order after second yes. **40/40 handled with explicit synthetic recovery** is a separate metric. CI fails if the recovery fails. See the per-case `recovery` record in `evals/results.json`.
- All six bundled files are byte-identical to the original uploaded project ZIP. The official dataset URL could not be independently downloaded due to DNS failure. No catalogue, expected-intent, or original test edits were made. Hashes: evidence/dataset-sha256.txt.

## Blockers and handoff

Official MCP SDK installation was blocked by unavailable package/network access; Inspector/Claude Desktop/Cursor not executed. CI is configured to install SDK and run the client on push; CI has not run here. Docker was not installed locally, so Compose build/healthcheck and browser CI remain unverified; actual HTTP restart persistence passed. Chromium navigation was blocked by administrator policy (net::ERR_BLOCKED_BY_ADMINISTRATOR); browser rendering and voice not verified. Real LLM provider requires a user API key; only the mock path has run. Public repository, HTTPS hosting, persistent hosting storage, actual submission, hidden tests and judges' score remain unverified. This is a simulator, not real delivery/payment. External bearer clients must implement human consent; labels are not kitchen cross-contact assurance. Use one worker and stable secret with persistent DB. Review and disclose AI assistance per rules.

## Reproduce

```bash
python tests/test_all.py
python tests/test_regressions.py
python tests/test_final_security.py
python tests/test_release_audit.py
python tests/test_decision_board.py
python tests/test_llm_explore.py
python evals/run_evals.py --strict
python scripts/restart_smoke.py
# With separate local server running:
python scripts/mcp_smoke.py http://127.0.0.1:8000
# Install official SDK / Playwright separately:
python scripts/mcp_smoke.py http://127.0.0.1:8000 --sdk
python scripts/browser_smoke.py http://127.0.0.1:8000
```
