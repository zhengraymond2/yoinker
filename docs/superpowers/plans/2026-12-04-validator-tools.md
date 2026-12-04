# Validator Tools Implementation Plan

**Goal:** Add a callable account-completeness validator and automatic watch/reply use.

**Architecture:** A focused validators module reads saved accounts/payments. Service
invokes it during account-owned watch creation; Agent exposes the same helper as
a fourth tool and rechecks it before booking. Checked-in prompts teach invocation
and handling; the existing durable outbox delivers reminders.

**Tech Stack:** Python 3.11+, SQLite, unittest, Markdown prompts.

## Constraints

- Preserve the concurrent profiles implementation and unrelated workspace edits.
- Require name, email and saved payment method; phone/address are provider-specific.
- Never expose real payment identifiers or accept them through model arguments.
- Preserve unowned local fixtures and existing booking/consent protections.
- Commit only the validator changes after verification.

## Tasks

- [x] Add failing validator and integration tests in `tests/test_validators.py`.
  Use real Store account/payment records once the concurrent schema is available.
  Assert complete accounts are valid, missing payment is named, cross-user tool
  calls fail, watch creation queues a reminder and booking cannot bypass checks.
  Run `python3 -m unittest discover -s tests -p test_validators.py -v`.
- [x] Implement `reservation_lab/validators.py` and Service integration. Queue
  reminders through the existing durable delivery path, without inventing a
  reservation opening. Test deletion and missing-recipient behavior.
- [x] Add the `validate_user_details` schema, dispatcher and owner context to
  `agent.py`, plus a current-account guard before booking. Update ScriptedModel
  for account-owned workflows and update OpenRouter's allowed tool set.
- [x] Add a packaged validator tool guide and update shared/email/booking guides,
  prompt composition/version and README tool documentation. Verify actual adapter
  payload includes the tool and system instructions.
- [x] Run the validator tests, full unittest suite, both scripted evaluation
  splits, compilation and `git diff --check`. Review and stage only this feature;
  commit with `feat: add user validation tools and profile readiness checks`.
