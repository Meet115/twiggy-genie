# Account UI upgrade

## What changed
- Full-screen branded login with clickable sample prompts (illustrative, not live AI calls).
- Separate sign-in and two-step registration with password reveal, length feedback, food profile, allergen chips, delivery address and default budget.
- Personal account button, sign-out confirmation, signed-out message, real token revocation across REST and MCP; separate sessions remain valid.
- Responsive layout, keyboard form submission, reduced-motion CSS, loading and error states. No new dependencies or external assets.

## Run locally
From the project root, install `requirements.txt` and run `python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --env-file .env` (omit `--env-file .env` if no .env exists). Open http://127.0.0.1:8000. Create an account, test food preferences, then use the account button to sign out. Instant Demo is preserved for judges.

## Tests and limits
`python tests/test_auth_upgrade.py` passed three groups. All 53 existing functional groups and two restart groups also passed; raw HTTP MCP smoke passed. The offline evaluation remains 39/40 with zero observed violations. JavaScript syntax passed `node --check`. The Chromium navigation policy in the review runtime blocked localhost, so visual verification and browser smoke are not claimed. On your own computer run `pip install playwright`, `playwright install chromium`, and `python scripts/auth_browser_smoke.py http://127.0.0.1:8000`. The test is also wired into CI. Keep a persistent database for revocations and user data. Signing out revokes that token for future requests; it does not cancel already submitted orders. No OAuth, OTP or email service was added.
