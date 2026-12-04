# Reservation Lab design

A local learning application with Python 3.11+, SQLite, one HTTP process and one worker. All reservation inventory, booking and email transport are simulated. A configured OpenAI Responses model chooses among exactly three tools. The separately labelled scripted runner tests software only.

The provider owns its own SQLite tables, separate from application JSON records. The application stores watches, selected offers, clients, conversations, messages, booking attempts, jobs/events and traces. SQLite transactions atomically join application mutations with outgoing work. Leased jobs can replay; durable unique keys and booking-attempt guards protect side effects. Unknown provider results require reconciliation rather than another submission.

The worker polls watches with ordinary Python, creates offer-specific conversations and queues outgoing messages. Delivered inbox messages accept replies. A reply stores structured client edits and explicit offer authorization alongside its text; ambiguous text alone cannot authorize an offer. Every reply creates a durable episode event. Application guards ensure changed details receive fresh validation, ownership and authorization are checked and uncertain/confirmed attempts cannot resubmit. Asking the user ends the episode. A bounded tool budget produces a resumable state.

The UI supports watch creation, inventory simulation, inbox replies, recovery, resets, and inspecting all application/provider state and traces. Input validation rejects invalid dates, sizes, malformed synthetic references, oversized content and unknown fields. HTML escapes untrusted content. The HTTP service binds to loopback.

Software tests use temporary fresh databases and injected clocks. Real-model evals instantiate independent fake environments, keep private grades outside runtime prompts and grade observable behavior with multiple valid sequences. Development and held-out cases are separate. No credentials means skipped model evals, never fabricated quality evidence.
