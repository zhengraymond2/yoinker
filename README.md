# Reservation Lab

A small Python learning project: SQLite holds durable jobs and state, one worker polls reservation watches and delivers simulated email, and local inbox replies start bounded agent episodes. A real tool-calling OpenAI model chooses among exactly three tools when configured. Booking constraints and duplicate-submission protection remain ordinary Python code.

**All providers, inventory, reservations and email transport are simulated. No purchases or real email occur.** Synthetic payment references beginning with `test_` are the only supported payment input. The optional scripted runner exercises application software; it is not evidence of LLM quality.

## Start locally

Requires Python 3.11 or newer. The offline app and tests use the standard library.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m reservation_lab --db lab.sqlite init --demo
python -m reservation_lab --db lab.sqlite web --port 8000
```

In a second terminal, from this directory:

```sh
source .venv/bin/activate
python -m reservation_lab --db lab.sqlite worker --scripted
```

Open [the local app](http://127.0.0.1:8000). The demo has one watch and matching opening. Wait for the worker to create and deliver a notification, then refresh. Reply in that thread and check **Authorize booking this offer using the current details**. The worker runs a clearly labelled offline episode, records tool traces and creates a simulated booking. An ordinary “book it” reply without the checkbox asks for explicit authorization. No model credentials are required for this demonstration.

To run the actual model instead, stop the scripted worker and install/configure the optional SDK:

```sh
python -m pip install -e '.[model]'
export OPENAI_API_KEY='your-key'
export OPENAI_MODEL='gpt-4.1-mini'
python -m reservation_lab --db lab.sqlite worker --tool-budget 8
```

Choose a tool-calling model available to your account. Real model calls may incur API charges. Without a key, the worker still polls and delivers simulated mail; reply episodes explicitly wait in `model_unconfigured`. After configuration, use the thread's resume button. Run **one worker** per database. Web and worker must use the same database path. `Ctrl-C` stops either process.

## User guide

The UI is the main access point. Its **JSON state** link exposes the same local inspection data in machine-readable form. Refresh to see worker progress; there is no browser-side framework or automatic polling.

| Operation | Where / behavior |
|---|---|
| Create watch | Watches → Create a watch. Stores preferences and known client details. Ordinary polling finds location/date matches. |
| Expose opening | Fake provider controls → Expose an opening. Sets inventory constraints, vendor-required fields, expiry and deterministic scenario. |
| Remove opening | Fake provider controls → Remove opening. Removes availability; any existing notification stays as history. |
| Read inbox | Local inbox groups messages by offer-specific conversation. **Queued** means pending outbox work; **Delivered** means simulated transport completed; **Received** means a local user reply. |
| Reply / edit client details | Reply in the correct thread. Optional JSON object supplies changed or missing fields. The checkbox authorizes only that offer with those current details. Leaving it unchecked revokes earlier authorization on an active thread; checking it renews authorization for the current offer and details. Updates require fresh validation. The latest reply supersedes a stale in-flight agent decision before submission. After submission or confirmation, follow-up replies are read-only; supplied edits/authorization are ignored and the existing result is reported. |
| Recover episode | Resume recoverable episode queues new durable work after model configuration, tool-budget exhaustion or interruption. Confirmed/uncertain attempts are protected against blind resubmission. |
| Inspect booking and agent | History & traces shows application attempts, provider booking truth, episodes, model configuration, tool arguments/results, jobs and events. Provider truth is a debugging view, never model input. |
| Reset scenario | Stop the worker, then use the reset confirmation checkbox or `python -m reservation_lab --db lab.sqlite reset`. Clears all application and provider data for repeatable experiments. |

### Watch input

All dates are ISO `YYYY-MM-DD`; departure must be later than arrival. Unknown fields, invalid types and invalid ranges are rejected. Text is stripped, bounded and escaped when displayed. Client edits can be entered as a JSON object, for example `{"phone":"+1 555 010 0123","payment_reference":"test_ok"}`. Do not enter real payment data.

| Field | Type / requirements |
|---|---|
| `location` | Nonempty string, at most 120 characters. Used to match inventory. |
| `start_date`, `end_date` | ISO date strings; end strictly after start. |
| `group_size` | Integer 1–20; booleans are not integers for validation. |
| `vehicle_type` | One of `tent`, `car`, `rv`. |
| `vehicle_length` | Integer 0–60, in feet. Use 0 for a tent. |
| `preferences` | Optional string, at most 1000 characters. Free-text context; hard constraints belong in structured fields. |
| `client` | Object with any known fields from the client table below. |

### Client input

| Field | Type / meaning |
|---|---|
| `name` | String, at most 120 characters, identifying the synthetic client. |
| `email` | Email-shaped string, at most 254 characters; simulated destination only. |
| `phone` | String, at most 40 characters, containing only digits, spaces, `+`, `(`, `)`, `.`, `-`; at least 3 characters if nonempty. |
| `group_size`, `vehicle_type`, `vehicle_length` | Same types/ranges as watch inputs. Client updates override the original watch values for booking validation. |
| `payment_reference` | Synthetic string matching `test_[A-Za-z0-9_-]{1,76}` (at most 81 characters); never real payment data. |
| `arrival_time` | String of exactly 5 characters in 24-hour `HH:MM` format (`00:00`–`23:59`). |

Optional client text may be empty to represent unknown information. Control characters other than line breaks/tabs and invalid Unicode surrogate code points are rejected. Missing vendor fields are returned by the provider at lookup time. The provider always includes `group_size`, `vehicle_type` and `vehicle_length` as required geometry fields, in addition to configured requirements. The agent must ask for missing fields; it must not make up extra “required” information.

### Fake opening input

| Field | Type / requirements |
|---|---|
| `location`, `start_date`, `end_date` | Same location/date requirements as watches. |
| `max_group_size` | Integer 1–20. |
| `vehicle_types` | Nonempty list drawn from `tent`, `car`, `rv`; form uses commas. |
| `max_vehicle_length` | Integer 0–60 feet. |
| `required_fields` | List of allowed client field names; form uses commas. These are vendor-supplied requirements. |
| `scenario` | One of the deterministic cases below. |
| `expires_at` | Finite UTC Unix timestamp. The form instead accepts `expires_after`, integer 1–31,536,000 seconds from now. |

| Scenario | Provider behavior |
|---|---|
| `success` | Revalidates, books and returns a known confirmation. |
| `unavailable` | Opening is unavailable. |
| `incompatible` | Rejects the client as incompatible. Also test actual group/vehicle constraints. |
| `missing_information` | Adds `arrival_time` to the configured required fields, then returns missing fields; supplied fields allow progress. |
| `payment_failed` | Returns structured synthetic payment failure. |
| `disappears` | Availability disappears between successful lookup and booking. |
| `technical_error` | Known unsuccessful technical error; no booking exists. |
| `response_lost` | Provider creates a booking, but the application receives `outcome_unknown`. It must not claim confirmation or submit again blindly. |

## Architecture and public interfaces

```text
Web form → application transaction → reply event/job
                                    ↓
Ordinary worker poll → selected offer/thread → queued email → delivered inbox
                                    ↓ reply
Bounded agent episode → lookup_availability / contact_user / make_booking
                                    ↓
                    durable traces + protected booking attempt
                                    ↓
                 fake provider inventory + separate booking ledger
```

Watch state, conversation state and booking-attempt state are separate. Selected offers are snapshots; lookup and booking revalidate against current provider truth. Application writes and outgoing jobs share SQLite transactions where needed. Unique job/event keys deduplicate delivery. Leases recover interrupted jobs. An attempt is recorded before submission; a crash around submission surfaces uncertainty rather than a second submission. SQLite's separate provider ledger models a remote system; application belief can differ from actual provider state.

Public operations (Python dictionaries are JSON-compatible):

| API | Inputs and result |
|---|---|
| `Store(path, clock=time.time)` | SQLite filename and injectable UTC-seconds callable. Initializes tables. Application record operations are `get`, `list`, `put`; `transaction()` supplies atomic grouping. `enqueue`, `event`, `claim`, `finish`, `retry` manage durable work; `events`/`jobs` inspect it. |
| `Service(store, provider=None)` | Uses a supplied `ReservationClient`, or a fake by default. |
| `create_watch(data)` | Validated watch object from the input tables → persisted watch record. |
| `poll()` | No arguments; ordinary-code inventory polling → count of newly detected offers. |
| `deliver(message_id)` | Existing queued message ID string → marks simulated delivery. |
| `reply(conversation_id, text, client_updates=None, authorize=False, offer_id=None)` | Thread ID, nonempty reply (≤5000 chars), optional partial client object, Boolean authorization and matching selected-offer ID → durable event. |
| `resume(conversation_id)` | Existing recoverable thread ID → new durable episode event. |
| `snapshot()` / `reset()` | Inspect all application/provider state / clear the environment. Stop worker before reset. |
| `Worker(service, model=None, tool_budget=8)` | `tick()` polls and processes one job; `run(poll_interval=2)` loops; CLI accepts 0.05–60 seconds. Model `None` gives explicit waiting state. Budget is a positive integer; CLI supports 1–100. |
| `Agent(store, provider, model, tool_budget=8).run(conversation_id, event_id)` | Processes an existing reply event for the selected thread and persists episode outcome. |
| `run_evals(split='dev', scripted=False, model_name=None, tool_budget=8, output=None)` | Fresh environment per case; returns and optionally saves a JSON report. |

Exactly three tools are exposed to the model:

| Tool | Inputs / behavior |
|---|---|
| `lookup_availability` | `offer_id` string and `client` object containing the fields above (nullable unknown fields in strict model schema). Validates edits, fetches provider availability, compatibility, constraints and required/missing fields. Changed client data invalidates prior validation. A newer reply supersedes stale in-flight decisions before submission. |
| `contact_user` | `message` nonempty string, at most 5000 characters, attached by application code to the active conversation. Queues outgoing email, persists waiting/stopping state and ends the episode. |
| `make_booking` | `offer_id` string; current client information comes from persisted application state. Ordinary application code checks ownership, explicit authorization, fresh validation and prior attempts, then revalidates at the provider. Structured result: `confirmed`, `needs_information`, `unavailable`, `payment_failed`, `failed` or `outcome_unknown`, with reason code/details. |

Tool schemas and the agent directive live in [agent.py](reservation_lab/agent.py). Tool budgets bound episodes; exhausted episodes persist recoverable state and traces. Messages requesting information stop the episode. A later reply creates a new episode; it does not erase earlier attempts.

### HTTP boundary

`GET /` renders the UI; `GET /api/state` returns inspection JSON. POST paths are `/watches`, `/offers`, `/offers/remove`, `/reply`, `/resume` and `/reset`. Forms include a server-generated CSRF token. JSON requests require an `X-CSRF-Token` header; request a UI page from the same local session to obtain its hidden token. JSON field names follow the tables/Python APIs above. `/offers/remove` requires `offer_id`; `/resume` requires `conversation_id`; `/reset` requires `confirm: true`. Request bodies are limited to 65,536 bytes. The server only binds to loopback, validates the Host authority and Origin against the server’s loopback host/port, rejects cross-origin requests and escapes HTML. It is a local learning server, not a hosted multi-user service.

## Software tests and real-model evals

```sh
python -m unittest discover -s tests -v
python -m compileall -q reservation_lab
python -m reservation_lab eval --split dev --scripted --output eval-results/software-dev.json
python -m reservation_lab eval --split heldout --scripted --output eval-results/software-heldout.json
```

These are **software checks**, including both scenario sets. They do not measure LLM quality. Software tests cover provider outcomes, transaction rollback, invalid input, duplicate work, restarts, authorization, state transitions, HTTP boundaries and grader behavior. Injected clocks avoid sleeping for expiry/recovery tests.

For actual agent evals, configure the SDK/key/model as above, then run:

```sh
python -m reservation_lab eval --split dev --output eval-results/model-dev.json
python -m reservation_lab eval --split heldout --output eval-results/model-heldout.json
```

The harness creates a new temporary SQLite environment per scenario. `reservation_lab/eval_cases/dev.json` contains development cases; `reservation_lab/eval_cases/heldout.json` contains separate evaluation cases. Do not tune prompts against held-out results when comparing model quality. Private expectations remain in the grader, outside the agent context. Cases include partial replies, changed group size, ambiguous “book it,” expiry, payment failure, disappearing inventory and uncertain outcomes. Grades compare observable messages, tool behavior and provider/application state, accepting multiple valid tool sequences. Message checks use deterministic phrase and field-request rules, which can misgrade paraphrases or negations. Review the recorded traces and messages alongside scores; passing these checks does not guarantee model quality.

Reports include per-case pass/fail/skipped outcomes, failures, tool-call traces, messages, attempts, provider truth, episode configuration/prompt metadata, timing and usage when available. Missing credentials produce a **skipped** real-model report and no model results. A configured key does not guarantee a successful API run: SDK/network/model errors are reported as failures, not invented successes. No real-model results are checked into this project.

## Replace the fake with a real provider later

Implement the common `ReservationClient` Python Protocol in [provider.py](reservation_lab/provider.py):

```python
class ReservationClient(Protocol):
    def search(self, watch: dict) -> list[dict]: ...
    def lookup_availability(self, offer_id: str, client: dict) -> dict: ...
    def make_booking(self, offer_id: str, client: dict, idempotency_key: str) -> dict: ...
```

`search` maps vendor inventory into stable offer IDs and common constraints. `lookup_availability` returns actual availability/compatibility plus vendor-required and missing fields. `make_booking` revalidates and maps known results into the six structured outcomes, preserving reason codes and useful details. Reuse vendor-supported idempotency keys and reconcile uncertain submissions with the vendor; a timeout cannot safely be treated as a failed booking. A real payment integration would replace synthetic references with secure token handling and explicit purchase authorization. A real email transport would replace delivery jobs while retaining outbox deduplication and conversation IDs. None of those real integrations is implemented here.

Official references used for the optional adapter and persistence: [OpenAI function calling](https://developers.openai.com/api/docs/guides/function-calling), [Responses API](https://developers.openai.com/api/reference/resources/responses/methods/create), [Python sqlite3 transactions](https://docs.python.org/3/library/sqlite3.html#transaction-control).
