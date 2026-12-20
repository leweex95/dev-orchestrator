"""Durable adapter for TextGenHub's persistent ChatGPT conversation API."""

import asyncio
import hashlib
import importlib.util
import json
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from ..contracts.v1 import (
    AgentResponse,
    Conversation,
    ConversationReference,
    FailureCode,
    Prompt,
    ProviderError,
    ProviderFailure,
    RequestResolution,
    RequestResolutionStatus,
    ResponseStatus,
    SubmissionCertainty,
    SubmissionReceipt,
)

TEXTGENHUB_VERSION = "3.4.1"
BROWSER_OPERATIONS = frozenset(
    {
        "browser_lock",
        "browser_connection",
        "profile_verification",
        "conversation_navigation",
        "dom_snapshot",
        "composer_preparation",
        "submission",
    }
)
SAFE_BROWSER_REASONS = frozenset(
    {
        "browser_operation_interrupted",
        "conversation_changed",
        "composer_mismatch",
        "composer_missing",
        "send_control_missing",
        "lock_busy",
        "unspecified",
    }
)


def browser_diagnostic(operation=None, reason=None):
    """Expose only fixed TextGenHub diagnostic labels."""
    labels = []
    if isinstance(operation, str) and operation in BROWSER_OPERATIONS:
        labels.append(operation)
    if isinstance(reason, str) and reason in SAFE_BROWSER_REASONS:
        labels.append(reason)
    return f" ({', '.join(labels)})" if labels else ""


def restore_rendered_response(text: str) -> str:
    """Restore a single rendered protocol code block without altering its JSON."""
    lines = text.splitlines()
    markers = [i for i, line in enumerate(lines) if line == "orchestrator-response-v1"]
    if len(markers) != 1 or "```" in text:
        return text
    index = markers[0]
    body = "\n".join(lines[index + 1 :]).strip()
    try:
        payload = json.loads(body)
    except ValueError:
        return text
    if not isinstance(payload, dict) or payload.get("schema_version") != "1.0":
        return text
    return "\n".join([*lines[:index], "```orchestrator-response-v1", body, "```"])


def check_textgenhub_compatibility():
    """Fail before opening a conversation when the pinned runtime is unavailable."""
    if sys.version_info < (3, 13):
        raise RuntimeError("TextGenHub requires Python 3.13 or newer")
    try:
        installed = version("textgenhub")
    except PackageNotFoundError as exc:
        raise RuntimeError(
            "Install the textgenhub extra with uv sync --locked --extra textgenhub"
        ) from exc
    if installed != TEXTGENHUB_VERSION:
        raise RuntimeError(f"TextGenHub {TEXTGENHUB_VERSION} required, found {installed}")
    try:
        node = subprocess.run(
            ["node", "--version"], capture_output=True, text=True, check=True, timeout=10
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Node.js 22.12 or newer is required") from exc
    match = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", node)
    if not match or tuple(map(int, match.groups())) < (22, 12, 0):
        raise RuntimeError("Node.js 22.12 or newer is required")
    spec = importlib.util.find_spec("textgenhub")
    root = (
        Path(next(iter(spec.submodule_search_locations)))
        if spec and spec.submodule_search_locations
        else None
    )
    if not root or not (root / "node_modules" / "puppeteer" / "package.json").is_file():
        raise RuntimeError(
            "Run python scripts/install_textgenhub.py to install locked Node dependencies"
        )


class TextGenHubProvider:
    """Keep local session keys and submission intent durable across process restarts.

    Conversation IDs at the orchestration boundary are TextGenHub handles. A
    newly created handle receives its remote ChatGPT ID on first submission.
    """

    def __init__(self, database: Path, *, session: int):
        check_textgenhub_compatibility()
        from textgenhub.webui.chatgpt import Conversation as Transport
        from textgenhub.webui.chatgpt import ConversationError

        self.transport = Transport
        self.transport_error = ConversationError
        self.database = database
        self.session = session
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    handle TEXT PRIMARY KEY, session INTEGER NOT NULL,
                    session_key TEXT UNIQUE, url TEXT
                );
                CREATE TABLE IF NOT EXISTS submissions (
                    handle TEXT NOT NULL, request_id TEXT NOT NULL, digest TEXT NOT NULL,
                    PRIMARY KEY (handle, request_id)
                );
                CREATE TABLE IF NOT EXISTS aliases (
                    identity TEXT PRIMARY KEY, handle TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS submission_outcomes (
                    handle TEXT NOT NULL, request_id TEXT NOT NULL, outcome TEXT NOT NULL,
                    PRIMARY KEY (handle, request_id)
                );
                """
            )

    def _connect(self):
        return sqlite3.connect(self.database, timeout=30)

    def _client(self, handle):
        with closing(self._connect()) as db:
            row = db.execute(
                """SELECT handle, session FROM conversations WHERE handle = COALESCE(
                    (SELECT handle FROM aliases WHERE identity = ?), ?)""",
                (handle, handle),
            ).fetchone()
        if not row:
            raise ValueError("Unknown TextGenHub handle")
        return self.transport(row[0], session=row[1])

    def _failure(self, exc, *, uncertain=False):
        state = getattr(exc, "state", "")
        code = {
            "authentication_required": FailureCode.AUTHENTICATION,
            "usage_limit_reached": FailureCode.RATE_LIMITED,
            "context_exhausted": FailureCode.CONTEXT_EXHAUSTED,
            "conversation_unavailable": FailureCode.UNAVAILABLE,
            "service_unavailable": FailureCode.UNAVAILABLE,
            "submission_outcome_uncertain": FailureCode.UNAVAILABLE,
        }.get(state, FailureCode.UNKNOWN)
        stage = browser_diagnostic(getattr(exc, "operation", None), getattr(exc, "reason", None))
        return ProviderFailure(
            code=code,
            message=f"TextGenHub operation: {state or type(exc).__name__}{stage}",
            retryable=code == FailureCode.UNAVAILABLE,
            submission=(
                SubmissionCertainty.UNCERTAIN if uncertain else SubmissionCertainty.NOT_SUBMITTED
            ),
        )

    async def open(self, *, session_key: str) -> Conversation:
        def operation():
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT handle, url FROM conversations WHERE session_key = ?", (session_key,)
                ).fetchone()
                if row:
                    return Conversation(conversation_id=row[0], url=row[1])
                client = self.transport.create(session=self.session)
                db.execute(
                    "INSERT INTO conversations VALUES (?, ?, ?, NULL)",
                    (client.handle, self.session, session_key),
                )
                return Conversation(conversation_id=client.handle)

        try:
            return await asyncio.to_thread(operation)
        except self.transport_error as exc:
            raise ProviderError(self._failure(exc)) from exc

    async def attach(self, reference: ConversationReference) -> Conversation:
        def operation():
            address = reference.url or reference.conversation_id
            if reference.url:
                parsed = urlsplit(reference.url)
                if (
                    parsed.scheme != "https"
                    or parsed.netloc not in ("chatgpt.com", "chat.openai.com")
                    or not parsed.path.startswith("/c/")
                    or parsed.query
                    or parsed.fragment
                ):
                    raise ValueError("Expected a ChatGPT conversation URL")
                remote_id = str(UUID(parsed.path.removeprefix("/c/").rstrip("/")))
            else:
                remote_id = str(UUID(reference.conversation_id))
            if reference.url and reference.conversation_id:
                if remote_id != str(UUID(reference.conversation_id)):
                    raise ValueError("Conversation URL and ID disagree")
            if reference.conversation_id:
                with closing(self._connect()) as db:
                    existing = db.execute(
                        "SELECT aliases.handle, conversations.url FROM aliases "
                        "JOIN conversations ON conversations.handle = aliases.handle "
                        "WHERE aliases.identity = ?",
                        (reference.conversation_id,),
                    ).fetchone()
                if existing:
                    return Conversation(conversation_id=reference.conversation_id, url=existing[1])
            # TextGenHub verifies the addressed remote identity before submission.
            client = self.transport.attach(address, session=self.session)
            url = reference.url or f"https://chatgpt.com/c/{remote_id}"
            with closing(self._connect()) as db, db:
                db.execute(
                    "INSERT INTO conversations VALUES (?, ?, NULL, ?)",
                    (client.handle, self.session, url),
                )
                if reference.conversation_id:
                    db.execute(
                        "INSERT INTO aliases VALUES (?, ?)",
                        (reference.conversation_id, client.handle),
                    )
            return Conversation(conversation_id=reference.conversation_id or client.handle, url=url)

        try:
            return await asyncio.to_thread(operation)
        except self.transport_error as exc:
            raise ProviderError(self._failure(exc)) from exc

    def _has_submission(self, handle, request_id):
        with closing(self._connect()) as db:
            return (
                db.execute(
                    "SELECT 1 FROM submissions WHERE handle = ? AND request_id = ?",
                    (handle, request_id),
                ).fetchone()
                is not None
            )

    async def submit(self, conversation_id: str, prompt: Prompt) -> SubmissionReceipt:
        def operation():
            client = self._client(conversation_id)
            digest = hashlib.sha256(prompt.text.encode()).hexdigest()
            with closing(self._connect()) as db, db:
                inserted = db.execute(
                    "INSERT OR IGNORE INTO submissions VALUES (?, ?, ?)",
                    (conversation_id, prompt.request_id, digest),
                ).rowcount
                existing = db.execute(
                    "SELECT digest FROM submissions WHERE handle = ? AND request_id = ?",
                    (conversation_id, prompt.request_id),
                ).fetchone()[0]
                if existing != digest:
                    raise ValueError("Request ID reused with a different prompt")
                retry = False
                if not inserted:
                    retry = bool(
                        db.execute(
                            "DELETE FROM submission_outcomes WHERE handle=? "
                            "AND request_id=? AND outcome='absent'",
                            (conversation_id, prompt.request_id),
                        ).rowcount
                    )
                if inserted or retry:
                    db.execute(
                        "DELETE FROM submission_outcomes WHERE handle=? AND request_id=?",
                        (conversation_id, prompt.request_id),
                    )
            if not inserted and not retry:
                return None  # Reconcile the original attempt without submitting again.
            try:
                return client.submit(prompt.text, prompt.request_id)
            finally:
                # A crash leaves no completion marker, so absence cannot authorize replay.
                with closing(self._connect()) as db, db:
                    db.execute(
                        "INSERT OR REPLACE INTO submission_outcomes VALUES (?, ?, 'returned')",
                        (conversation_id, prompt.request_id),
                    )

        try:
            result = await asyncio.to_thread(operation)
        except (self.transport_error, RuntimeError) as exc:
            raise ProviderError(self._failure(exc, uncertain=True)) from exc
        if result is None:
            return await self.reconcile(conversation_id, prompt.request_id)
        certainty = (
            SubmissionCertainty.ACCEPTED
            if result.get("state") in ("submitted", "generating", "completed")
            else SubmissionCertainty.UNCERTAIN
        )
        return SubmissionReceipt(
            conversation_id=conversation_id, request_id=prompt.request_id, certainty=certainty
        )

    async def reconcile(self, conversation_id: str, request_id: str) -> SubmissionReceipt:
        def operation():
            if not self._has_submission(conversation_id, request_id):
                return SubmissionCertainty.NOT_SUBMITTED
            try:
                status = self._client(conversation_id).reconcile(request_id)
            except self.transport_error as exc:
                if exc.state == "failed" and str(exc) == "Request ID not found":
                    with closing(self._connect()) as db, db:
                        returned = db.execute(
                            "SELECT 1 FROM submission_outcomes WHERE handle=? AND request_id=? "
                            "AND outcome IN ('returned', 'absent')",
                            (conversation_id, request_id),
                        ).fetchone()
                        if returned:
                            db.execute(
                                "UPDATE submission_outcomes SET outcome='absent' "
                                "WHERE handle=? AND request_id=?",
                                (conversation_id, request_id),
                            )
                            return SubmissionCertainty.NOT_SUBMITTED
                    return SubmissionCertainty.UNCERTAIN
                raise
            return (
                SubmissionCertainty.ACCEPTED
                if status.get("state") in ("submitted", "generating", "completed")
                else SubmissionCertainty.UNCERTAIN
            )

        try:
            certainty = await asyncio.to_thread(operation)
        except self.transport_error as exc:
            raise ProviderError(self._failure(exc)) from exc
        return SubmissionReceipt(
            conversation_id=conversation_id, request_id=request_id, certainty=certainty
        )

    async def retrieve(self, conversation_id: str, request_id: str) -> AgentResponse:
        def operation():
            client = self._client(conversation_id)
            status = client.status(request_id)
            state = status.get("state")
            if state == "completed":
                return AgentResponse(
                    conversation_id=conversation_id,
                    request_id=request_id,
                    status=ResponseStatus.COMPLETED,
                    text=restore_rendered_response(client.retrieve(request_id)),
                )
            if state in ("submitted", "generating"):
                return AgentResponse(
                    conversation_id=conversation_id,
                    request_id=request_id,
                    status=ResponseStatus.RUNNING,
                )
            failure = self._failure(self.transport_error(state, state or "unknown"))
            if state == "submission_outcome_uncertain":
                reason = status.get("reason", "unverified")
                raise ProviderError(
                    ProviderFailure(
                        code=FailureCode.CONFLICT,
                        message=f"TextGenHub cannot verify the submitted turn: {reason}",
                        retryable=False,
                        submission=SubmissionCertainty.UNCERTAIN,
                    )
                )
            if state == "service_unavailable" or (
                state == "conversation_unavailable" and status.get("permanent") is False
            ):
                failure = failure.model_copy(
                    update={
                        "code": FailureCode.UNAVAILABLE,
                        "retryable": True,
                        "retry_after_seconds": status.get("retryAfterMs", 0) / 1000,
                        "message": failure.message
                        + browser_diagnostic(status.get("operation"), status.get("reason")),
                    }
                )
                raise ProviderError(failure)
            if state == "conversation_unavailable" and status.get("permanent"):
                failure = failure.model_copy(update={"code": FailureCode.CONVERSATION_INACCESSIBLE})
            return AgentResponse(
                conversation_id=conversation_id,
                request_id=request_id,
                status=ResponseStatus.FAILED,
                failure=failure,
            )

        try:
            return await asyncio.to_thread(operation)
        except self.transport_error as exc:
            raise ProviderError(self._failure(exc)) from exc

    async def resolve_request(self, conversation_id: str, request_id: str) -> RequestResolution:
        try:
            response = await self.retrieve(conversation_id, request_id)
        except ProviderError:
            response = None
        status = RequestResolutionStatus.UNKNOWN
        if response and response.status == ResponseStatus.COMPLETED:
            status = RequestResolutionStatus.COMPLETED
        elif response and response.status == ResponseStatus.RUNNING:
            status = RequestResolutionStatus.PENDING
        return RequestResolution(
            conversation_id=conversation_id,
            request_id=request_id,
            status=status,
            response=response if status == RequestResolutionStatus.COMPLETED else None,
        )
