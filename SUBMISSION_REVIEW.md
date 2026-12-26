# Submission review — 24 December 2026

This revision preserves the uploaded project structure and all six dataset files. It makes two narrowly scoped fixes instead of rewriting the agent shortly before the deadline.

## Changes

1. `app/agent.py`: repeat-order memory checks all current requested diet/allergen/budget/ETA constraints before adding items; current catalogue prices and ETA are used. The guarded add and preview preserve the constraints. The remembered meal still requires user confirmation. Multi-item repeat is not a single atomic import; concurrent external changes may leave a partial cart but no order is automatically placed.
2. `scripts/mcp_smoke.py`: support the older MCP v1 `headers=` transport and the newer `http_client=` transport. This is a client-script compatibility patch, not a claim of actual SDK interoperability. The installed environment has no MCP SDK.
3. `tests/test_submission_review.py` and CI: five new regression checks for repeat-order constraint handling.
4. `render-persistent.yaml`: optional paid single-worker blueprint with 1 GB attached disk. The original deployment option is unchanged. Review charges before deployment; no hosting has been created.
5. README: demo access, review-specific AI assistance log; complete your actual earlier usage. `SUBMISSION_GUIDE.md`: removed scoring assumptions absent from the supplied brief.

## Measured post-patch results

| Check | Result | Evidence |
|---|---|---|
| Existing functional/security/mocked-provider checks | 48/48 | evidence/submission-review-tests.txt |
| New repeat-order regression checks | 5/5 | evidence/submission-review-tests.txt |
| Restart persistence groups | 2/2 | evidence/submission-review-restart.txt |
| Raw HTTP MCP smoke, all required tools | PASS | evidence/submission-review-http.txt |
| Six bundled dataset checksums | PASS | evidence/submission-review-dataset.txt |
| Exact supplied intents | 39/40 (97.5%) | evidence/submission-review-evals.txt, evals/results.json |
| Observed constraint violations | 0 | same |
| Average tool calls / latency / p95 | 2.98 / 60.43 ms / 96.30 ms | same |
| Estimated provider cost | $0.00 (offline deterministic mode) | same |
| Separate recovery-aware metric | 40/40 with one synthetic substitute scenario | same |

The exact Pune paneer biryani request is infeasible with the supplied catalogue. Do not count the substitute as an exact success. Tests ran against disposable local data and are not judge results. Original evidence files document the earlier revision; this addendum records the latest measured run.

## Before submission

- Review and understand the diff; preserve genuine Git history, never backdate commits. Confirm contest eligibility and AI-use rules with organizers if unclear.
- Run locally and in a browser, set a stable secret, deploy HTTPS with durable storage and a single worker. Ensure the service remains accessible through 31 January 2027.
- Run the official MCP SDK smoke (`pip install 'mcp>=1.9,<2'` then `python scripts/mcp_smoke.py YOUR_URL --sdk`), and connect Inspector/Cursor using a fresh test token. The local raw HTTP test is not an official SDK test.
- Configure and test the optional live LLM if you choose to demo it; actual provider performance is unverified. Normal Genie ordering remains deterministic.
- Test signup, preview, confirmation, cart panel, group links, voice and SSE tracking on the deployed website in a private browser window. Browser rendering, voice, Docker build and hosted deployment were not verified in this review.
- Confirm the source repository is public, no tokens or secrets are in the entire Git history, links work, and the judging contract names are unchanged. Do not submit before checking the locked links.
