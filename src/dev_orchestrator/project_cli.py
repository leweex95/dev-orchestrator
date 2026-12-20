"""Project operations and unattended qualification recording."""

import argparse
import asyncio
import hashlib
import importlib
import json
from datetime import datetime, timedelta
from pathlib import Path

from .contracts.base_v1 import utc_now
from .engine import Engine
from .supervisor import Project, Supervisor


def load_factory(name):
    module, attribute = name.split(":", 1)
    return getattr(importlib.import_module(module), attribute)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dev-orchestrator projects")
    parser.add_argument("--directory", type=Path, required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("register").add_argument("config", type=Path)
    for name in ("status", "report"):
        sub.add_parser(name)
    for name in ("pause", "resume", "stop"):
        sub.add_parser(name).add_argument("execution_id")
    for name in ("run", "qualify"):
        command = sub.add_parser(name)
        command.add_argument("--interval", type=float, default=5)
        if name == "qualify":
            command.add_argument("--evidence", type=Path, required=True)
            command.add_argument("--commit", required=True)
    args = parser.parse_args(argv)
    supervisor = Supervisor(args.directory)
    if args.action == "register":
        supervisor.register(Project.model_validate_json(args.config.read_text("utf-8")))
    elif args.action in ("status", "report"):
        print(json.dumps(getattr(supervisor, args.action)(), indent=2))
    elif args.action in ("pause", "resume", "stop"):
        engine = Engine(supervisor.store, None, None, None, None, None)
        print(getattr(engine, args.action)(args.execution_id).model_dump_json(indent=2))
    elif args.action == "run":
        asyncio.run(supervisor.run(load_factory, interval=args.interval))
    else:
        if args.interval <= 0:
            parser.error("qualification interval must be positive")
        asyncio.run(qualify(supervisor, args.evidence, args.commit, args.interval))
    return 0


async def qualify(supervisor, evidence, commit, interval):
    """Record real wall time. Resume the same evidence chain after interruption."""
    import re

    if not re.fullmatch(r"[0-9a-f]{40}", commit) or interval <= 0:
        raise ValueError("Full commit SHA and positive interval required")
    evidence.mkdir(parents=True, exist_ok=True)
    path = evidence / "progress.jsonl"
    # Separate lock prevents concurrent writers to this evidence file.
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(evidence / "evidence-lock.sqlite", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        previous = "0" * 64
        start = None
        if path.exists():
            for line in path.read_text("utf-8").splitlines():
                entry = json.loads(line)
                digest = entry.pop("sha256")
                if (
                    entry["previous"] != previous
                    or hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()
                    != digest
                    or entry["commit"] != commit
                ):
                    raise ValueError("Invalid evidence chain or commit mismatch")
                previous = digest
                start = datetime.fromisoformat(entry["start"])
        start = start or utc_now()
        deadline = start + timedelta(hours=8)
        if not supervisor.projects():
            raise ValueError("Register projects before qualification")

        def sample():
            nonlocal previous
            entry = {
                "commit": commit,
                "start": start.isoformat(),
                "time": utc_now().isoformat(),
                "previous": previous,
                "projects": supervisor.report(),
            }
            digest = hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({**entry, "sha256": digest}, sort_keys=True) + "\n")
                stream.flush()
                import os

                os.fsync(stream.fileno())
            previous = digest

        async def monitor():
            while True:
                sample()
                if utc_now() >= deadline:
                    return
                await asyncio.sleep(min(interval, max(0, (deadline - utc_now()).total_seconds())))

        async def drive():
            while utc_now() < deadline:
                await supervisor.run(load_factory, interval=min(interval, 5))
                await asyncio.sleep(min(interval, max(0, (deadline - utc_now()).total_seconds())))

        await asyncio.gather(drive(), monitor())
        sample()
