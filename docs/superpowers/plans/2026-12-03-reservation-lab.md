# Reservation Lab Implementation Plan

> **For agentic workers:** Use subagent-driven-development and isolated worktrees; each owner tests and commits its implementation. The coordinator integrates branches into main.

**Goal:** A runnable, documented local reservation-agent learning app with durable state and honest evals.

**Architecture:** SQLite JSON record tables plus durable leased jobs and a separate provider ledger. HTTP UI and one worker share application services; only reply events invoke the model.

**Tech Stack:** Python 3.11+ standard library; optional OpenAI Python SDK for real model calls. unittest for software tests.

## Global constraints

- Exactly three agent tools: lookup_availability, contact_user, make_booking.
- Simulated provider and email only; synthetic payment references only.
- Scheduling, persistence, deduplication, authorization and booking constraints live outside the LLM.
- Scripted checks never imply model quality; held-out expectations never enter model context.
- Each subagent receives the original request through inherited context, works in its own Git worktree and commits after its final checks.

## Task 1 — Storage, validation and provider

Owner: foundation. Files: reservation_lab/{__init__,storage,domain,provider}.py; tests/test_foundation.py.

- [x] Write and run failing unittest cases for valid/invalid inputs, deterministic provider outcomes, separate provider state, idempotency, transactional storage and leased-job recovery.
- [x] Implement shared contracts documented below and test with `python -m unittest discover -s tests -v`.
- [x] Commit with a meaningful message; report revision and checks.

## Task 2 — Application, agent and worker

Owner: engine. Files: reservation_lab/{service,agent,worker}.py; tests/test_engine.py.

- [x] Add failing tests for polling, delivery, reply events, duplicate/restart recovery, budget exhaustion and authorization/changed-client guards.
- [x] Implement service/worker and exactly three tool schemas, optional Responses adapter and clearly labelled scripted model.
- [x] Verify tests, compile imports and commit.

## Task 3 — UI, CLI, documentation and evals

Owner: experience. Files: reservation_lab/{web,__main__,evals}.py; eval_cases/; tests/test_experience.py; README.md; pyproject.toml.

- [x] Add failing tests for HTTP/input handling and eval grading/reporting, then implement.
- [x] Document all public operations, detailed input schemas, simulation boundaries, startup and real-provider contract.
- [x] Implement fresh-environment real-model evals with development/held-out split and private expectations, metadata and traces; absent credentials skip honestly.
- [x] Verify offline integration and commit.

## Frozen integration contracts

All data are JSON-compatible dictionaries; IDs are strings; timestamps are UTC float seconds from injectable `clock: Callable[[], float]` (default time.time). Domain validation raises ValueError. No mandatory third-party dependencies.

`Store(path, clock=time.time)` initializes schema. `transaction()` is a context manager yielding a sqlite3.Connection with rows supporting name indexing; uses BEGIN IMMEDIATE and commit/rollback. `get(table,id,conn=None)` -> dict|None; `list(table,conn=None)` -> list[dict]; `put(table,record,conn=None)` upserts record containing id. Tables: watches, offers, clients, conversations, messages, attempts, traces, episodes. Records stored as id TEXT PRIMARY KEY,data TEXT. `enqueue(kind,payload,key,conn=None,delay=0)` -> job id, unique key dedupes. `claim(lease_seconds=60)` -> job dict|None; job has id,kind,payload,state,attempts,lease_until. `finish(job_id,conn=None)` and `retry(job_id,error,delay=1)`; `jobs()` list; `event(kind,payload,key,conn=None)` persists event and enqueues same job atomically; `events()` list. `reset()` clears all application and provider state. Store path available as `.path`, clock as `.clock`. Operations without conn own a transaction.

`validate_watch(data)` -> sanitized dict with location(str1..120),start_date/end_date(ISO dates,end>start),group_size(int1..20),vehicle_type(tent/car/rv),vehicle_length(int0..60),preferences(str<=1000),client(dict). `validate_client(data, partial=False)` -> sanitized dict allowing name,email,phone,group_size,vehicle_type,vehicle_length,payment_reference (synthetic `test_` prefix),arrival_time. No real card fields. `validate_offer(data)` -> dict with location,start_date,end_date,max_group_size,vehicle_types(list),max_vehicle_length,required_fields(list of allowed client keys),scenario,expires_at(float). Scenario enum success,unavailable,incompatible,missing_information,payment_failed,disappears,technical_error,response_lost. Provider may default optional constraints. `clean_text(value, field, maximum)` -> stripped str or ValueError.

`ReservationClient` Protocol: `search(watch:dict)->list[dict]`; `lookup_availability(offer_id:str,client:dict)->dict`; `make_booking(offer_id:str,client:dict,idempotency_key:str)->dict`. `FakeReservationClient(store)` implements it. `expose(data:dict)->dict` creates provider offer with id; `remove(offer_id)` disables; `inventory()->list[dict]`; `bookings()->list[dict]`. lookup returns offer_id,available,compatible,required_fields,missing_fields,reason_code and relevant constraints. booking returns status in confirmed,needs_information,unavailable,payment_failed,failed,outcome_unknown; reason_code; booking_id when known. Separate provider submission ledger keyed by idempotency_key protects repeated submissions. Response-lost records actual provider booking but returns unknown without disclosing confirmation. Clock drives expiry.

`Service(store, provider=None)` methods: `create_watch(data)->dict`; `poll()->int`; `deliver(message_id)->None`; `reply(conversation_id,text,client_updates=None,authorize=False,offer_id=None)->dict`; `snapshot()->dict` with all record-table lists plus jobs/events/inventory/provider_bookings; `resume(conversation_id)->dict` queues recoverable episode; `reset()->None`. Conversations carry id,watch_id,offer_id,client_id,state; messages id,conversation_id,direction,body,status(queued/delivered/received). Polling never calls a model. Offers are provider snapshots. Reply persists client updates before event and explicit authorization scoped to offer/current-client version; LLM may extract changed details via lookup client argument, but cannot invent authorization.

`Agent(store, provider, model, tool_budget=8)`; `run(conversation_id,event_id)->dict`. `ScriptedModel()` chooses deterministic offline calls; `OpenAIModel(model=None)` reads OPENAI_API_KEY and OPENAI_MODEL (default gpt-4.1-mini). Model adapter `respond(context:dict,history:list[dict],tools:list[dict])->dict` returns {'calls':[{'id':str,'name':str,'arguments':dict}], 'text':str, optional usage/config}. Agent traces persist tool name,args,result,episode_id,conversation_id and timing; episodes persist state, model/prompt configuration, timing and usage. Preserve model continuation state across tool turns as needed inside adapter; never leak private eval expectations.

`Worker(service, model=None, tool_budget=8)`; `.tick()->bool` polls once then claims/handles one job; `.run(poll_interval=2)` loop. Job kinds: deliver_message(payload.message_id),agent_episode(payload.conversation_id,event_id). No configured key => model=None and episode waits in explicit model_unconfigured state; scripted mode only when explicitly selected. CLI: `python -m reservation_lab --db lab.sqlite init|web|worker|reset|eval`; worker `--scripted`; eval `--split dev|heldout --output PATH [--scripted]`. Web forms use Service API; no model in HTTP process.
