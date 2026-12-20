"""Project operations and unattended qualification recording."""

import argparse
import asyncio
import importlib
import json
import re
import sqlite3
import subprocess
import time
from contextlib import closing
from pathlib import Path
from uuid import uuid4

from .contracts.base_v1 import utc_now
from .engine import Engine
from .qualification import EvidenceChain, QualificationPolicy, assess, audit_live, baseline
from .supervisor import AccountLimits, Project, Supervisor


def load_factory(name):
    module, attribute = name.split(":", 1)
    return getattr(importlib.import_module(module), attribute)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="dev-orchestrator projects")
    parser.add_argument("--directory", type=Path, required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("register").add_argument("config", type=Path)
    account = sub.add_parser("configure-account")
    account.add_argument("account")
    account.add_argument("config", type=Path)
    review = sub.add_parser("verify-qualification")
    review.add_argument("--evidence", type=Path, required=True)
    review.add_argument("--commit", required=True)
    for name in ("status", "report", "diagnostics"):
        sub.add_parser(name)
    for name in ("pause", "resume", "stop"):
        sub.add_parser(name).add_argument("execution_id")
    for name in ("run", "qualify"):
        command = sub.add_parser(name)
        command.add_argument("--interval", type=float, default=5)
        if name == "qualify":
            command.add_argument("--evidence", type=Path, required=True)
            command.add_argument("--commit", required=True)
            command.add_argument("--policy", type=Path)
            command.add_argument("--d5-acceptance", type=Path, required=True)
    args = parser.parse_args(argv)
    supervisor = Supervisor(args.directory)
    if args.action == "register":
        supervisor.register(Project.model_validate_json(args.config.read_text("utf-8")))
    elif args.action == "configure-account":
        supervisor.configure_account(
            args.account, AccountLimits.model_validate_json(args.config.read_text("utf-8"))
        )
    elif args.action == "verify-qualification":
        chain = EvidenceChain(args.evidence / "progress.jsonl", args.commit)
        if not chain.entries:
            parser.error("Evidence is empty")
        policy = QualificationPolicy.model_validate(chain.entries[0]["policy"])
        if policy.minimum_active_seconds < 28800:
            parser.error("Evidence does not cover an eight-hour qualification policy")
        audit = next((e["audit"] for e in reversed(chain.entries) if e["kind"] == "audit"), None)
        result = assess(chain.entries, policy, audit)
        print(json.dumps({**result, "audit": audit}, indent=2))
        return int(result["verdict"] != "PASS")
    elif args.action in ("status", "report", "diagnostics"):
        print(json.dumps(getattr(supervisor, args.action)(), indent=2, default=str))
    elif args.action in ("pause", "resume", "stop"):
        engine = Engine(supervisor.store, None, None, None, None, None)
        print(getattr(engine, args.action)(args.execution_id).model_dump_json(indent=2))
    elif args.action == "run":
        asyncio.run(supervisor.run(load_factory, interval=args.interval))
    else:
        if args.interval <= 0:
            parser.error("qualification interval must be positive")
        policy = (
            QualificationPolicy.model_validate_json(args.policy.read_text("utf-8"))
            if args.policy
            else QualificationPolicy()
        )
        result = asyncio.run(
            qualify(
                supervisor, args.evidence, args.commit, args.interval, policy, args.d5_acceptance
            )
        )
        print(json.dumps(result, indent=2))
        return int(result["verdict"] != "PASS")
    return 0


def verify_checkout(commit):
    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    if not re.fullmatch(r"[0-9a-f]{40}", commit) or git("rev-parse", "HEAD") != commit:
        raise ValueError("Qualification requires the specified checkout")
    if git("status", "--porcelain"):
        raise ValueError("Qualification requires a clean checkout")


async def verify_d5(path):
    import hashlib

    from .github_monitor import GitHubREST

    record = json.loads(path.read_text("utf-8"))
    report_bytes = (path.parent / record["report"]).read_bytes()
    if (
        record.get("accepted") is not True
        or not record.get("reviewed_by")
        or hashlib.sha256(report_bytes).hexdigest() != record["sha256"]
    ):
        raise ValueError("D5 acceptance record is invalid")
    report = json.loads(report_bytes)
    if not (
        report.get("phase") == "complete"
        and report.get("control") == "active"
        and report.get("generation", 0) >= 1
        and report.get("restart_recovered") is True
        and report.get("outage_injected") is True
        and report.get("submissions", 0) > 0
        and report["submissions"] == report.get("unique_request_ids")
    ):
        raise ValueError("D5 qualification did not pass")
    pr = await GitHubREST().get("repos/leweex95/dev-orchestrator/pulls/6")
    if pr.get("merged") is not True or pr.get("merge_commit_sha") != record["merge_commit"]:
        raise ValueError("D5 PR has not been merged with the accepted commit")
    subprocess.run(
        ["git", "merge-base", "--is-ancestor", record["merge_commit"], "HEAD"], check=True
    )
    return {
        "merge_commit": record["merge_commit"],
        "sha256": record["sha256"],
        "reviewed_by": record["reviewed_by"],
    }


async def qualify(supervisor, evidence, commit, interval, policy, d5_acceptance):
    from .providers.textgenhub import TextGenHubProvider

    policy.validate_window()
    if policy.minimum_active_seconds < 28800:
        raise ValueError("Live qualification requires at least eight active hours")
    if interval > policy.maximum_gap_seconds / 2:
        raise ValueError("Sampling interval exceeds half the allowed gap")
    verify_checkout(commit)
    d5 = await verify_d5(d5_acceptance)
    projects = supervisor.projects()
    if len(projects) < 2 or any(
        p.factory != "dev_orchestrator.live_factory:create_engine" for p in projects
    ):
        raise ValueError("Qualification requires at least two production projects")

    def live_loader(name):
        factory = load_factory(name)

        def create(store):
            engine = factory(store)
            if not isinstance(engine.conversation, TextGenHubProvider):
                raise ValueError("Qualification requires the live provider")
            return engine

        return create

    evidence.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(evidence / "evidence-lock.sqlite", timeout=0)) as lock:
        lock.execute("BEGIN EXCLUSIVE")
        chain = EvidenceChain(evidence / "progress.jsonl", commit)
        if chain.entries:
            first = chain.entries[0]
            if first["policy"] != policy.model_dump() or first["d5"] != d5:
                raise ValueError("Qualification policy or D5 acceptance changed")
            if any(e["kind"] == "audit" for e in chain.entries):
                raise ValueError("Qualification already finalized; use a fresh evidence directory")
            initial = first["baseline"]
        else:
            initial = baseline(supervisor)
        session = str(uuid4())
        heartbeat = 0
        ticks = {}

        def sample(kind):
            chain.append(
                {
                    "kind": kind,
                    "session": session,
                    "heartbeat": heartbeat,
                    "ticks": dict(ticks),
                    "time": utc_now().isoformat(),
                    "monotonic": time.monotonic(),
                    **(
                        {"policy": policy.model_dump(), "baseline": initial, "d5": d5}
                        if not chain.entries
                        else {}
                    ),
                }
            )

        def tick(key):
            nonlocal heartbeat
            heartbeat += 1
            ticks[key] = ticks.get(key, 0) + 1

        with supervisor.guard():
            sample("start")
            task = asyncio.create_task(
                supervisor.run(
                    live_loader, interval=min(interval / 2, 5), locked=True, on_tick=tick
                )
            )
            try:
                while True:
                    await asyncio.sleep(interval)
                    if task.done():
                        task.result()
                        break
                    sample("sample")
                    progress = assess(chain.entries, policy)
                    if (
                        progress["active_seconds"] >= policy.minimum_active_seconds
                        and progress["concurrent_seconds"] >= policy.minimum_concurrent_seconds
                    ) or progress["wall_seconds"] >= policy.maximum_wall_seconds:
                        break
            finally:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                sample("stop")
            verify_checkout(commit)
            audit = await audit_live(supervisor, initial, policy)
            chain.append({"kind": "audit", "time": utc_now().isoformat(), "audit": audit})
        return {**assess(chain.entries, policy, audit), "audit": audit}
