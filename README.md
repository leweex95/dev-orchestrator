# dev-orchestrator

Foundations for autonomous, event-driven software development orchestration. The intended engine coordinates long-running conversations, independently verifies GitHub dependencies and generates follow-up prompts. D3 provides the durable coordinator and SQLite planning store.

## Getting started

Install Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --locked --extra dev
uv run dev-orchestrator validate examples/project.toml
uv run dev-orchestrator schema execution-state
uv run dev-orchestrator roadmap planning/active-roadmap.json
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

The lockfile pins runtime and development dependencies. Update it with `uv lock` when changing dependencies. Export schemas with `uv run dev-orchestrator schema --output schemas/v1`.

## Layout

- `src/dev_orchestrator/contracts` contains versioned models and service boundaries.
- `src/dev_orchestrator/providers` contains deterministic offline simulations.
- `schemas/v1` contains machine-readable JSON schemas.
- `planning/active-roadmap.json` holds active planning state.
- `docs/roadmap.md` is the generated roadmap view.
- `docs/architecture.md` defines D1–D3 ownership and integration boundaries.
- `docs/contracts.md` specifies response, GitHub, persistence and handoff contracts.
- [D1 agent communication](docs/agent-communication.md) documents prompt generation,
  response validation and strategic prioritization.

Regenerate the roadmap with `uv run dev-orchestrator roadmap planning/active-roadmap.json --output docs/roadmap.md`.

Browser automation remains outside this repository. TextGenHub integration belongs to D5.

[D3 core engine and offline CLI example](docs/core-engine.md)

[D2 GitHub monitoring API and configuration](docs/github-monitoring.md)

[D4 bounded context and conversation rollover](docs/context-rollover.md)

[D6 multi-project operation and qualification](docs/d6-multi-project.md)
