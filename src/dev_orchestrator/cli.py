"""Command-line entry point for project validation and schema export."""

import argparse
import asyncio
import importlib
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from .config import load_config
from .contracts.roadmap_v1 import ActiveRoadmap
from .contracts.v1 import ConversationReference
from .engine import Engine
from .engine_models import AuthorizationPolicy, RetryPolicy
from .roadmap import render_roadmap
from .schemas import SCHEMAS
from .storage import OwnershipError, SQLiteStore


def main(argv: list[str] | None = None) -> int:
    arguments = argv if argv is not None else sys.argv[1:]
    if arguments[:1] == ["projects"]:
        from .project_cli import main as projects_main

        return projects_main(arguments[1:])
    parser = argparse.ArgumentParser(prog="dev-orchestrator")
    commands = parser.add_subparsers(dest="command", required=True)
    validate = commands.add_parser("validate", help="Validate a TOML project configuration")
    validate.add_argument("path", type=Path)
    roadmap = commands.add_parser("roadmap", help="Render an active roadmap JSON file")
    roadmap.add_argument("path", type=Path)
    roadmap.add_argument("--output", type=Path, help="Write the generated Markdown view")
    schema = commands.add_parser("schema", help="Print or export v1 JSON schemas")
    schema.add_argument("name", choices=sorted(SCHEMAS), nargs="?")
    schema.add_argument("--output", type=Path, help="Export all schemas to this directory")
    engine = commands.add_parser("engine", help="Manage a durable execution")
    operations = engine.add_subparsers(dest="operation", required=True)
    for name in ("init", "run", "status", "pause", "resume", "stop", "roadmap", "resolve"):
        operation = operations.add_parser(name)
        operation.add_argument("execution_id")
        operation.add_argument("--database", type=Path, required=True)
        if name == "init":
            operation.add_argument("--roadmap", type=Path, required=True)
            operation.add_argument("--policy", type=Path)
            operation.add_argument("--retries", type=Path)
            operation.add_argument("--conversation-id")
            operation.add_argument("--conversation-url")
        if name == "run":
            operation.add_argument("--factory", required=True, help="Python module:factory")
            operation.add_argument("--interval", type=float, default=5)
            operation.add_argument("--max-steps", type=int)
        if name == "resolve":
            operation.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            load_config(args.path)
            print("Configuration valid")
        elif args.command == "engine":
            store = SQLiteStore(args.database)
            coordinator = Engine(store, None, None, None, None, None)
            if args.operation == "init":
                roadmap_state = ActiveRoadmap.model_validate_json(args.roadmap.read_text("utf-8"))
                policy = (
                    AuthorizationPolicy.model_validate_json(args.policy.read_text("utf-8"))
                    if args.policy
                    else AuthorizationPolicy()
                )
                retries = (
                    RetryPolicy.model_validate_json(args.retries.read_text("utf-8"))
                    if args.retries
                    else RetryPolicy()
                )
                result = coordinator.initialize(
                    args.execution_id,
                    roadmap_state,
                    policy=policy,
                    retries=retries,
                    attachment=(
                        ConversationReference(
                            conversation_id=args.conversation_id, url=args.conversation_url
                        )
                        if args.conversation_id or args.conversation_url
                        else None
                    ),
                )
            elif args.operation == "run":
                module, name = args.factory.split(":", 1)
                coordinator = getattr(importlib.import_module(module), name)(store)
                result = asyncio.run(
                    coordinator.run(
                        args.execution_id, interval=args.interval, max_steps=args.max_steps
                    )
                )
            elif args.operation == "status":
                print(json.dumps(store.report(args.execution_id), indent=2))
                return 0
            elif args.operation == "roadmap":
                state = store.load(args.execution_id)
                print(render_roadmap(store.roadmap(state.product)), end="")
                return 0
            elif args.operation == "resolve":
                result = coordinator.resolve_blockers(args.execution_id, resolution=args.reason)
            else:
                result = getattr(coordinator, args.operation)(args.execution_id)
            print(result.model_dump_json(indent=2))
        elif args.command == "roadmap":
            state = ActiveRoadmap.model_validate_json(args.path.read_text(encoding="utf-8"))
            view = render_roadmap(state)
            if args.output:
                args.output.write_text(view, encoding="utf-8", newline="\n")
            else:
                print(view, end="")
        elif args.output:
            if args.name:
                parser.error("schema name and --output cannot be combined")
            args.output.mkdir(parents=True, exist_ok=True)
            for name, model in SCHEMAS.items():
                (args.output / f"{name}.schema.json").write_text(
                    json.dumps(model.model_json_schema(), indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
        elif args.name:
            print(json.dumps(SCHEMAS[args.name].model_json_schema(), indent=2, sort_keys=True))
        else:
            parser.error("provide a schema name or --output")
    except (OSError, ValueError, KeyError, OwnershipError, ValidationError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
