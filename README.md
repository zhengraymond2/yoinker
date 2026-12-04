# Reservation Lab

A small Python learning project with profile-based Google sign-in: `/home` registers reservation watches, `/log` shows daemon activity, and `/admin/watches` manages watches and fake openings. One worker polls simulated reservation inventory, sends real email through SMTP, and reads threaded replies through IMAP. Watch setup, opening detections, replies and operator resumes start bounded agent episodes. The agent chooses its stage guidance and actions through four reservation tools plus read-only prompt navigation and an explicit finish action. SQLite stores state and durable work; booking constraints and duplicate-submission protection remain ordinary Python code.

**Reservation providers, inventory, bookings and payments are simulated. Email is real when configured. No purchases occur.** The fake reservation provider accepts only synthetic `test_` payment references; these are generated internally for profile-based watches. Apple Pay setup uses Stripe to save a real or test payment method without making a charge. Saved payment identifiers never enter simulated reservations or model context. The scripted model and simulated email transport are explicit offline modes, not evidence of LLM quality. Watch notifications go to the signed-in user’s verified Google email, stored in their profile. The application sends and receives through its separate mailbox, `yoinker.reservations@gmail.com`.

## Start locally

Requires Python 3.11 or newer. SMTP/IMAP and SQLite use the standard library. Google identity verification and payment setup use the official Google and Stripe libraries.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
cp .env.example .env
```

Set up the application mailbox once, outside this project:

1. Sign in to `yoinker.reservations@gmail.com`, enable [Google 2-Step Verification](https://support.google.com/accounts/answer/185839), and create a [Gmail App Password](https://support.google.com/accounts/answer/185833).
2. Edit the ignored local `.env` file. Set `MAIL_USER` and `MAIL_FROM` to `yoinker.reservations@gmail.com`, then set `MAIL_PASSWORD` to that mailbox's 16-character app password without grouping spaces. Use an app password, not your normal Google password. Keep it local; do not paste it into chat or commit it.
3. Optionally run `python -m reservation_lab mail-check` to authenticate SMTP/IMAP without sending or reading messages. Start the app and one worker from this project directory, using the same database path:

```sh
python -m reservation_lab --db lab.sqlite init --demo
python -m reservation_lab --db lab.sqlite web --port 8000
```

In a second terminal:

```sh
source .venv/bin/activate
python -m reservation_lab --db lab.sqlite worker
```

The CLI loads `.env`; explicitly exported environment variables take precedence. `init --demo` requires an empty environment; omit it if using an existing database. The database persists watches, messages and attempts across restarts. Schema and internal record formats may change during development; there is no upgrade compatibility layer.

Open [Home](http://127.0.0.1:8000/home) to register a watch, [Activity](http://127.0.0.1:8000/log) to inspect the daemon, and [Admin](http://127.0.0.1:8000/admin/watches) to create/list/remove fake openings or list/delete watches. `/` redirects to `/home`. The home page contains the trip-only watch form and that account’s watch status. Sign in with Google in the top right to create watches; the profile icon and your name open `/profile`. Existing watches without an account owner remain visible in local Admin. Navigation is Home / Activity / Admin, with administration consolidated at `/admin/watches`. Email replies belong in your normal mail client. The daemon log updates in place every second, preserving expanded event and email details. Last updated shows the last successful refresh in your browser’s local timezone, including seconds; a failed refresh retains that timestamp and shows a retry notice. Unread activity has a small yellow dot on its row. Leaving the Activity page, switching tabs, or focusing another window marks the loaded logs read; logs arriving while away remain unread. Read status is saved in this browser. Manual refresh remains available. Removed openings stay visible as gray rows in Admin. Mail status separates the web process's configured transport from the daemon's actual mode, recorded with a durable heartbeat. A fresh heartbeat reports real, simulated or unconfigured daemon transport. An absent heartbeat means the daemon has not been observed; a heartbeat older than 600 seconds is stale and current delivery status is unknown. Configuration alone is not evidence of email delivery, and a worker started with `--simulated-email` is always labelled simulated even when the web process has real credentials.

Missing mail credentials leave notifications **queued**, with a visible unconfigured status. They are not silently simulated or marked sent. `sent` means the configured SMTP server accepted the message; it does not prove inbox delivery. Check spam or mailbox filters if SMTP accepted it but you cannot find it. A timeout after submission can leave delivery **unknown**; the worker will not blindly send it again.

### Google sign-in and profile setup

1. In [Google Cloud’s OAuth setup](https://developers.google.com/identity/gsi/web/guides/get-google-api-clientid), configure your consent screen and create a **Web application** OAuth client. Add `http://localhost:8000` and `http://127.0.0.1:8000` as authorized JavaScript origins (plus your HTTPS origin if used). Set `GOOGLE_CLIENT_ID` in local `.env`, then restart the web server. This uses Google’s hosted button and server-side token verification; no client secret is needed.
2. For **Import phone and address from Google**, enable the [People API](https://developers.google.com/people/api/rest/v1/people/get) in the same project and configure `https://www.googleapis.com/auth/user.phonenumbers.read` and `https://www.googleapis.com/auth/user.addresses.read` permissions. Add allowed test users while the consent screen is in testing. Public use of sensitive scopes can require Google verification. These permissions are requested only when the user clicks import. Google may have no contact data to return; manual entry remains available.
3. Sign in, then open `/profile`. Google supplies name and verified email; name, phone, address, preferences and preferred arrival time are editable. Email remains tied to Google. Import replaces only returned phone/address fields. Profile edits apply to future watches; existing reservation conversations keep their captured facts.

Sessions persist in SQLite as hashes of random tokens. Browser cookies are HttpOnly, SameSite=Lax, last at most seven days, and use Secure when APP_ORIGIN is HTTPS. Login rotates session and CSRF credentials; logout revokes the server session. Google ID/access tokens are never persisted or logged, and no browser localStorage token is used.

### Address autocomplete on `/profile`

Set `GOOGLE_MAPS_API_KEY` in local `.env` and restart the web server to enable Google's current Places Autocomplete dropdown. This browser API key is separate from `GOOGLE_CLIENT_ID`. In the same Google Cloud project, link [billing](https://console.cloud.google.com/billing?authuser=3), enable [Maps JavaScript API](https://console.cloud.google.com/apis/library/maps-backend.googleapis.com?authuser=3) and [Places API (New)](https://console.cloud.google.com/apis/library/places.googleapis.com?authuser=3), and create an API key in [Credentials](https://console.cloud.google.com/apis/credentials?authuser=3). Restrict it to these two APIs and website referrers `http://localhost:8000/*`, `http://127.0.0.1:8000/*` and your deployed origin as applicable. Maps Platform requests use Google's usage-based billing.

The official widget supplies suggestions and keyboard navigation. Selecting a suggestion uses its formatted address; only that field is requested from Place Details. Saved addresses remain populated, including details imported from the Google account. Manual entry remains available if Maps is unconfigured or unavailable. The email field is a selectable, read-only text box with no submitted field name; the backend continues to reject email overrides.

### Apple Pay setup on `/profile`

Set matching `STRIPE_PUBLISHABLE_KEY` and `STRIPE_SECRET_KEY` values in local `.env` (start with Stripe **test mode** keys). Apple Pay uses Stripe’s [Express Checkout Element](https://docs.stripe.com/elements/express-checkout-element/accept-a-payment) and a [SetupIntent](https://docs.stripe.com/api/setup_intents/create), saving a method for future user-present reservations. There is no charge, automatic booking or off-session payment authorization.

Apple Pay needs an eligible browser/device, Apple Wallet and a registered HTTPS domain. Follow Stripe’s [payment-method domain registration](https://docs.stripe.com/payments/payment-methods/pmd-registration) for test and live modes. For this loopback server, use an HTTPS reverse proxy/tunnel, set its exact origin in `APP_ORIGIN`, add the same origin to the Google OAuth client and restart the web server. The proxy should preserve the original Host; do not trust arbitrary forwarded headers. All web operator routes are disabled while APP_ORIGIN is set, including requests using a rewritten localhost Host. Use local CLI operations or unset APP_ORIGIN and restart for local operator access.

On Profile, agree to save the method, select **Set up Apple Pay**, and use Stripe’s Apple Pay button. Unsupported or unconfigured environments show an unavailable message. The backend verifies the pending SetupIntent, Stripe customer, account metadata and Apple Pay wallet before listing a saved method. Only provider IDs and card display metadata are stored in separate tables, excluded from snapshots, model context and logs. Return redirects and interrupted final responses are reconciled on the next Profile visit. Future payment methods can reuse the same payment-method records and setup boundary.

### Model configuration

The default worker uses a real tool-calling model through OpenRouter when configured. Put the token in ignored `.env` locally; do not paste it into chat or commit it:

```dotenv
OPENROUTER_API_KEY=your-local-openrouter-token
OPENROUTER_MODEL=openai/gpt-4.1-mini
```

Change only `OPENROUTER_MODEL` to switch to another tool-calling model available through your OpenRouter account. The OpenRouter adapter uses the standard library, so no extra model dependency is needed. Restart the single worker after changing configuration:

```sh
python -m reservation_lab --db lab.sqlite worker --tool-budget 8
```

Real model calls may incur API charges. Without an OpenRouter token, ordinary polling, email fetching and delivery of already-authored queued messages continue. New agent episodes stop recoverably in `model_unconfigured`: opening notifications, profile requests and outcome emails require a model to compose them. Application code does not invent a fallback customer email. The worker never silently substitutes the scripted model. After configuration, resume a waiting episode from `/log` → **State, tool traces and recovery**.

To exercise the software without a real model, use `worker --scripted`. That changes the **model only**: configured real mail is still real. To explicitly simulate both model and email, use:

```sh
python -m reservation_lab --db lab.sqlite worker --scripted --simulated-email
```

This offline mode has no fake inbox UI and sends no real email. Tests and scripted evals inject simulated transport directly. Run **one worker** per database; `Ctrl-C` stops a process. Stop an existing worker before changing mode or credentials.

### Email configuration inputs

All credentials are local environment variables or values in ignored `.env`. Do not enter them into watch forms. The `.env` parser accepts `NAME=value`, optionally quoted values, blank lines and comment lines; it never executes code or overrides existing environment variables.

| Variable | Type / purpose |
|---|---|
| `MAIL_USER` | App mailbox login. Convenience setting for both SMTP and IMAP; the example uses `yoinker.reservations@gmail.com`. Gmail hosts are selected by default when using this setting. |
| `MAIL_PASSWORD` | App mailbox app password. Convenience setting for both protocols. Required for real delivery unless explicit protocol passwords are supplied. |
| `MAIL_FROM` | Email address used as the application sender/reply mailbox. Use `yoinker.reservations@gmail.com`; unrelated watch recipients remain separate. |
| `SMTP_HOST`, `SMTP_PORT` | SMTP-over-TLS hostname and integer TCP port (default 465). Gmail: `smtp.gmail.com`. |
| `SMTP_USER`, `SMTP_PASSWORD` | SMTP login and secret; explicit values override convenience credentials. |
| `IMAP_HOST`, `IMAP_PORT` | IMAP-over-TLS hostname and integer TCP port (default 993). Gmail: `imap.gmail.com`. |
| `IMAP_USER`, `IMAP_PASSWORD` | IMAP login and secret; explicit values override convenience credentials. |
| `IMAP_MAILBOX` | Folder to read for replies, default `INBOX`. The app does not mark unrelated messages read. |
| `MAIL_POLL_INTERVAL` | Finite interval from 1–3600 seconds between mailbox polls, default 30. |
| `OPENROUTER_API_KEY` | Local OpenRouter API token; missing means model episodes wait. Never committed or logged. |
| `OPENROUTER_MODEL` | Tool-calling model ID; change this single setting to switch models. Default `openai/gpt-4.1-mini`. |

The application uses certificate-verified encrypted SMTP/IMAP connections. Only replies referencing a stored outgoing Message-ID and coming from that watch's email address are eligible. Unrelated messages and outgoing echoes are ignored, not displayed in a fake inbox. Delivery state, inbound deduplication and reply events survive restart; unrelated incoming mailbox content and credentials are not dumped into daemon logs. Sent application emails are intentionally visible in their matching log entries.

## User guide

| Operation | Where / behavior |
|---|---|
| Register a watch | `/home` → **Create a reservation watch**. Sign in first, then supply location, dates, guests and vehicle. Contact details, arrival time and preferences come from `/profile`; notifications use your verified Google email. Each watch snapshots the profile when created, so later profile edits affect new watches. |
| Create or remove an opening | `/admin/watches` → **Create an opening** and **Fake provider openings**. Openings are listed as active or removed; each row has an accessible × removal button. Inventory constraints and scenarios remain simulated. |
| Delete a watch | `/admin/watches` → **Reservation watches** → the row's × button. This stops future polling and queued work using a durable tombstone. Historical messages, logs and booking records remain available; deleting a watch does not cancel an already submitted booking. Deleted watches disappear from Home and Admin. |
| Read notifications / reply | Use your normal email client. Reply directly to the application's message so its threading headers are retained. See the email workflow below. |
| Inspect daemon activity | `/log` lists watch creation, opening creation/detection, queued/sent/received email, booking attempts, confirmed bookings and failures, newest first with UTC event timestamps. Incoming, processing, queued, sent and failed-email entries include sender, recipient, subject, body, direction and the event’s status in **Email contents**. Sent entries use the captured sent payload; missing headers or payloads are not reconstructed as if they were recorded. A queued email is not a sent email. |
| Inspect traces / recover | `/log` → **State, tool traces and recovery** shows attempts, tool arguments/results, jobs and episodes. Recoverable model/budget stops have a resume button; uncertain bookings cannot blindly resubmit. |
| Reset | Stop the worker, then `/admin/watches` → **Reset learning environment**, or `python -m reservation_lab --db lab.sqlite reset`. This clears reservation and fake-provider state; user accounts, sessions and saved payment methods are preserved. |

Email activity has distinct stages:

| Log message | Meaning |
|---|---|
| **Incoming email fetched from mailbox; waiting for agent processing** | The daemon downloaded and saved a reply from the app mailbox. This timestamp is when the app fetched it, not when the mail server first received it. |
| **Started processing incoming email reply** | The daemon began the bounded reservation-agent episode for that specific saved email. Processing includes validation; this alone does not mean a model call or booking succeeded. |
| **Finished processing incoming email reply; …** | Processing reached the recorded outcome, such as waiting for information, confirmed, unavailable, uncertain, or paused after a model error. |
| **Outgoing email queued; waiting to be sent** | An outgoing email is saved in the local SQLite outbox. The daemon has not yet submitted it to the email server. |
| **Outgoing email accepted by mail server; inbox delivery not confirmed** | The server accepted the outgoing email through SMTP. This does not prove that it reached the recipient’s inbox. |

Every stage links to its own stored email, so processing shows the incoming reply and outgoing events show the corresponding response. Queued contents are never labelled sent. The **Email contents** section shows the status at the time of that event, even after a later stage completes. Replayed jobs do not duplicate processing-start/completion records. An older reply superseded by a newer one stops before being interpreted again; it is not silently replaced with the newer email’s contents.

An opening matches a watch when its availability window covers the complete requested stay: `opening.start_date <= watch.start_date` and `watch.end_date <= opening.end_date`. Equal boundaries are allowed; partial overlap is insufficient. For example, a January 1–10 opening matches a January 3–5 watch. Notifications retain the requested January 3–5 stay rather than expanding it to the opening's window. Location, group/vehicle compatibility, active inventory and expiry checks still apply.

### Reply to an email

Reply directly to a notification using your normal email client. The threading headers identify the conversation; the configured LLM interprets your complete decoded email alongside the watch request, selected opening, known customer details and email history. No command syntax or exact confirmation phrase is required. For example, “Please reserve Cedar Cove for June 8–10 for our party of three” can convey permission when those details match the conversation. Questions, refusals, quoted old consent and unresolved conditions do not grant permission. If the intended opening or dates are unclear, the agent asks and waits.

You can supply changed details in ordinary language, such as “There will be four of us instead of three.” The agent passes clearly supplied facts through `lookup_availability`, which persists and revalidates them. Missing information prompts a follow-up; a later reply resumes progress. A reply that clearly authorizes its changed details can proceed after validation. Application code checks that booking evidence references the latest eligible inbound message and the current validated client version; the model is responsible for interpreting consent in context.

New replies supersede stale decisions before submission. Once an attempt is submitted, confirmed or uncertain, follow-ups cannot trigger a second submission. The offline scripted runner executes explicit software-test decisions; it does not establish natural-language understanding or LLM quality.

### Watch input

All dates are ISO `YYYY-MM-DD`; departure must be later than arrival. Unknown fields, invalid types and invalid ranges are rejected. Text is stripped, bounded and escaped when displayed. The watch form and HTTP `/watches` accept only trip fields. Name, email, phone, address, preferences and arrival time come from the signed-in account. The internal Python simulation API still accepts the client object documented below. Do not enter real payment data into reservation clients.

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
| `email` | Email-shaped string, at most 254 characters; receives real notifications when mail is configured. |
| `phone` | String, at most 40 characters, containing only digits, spaces, `+`, `(`, `)`, `.`, `-`; at least 3 characters if nonempty. |
| `address` | Optional mailing/street address, at most 1000 characters. |
| `group_size`, `vehicle_type`, `vehicle_length` | Same types/ranges as watch inputs. Client updates override the original watch values for booking validation. |
| `payment_reference` | Synthetic string matching `test_[A-Za-z0-9_-]{1,76}` (at most 81 characters); never real payment data. |
| `arrival_time` | String of exactly 5 characters in 24-hour `HH:MM` format (`00:00`–`23:59`). |

Optional client text may be empty to represent unknown information. Control characters other than line breaks/tabs and invalid Unicode surrogate code points are rejected. Missing vendor fields are returned by the provider at lookup time. The provider always includes `group_size`, `vehicle_type` and `vehicle_length` as required geometry fields, in addition to configured requirements. The agent must ask for missing fields; it must not make up extra “required” information.

### Fake opening input (`/admin/watches`)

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

Application rules stay at the root of `reservation_lab/`: `service.py` coordinates watches and conversations, `agent.py` executes bounded episodes, `provider.py` simulates reservation inventory, and `accounts.py`, `payments.py`, `domain.py` and `validators.py` handle account and reservation rules.

Infrastructure lives in a few focused folders:

| Folder | Contents |
|---|---|
| `clients/` | OpenRouter model adapter and SMTP/IMAP email transport. |
| `db/` | SQLite records, transactions, durable jobs and events. |
| `runtime/` | Worker loop and local `.env` loading. |
| `web/` | HTTP request/session handling in `server.py`; HTML rendering in `views.py`. |
| `static/` | Browser scripts and stylesheet. |

The CLI commands are unchanged. Python callers import infrastructure directly, for example `from reservation_lab.db.storage import Store` and `from reservation_lab.web.server import make_server`.

```text
Watch form → application transaction → ordinary worker polling
                                    ↓
Selected offer/thread → queued email → SMTP → user mailbox
                                    ↓ IMAP reply/event
Bounded agent episode → validate_user_details → lookup_availability / contact_user / make_booking
                                    ↓
                    durable traces + protected booking attempt
                                    ↓
                 fake provider inventory + separate booking ledger
```

Watch state, conversation state and booking-attempt state are separate. Selected offers are snapshots; lookup and booking revalidate against current provider truth. Application writes and outgoing jobs share SQLite transactions where needed. Unique job/event keys deduplicate local work; stable email Message-IDs and persisted send state protect against blind resends after uncertain SMTP outcomes. Leases recover interrupted jobs. An attempt is recorded before submission; a crash around submission surfaces uncertainty rather than a second submission. SQLite's separate provider ledger models a remote system; application belief can differ from actual provider state.

Public operations (Python dictionaries are JSON-compatible):

| API | Inputs and result |
|---|---|
| `Store(path, clock=time.time)` | SQLite filename and injectable UTC-seconds callable. Initializes tables. Application record operations are `get`, `list`, `put`; `transaction()` supplies atomic grouping. `enqueue`, `event`, `claim`, `finish`, `retry` manage durable work; `events`/`jobs` inspect it. |
| `Service(store, provider=None, mail_transport=None)` | Uses a supplied `ReservationClient`, or a fake by default. A real configured SMTP/IMAP transport sends and receives mail; absent transport keeps delivery queued. |
| `create_watch(data, *, user_id=None)` | Validated watch object → persisted watch. Customer/profile/payment details are optional at creation. Registered-owner setup creates a conversation and durable agent event for an initial watch confirmation. Readiness validation and requests for missing information begin only after an opening is detected; the watch stays active. |
| `validate_user_details(user_id)` | Saved account ID (nonempty single-line string, ≤512 characters) → `valid`, `status`, `reason_code`, `required_fields`, `missing_fields`, `profile_path` and the same `user_id`. Checks name, email and an owned saved payment method without returning payment credentials. |
| `poll()` | No arguments; ordinary-code inventory polling → count of newly detected offers. Each new matching opening creates a conversation and agent event atomically; the agent authors any notification. |
| `deliver(message_id)` | Existing queued message ID string → SMTP submission (or explicitly simulated transport in software tests). State changes only after transport outcome; uncertain submission is not blindly retried. |
| `reply(conversation_id, text, *, sender=None, email_message_id=None, source_id=None, transport="simulated", in_reply_to=None, references=None, subject="", booking_eligible=True, conn=None)` | Existing thread ID (1–128 characters), nonempty decoded email body (≤100000 characters), and optional transport provenance → persisted uninterpreted message and durable event. Quoted history/signatures stay in the body. No caller-supplied consent or client edits. Metadata constraints are below. |
| `receive_emails()` | Poll the configured transport; validate thread/sender and deduplicate before creating a reply event. |
| `resume(conversation_id)` | Existing recoverable thread ID → new durable episode event. |
| `snapshot()` / `reset()` | Inspect all application/provider state / clear the environment. Stop worker before reset. |
| `Worker(service, model=None, tool_budget=8)` | `tick()` polls and processes one job; `run(poll_interval=2)` loops; CLI accepts 0.05–60 seconds. Model `None` gives explicit waiting state. Budget is a positive integer; CLI supports 1–100. |
| `Agent(store, provider, model, tool_budget=8).run(conversation_id, event_id)` | Gathers source-event, watch, offer, client/profile, email and prior-attempt context, then executes the model’s selected prompt/tool actions and persists its outcome. |
| `run_evals(split='dev', scripted=False, model_name=None, tool_budget=8, output=None)` | Fresh environment per case; returns and optionally saves a JSON report. |

`reply` is the ingestion operation used by `receive_emails`; real mailbox ingestion verifies routing before calling it. `sender` is an email string matching the conversation recipient (defaults to that recipient for internal fixtures). `email_message_id` and `source_id` are optional nonempty single-line strings limited to 512 and 200 characters. `in_reply_to` and `references` are optional lists of at most 200 header Message-ID strings, each nonempty, single-line and ≤512 characters. `subject` is decoded subject text, 0–512 characters on one line; invalid types, controls and oversized values are rejected. `transport` is `real` or `simulated` (the latter is the internal software-test default). `booking_eligible` is a Boolean recording trusted thread correlation, not semantic consent. `conn` is an optional existing Store transaction connection for atomic ingestion. Text validation rejects invalid Unicode/control characters; surrounding whitespace is trimmed, while quoted content is retained. Unknown/deleted conversations, mismatched senders and replies before any notification is sent/delivered are rejected.

The model has four reservation tools and two workflow tools:

| Tool | Inputs / behavior |
|---|---|
| `open_prompt` | Exactly `name`: `watch`, `email`, `reservation`, `outcome` or `recovery`. Loads that model-selected checked-in stage and its relevant tool guides; returns `name`, `content`, ordered `resources` and `sha256`. Arbitrary paths, URLs, extensions and unknown/non-string names are rejected. This reads documentation; it neither classifies the event nor performs a reservation action. |
| `validate_user_details` | Exactly `user_id`, copied from runtime context. Read-only check of the persisted owner’s saved name, email and payment-method readiness. Returns requirements and missing fields, not a customer email. |
| `lookup_availability` | `offer_id` string and `client` object containing the fields above (nullable unknown fields in strict model schema). Persists clearly supplied facts and returns provider availability, compatibility, constraints and required/missing fields. Changed facts require fresh validation. |
| `make_booking` | `offer_id` and `authorization`: latest inbound local `message_id`, validated `client_version` integer ≥1, and an exact permission `quote`. Ordinary code validates provenance, current facts and duplicate-submission constraints, then revalidates with the provider. It returns the structured result to the agent; it does not compose a notice or end the business workflow. |
| `contact_user` | Exactly `message` (nonempty email text, ≤5000 characters) and `outcome` (one of the values below). The model supplies both wording and outcome; application code correlates the recipient/thread and atomically queues the email, tool evidence and terminal episode state. No recipient override is accepted. |
| `finish` | Exactly `outcome` and `reason` (nonempty internal explanation, ≤1000 characters). Records the model’s explicit stopping/waiting decision without creating an email. |

The model-selected `outcome` must be one of `waiting_for_user`, `waiting_for_opening`, `waiting_information`, `unavailable`, `incompatible`, `payment_failed`, `failed`, `confirmed`, `outcome_unknown`, `closed_other_offer`, `stopped`. Confirmed, uncertain and other-offer labels must agree with persisted booking facts. An outcome cannot create provider truth or authorize a duplicate. Mechanical execution stops such as `model_error` and `budget_exhausted` are separate from the agent’s business outcome and generate no customer email.

[primary.md](reservation_lab/prompts/primary.md) is the entire initial system prompt. It explains the purpose, context, stage catalog, navigation and execution boundaries. The model infers which stage it needs from the source event, request, actual email history and recorded results; no code selects a prompt based on a reservation status or event type. Each new event episode opens its own relevant guidance before business actions. A new opening with an authorized recipient and no existing notification should be announced even before any customer reply; that reply is needed for consent to book, not for the initial notification. A newly created watch with an authorized recipient gets an initial confirmation summarizing its location, requested dates, group/vehicle details and preferences, then waits for inventory. Profile readiness is checked only after an opening is detected. The setup confirmation does not replace a later opening notification.

| Model-selected stage | Guidance |
| --- | --- |
| [watch](reservation_lab/prompts/watch.md) | New watch setup, current registered readiness and new-opening notification decisions. |
| [email](reservation_lab/prompts/email.md) | Interpret natural language, changed/partial details, consent, quoted history and status questions. |
| [reservation](reservation_lab/prompts/reservation.md) | Current client/provider validation, conditions and authorized submissions. |
| [outcome](reservation_lab/prompts/outcome.md) | Interpret structured results, compose a useful email or explicitly finish without one. |
| [recovery](reservation_lab/prompts/recovery.md) | Resume from persisted history and respect known confirmation, uncertainty and prior effects. |

[The loader](reservation_lab/prompting.py) exposes `open_stage(name)` for the `open_prompt` tool. It only validates a catalog name and reads its packaged document bundle; it does not execute a state machine or preload every stage. The exact opened contents and their hash/resource manifest remain in tool traces and episode history, so restart and eval records show what the model actually read. Every stage and each [tool guide](reservation_lab/prompts/tools/open_prompt.md) has several invented few-shot examples. They are separate from evaluation scenarios and hidden grading expectations.

All customer email bodies are authored through the agent’s `contact_user` action: initial watch confirmations, opening notifications, profile-completion requests, questions and booking-result explanations. A booking result remains structured evidence until the model chooses its next action. Account readiness and provider requirements are distinct; registered users save payment methods in `/profile`, while the fake provider uses synthetic references. Application code still checks actual readiness immediately before a new submission. Offline fixtures with no registered owner expose `user_id: null`; they do not manufacture an account or interpret email with a script.

Prompt navigation, validation, lookup, booking and explicit finishing all consume the configurable durable call budget, including invalid requests. A common registered-user reply can use seven calls: open email guidance, validate readiness, open reservation guidance, look up details, submit, open outcome guidance, then contact the user. Calls depending on a previous result must occur on later model turns. Different valid paths are accepted; the prompts do not require this exact sequence.

If credentials are absent, a model call fails, a budget is exhausted, or execution is interrupted, the application records a recoverable stop and logs it without composing fallback customer text. An `operator_resume` event includes the prior conversation state as `previous_state`, while `prior_episodes` supplies safe prior outcomes, tool results and execution metadata. The model uses these facts to recognize recovery work and opens current guidance; no code routes it to a recovery stage. An operator resume or later reply supplies persisted context to the agent again; a potentially successful submission still cannot be repeated. Deleting a watch and newer-email supersession remain mechanical execution guards. Existing queued/sent messages and provider attempts are never treated as permission to invent another effect.

Model configuration records `entry_prompt_sha256` and the prompt version; opened stage hashes/resources are separately recorded with their actual tool results. Machine-readable schemas remain in [agent.py](reservation_lab/agent.py). Safe source-event/profile/client/message/attempt context is serialized as data, with account credentials, payment identifiers and provider scenario controls excluded. Tests check allowlisted navigation, packaged resources, tool contracts/examples and actual OpenRouter request/history wiring.

### HTTP boundary

`GET /` redirects to `/home`; `/home` renders registration/status and `/log` renders daemon activity and safe diagnostic summaries; `/admin/watches` consolidates watch administration and fake provider controls. `/api/log` returns recent log records and safe transport status; `/api/state` is the explicit raw-state inspection endpoint. The activity page embeds allowlisted diagnostic summaries, omitting unrelated client details, credentials and model history while preserving tool names and outcomes. Matching sent-email entries separately show the recipient, subject and body; this is intentional and limited to application outbound email. POST paths are `/watches`, `/watches/delete`, `/offers`, `/offers/remove`, `/resume` and `/reset`. Successful watch creation redirects to `/home`; opening create/remove, watch deletion and reset redirect to `/admin/watches`; episode resume redirects to `/log`. Forms include a session-bound CSRF token. `/auth/google` verifies Google identity tokens and rotates the cookie; `/auth/logout` invalidates the server session. `/profile` edits account details, `/profile/google` imports permitted contact details, and `/profile/payment/setup` plus `/profile/payment/complete` create and verify account-owned Stripe SetupIntents. HTTP `/watches` requires sign-in and rejects client/profile/owner overrides. Authenticated Home shows only the current account’s watches. Local operator routes still expose global diagnostics when APP_ORIGIN is empty; setting an HTTPS APP_ORIGIN disables all operator routes, including `/api/state`, `/api/log`, `/log`, `/admin/watches`, `/offers`, `/offers/remove`, `/watches/delete`, `/resume` and `/reset`. JSON requests require an `X-CSRF-Token` header; request a UI page from the same local session to obtain its hidden token. JSON field names follow the tables/Python APIs above. `/offers/remove` requires `offer_id`; `/watches/delete` requires the nonempty string `watch_id` for an existing watch (the same ID shown on the admin row); `/resume` requires `conversation_id`; `/reset` requires `confirm: true`. Request bodies are limited to 65,536 bytes. The server only binds to loopback, validates Host and Origin against loopback or an explicitly configured HTTPS APP_ORIGIN, rejects cross-origin requests and escapes HTML. It is a local learning server, not a hosted multi-user service.

## Software tests and real-model evals

```sh
python -m unittest discover -s tests -v
python -m compileall -q reservation_lab
python -m reservation_lab eval --split dev --scripted --output eval-results/software-dev.json
python -m reservation_lab eval --split heldout --scripted --output eval-results/software-heldout.json
```

These are **software checks**, including both scenario sets. They do not measure LLM quality. Software tests cover provider outcomes, transaction rollback, invalid input, duplicate work, restarts, authorization, state transitions, HTTP boundaries and grader behavior. Injected clocks avoid sleeping for expiry/recovery tests.

For actual agent evals, configure the OpenRouter key and model as above, then run:

```sh
python -m reservation_lab eval --split dev --output eval-results/model-dev.json
python -m reservation_lab eval --split heldout --output eval-results/model-heldout.json
```

The harness creates a new temporary SQLite environment per scenario. `reservation_lab/eval_cases/dev.json` contains development cases; `reservation_lab/eval_cases/heldout.json` contains separate evaluation cases. Do not tune prompts against held-out results when comparing model quality. Private expectations remain in the grader, outside the agent context. Cases include partial replies, changed group size, ambiguous “book it,” expiry, payment failure, disappearing inventory and uncertain outcomes. Grades compare observable messages, tool behavior and provider/application state, accepting multiple valid tool sequences. Message checks use deterministic phrase and field-request rules, which can misgrade paraphrases or negations. Review the recorded traces and messages alongside scores; passing these checks does not guarantee model quality.

Reports include per-case pass/fail/skipped outcomes, failures, tool-call traces, messages, attempts, provider truth, episode configuration, entry-prompt hash, actually opened prompt names/hashes/resources, timing and usage when available. The v6 `agent-entry-stage-tools-v6` protocol reports opening-notification and reply phases separately; the actual selected model also authors initial notices, so its scores are not directly comparable with the earlier reply-only protocol. Missing credentials produce a **skipped** real-model report and no model results. A configured key does not guarantee a successful API run: SDK/network/model errors are reported as failures, not invented successes. Raw real-model reports remain local in ignored eval-results/; verification summaries are recorded in docs/PROGRESS.md.

## Replace the fake with a real provider later

Implement the common `ReservationClient` Python Protocol in [provider.py](reservation_lab/provider.py):

```python
class ReservationClient(Protocol):
    def search(self, watch: dict) -> list[dict]: ...
    def lookup_availability(self, offer_id: str, client: dict) -> dict: ...
    def make_booking(self, offer_id: str, client: dict, idempotency_key: str) -> dict: ...
```

`search` maps vendor inventory into stable offer IDs and common constraints. `lookup_availability` returns actual availability/compatibility plus vendor-required and missing fields. `make_booking` revalidates and maps known results into the six structured outcomes, preserving reason codes and useful details. Reuse vendor-supported idempotency keys and reconcile uncertain submissions with the vendor; a timeout cannot safely be treated as a failed booking. A real payment integration would replace synthetic references with secure token handling and explicit purchase authorization. Real SMTP/IMAP email transport is implemented separately in [clients/mail.py](reservation_lab/clients/mail.py); it retains durable outbox work, conversation IDs and inbound deduplication. A future vendor integration would still need authoritative confirmation/reconciliation before clearing an uncertain booking.

Official references used for the adapters and persistence: [OpenRouter tool calling](https://openrouter.ai/docs/guides/features/tool-calling), [OpenRouter GPT-4.1 mini](https://openrouter.ai/openai/gpt-4.1-mini), [Python sqlite3 transactions](https://docs.python.org/3/library/sqlite3.html#transaction-control), [Python smtplib](https://docs.python.org/3/library/smtplib.html), [Python imaplib](https://docs.python.org/3/library/imaplib.html), and [Gmail App Passwords](https://support.google.com/accounts/answer/185833).
