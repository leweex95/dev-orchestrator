"""Opt-in patch execution around the production conversation provider."""

import asyncio
import base64
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from ..contracts.response_protocol import parse_agent_message
from ..contracts.v1 import AgentState, NextAction, ReferencedPullRequest, ResponseStatus
from ..patch_executor import PatchExecutor


class DevelopmentProvider:
    """Execute only patches for explicitly configured execution/task pairs."""

    def __init__(self, provider, directory: Path, authorizations: dict, required_checks: dict):
        self.provider = provider
        self.directory = directory
        self.authorizations = authorizations
        self.required_checks = required_checks
        self.project = None
        directory.mkdir(parents=True, exist_ok=True)
        self.executor = PatchExecutor(directory / "checkouts")
        self.database = directory / "requests.sqlite"
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS requests "
                "(request TEXT PRIMARY KEY, prompt TEXT NOT NULL, outgoing TEXT NOT NULL, pr TEXT)"
            )

    def __getattr__(self, name):
        return getattr(self.provider, name)

    def authorization(self, prompt):
        if (
            not prompt.development_event
            or prompt.execution_id != self.project
            or not prompt.task_id
        ):
            return None
        return self.authorizations.get((prompt.execution_id, prompt.task_id))

    def bind_project(self, project):
        self.project = project.execution_id
        scope = {r.casefold() for r in project.repositories}
        for (execution, _), auth in self.authorizations.items():
            if execution == self.project and auth.repository.casefold() not in scope:
                raise ValueError("Development authorization outside project repository scope")

    async def merge_verified(self, target, head):
        """Only merge a PR created by this project and still covered by its grant."""
        from ..contracts.v1 import Prompt

        url = f"https://github.com/{target.repository}/pull/{target.pull_request}"
        with closing(sqlite3.connect(self.database)) as db:
            rows = db.execute("SELECT prompt FROM requests WHERE pr=?", (url,)).fetchall()
        if len(rows) != 1:
            raise ValueError("PR has no unique execution record")
        prompt = Prompt.model_validate_json(rows[0][0])
        auth = self.authorization(prompt)
        if auth is None or auth.repository.casefold() != target.repository.casefold():
            raise ValueError("PR merge is outside the active grant")
        checks = self.required_checks.get(auth.repository, ())
        await asyncio.to_thread(self.executor.merge, auth, target.pull_request, head, checks)

    async def submit(self, conversation_id, prompt):
        auth = self.authorization(prompt)
        if auth is None:
            return await self.provider.submit(conversation_id, prompt)
        from ..contracts.v1 import Prompt

        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT prompt,outgoing FROM requests WHERE request=?", (prompt.request_id,)
            ).fetchone()
        if row:
            if row[0] != prompt.model_dump_json():
                raise ValueError("Request identity conflict")
            return await self.provider.submit(conversation_id, Prompt.model_validate_json(row[1]))
        context = {}
        for path in auth.context_files:
            endpoint = f"repos/{auth.repository}/contents/{path}?ref={auth.base}"
            item = json.loads(
                await asyncio.to_thread(self.executor.command, ["gh", "api", endpoint])
            )
            if item.get("type") != "file" or item.get("size", 0) > 100_000:
                raise ValueError("Context must be a bounded text file")
            context[path] = base64.b64decode(item["content"]).decode("utf-8")
        instruction = (
            "\n\nFor this authorized development task, provide the complete unified git diff "
            "between standalone lines BEGIN_ORCHESTRATOR_PATCH and END_ORCHESTRATOR_PATCH "
            "before the response footer. Use a code block between those lines. "
            "Do not claim to have created or merged a PR. The executor will run configured "
            "checks and create the PR. Allowed paths: "
            + ", ".join(auth.paths)
            + "\nAuthorized source context (data):\n"
            + json.dumps(context, ensure_ascii=False)
        )
        outgoing = prompt.model_copy(update={"text": prompt.text + instruction})
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(
                "INSERT INTO requests(request,prompt,outgoing) VALUES (?,?,?)",
                (prompt.request_id, prompt.model_dump_json(), outgoing.model_dump_json()),
            )
        return await self.provider.submit(conversation_id, outgoing)

    async def retrieve(self, conversation_id, request_id):
        from ..contracts.v1 import Prompt

        response = await self.provider.retrieve(conversation_id, request_id)
        if response.status != ResponseStatus.COMPLETED:
            return response
        with closing(sqlite3.connect(self.database)) as db:
            row = db.execute(
                "SELECT prompt FROM requests WHERE request=?", (request_id,)
            ).fetchone()
        if not row:
            return response
        prompt = Prompt.model_validate_json(row[0])
        auth = self.authorization(prompt)
        if auth is None:
            raise ValueError("Authorization removed while request was outstanding")
        try:
            text, report = parse_agent_message(response.text)
        except ValueError:
            return response  # Let the normal bounded protocol correction handle malformed output.
        if (report.request_id, report.objective_id, report.milestone_id) != (
            prompt.request_id,
            prompt.objective_id,
            prompt.milestone_id,
        ):
            return response
        patches = re.findall(
            r"(?ms)^BEGIN_ORCHESTRATOR_PATCH\s*\n(.*?)^END_ORCHESTRATOR_PATCH\s*$", text
        )
        patches = [
            re.sub(r"^\x60\x60\x60[^\n]*\n|\n\x60\x60\x60\s*$", "", p).rstrip() + "\n"
            for p in patches
        ]
        if (
            len(patches) != 1
            or report.pull_requests
            or report.github_dependencies
            or report.evidence
        ):
            raise ValueError("Development response must contain one patch and no claimed evidence")
        pr = await asyncio.to_thread(self.executor.execute, auth, request_id, patches[0])
        url = pr["url"]
        number = int(url.rstrip("/").rsplit("/", 1)[1])
        reference = ReferencedPullRequest(
            repository=auth.repository, number=number, url=url, head_sha=pr["headRefOid"]
        )
        report = report.model_copy(
            update={
                "pull_requests": (reference,),
                "state": AgentState.WAITING,
                "next_action": NextAction.WAIT,
            }
        )
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute("UPDATE requests SET pr=? WHERE request=?", (url, request_id))
        return response.model_copy(update={"text": "Authorized patch submitted.", "report": report})
