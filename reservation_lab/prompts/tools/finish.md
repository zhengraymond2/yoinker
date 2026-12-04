# Tool: finish

End the current episode without sending a customer email. You decide when a no-email finish is useful; application code does not substitute a status response.

## Inputs

Exactly:

- `outcome`: string, one of `waiting_for_user`, `waiting_for_opening`, `waiting_information`, `unavailable`, `incompatible`, `payment_failed`, `failed`, `confirmed`, `outcome_unknown`, `closed_other_offer`, `stopped`.
- `reason`: nonempty string of at most 1000 characters explaining your evidence-based stopping/waiting decision. It is internal recorded reasoning, not customer email copy. General bounded-text validation applies; never include secrets or payment credentials.

Confirmation, uncertainty and another-offer outcomes must be consistent with actual persisted attempts. Never use an outcome to overwrite provider facts. Use `contact_user` if a new customer email is useful and an authorized recipient exists. Both actions are terminal, so choose one rather than proposing another tool after it.

## Outputs

Returns `status: "finished"`, `reason_code: "model_finished"` and your `outcome`. Your reason is saved as the episode's `outcome_reason`; it is not echoed in the tool result. The bound episode identifies the conversation. The episode ends atomically with its tool evidence. No message is queued, sent or implied. The recorded outcome is separate from the watch's provider booking ledger. The call consumes the normal durable budget, including invalid requests.

## Few-shot examples

### Example 1: No new information to send

The existing requested explanation is already queued, and no new customer question arrived.

```json
{"tool":"finish","arguments":{"outcome":"waiting_for_user","reason":"The requested explanation is already queued; another email would duplicate it."}}
```

Wait for a later event without sending another copy.

### Example 2: No authorized recipient

A watch setup event has no selected opening and no usable authorized email address. Missing customer details do not prevent an active watch.

```json
{"tool":"finish","arguments":{"outcome":"waiting_for_opening","reason":"The watch is active with no selected opening or authorized email recipient; defer customer-detail checks until an opening is detected."}}
```

Do not invent an address or claim a reminder was sent.

### Example 3: Preserve an uncertain attempt

An uncertain attempt is recorded and an explanatory notice is already sent; an operator resumes without new evidence.

```json
{"tool":"finish","arguments":{"outcome":"outcome_unknown","reason":"The existing submission remains uncertain and its explanation is already sent; no new submission or email is justified."}}
```

The absence of another email is not proof of failure or provider reconciliation.
