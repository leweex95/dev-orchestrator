# Roadmap: dev-orchestrator

Generated from structured roadmap state. Edit the source and regenerate this view.

Revision: 0

## Autonomous development orchestration

Coordinate long-running development conversations and independent CI observations.

### D0 — Project foundation

- Acceptance D0-exit: Package, contracts, fakes, CI and documentation are verified.

### D1 — Agent communication

- Acceptance D1-exit: Session recovery, idempotent submission and polling work through the transport.
- [todo] D1-1: Implement the TextGenHub conversational adapter

### D2 — GitHub monitoring

- Acceptance D2-exit: PR head and checks are normalized independently of conversation I/O.
- [todo] D2-1: Implement GitHub observation

### D3 — Orchestration and persistence

- Acceptance D3-exit: Event routing, state revisions and durable storage survive restart.
- [todo] D3-1: Implement the coordination and persistence interfaces

### D4 — Autonomous follow-up policy

- Acceptance D4-exit: Independent observations drive bounded follow-ups and terminal decisions.
- [todo] D4-1: Implement follow-up and termination policy

### D5 — Recovery and reconciliation

- Acceptance D5-exit: Partial writes and restarts recover without duplicate prompt submission.
- [todo] D5-1: Implement recovery and reconciliation

### D6 — Operational hardening

- Acceptance D6-exit: End-to-end tests cover cancellation, retries and observability.
- [todo] D6-1: Add operational controls and end-to-end verification
