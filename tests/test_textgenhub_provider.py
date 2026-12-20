import asyncio
import sys
import types
from types import SimpleNamespace

import pytest

from dev_orchestrator.contracts.v1 import (
    ConversationReference,
    Prompt,
    ProviderError,
    RequestResolutionStatus,
    ResponseStatus,
    SubmissionCertainty,
)
from dev_orchestrator.providers import textgenhub as adapter
from dev_orchestrator.providers.textgenhub import TextGenHubProvider


def test_restores_only_complete_rendered_protocol_payload():
    rendered = 'Work done\norchestrator-response-v1\n{"schema_version":"1.0","state":"failed"}'
    restored = adapter.restore_rendered_response(rendered)
    assert "```orchestrator-response-v1\n" in restored
    assert restored.endswith("\n```")
    for invalid in (
        rendered + "\nextra",
        rendered.replace('"1.0"', '"2.0"'),
        rendered + "\norchestrator-response-v1",
        restored,
    ):
        assert adapter.restore_rendered_response(invalid) == invalid


def test_compatibility_rejects_wrong_release_and_node(monkeypatch, tmp_path):
    monkeypatch.setattr(adapter, "sys", SimpleNamespace(version_info=(3, 13)))
    monkeypatch.setattr(adapter, "version", lambda _: "3.3.0")
    with pytest.raises(RuntimeError, match="3.4.1 required"):
        adapter.check_textgenhub_compatibility()
    monkeypatch.setattr(adapter, "version", lambda _: "3.4.1")
    monkeypatch.setattr(
        adapter.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="v20.0.0")
    )
    with pytest.raises(RuntimeError, match="Node.js 22.12"):
        adapter.check_textgenhub_compatibility()
    monkeypatch.setattr(
        adapter.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="v22.15.1")
    )
    monkeypatch.setattr(
        adapter.importlib.util,
        "find_spec",
        lambda _: SimpleNamespace(submodule_search_locations=[str(tmp_path)]),
    )
    with pytest.raises(RuntimeError, match="install_textgenhub"):
        adapter.check_textgenhub_compatibility()
    package = tmp_path / "node_modules" / "puppeteer" / "package.json"
    package.parent.mkdir(parents=True)
    package.write_text("{}", encoding="utf-8")
    adapter.check_textgenhub_compatibility()


class TransportError(RuntimeError):
    def __init__(self, state, message):
        super().__init__(message)
        self.state = state


def test_missing_transport_request_allows_retry_only_after_return(provider, monkeypatch):
    async def scenario():
        conversation = await provider.open(session_key="retry")
        prompt = Prompt(request_id="r-retry", objective_id="O1", milestone_id="M1", text="Work")
        with pytest.raises(ProviderError):
            await provider.submit(conversation.conversation_id, prompt)

        def missing(self, request_id):
            raise TransportError("failed", "Request ID not found")

        monkeypatch.setattr(Transport, "reconcile", missing)
        receipt = await provider.reconcile(conversation.conversation_id, prompt.request_id)
        assert receipt.certainty == SubmissionCertainty.NOT_SUBMITTED
        with pytest.raises(ProviderError):
            await provider.submit(conversation.conversation_id, prompt)
        assert Transport.calls == 2
        # A missing return marker models a crash during submission.
        with provider._connect() as db:
            db.execute("DELETE FROM submission_outcomes")
        receipt = await provider.reconcile(conversation.conversation_id, prompt.request_id)
        assert receipt.certainty == SubmissionCertainty.UNCERTAIN
        await provider.submit(conversation.conversation_id, prompt)
        assert Transport.calls == 2

    asyncio.run(scenario())


class Transport:
    calls = 0
    states = {}

    def __init__(self, handle, *, session):
        self.handle = handle

    @classmethod
    def create(cls, *, session):
        return cls("handle", session=session)

    @classmethod
    def attach(cls, address, *, session):
        return cls("attached", session=session)

    def submit(self, text, request_id):
        type(self).calls += 1
        self.states[request_id] = "generating"
        raise TransportError("submission_outcome_uncertain", "lost acknowledgement")

    def status(self, request_id):
        return {"state": self.states[request_id]}

    def reconcile(self, request_id):
        return self.status(request_id)

    def retrieve(self, request_id):
        return "raw response"


@pytest.fixture
def provider(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "dev_orchestrator.providers.textgenhub.check_textgenhub_compatibility", lambda: None
    )
    module = types.ModuleType("textgenhub.webui.chatgpt")
    module.Conversation = Transport
    module.ConversationError = TransportError
    monkeypatch.setitem(sys.modules, module.__name__, module)
    Transport.calls = 0
    Transport.states = {}
    return TextGenHubProvider(tmp_path / "transport.sqlite", session=4)


def test_durable_submission_reconciliation(provider):
    async def scenario():
        conversation = await provider.open(session_key="run:1")
        reopened = TextGenHubProvider(provider.database, session=4)
        assert await reopened.open(session_key="run:1") == conversation
        prompt = Prompt(request_id="r1", objective_id="O1", milestone_id="M1", text="Work")
        receipt = await reopened.reconcile(conversation.conversation_id, "r1")
        assert receipt.certainty == SubmissionCertainty.NOT_SUBMITTED
        with pytest.raises(Exception) as exc:
            await provider.submit(conversation.conversation_id, prompt)
        assert exc.value.failure.submission == SubmissionCertainty.UNCERTAIN
        assert exc.value.failure.retryable
        receipt = await reopened.submit(conversation.conversation_id, prompt)
        assert receipt.certainty == SubmissionCertainty.ACCEPTED
        assert Transport.calls == 1
        Transport.states["r1"] = "completed"
        response = await reopened.retrieve(conversation.conversation_id, "r1")
        assert response.status == ResponseStatus.COMPLETED
        assert response.text == "raw response"
        resolution = await reopened.resolve_request(conversation.conversation_id, "r1")
        assert resolution.status == RequestResolutionStatus.COMPLETED

    asyncio.run(scenario())


def test_attach_rejects_foreign_or_conflicting_identity(provider):
    async def scenario():
        with pytest.raises(ValueError):
            await provider.attach(ConversationReference(url="https://example.com/c/test"))
        with pytest.raises(ValueError):
            await provider.attach(
                ConversationReference(
                    conversation_id="11111111-1111-1111-1111-111111111111",
                    url="https://chatgpt.com/c/22222222-2222-2222-2222-222222222222",
                )
            )
        result = await provider.attach(
            ConversationReference(url="https://chatgpt.com/c/11111111-1111-1111-1111-111111111111")
        )
        assert result.conversation_id == "attached"

    asyncio.run(scenario())


def test_attach_by_id_is_stable_across_restart(provider):
    async def scenario():
        identity = "11111111-1111-1111-1111-111111111111"
        attached = await provider.attach(ConversationReference(conversation_id=identity))
        reopened = TextGenHubProvider(provider.database, session=4)
        assert attached.conversation_id == identity
        assert await reopened.attach(ConversationReference(conversation_id=identity)) == attached
        assert reopened._client(identity).handle == "attached"

    asyncio.run(scenario())


def test_unverified_turn_is_never_replayed(provider, monkeypatch):
    async def scenario():
        conversation = await provider.open(session_key="run:1")
        prompt = Prompt(request_id="r1", objective_id="O1", milestone_id="M1", text="Work")
        with pytest.raises(ProviderError):
            await provider.submit(conversation.conversation_id, prompt)
        monkeypatch.setattr(
            Transport,
            "status",
            lambda self, rid: {
                "state": "submission_outcome_uncertain",
                "reason": "turn_not_verified",
            },
        )
        with pytest.raises(ProviderError) as exc:
            await provider.retrieve(conversation.conversation_id, "r1")
        assert exc.value.failure.code == "conflict"
        assert (
            await provider.resolve_request(conversation.conversation_id, "r1")
        ).status == "unknown"
        assert Transport.calls == 1

    asyncio.run(scenario())


def test_failure_reports_only_known_browser_operation(provider):
    error = TransportError("service_unavailable", "private prompt")
    error.operation = "composer_preparation"
    failure = provider._failure(error, uncertain=True)
    assert "composer_preparation" in failure.message
    assert "private prompt" not in failure.message
    error.operation = "private URL"
    assert "private URL" not in provider._failure(error).message
    assert failure.submission == SubmissionCertainty.UNCERTAIN


def test_temporary_status_preserves_safe_diagnostics_and_retry_delay(provider, monkeypatch):
    async def scenario():
        conversation = await provider.open(session_key="temporary-outage")
        monkeypatch.setattr(
            Transport,
            "status",
            lambda self, rid: {
                "state": "service_unavailable",
                "operation": "dom_snapshot",
                "reason": "browser_operation_interrupted",
                "retryAfterMs": 30000,
            },
        )
        with pytest.raises(ProviderError) as caught:
            await provider.retrieve(conversation.conversation_id, "r1")
        failure = caught.value.failure
        assert failure.retryable
        assert failure.retry_after_seconds == 30
        assert "dom_snapshot" in failure.message
        assert "browser_operation_interrupted" in failure.message
        monkeypatch.setattr(
            Transport,
            "status",
            lambda self, rid: {
                "state": "service_unavailable",
                "operation": "private URL",
                "reason": "private prompt",
            },
        )
        with pytest.raises(ProviderError) as caught:
            await provider.retrieve(conversation.conversation_id, "r1")
        assert "private" not in caught.value.failure.message
        assert Transport.calls == 0

    asyncio.run(scenario())
