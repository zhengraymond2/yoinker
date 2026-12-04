# Implementation progress

The original request is the acceptance specification. The design and frozen interfaces are in `superpowers/specs/` and `superpowers/plans/`.

| Task | Branch | Status | Verification |
| --- | --- | --- | --- |
| Storage, validation, fake provider | feat/foundation | Integrated | 18 foundation tests; task review approved |
| Application, three-tool agent, worker | feat/engine | Integrated | 30 engine tests; task review approved |
| UI, CLI, evals and user documentation | feat/experience | Integrated | 15 HTTP/eval tests; task review approved |
| Integration and independent review | main | Complete; independently approved | 63 tests, compilation, package and process startup checks pass |

Native worktree creation rejected the newly initialized repository. Each implementer therefore uses the documented Git fallback under ignored `.worktrees/`; no source files are shared between implementers.

## Integration acceptance checks

- Protocol has one fake provider; provider inventory/submissions/bookings are separate from application offers/attempts.
- Exactly three tools exposed; unconfigured model state and explicit scripted mode are visible.
- Queued and delivered mail differ; reply event attaches to correct offer/conversation.
- Changed details require fresh validation; ambiguous text cannot grant authorization.
- Missing data ends an episode; partial later replies preserve earlier known information.
- Failed and unknown outcomes differ; response-loss/replay never blindly submits again.
- Durable jobs, event keys and attempt records survive restart; budgets stop recoverably.
- Invalid user/tool inputs rejected; HTML escaped; SQL parameterized; synthetic payments only.
- Real eval environments are fresh; hidden expectations absent from agent runtime context; dev/heldout split.
- Report tools, messages, state, failures, model/prompt config, timing and available usage.
- No credentials produces a skipped real-model result, never a model-quality claim.
- README startup and end-to-end local workflow are exercised against the integrated app.

## Verification evidence

On the integrated implementation, `python3 -m unittest discover -s tests -v`
passed all 63 software tests. Compilation and `git diff --check` passed.
Scripted development (3) and held-out (5) scenarios passed. These are software
checks, not LLM-quality measurements. Real-model runs for both splits were
skipped because `OPENAI_API_KEY` was absent. Reports are generated locally in
ignored `eval-results/`.

A process-level smoke test initialized a fresh database with the documented
CLI, served the HTTP UI, ran a separate scripted worker, received delivered
email, authorized a simulated booking, restarted the worker and confirmed a
follow-up did not create another submission. Temporary smoke-test processes
were stopped and their databases removed.

The wheel built successfully, installed into an isolated environment and ran
both scripted scenario splits from outside the source checkout. No real model,
email transport, purchase or cloud deployment was used.

The final independent review reproduced and verified the fix for a newer reply
arriving during a booking decision. The transaction now supersedes stale
decisions before an attempt is created. Unchecked normal replies revoke prior
authorization. JSON reset requests require the Boolean value true; invalid
confirmation types preserve existing state. Both findings were independently
retested and approved.

## Routed UI, email and administration revision

Implemented `/home` for watch registration, `/log` for readable daemon activity,
and `/admin/watches` for opening creation/list/removal and watch list/deletion.
The fake inbox has been removed. Watch deletion stops pending work, preserves
booking history and remains effective through model/provider races and restart.

Real SMTP/IMAP transport now uses the dedicated application mailbox, separate
from each watch's user recipient. Test/development recipient defaults to
`rwen6228@gmail.com`; arbitrary watch emails remain supported. Offline transport
requires explicit selection. Mail receipts, UID cursors, one-time migration and
worker heartbeat are durable. Unknown SMTP outcomes do not automatically retry;
matched recipient replies can reconcile them. Credentials stay in ignored local
configuration and are omitted from status, logs and UI diagnostics.

The integrated revision passed all 110 software tests with ResourceWarning
handling enabled, compilation and diff checks, and all eight explicitly
scripted software scenarios. An HTTP smoke test verified watch registration,
opening creation/removal, watch row deletion, redirect targets and daemon log
events in a temporary database with simulated email only. Independent review
reproduced and approved fixes for IMAP response parsing/bounds, malformed-reply
authorization/replay, migration scope, deleted-watch crash recovery and honest
worker transport status.

The running local app retained both existing watches. Live Gmail SMTP and IMAP
authentication succeeded, and Gmail accepted two upgrade notifications through
SMTP. No live recipient reply has been used as verification evidence; inbound
processing was tested with controlled transport boundaries. The local worker
currently uses the explicitly scripted model and real email transport; provider
inventory and bookings remain simulated. Local credential values are not part
of this report or Git history.

## Customer-facing email and standardized OpenRouter prompt

Opening notifications now contain only the location and readable dates. The
technical reply footer, internal offer identifiers and simulation disclaimers
are omitted from customer email. Exact outbound subject/body/client version are
captured before SMTP submission; sent-event views show those contents, with an
explicit legacy label when an older message lacks a send snapshot. Email and
event disclosures remain independently open during one-second refresh. The log
shows its last successful refresh in the browser's local timezone, including
seconds and timezone.

The normal daemon now uses the configured real OpenRouter model, selected by
`OPENROUTER_MODEL`; `OPENROUTER_API_KEY` remains in ignored local configuration.
The adapter uses exactly the three local tools and requires a tool action on
each turn. It preserves continuation/reasoning metadata, usage and configuration,
rejects nonfinite response data before persistence, and never silently substitutes
a scripted runner. Friendly email consent is bound to the direct email parent
and current client version; conditional, quoted, ambiguous and cross-reservation
replies cannot authorize a booking.

The canonical checked-in prompt is
`reservation_lab/prompts/reservation_agent.md`, loaded as `DIRECTIVE` by
`reservation_lab.agent`. Version `reservation-agent-v3-tool-contract` describes
the application purpose, execution boundary, all three tools' input/output
contracts, stopping outcomes, authorization and recovery. The runtime sends this
resource as the system message; episode configuration records its version and
hash. Tests capture the actual adapter request and verify the packaged resource,
tool contracts and metadata. Wheel loading outside the checkout was verified.

All 142 software tests passed with ResourceWarning handling enabled, along with
compilation, JavaScript syntax and diff checks. Real OpenRouter development
scenarios passed 3/3 using `openai/gpt-4.1-mini`; held-out scenarios passed 4/5
automatically. The single held-out flag was the message keyword rubric in
`changed-group-size`: the model explained that the site “can only accommodate
up to 4 people” while the group was eight, stopped as incompatible and made zero
application attempts/provider bookings. Manual inspection found the explanation
valid; the automated failed result remains unchanged. Raw reports are local:
`eval-results/openrouter-v3-dev.json` and `eval-results/openrouter-v3-heldout.json`.
Earlier optional-tool-choice failures and the subsequent required-tool results
are preserved separately. No prompt tuning was performed against held-out
wording. These bounded observations do not establish general model quality.

Browser checks verified dynamic insertion without reloading, preserved expanded
details, fully gray removed-opening rows, rendered email contents, and advancing
local refresh timestamps. Temporary test data was isolated from the live database
and sent no email. The live worker was restarted with the real OpenRouter model;
real email remains configured, while reservation inventory/bookings remain fake.

## Agent interpretation of email replies and modular prompts

Reply bodies are now decoded and persisted intact, including signatures and
quoted history. There is no body command parser, exact confirmation phrase,
legacy command support, recipient migration or HTTP reply endpoint. The real
OpenRouter agent receives the selected opening, original watch request, current
client facts/version, full conversation history, latest email metadata and known
booking attempts. It interprets intent and changed facts, validates facts through
lookup, and supplies current email/version/quote evidence when requesting booking.
Ordinary code enforces routing, sender ownership, freshness, validation, durable
deduplication and submission constraints. Evidence is retained on attempts.

The checked-in v4 system prompt composes `primary.md`, `email.md` and three tool
guides from `reservation_lab/prompts/`. The email workflow has five few-shot
examples; every tool guide has three. Other callers can select only the task and
tool documentation they need. There are exactly three tools. Confirmed/uncertain
follow-up emails also reach the agent; application guards and fallback messages
preserve known outcomes and identify bookings belonging to another selected offer.
Trusted newer emails with invalid content supersede older decisions without
storing invalid body data. No compatibility aliases were added.

All 136 software tests passed with ResourceWarning errors enabled. Compilation,
JavaScript syntax and diff checks passed. A wheel was built and its composed
prompt loaded outside the checkout. Independent review approved the final code.
Scripted checks passed six development and five held-out scenarios; those are
software checks only. Real evals never apply fixture extraction or consent flags.

Real OpenRouter v4 runs used `openai/gpt-4.1-mini`: development passed 6/6
(16 tool calls, 38.75 seconds); held-out passed 4/5 automatically (12 tool calls,
27.62 seconds). The changed-group-size message rubric flagged the explanation
that the site "accommodates up to four guests" and "cannot fit all of you
together" when eight guests were requested. The agent performed a lookup,
persisted `incompatible`, and created zero attempts/provider bookings. The raw
failed grade remains unchanged. Reports with configuration, prompt hash, timing,
usage and traces are in ignored `eval-results/openrouter-v4-dev.json` and
`eval-results/openrouter-v4-heldout.json`. These cases now use raw email input;
the ambiguity case was made explicitly ambiguous, and development cases were
added. V4 scores are therefore not a direct comparison with earlier runs. No
prompt or rubric was tuned against the held-out wording flag. Eval email
transport was simulated throughout, and no test email was sent to Gmail.

## Model-owned workflow and prompt navigation

Production code no longer builds opening notices, profile reminders, booking
status responses or fallback customer emails. `primary.md` is the sole initial
system prompt. The model selects watch/email/reservation/outcome/recovery
guidance through `open_prompt`; that guide's documented tools become available
on the next turn. Opened resource hashes are durable episode evidence. Tool
exposure is frozen per model response, preventing a batched navigation call
from unlocking an unread action in the same response. All actions share the
configured budget.

`make_booking` returns structured facts to the model and continues the episode.
The model writes `contact_user(message, outcome)` or chooses
`finish(outcome, reason)` without email. Both terminal actions commit with their
tool evidence; only the former queues a message. Mechanical stops for missing
models, model failures, exhausted budgets, deletion, supersession or interrupted
execution persist recovery state without inventing an email. Unexpected tool
errors return sanitized structured information to the model. Booking truth,
authorization provenance, ownership and duplicate-submission checks remain
ordinary code. Scripted decisions and fixed software-fixture wording live only
in the explicitly selected `scripted.py` driver.

Context now includes source events, triggers, same-watch event/thread history,
safe profile details, known attempts and prior execution summaries. An operator
resume carries its previous state; the model can infer recovery without Python
choosing its stage. Account setup and opening detection queue agent events
instead of authored email. The concurrent infrastructure reorganization into
`clients/`, `db/`, `runtime/` and `web/` was preserved and merged.

Final verification passed 221 Python software tests with ResourceWarning errors,
six JavaScript checks, syntax/compilation and installed-wheel imports/resources.
Independent review approved the implementation. Scripted development/held-out
checks are software evidence only, not model-quality measurements.

Real OpenRouter development runs exposed initial silent-notification and prompt
discovery failures. Their original reports remain in ignored `eval-results/`.
Development fixes clarified notification duties, exact date/evidence copying,
waiting outcomes and resource-based tool disclosure. Prompts were then frozen.
The mini model's frozen held-out run made an incorrect booking after an ambiguous
reply; that actual failure remains recorded in
`openrouter-v6-frozen-heldout.json`. No parser or canned response was introduced
to conceal it.

Using the same frozen prompts, real `openai/gpt-4.1` runs passed 6/7 development
and 3/5 held-out scenarios automatically. The three remaining automatic flags
were literal-message checks: the model accurately explained a declined payment
method, a site accommodating four rather than eight people, and a lost provider
response whose success could not be determined. Corresponding provider/application
state and messages were manually inspected; the failed automated grades were
kept unchanged. The ambiguous reply correctly produced clarification and zero
booking attempts/provider bookings. Reports preserve tool calls, actual model
turns observing booking results, entry/opened-prompt hashes, timing and usage:
`openrouter-v6-gpt41-dev.json` (64 calls, 83.11 seconds) and
`openrouter-v6-gpt41-heldout.json` (40 calls, 52.49 seconds).

Two additional real GPT-4.1 registered-profile probes passed: missing payment
readiness led to a model-authored profile request and `waiting_information`;
a ready profile finished `waiting_for_opening` without email. Both used three
calls and made no booking attempts. Their report is
`openrouter-v6-gpt41-profile-probes.json`. Earlier mini-profile probe results,
including its literal `/profile` grading flag, remain separate.

Local `OPENROUTER_MODEL` is now `openai/gpt-4.1`; credentials were unchanged and
remain outside Git. Model selection used the observed comparison cases, so these
are bounded regression observations, not a fresh unseen estimate after model
selection. No prompt or grading rule was tuned to the held-out wording flags.
[OpenRouter's model documentation](https://openrouter.ai/openai/gpt-4.1) confirms
the supported tool-calling model. All eval email/provider/payment effects were
simulated; only model requests used the network. The local app and worker were
restarted using the existing database and verified healthy.
