# Architecture

The intended engine coordinates long-running development conversations with an independent GitHub observation loop. It evaluates responses and current-head CI results to generate follow-up prompts and continue automatically. D0 supplies contracts and offline adapters. Browser automation stays outside this repository. TextGenHub is the planned conversational transport.

## Ownership

| Module or boundary | Owner | Responsibility |
| --- | --- | --- |
| `contracts/v1.py`, `contracts/roadmap_v1.py`, `schemas/v1/` | Shared contract maintainers | Versioned wire models and schemas |
| `contracts/response_protocol.py` | Shared contract maintainers | Parse and format the required response footer |
| `ConversationProvider`, future TextGenHub adapter | D1 | Open or recover sessions, submit idempotently and poll; validate response footers |
| `GitHubProvider`, future GitHub adapter | D2 | Observe PR heads and normalize checks independently |
| `StateStore`, `EventSink`, `PlanningStore`, future coordinator and storage | D3 | Route events, coordinate independent polling, persist revisions and planning records |
| Future follow-up policy | D4 | Decide prompts, required checks and terminal outcomes |
| Recovery and operational controls | D5–D6 | Reconcile partial writes, bound retries and provide operational verification |

D1, D2 and D3 can implement their boundaries independently against the public protocols. Shared contract changes require coordination with all three owners. Adapters return typed values and surface transport failures. Policy belongs to the coordinator and follow-up policy layer.

## Intended execution flow

1. Recover execution state and its checkpoint or create a new execution.
2. Open a conversation with a stable session key and submit a prompt with a stable request ID. Poll outstanding requests without resubmitting.
3. Observe the PR head and checks on an independent cadence while the conversation is running.
4. Route observations as events. Serialize decisions per execution while allowing provider I/O to proceed independently.
5. Evaluate the response report and current-head checks. Wait, generate a follow-up or finish according to policy.
6. Persist state revisions and checkpoints. For conversation rollover, open a fresh session and send a bounded context package built from the checkpoint and active planning state.

A new head invalidates decisions based on older checks. Empty or unknown checks do not establish success. Required-check policy, retry limits and termination criteria are planned policy work.

## Failure boundaries

A failed agent response carries an error. Transport failures may raise exceptions. State saves use compare-and-swap revisions. Event append, state save and planning writes are separate operations. D5 will define reconciliation for partial writes and durable recovery guarantees. Stable request IDs and checkpoints must survive rollover.
