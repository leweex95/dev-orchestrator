# Architecture

The intended engine coordinates long-running development conversations and independently observes GitHub. It evaluates correlated responses and current execution identities, then generates follow-up prompts and continues according to policy. D0 supplies shared contracts and offline simulations. Browser automation stays outside this repository. TextGenHub integration belongs to D5.

## Ownership and shared interfaces

| Owner | Interface | Responsibility |
| --- | --- | --- |
| Shared contract maintainers | `contracts/*_v1.py`, `contracts/v1.py`, `schemas/v1/` | Versioned wire models, validation and schema compatibility |
| D1 | `ConversationProvider`, `ResponseValidator`, `PromptGenerator`, `StrategicPrioritizer` | Attachment, asynchronous submission and retrieval, reconciliation, footer validation, correlated prompts and strategic task ordering |
| D2 | `GitHubProvider`, `GitHubVerifier` | Deterministic PR, workflow run, job and post-merge observation and verification |
| D3 | `ExecutionCoordinator`, `StateStore`, `EventStore`, `PlanningStore` | Independent polling and event routing, execution decisions, persistent roadmap, checkpoints and restart recovery |
| D4 | `ContextPackage`, `ExecutionCheckpoint` | Context compaction and conversation rollover implementation |
| D5 | `ConversationProvider` | TextGenHub production integration |
| D6 | Coordinator and storage boundaries | Multi-project operation and unattended overnight qualification |

**D1, D2 and D3 can be implemented independently against these shared v1 interfaces without incompatible shared-contract changes.** Each owner can test against the offline providers and typed fixtures. Shared contract changes require coordination with all three owners. D1 owns response and prompt services, D2 owns GitHub verification policy, and D3 owns scheduling, state transitions and persistence.

D1 supplies `AgentServices` and the response protocol parser. See
[agent communication](agent-communication.md) for the service boundary and
correction policy. D2 verification results are supplied to prompt generation
by the coordinator.

## Intended coordination

D3 starts or resumes an execution from persisted state. It submits a correlated prompt through D1, polls generation independently of D2 observations, and routes observations as ordered events. It uses D2 verification results and D1's structured report to determine the next action. Decisions for one execution are serialized while provider I/O proceeds independently.

Persist the pending prompt and submission receipt. Reconcile uncertain delivery before any resubmission. A changed head or workflow attempt invalidates evidence tied to an earlier identity. Missing and uncertain outcomes require an explicit policy decision. D3 defines durable transitions and recovery across separate event, state and planning writes.

D4 implements compaction and rollover using the bounded package and checkpoint contracts. D5 supplies the production conversational transport. D6 qualifies unattended multi-project operation. D0 does not implement these production services.

D3 is implemented in [core engine](core-engine.md). The coordinator adapter exposes the shared D0 boundary. D2 supplies the injected [GitHub monitor and verifier](github-monitoring.md); the offline example uses a fixture verifier. D4–D6 remain future work.
