# Roadmap: dev-orchestrator

Generated from structured roadmap state. Edit the source and regenerate this view.

Revision: 0

## Autonomous development orchestration

Coordinate long-running development conversations and independent GitHub verification.

- Constraint: Browser automation remains outside this repository.
- Constraint: D1, D2 and D3 share stable contracts and can proceed independently.

### D0 — Project foundation and shared contracts

- Acceptance D0-exit: Versioned interfaces, offline fakes, schemas and CI are verified.

### D1 — Agent communication, response protocol, prompt generation and strategic prioritization

- Acceptance D1-exit: Correlated responses, prompt generation and priorities are validated through a provider.
- [todo] D1-1: Implement agent communication and strategic prompt services (normal)
  - Rationale: Correlated responses, prompt generation and priorities are validated through a provider.
  - Criteria: D1-exit

### D2 — Deterministic GitHub monitoring and verification

- Acceptance D2-exit: PR, workflow, job and post-merge observations are independently verified.
- [todo] D2-1: Implement GitHub observation and verification (normal)
  - Rationale: PR, workflow, job and post-merge observations are independently verified.
  - Criteria: D2-exit

### D3 — Core orchestration engine, persistent roadmap, checkpoints and execution recovery

- Acceptance D3-exit: Durable state, event routing and restart recovery pass deterministic tests.
- [todo] D3-1: Implement core orchestration and persistence (normal)
  - Rationale: Durable state, event routing and restart recovery pass deterministic tests.
  - Criteria: D3-exit

### D4 — Context compaction and conversation rollover

- Acceptance D4-exit: Bounded context handoffs preserve decisions and outstanding work.
- [todo] D4-1: Implement context compaction and rollover (normal)
  - Rationale: Bounded context handoffs preserve decisions and outstanding work.
  - Criteria: D4-exit

### D5 — TextGenHub integration

- Acceptance D5-exit: The production conversational transport passes integration tests.
- [todo] D5-1: Integrate TextGenHub transport (normal)
  - Rationale: The production conversational transport passes integration tests.
  - Criteria: D5-exit

### D6 — Multi-project operation and unattended overnight qualification

- Acceptance D6-exit: Multiple projects pass an unattended overnight qualification run.
- [todo] D6-1: Qualify multi-project overnight operation (normal)
  - Rationale: Multiple projects pass an unattended overnight qualification run.
  - Criteria: D6-exit
