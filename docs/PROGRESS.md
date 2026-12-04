# Implementation progress

The original request is the acceptance specification. The design and frozen interfaces are in `superpowers/specs/` and `superpowers/plans/`.

| Task | Branch | Status | Verification |
| --- | --- | --- | --- |
| Storage, validation, fake provider | feat/foundation | In progress | Pending |
| Application, three-tool agent, worker | feat/engine | In progress | Pending |
| UI, CLI, evals and user documentation | feat/experience | In progress | Pending |
| Integration and independent review | main | Pending | Pending |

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
