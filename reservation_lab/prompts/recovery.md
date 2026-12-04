# Recovery and existing-attempt stage

Use persisted context after a resume, interrupted episode, uncertain side effect or status question about an existing request. For `trigger: "operator_resume"`, read the event payload’s `previous_state`, `prior_episodes` summaries (safe recorded outcomes/tool results/execution metadata), message delivery statuses and booking attempts before acting. A prior prompt manifest says what was read then; it does not preload those document contents into this episode. Open the relevant stage guidance anew before business actions. Do not assume a resumed budget means a new request is safe or wanted.

Execution stops for an unavailable model, model error, budget exhaustion, deleted watch or superseded event are recorded by application code. There is no customer email manufactured by that stop. When a model is available again, you decide whether a useful explanation, missing-information request, continued validation or no-email finish is appropriate. If the latest email has changed, interpret that current email rather than reviving obsolete instructions.

A submitted attempt interrupted around its response is conservatively uncertain. A known confirmed/submitted/uncertain attempt blocks another local submission, including another offer for the same watch. The exposed tools do not reconcile an uncertain request with an external vendor. State what is known and what remains unknown; do not claim you checked an unexposed system. Profile incompleteness can block future requests but does not erase an existing booking.

If there is no possibly successful attempt and the customer request remains current, open `email` or `reservation` for fresh readiness, client and provider validation. Do not reuse stale lookup/client versions. If a result or response is already recorded, open `outcome` or use the included contact/finish guides to end without repeating effects. Choose your own outcome from evidence; do not interpret an internal execution-error label as proof that a booking failed.

## Few-shot examples

### Example 1: Budget ran out before submission

The episode used its budget validating details, no booking attempt exists, and the current reply still asks to reserve. Open the relevant email/reservation guidance and obtain fresh checks. If the budget or facts do not support completion, ask a useful question or finish with a reason; do not claim a reservation was made.

### Example 2: Provider response was lost

A persisted attempt is uncertain and the customer asks, "Can you try that again?" Explain that a reservation may already exist and another submission could duplicate it, choosing `outcome_unknown`. Do not call `make_booking` to discover what happened.

### Example 3: Confirmation is already known

A confirmed attempt exists, while a previous follow-up episode stopped after a model error and sent no email. Compose a response using the actual confirmed stay and current question. Missing profile fields affect future actions; they do not justify saying that the existing reservation disappeared.
