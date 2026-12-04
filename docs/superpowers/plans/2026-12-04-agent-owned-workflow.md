# Agent-owned reservation workflow

> **For agentic workers:** Use subagent-driven development in isolated worktrees; integrate and review in the primary chat.

**Goal:** The real model chooses the workflow stage, opens checked-in guidance, interprets tool results and authors customer emails. Runtime code supplies facts and executes validated actions.

**Architecture:** Each episode starts with `primary.md` and a complete, safe context snapshot. The model calls `open_prompt` to load an allowlisted stage bundle, uses the existing reservation/account tools, and ends explicitly through `contact_user` or `finish`. Booking results return to the model. The runtime never generates customer fallback prose.

**Stack:** Python, SQLite, existing OpenRouter Chat Completions adapter; no additional dependencies.

## Constraints and interfaces

- Preserve durable queues, threading/ownership, input checks, fresh authorization evidence and provider-attempt deduplication. These enforce actions; they do not select wording or workflow stages.
- Keep registered-account validation and per-opening email chains from current main.
- `open_prompt({name})`: `name` is one of `watch`, `email`, `reservation`, `outcome`, `recovery`. `prompting.open_stage(name)` returns `{name, content, sha256, resources}`. Paths are never caller supplied.
- `contact_user({message, outcome})`: model-written nonempty message, at most 5000 characters; queues it and atomically ends with the explicitly chosen outcome.
- `finish({outcome, reason})`: ends without sending email; reason is nonempty bounded text, at most 1000 characters.
- Outcomes: `waiting_for_user`, `waiting_information`, `unavailable`, `incompatible`, `payment_failed`, `failed`, `confirmed`, `outcome_unknown`, `closed_other_offer`, `stopped`. Claims of known booking state must agree with persisted attempts.
- All six exposed calls, including navigation and finish, consume the persisted configured budget. No separate unbounded routing loop.
- Model/transport errors, missing model, exhausted budget, deletion, supersession and interrupted execution persist recoverable mechanical stops with no templated customer email.
- Opening detection and incomplete-profile watch events queue agent work rather than canned email. Polling itself remains ordinary code.
- Context includes source event/type/trigger, relevant event history, watch and selected offer (possibly absent), safe user/profile facts, current client revision, full relevant emails, and known attempts. Never include credentials, session tokens, private scenario controls or grader expectations.
- Fixed messages and scripted routing may exist only in the explicitly offline software driver, never as a real-model fallback.
- Preserve unrelated edits in the main checkout.

## Execution

- [x] Runtime worker: remove automatic result/profile/opening prose and status-driven conversation choices; implement model-selected outcomes, prompt loading and explicit finish. Return booking results to the model. Add meaningful tests for no-model/error/budget silence, result continuation, prompt replay, supersession and booking safety.
- [x] Prompt worker: replace eager prompt composition with primary-only entry and demand-loaded stage bundles; document stage interpretation, every tool's contract, and at least three examples per guide. Test allowlists, packaged resources and request wiring.
- [x] Adapter/eval worker: expose canonical schemas, preserve navigation tool continuations, and report entry/opened-prompt configuration. Bootstrap notifications using the real agent in real evals; retain explicit offline fixtures only in scripted runs. Grade observable state/messages/actions without leaking expectations.
- [x] Primary integration: review all changes, resolve cross-task contracts, run software checks and fresh real-model evaluations with simulated email only. Preserve actual failures in reports.
- [x] Deploy: integrate with current main without overwriting unrelated changes, restart the existing local app/worker with the same database, and verify health and recoverable state.
