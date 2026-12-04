# User Profiles Implementation Plan

**Goal:** Move customer details into Google-authenticated profiles and add Apple Pay setup.
**Architecture:** Existing Python server and SQLite; google-auth verifies identity, Stripe SDK handles SetupIntents, hosted Google/Stripe components handle provider UI.
**Tech stack:** Python 3.11+, SQLite, google-auth[requests], Stripe Python SDK, plain JavaScript.

## Constraints

Preserve existing uncommitted Activity changes. Keep reservation payments simulated. Never expose session secrets or Stripe records in service snapshots. No real charge occurs. Preserve local operator routes and loopback binding.

## Tasks

- [x] Add HTTP regression tests for removed fields, profile-sourced watch creation, session cookies, CSRF, account isolation and logout. Run `python3 -m unittest discover -s tests -p test_accounts.py -v` and confirm missing behavior fails.
- [x] Add `accounts.py` for Google verification/import, profile validation and persistent sessions. Add separate account/session/payment tables to Store, excluded from reservation snapshots and reset. Add `payments.py` for Stripe customer/setup creation and verified wallet completion.
- [x] Update `web.py` with sign-in/profile navigation, authenticated profile/watch routes, session CSRF, profile form, Apple Pay panel and static scripts. Preserve Host/Origin validation and extend CSP only for official providers. Add `static/account.js` and `static/payment.js`.
- [x] Update dependencies, `.env.example` and README with Google setup, People API permissions, Stripe test mode, HTTPS/domain prerequisites and explicit simulation boundary.
- [x] Run account/payment tests and full `python3 -m unittest discover -s tests -v`, Python compilation, JS syntax checks and scripted evaluations. Review the final diff for accidental changes or secrets.

Verification: the isolated commit snapshot passes all 187 tests, including committed profile-readiness validation and excluding unrelated pending email-threading edits. Both scripted evaluation sets pass, Python compiles, JavaScript syntax and whitespace checks pass. Browser inspection confirms the simplified watch form and profile navigation/layout. Google consent and Apple Pay wallet authorization need configured provider accounts and an eligible HTTPS browser/device.
