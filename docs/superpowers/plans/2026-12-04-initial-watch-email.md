# Initial watch email implementation plan

**Goal:** Send an agent-authored setup email for every newly registered watch with an authorized recipient, including complete profiles.

**Architecture:** Reuse the existing `watch_created` episode and durable mail queue. Update model guidance and the explicit offline fixture. Keep application code responsible for delivery and deduplication, and the model responsible for wording and decisions. Preserve the concurrent change that defers profile validation until an opening is detected; setup confirms the watch without requesting profile information.

**Scope:** Registered watches created through the application. Unowned internal simulation fixtures retain their existing setup behavior. No new mail transport, schema, or fallback templates.

- [x] Add regression coverage for complete-profile setup, replay, restart, and continued inventory polling. Run the focused tests and confirm the missing behavior fails.
- [x] Update primary/watch guidance to require an initial watch summary with exact requested dates, group/vehicle details and preferences when provided. Explain future opening notifications without claiming a booking. Replace the silent setup example with a confirmation example and retain duplicate/recipient checks.
- [x] Update `ScriptedModel` to exercise the same setup confirmation in offline plumbing tests without requiring profile readiness.
- [x] Update service/README documentation. Run `.venv/bin/python -m unittest discover -s tests` and inspect `git diff --check` and the final diff. All 228 tests pass. These are offline checks; no customer mail is sent.
