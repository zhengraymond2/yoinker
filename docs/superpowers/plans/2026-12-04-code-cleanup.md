# Code Cleanup Implementation Plan

**Goal:** Simplify infrastructure and remove obsolete compatibility paths without changing reservation behavior.

**Architecture:** Keep application rules at the package root. Group external transports in `clients/`, SQLite in `db/`, worker/configuration in `runtime/`, and HTTP handlers/rendering in `web/`. Update all callers directly, without import shims.

**Tech Stack:** Python 3.11+, stdlib HTTP/SQLite/mail, setuptools, unittest, Node test runner.

## Constraints

- Preserve booking authorization, idempotency, uncertainty recovery, and mail correlation checks.
- Preserve existing shortened log-page copy; restore activity markup accidentally removed by that edit.
- Keep explicit offline fixtures used by demos and evaluations.
- Do not alter the local database, credentials, or running application processes.

## Tasks

- [x] Restore log-page structure; verify the three baseline failures with `python -m unittest discover -s tests -p test_experience.py`.
- [x] Move `openrouter.py` and `mail.py` to `clients/`; move dotenv loading to `runtime/config.py`; move `storage.py` to `db/` and `worker.py` to `runtime/`. Split `web.py` into `web/server.py` and `web/views.py`. Update relative imports, test patches, and setuptools package discovery. Keep static resources at their existing paths.
- [x] Remove the unused `validate_client(partial=...)` argument, obsolete email-subject reconstruction and its upgrade-only tests, alternate worker event-ID shapes, duplicate queue row decoding, unused imports/locals, and legacy terminology. Retain tests of current thread subjects, restart persistence, and queue/event linkage.
- [x] Update README module links and add a short source map.
- [x] Run the full Python suite, Node account UI tests, compile checks, scripted evals for both splits, and an installed-wheel smoke check. Review the diff for unintended behavior changes and obsolete import paths.

## Baseline

`python -m unittest discover -s tests`: 197 tests, two failures and one error, all caused by absent Activity-page markup in the pre-existing `web.py` edit.

## Verification

- Python: 197 tests passed after concurrent profile changes landed.
- Browser account script: 6 tests passed.
- Compilation and whitespace checks passed; no unused application imports or active legacy references found.
- A clean source copy built an isolated wheel. Installation outside the checkout verified the new packages, HTML/CSS/prompt resources, SQLite, HTTP server, worker, and both scripted evaluation splits (6 dev + 5 heldout scenarios). Obsolete module paths are absent from the wheel.
- Read-only code review found no actionable issues.
- Preserved concurrent profile edits, including removal of the arrival-time input, display-only Google email, and Google contact-consent handling. Removed a duplicate status element introduced when those edits overlapped.
