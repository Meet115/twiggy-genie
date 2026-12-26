# Recovery and deployment-readiness update

- Substitute recommendations prioritize meaningful requested-name overlap (e.g. paneer) and flag above-default-budget choices before selection.
- Original exact-intent evaluation remains unchanged; a new integrated synthetic follow-up validates explicit substitute selection, preview, two separate confirmations and persisted order independently. CI now requires recovery as well as the original strict successes.
- Added durable Docker Compose volume, healthcheck, environment configuration, `.dockerignore` and real HTTP process-restart smoke (two passing groups).
- Real HTTP smoke now verifies every required MCP tool, including search, menu, view cart and cancel; CI also checks dataset hashes and is configured for official SDK, container and browser tests.
- Updated actual measurements and remaining blockers in README, verification and submission guide. No dataset changes. No public deployment or hidden-test guarantee.

# Changes from the uploaded audited release

- `app/planner.py`: exhaustive cheapest, fastest and highest-rated objective winners; read-only safe substitute suggestions for unavailable requested dishes.
- `app/agent.py`: session-scoped decision selection, exact catalogue-name matching, retained user constraints, guarded add/preview, cancellation revocation, restricted read-only LLM exploration; normal deterministic ordering remains the default.
- `app/commerce.py`, `app/guardrails.py`: atomic projected cart checks, current profile revalidation, guardrail logging in the same transaction, constrained preview, stable cart snapshot.
- `app/mcp_server.py`: backward-compatible optional constraints and typed decision-board outputs.
- `app/static/index.html`: decision comparison cards and explicit choose-and-preview controls.
- `tests/test_decision_board.py`, `tests/test_llm_explore.py`: 11 added test groups; existing tests and dataset preserved.
- `evals/recovery_result.json`: separate impossible-intent recovery evidence; original strict evaluation not redefined.
- README, architecture, walkthrough, verification, CI and browser script updated.

Review changes before signing any contest authorship declaration. This revision was AI-assisted.
