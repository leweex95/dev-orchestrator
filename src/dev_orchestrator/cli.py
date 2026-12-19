"""Command-line entry point for project validation and schema export."""

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from .config import load_config
from .contracts.roadmap_v1 import ActiveRoadmap
from .roadmap import render_roadmap
from .schemas import SCHEMAS


def main(argv: list[str] | None = None) -> int:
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
    args = parser.parse_args(argv)
    try:
        if args.command == "validate":
            load_config(args.path)
            print("Configuration valid")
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
    except (OSError, ValueError, ValidationError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0
