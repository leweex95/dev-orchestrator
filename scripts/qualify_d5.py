"""Run the Windows D5 qualification from a clean, pinned checkout."""

import argparse
import asyncio
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from dev_orchestrator.contracts.v1 import (
    Prompt,
    ProviderError,
    ResponseStatus,
    SubmissionCertainty,
)
from dev_orchestrator.providers.textgenhub import TextGenHubProvider
from dev_orchestrator.storage import SQLiteStore


async def provision(directory, session):
    """Create and verify a dedicated conversation once, including after a crash."""
    provider = TextGenHubProvider(directory / "bootstrap.sqlite", session=session)
    conversation = await provider.open(session_key="d5-bootstrap")
    prompt = Prompt(
        request_id="d5-bootstrap-v1",
        objective_id="O1",
        milestone_id="D5",
        text="This is a dedicated D5 qualification conversation. Reply exactly D5_READY.",
    )
    try:
        receipt = await provider.submit(conversation.conversation_id, prompt)
    except ProviderError as exc:
        if exc.failure.submission != SubmissionCertainty.UNCERTAIN:
            raise
        receipt = await provider.reconcile(conversation.conversation_id, prompt.request_id)
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        if receipt.certainty != SubmissionCertainty.ACCEPTED:
            await asyncio.sleep(10)
            receipt = await provider.reconcile(conversation.conversation_id, prompt.request_id)
            continue
        response = await provider.retrieve(conversation.conversation_id, prompt.request_id)
        if response.status == ResponseStatus.COMPLETED:
            if response.text.strip() != "D5_READY":
                raise RuntimeError("Unexpected bootstrap response")
            status = await asyncio.to_thread(
                provider._client(conversation.conversation_id).status, prompt.request_id
            )
            remote_id = status.get("conversationId")
            if not remote_id or not re.fullmatch(r"[a-f0-9-]{36}", remote_id):
                raise RuntimeError("Bootstrap conversation identity missing")
            return f"https://chatgpt.com/c/{remote_id}"
        if response.status != ResponseStatus.RUNNING:
            raise RuntimeError("Bootstrap generation failed")
        await asyncio.sleep(10)
    raise TimeoutError("Bootstrap deadline expired. Preserve the journal.")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--commit", required=True)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--workflow-id", required=True, type=int)
    parser.add_argument("--session", default=4, type=int)
    parser.add_argument(
        "--conversation-url-file", type=Path,
        help="Private file containing an existing dedicated conversation with no outstanding requests",
    )
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("Qualification requires Windows")
    if not re.fullmatch(r"[\w-]+/dev-orchestrator-d5-qualification-\d+", args.repository):
        parser.error("Use a dedicated dev-orchestrator-d5-qualification-N disposable repository")

    def git(*command):
        return subprocess.check_output(["git", *command], text=True).strip()

    if git("status", "--porcelain") or git("rev-parse", "HEAD") != args.commit:
        parser.error("Qualification requires the specified clean committed checkout")
    directory = args.directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / "execution.sqlite").exists():
        parser.error("Use a fresh private qualification directory")
    if not os.environ.get("TEXTGENHUB_CONVERSATIONS"):
        parser.error("Set TEXTGENHUB_CONVERSATIONS to a private absolute registry path")
    url = (
        args.conversation_url_file.read_text(encoding="utf-8").strip()
        if args.conversation_url_file
        else asyncio.run(provision(directory, args.session))
    )
    command = [
        sys.executable,
        str(Path(__file__).with_name("live_d5.py")),
        "--qualification",
        "--repository",
        args.repository,
        "--workflow-id",
        str(args.workflow_id),
        "--directory",
        str(directory),
        "--session",
        str(args.session),
    ]
    log = directory / "qualification.log"
    with log.open("w", encoding="utf-8") as output:
        subprocess.run(
            [*command, "--conversation-url", url, "--steps", "3"],
            stdout=output,
            stderr=subprocess.STDOUT,
            check=True,
        )
        store = SQLiteStore(directory / "execution.sqlite")
        before = store.load("d5-live")
        if before.control != "active" or before.phase == "complete":
            raise RuntimeError("Execution did not reach the controlled restart boundary")
        output.write("\nControlled process restart\n")
        output.flush()
        subprocess.run(command, stdout=output, stderr=subprocess.STDOUT, check=True)
    state = store.load("d5-live")
    with sqlite3.connect(directory / "transport.sqlite") as db:
        total, unique = db.execute(
            "SELECT count(*), count(DISTINCT request_id) FROM submissions"
        ).fetchone()
    result = {
        "commit": args.commit,
        "phase": state.phase,
        "control": state.control,
        "generation": state.conversation_generation,
        "restart_recovered": True,
        "outage_injected": (directory / "temporary-outage-injected").exists(),
        "submissions": total,
        "unique_request_ids": unique,
        "diagnostic": state.diagnostic,
    }
    (directory / "qualification.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result))
    if not (
        state.phase == "complete"
        and state.control == "active"
        and state.conversation_generation >= 1
        and total == unique
        and result["outage_injected"]
    ):
        raise SystemExit("Qualification incomplete. Inspect the private log.")


if __name__ == "__main__":
    main()
