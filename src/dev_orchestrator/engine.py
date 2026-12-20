"""Event-driven D3 coordinator. Provider I/O is separated from durable decisions."""

import asyncio
import hashlib
from contextlib import suppress
from datetime import timedelta
from uuid import uuid4

from .agent import AgentServices, make_context_package
from .context import build_handover, make_handoff_prompt
from .contracts.agent_services import (
    EventKind,
    PromptEvent,
    PromptGenerator,
    ResponseValidator,
    StrategicPrioritizer,
)
from .contracts.base_v1 import utc_now
from .contracts.github_v1 import (
    CheckStatus,
    GitHubObservation,
    GitHubTarget,
    MergeStatus,
    PostMergeValidation,
    PullRequestChecks,
    PullRequestState,
    WorkflowJob,
    WorkflowRun,
)
from .contracts.providers import ConversationProvider, GitHubProvider
from .contracts.roadmap_v1 import ActiveRoadmap, ExecutionCheckpoint
from .contracts.v1 import (
    AgentState,
    ConversationReference,
    FailureCode,
    NextAction,
    ProviderError,
    ProviderFailure,
    RequestResolutionStatus,
    ResponseStatus,
    SubmissionCertainty,
    SubmissionReceipt,
)
from .contracts.verification import GitHubVerifier
from .contracts.work_v1 import EvidenceResult, TaskStatus
from .engine_models import (
    AuthorizationPolicy,
    Control,
    DependencyResult,
    EngineState,
    Phase,
    RetryPolicy,
    Rollover,
    RolloverStage,
)
from .storage import OwnershipError, SQLiteStore

TERMINAL = {
    CheckStatus.SUCCESS,
    CheckStatus.FAILURE,
    CheckStatus.CANCELLED,
    CheckStatus.TIMED_OUT,
}
FAILURE = {CheckStatus.FAILURE, CheckStatus.CANCELLED, CheckStatus.TIMED_OUT}


def dependency_sources(observation: GitHubObservation) -> set[tuple[str, str]]:
    """Canonical evidence locations and exact commits for independently verified results."""
    dep = observation.dependency
    if isinstance(dep, (PullRequestChecks, PostMergeValidation)):
        pr = observation.pull_request
        if not pr:
            return set()
        sha = pr.merge_commit if isinstance(dep, PostMergeValidation) else pr.head_sha
        if not sha:
            return set()
        root = f"https://github.com/{dep.target.repository}"
        return {(f"{root}/pull/{dep.target.pull_request}", sha), (f"{root}/commit/{sha}", sha)}
    if isinstance(dep, (WorkflowRun, WorkflowJob)):
        items = observation.runs if isinstance(dep, WorkflowRun) else observation.jobs
        sources = set()
        for item in items:
            identity = item.execution
            url = f"https://github.com/{dep.repository}/actions/runs/{dep.run_id}"
            if isinstance(dep, WorkflowJob):
                url += f"/job/{dep.job_id}"
            sources.add((url, identity.head_sha))
        return sources
    return set()


def _updated(state, **changes):
    return EngineState.model_validate({**state.model_dump(), **changes})


class Engine:
    """One bounded step per tick. Call repeatedly or use run() with a stop signal."""

    def __init__(
        self,
        store: SQLiteStore,
        conversation: ConversationProvider,
        github: GitHubProvider,
        verifier: GitHubVerifier,
        prompts: PromptGenerator,
        validator: ResponseValidator,
        *,
        context_max_bytes: int = 32768,
        prioritizer: StrategicPrioritizer | None = None,
        now=utc_now,
    ):
        self.store = store
        self.conversation = conversation
        self.github = github
        self.verifier = verifier
        self.prompts = prompts
        self.validator = validator
        self.prioritizer = prioritizer or AgentServices()
        self.context_max_bytes = context_max_bytes
        self.now = now
        if context_max_bytes < 1:
            raise ValueError("context budget must be positive")

    def initialize(
        self,
        execution_id: str,
        roadmap: ActiveRoadmap,
        *,
        policy: AuthorizationPolicy | None = None,
        retries: RetryPolicy | None = None,
        attachment: ConversationReference | None = None,
    ) -> EngineState:
        roadmap = ActiveRoadmap.model_validate(roadmap.model_dump())
        if not roadmap.objectives or not roadmap.milestones:
            raise ValueError("objectives and milestones are required")
        if any(not m.acceptance_criteria for m in roadmap.milestones):
            raise ValueError("Every milestone requires acceptance criteria")
        state = EngineState(
            execution_id=execution_id,
            product=roadmap.product,
            policy=policy or AuthorizationPolicy(),
            retries=retries or RetryPolicy(),
            attachment=attachment,
        )
        self.store.initialize(state, roadmap)
        return state

    def _planning(self, state, roadmap, additional=()):
        verified = {
            e.criterion_id
            for e in (*self.store.evidence(state.execution_id), *additional)
            if e.result == EvidenceResult.PASSED
        }
        for milestone in roadmap.milestones:
            unresolved = tuple(
                c for c in milestone.acceptance_criteria if c.criterion_id not in verified
            )
            if unresolved:
                return milestone, unresolved
        return None, ()

    def _checkpoint(self, state, roadmap, evidence=()):
        milestone, unresolved = self._planning(state, roadmap, evidence)
        return ExecutionCheckpoint(
            checkpoint_id=str(uuid4()),
            execution_id=state.execution_id,
            roadmap_revision=roadmap.revision,
            state_revision=state.revision + 1,
            created_at=utc_now(),
            summary=(state.progress_summary or state.diagnostic or state.next_event)[:1024],
            current_milestones=(milestone,) if milestone else (),
            unresolved_criteria=unresolved,
            decisions=state.decisions,
            active_blockers=state.blockers,
            pending_dependencies=state.dependencies,
            next_task_ids=(state.task_id,) if state.task_id else (),
        )

    def _commit(
        self,
        state,
        owner,
        kind,
        *,
        roadmap=None,
        evidence=(),
        archive=(),
        event_id=None,
        objective_change_authorized=False,
        **changes,
    ):
        state = _updated(state, **changes)
        current = roadmap or self.store.roadmap(state.product)
        checkpoint = self._checkpoint(state, current, evidence)
        state = _updated(state, checkpoint_id=checkpoint.checkpoint_id)
        return self.store.commit(
            state,
            owner=owner,
            kind=kind,
            roadmap=roadmap,
            checkpoint=checkpoint,
            evidence=evidence,
            archive=archive,
            event_id=event_id,
            objective_change_authorized=objective_change_authorized,
            data={
                "diagnostic": state.diagnostic,
                "phase": state.phase.value,
                "control": state.control.value,
            },
        )

    def control(self, execution_id: str, control: Control) -> EngineState:
        state = self.store.load(execution_id)
        owner = str(uuid4())
        self.store.acquire(state.product, owner, state.retries.lease_seconds)
        try:
            state = self.store.load(execution_id)
            if state.control == Control.STOPPED and control != Control.STOPPED:
                raise ValueError("stopped executions cannot resume or pause")
            return self._commit(state, owner, "control", control=control)
        finally:
            self.store.release(state.product, owner)

    def pause(self, execution_id: str) -> EngineState:
        return self.control(execution_id, Control.PAUSED)

    def resume(self, execution_id: str) -> EngineState:
        state = self.control(execution_id, Control.ACTIVE)
        if state.phase == Phase.GENERATING and state.generation_deadline:
            owner = str(uuid4())
            self.store.acquire(state.product, owner, state.retries.lease_seconds)
            try:
                state = self.store.load(execution_id)
                if state.generation_deadline and self.now() >= state.generation_deadline:
                    return self._commit(
                        state,
                        owner,
                        "generation.extended",
                        generation_deadline=self.now()
                        + timedelta(seconds=state.retries.generation_timeout_seconds),
                    )
            finally:
                self.store.release(state.product, owner)
        return state

    def retry_correction(self, execution_id: str, *, reason: str) -> EngineState:
        """Operator recovery after fixing a correction integration. Retain the response."""
        if not reason.strip():
            raise ValueError("A correction recovery reason is required")
        state = self.store.load(execution_id)
        owner = str(uuid4())
        self.store.acquire(state.product, owner, state.retries.lease_seconds)
        try:
            state = self.store.load(execution_id)
            if (
                state.control != Control.PAUSED
                or state.phase != Phase.GENERATING
                or state.diagnostic != "Response correction budget exhausted"
                or not state.prompt
            ):
                raise ValueError("Execution is not paused at the correction boundary")
            return self._commit(
                state,
                owner,
                "correction.reopened",
                control=Control.ACTIVE,
                corrections=0,
                diagnostic=f"Correction recovery: {reason[:300]}",
            )
        finally:
            self.store.release(state.product, owner)

    def stop(self, execution_id: str) -> EngineState:
        return self.control(execution_id, Control.STOPPED)

    def resolve_blockers(self, execution_id: str, *, resolution: str) -> EngineState:
        """Resume a human-blocked execution after an operator supplies a resolution."""
        if not resolution.strip():
            raise ValueError("A blocker resolution is required")
        state = self.store.load(execution_id)
        owner = str(uuid4())
        self.store.acquire(state.product, owner, state.retries.lease_seconds)
        try:
            state = self.store.load(execution_id)
            if state.control != Control.PAUSED or not state.blockers:
                raise ValueError("Execution has no paused human blockers")
            return self._commit(
                state,
                owner,
                "blockers.resolved",
                control=Control.ACTIVE,
                phase=Phase.READY,
                blockers=(),
                prompt=None,
                receipt=None,
                next_event=EventKind.BLOCKER_RESOLVED.value,
                event_verification=None,
                event_detail=resolution[:1024],
                diagnostic="Operator resolved blockers",
            )
        finally:
            self.store.release(state.product, owner)

    def authorize(
        self, execution_id: str, policy: AuthorizationPolicy, *, reason: str
    ) -> EngineState:
        """Operator-only policy update. Never called in response to agent instructions."""
        if not reason.strip():
            raise ValueError("An authorization reason is required")
        state = self.store.load(execution_id)
        owner = str(uuid4())
        self.store.acquire(state.product, owner, state.retries.lease_seconds)
        try:
            state = self.store.load(execution_id)
            return self._commit(
                state,
                owner,
                "authorization.changed",
                policy=policy,
                diagnostic=f"Operator authorization: {reason[:300]}",
            )
        finally:
            self.store.release(state.product, owner)

    def change_roadmap(
        self,
        execution_id: str,
        roadmap: ActiveRoadmap,
        *,
        reason: str,
        change_objectives: bool = False,
    ) -> EngineState:
        """Apply an operator-authorized planning change while preserving original objectives."""
        state = self.store.load(execution_id)
        roadmap = ActiveRoadmap.model_validate(roadmap.model_dump())
        if not state.policy.scope_changes or not reason.strip():
            raise PermissionError("Scope change authorization and a reason are required")
        owner = str(uuid4())
        self.store.acquire(state.product, owner, state.retries.lease_seconds)
        try:
            state = self.store.load(execution_id)
            if not state.policy.scope_changes or state.phase != Phase.READY:
                raise PermissionError("Scope changes require authorization and a ready execution")
            current = self.store.roadmap(state.product)
            if roadmap.product != state.product or roadmap.revision != current.revision + 1:
                raise ValueError("Invalid roadmap revision")
            verified = {e.criterion_id for e in self.store.evidence(execution_id)}
            old = {c.criterion_id: c for m in current.milestones for c in m.acceptance_criteria}
            new = {c.criterion_id: c for m in roadmap.milestones for c in m.acceptance_criteria}
            if any(old.get(c) != new.get(c) for c in verified):
                raise ValueError("Verified criteria cannot be reopened without new evidence")
            return self._commit(
                state,
                owner,
                "roadmap.authorized",
                roadmap=roadmap,
                objective_change_authorized=change_objectives,
                next_event=EventKind.STRATEGIC_REASSESSMENT.value,
                event_verification=None,
                diagnostic=f"Authorized change: {reason[:300]}",
            )
        finally:
            self.store.release(state.product, owner)

    def _pause(self, state, owner, reason):
        return self._commit(state, owner, "paused", control=Control.PAUSED, diagnostic=reason)

    async def _heartbeat(self, product, owner, seconds):
        while True:
            await asyncio.sleep(seconds / 3)
            try:
                self.store.acquire(product, owner, seconds)
            except OwnershipError:
                return

    async def _release(self, heartbeat, product, owner):
        heartbeat.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat
        self.store.release(product, owner)

    async def tick(self, execution_id: str) -> EngineState:
        state = self.store.load(execution_id)
        owner = str(uuid4())
        self.store.acquire(state.product, owner, state.retries.lease_seconds)
        heartbeat = asyncio.create_task(
            self._heartbeat(state.product, owner, state.retries.lease_seconds)
        )
        try:
            state = self.store.load(execution_id)
            if state.control != Control.ACTIVE or state.phase == Phase.COMPLETE:
                return state
            if state.retry_at and self.now() < state.retry_at:
                return state
            try:
                if state.phase == Phase.READY:
                    return await self._ready(state, owner)
                if state.phase == Phase.SUBMITTING:
                    return await self._submit(state, owner)
                if state.phase == Phase.GENERATING:
                    return await self._retrieve(state, owner)
                if state.phase == Phase.MONITORING:
                    return await self._monitor(state, owner)
            except ProviderError as exc:
                # Provider calls can follow a durable submission-attempt write.
                state = self.store.load(execution_id)
                if (
                    exc.failure.retry_after_seconds is not None
                    and exc.failure.retry_after_seconds > state.retries.retry_max_seconds
                ):
                    return self._commit(
                        state,
                        owner,
                        "provider.paused",
                        control=Control.PAUSED,
                        retry_at=self.now() + timedelta(seconds=exc.failure.retry_after_seconds),
                        diagnostic="Provider retry delay exceeds configured budget",
                    )
                if (
                    state.phase == Phase.SUBMITTING
                    and exc.failure.submission == SubmissionCertainty.UNCERTAIN
                ):
                    attempts = state.reconciliations + 1
                    if attempts >= state.retries.reconciliation:
                        return self._pause(state, owner, "Uncertain submission budget exhausted")
                    return self._commit(
                        state,
                        owner,
                        "provider.uncertain",
                        phase=Phase.SUBMITTING,
                        reconciliations=attempts,
                        retry_at=self._retry_time(state, attempts, exc.failure.retry_after_seconds),
                        diagnostic=exc.failure.code.value,
                    )
                failures = state.failures + 1
                if not exc.failure.retryable or failures >= state.retries.failures:
                    return self._pause(state, owner, f"Provider failure: {exc.failure.code.value}")
                return self._commit(
                    state,
                    owner,
                    "provider.retry",
                    failures=failures,
                    retry_at=self._retry_time(state, failures, exc.failure.retry_after_seconds),
                    diagnostic=exc.failure.code.value,
                )
            return state
        finally:
            await self._release(heartbeat, state.product, owner)

    def _retry_time(self, state, attempt, retry_after=None):
        delay = min(
            state.retries.retry_max_seconds,
            state.retries.retry_initial_seconds * 2 ** min(attempt - 1, 20),
        )
        return self.now() + timedelta(seconds=max(delay, retry_after or 0))

    async def _io(self, operation, state, *, submitting=False):
        try:
            return await asyncio.wait_for(operation, state.retries.transport_timeout_seconds)
        except TimeoutError as exc:
            raise ProviderError(
                ProviderFailure(
                    code=FailureCode.TIMEOUT,
                    message="Provider transport timed out",
                    retryable=True,
                    submission=(
                        SubmissionCertainty.UNCERTAIN
                        if submitting
                        else SubmissionCertainty.NOT_SUBMITTED
                    ),
                )
            ) from exc

    async def _ready(self, state, owner):
        roadmap = self.store.roadmap(state.product)
        milestone, unresolved = self._planning(state, roadmap)
        if not milestone:
            return self._commit(
                state,
                owner,
                "completed",
                phase=Phase.COMPLETE,
                diagnostic="All acceptance criteria have verified evidence.",
            )
        if state.rollover and state.rollover.stage != RolloverStage.COMPLETE:
            return await self._rollover(state, owner, roadmap, milestone, unresolved)
        if not state.conversation:
            if state.attachment:
                try:
                    conversation = await self._io(self.conversation.attach(state.attachment), state)
                except KeyError:
                    return self._pause(state, owner, "Existing conversation was not found")
                if (
                    state.attachment.conversation_id
                    and conversation.conversation_id != state.attachment.conversation_id
                ) or (state.attachment.url and conversation.url != state.attachment.url):
                    return self._pause(state, owner, "Attached conversation identity mismatch")
            else:
                conversation = await self._io(
                    self.conversation.open(
                        session_key=f"{state.execution_id}:{state.conversation_generation}"
                    ),
                    state,
                )
            return self._commit(
                state,
                owner,
                "conversation.attached" if state.attachment else "conversation.opened",
                conversation=conversation,
                failures=0,
                retry_at=None,
            )
        checkpoint = ExecutionCheckpoint(
            checkpoint_id=str(uuid4()),
            execution_id=state.execution_id,
            roadmap_revision=roadmap.revision,
            state_revision=state.revision,
            created_at=utc_now(),
            summary=state.progress_summary or state.diagnostic or "Project initialized",
            current_milestones=(milestone,),
            unresolved_criteria=unresolved,
            decisions=state.decisions,
            active_blockers=state.blockers,
            pending_dependencies=state.dependencies,
            evidence_ids=tuple(e.evidence_id for e in self.store.evidence(state.execution_id))[
                -10:
            ],
            next_task_ids=(state.task_id,) if state.task_id else (),
        )
        try:
            context = make_context_package(
                roadmap,
                checkpoint,
                package_id=str(uuid4()),
                objective_id=milestone.objective_id,
                milestone_id=milestone.milestone_id,
                max_bytes=self.context_max_bytes,
            )
            kind = EventKind(state.next_event)
            detail = (
                "Authorization policy (data): "
                + state.policy.model_dump_json()
                + ". Do not deploy, perform destructive operations, spend money, or "
                "change scope without explicit authorization."
            )
            if state.event_detail:
                detail += "\nEvent detail: " + state.event_detail
            event = PromptEvent(kind, state.event_verification, detail)
            request_id = str(uuid4())
            ranked = self.prioritizer.prioritize(context)
            task_id = state.task_id or (ranked[0].task_id if ranked else None)
            prompt = self.prompts.generate(
                context, request_id=request_id, task_id=task_id, event=event
            )
        except ValueError as exc:
            return self._pause(state, owner, f"Cannot construct bounded prompt: {str(exc)[:300]}")
        return self._commit(
            state,
            owner,
            "submission.prepared",
            phase=Phase.SUBMITTING,
            prompt=prompt,
            task_id=task_id,
            event_detail="",
            receipt=None,
            submission_attempts=0,
            generation_deadline=None,
            diagnostic="Prompt intent persisted",
        )

    def _rollover_intent(self, state, reason, interrupted_request_id=None):
        if not state.conversation:
            raise ValueError("Rollover requires a predecessor")
        return Rollover(
            predecessor=state.conversation,
            generation=state.conversation_generation + 1,
            reason=reason,
            interrupted_request_id=interrupted_request_id,
            verification_deadline=self.now()
            + timedelta(seconds=state.retries.github_timeout_seconds),
        )

    async def _rollover(self, state, owner, roadmap, milestone, unresolved):
        rollover = state.rollover
        if rollover.stage == RolloverStage.ABORTED:
            return self._commit(
                state,
                owner,
                "rollover.requested",
                rollover=self._rollover_intent(
                    state, rollover.reason, rollover.interrupted_request_id
                ),
            )
        if rollover.stage == RolloverStage.REQUESTED:
            return self._commit(
                state,
                owner,
                "rollover.opening",
                rollover=rollover.model_copy(update={"stage": RolloverStage.OPENING}),
            )
        if rollover.stage != RolloverStage.OPENING:
            return self._pause(state, owner, "Invalid rollover phase")
        if not rollover.successor:
            # The key is durable before I/O. Providers must recover the same conversation
            # after a crash or a lost acknowledgement.
            successor = await self._io(
                self.conversation.open(session_key=f"{state.execution_id}:{rollover.generation}"),
                state,
            )
            if successor.conversation_id == rollover.predecessor.conversation_id:
                return self._pause(state, owner, "Successor matches predecessor")
            return self._commit(
                state,
                owner,
                "rollover.opened",
                rollover=rollover.model_copy(update={"successor": successor}),
            )

        repositories = set(state.policy.rollover_repositories)
        repositories.update(
            r for rule in state.policy.evidence_rules.values() for r in rule.repositories
        )
        if not repositories:
            return self._pause(state, owner, "Configure authorized rollover repositories")
        snapshots = []
        for repository in sorted(repositories):
            try:
                snapshot = await self._io(self.github.snapshot(repository), state)
                age = (self.now() - snapshot.observed_at).total_seconds()
                if snapshot.repository.casefold() != repository.casefold() or not (
                    -30 <= age <= state.retries.observation_max_age_seconds
                ):
                    raise ValueError("Repository snapshot identity or timestamp mismatch")
            except (ValueError, KeyError) as exc:
                return self._pause(state, owner, f"Rollover repository verification failed: {exc}")
            snapshots.append(snapshot)

        # Refresh independently verified evidence immediately before preparing handover.
        refreshed = []
        pending = tuple(dict.fromkeys((*state.dependencies, *state.deferred_dependencies)))
        dependencies = tuple(
            dict.fromkeys(
                (
                    *(
                        r.dependency
                        for r in state.results
                        if r.verification.outcome == CheckStatus.SUCCESS
                    ),
                    *pending,
                )
            )
        )
        for dependency in dependencies:
            try:
                observation = await self._io(self.github.observe(dependency), state)
                verification = await self._verified(
                    dependency, observation, state.retries.observation_max_age_seconds
                )
            except (ValueError, KeyError) as exc:
                return self._pause(state, owner, f"Rollover evidence invalid: {str(exc)[:200]}")
            if verification.outcome not in TERMINAL:
                if rollover.verification_deadline and self.now() >= rollover.verification_deadline:
                    return self._pause(state, owner, "Rollover verification deadline expired")
                return self._commit(
                    state,
                    owner,
                    "rollover.verification.pending",
                    retry_at=self._retry_time(state, 1),
                    diagnostic="Waiting for current GitHub evidence before handover",
                )
            refreshed.append(
                DependencyResult(
                    dependency=dependency, observation=observation, verification=verification
                )
            )
        failed = next((r for r in refreshed if r.verification.outcome in FAILURE), None)
        if failed:
            kind, verification = self._route(failed)
            state = _updated(state, next_event=kind.value, event_verification=verification)
        refreshed_by_id = {r.dependency: r for r in refreshed}
        results = tuple(refreshed_by_id.get(r.dependency, r) for r in state.results)
        checkpoint = ExecutionCheckpoint(
            checkpoint_id=str(uuid4()),
            execution_id=state.execution_id,
            roadmap_revision=roadmap.revision,
            state_revision=state.revision,
            created_at=self.now(),
            summary=(state.progress_summary or state.diagnostic or "Development handover")[:1024],
            current_milestones=(milestone,),
            unresolved_criteria=unresolved,
            decisions=state.decisions,
            active_blockers=state.blockers,
            pending_dependencies=pending,
            evidence_ids=tuple(e.evidence_id for e in self.store.evidence(state.execution_id))[
                -10:
            ],
            next_task_ids=(state.task_id,) if state.task_id else (),
        )
        request_id = str(uuid4())
        try:
            package = build_handover(
                roadmap,
                checkpoint,
                package_id=str(uuid4()),
                request_id=request_id,
                max_bytes=self.context_max_bytes,
                evidence=self.store.evidence(state.execution_id),
                snapshots=tuple(snapshots),
                original_objectives=self.store.original_objectives(state.product),
                operating_instructions=(
                    f"Authorization: {state.policy.model_dump_json()}. "
                    f"Next event: {state.next_event}. "
                    + (
                        f"Verification: {state.event_verification.model_dump_json()}. "
                        if state.event_verification
                        else ""
                    )
                ),
            )
            prompt = make_handoff_prompt(
                request_id,
                package,
                "Continue development using this verified handover.",
                objective_id=milestone.objective_id,
                milestone_id=milestone.milestone_id,
            ).model_copy(
                update={
                    "task_id": state.task_id,
                    "outstanding_criterion_ids": tuple(c.criterion_id for c in unresolved),
                }
            )
        except ValueError as exc:
            return self._pause(state, owner, f"Cannot construct bounded handover: {str(exc)[:300]}")
        return self._commit(
            state,
            owner,
            "rollover.handover.prepared",
            conversation=rollover.successor,
            conversation_generation=rollover.generation,
            rollover=rollover.model_copy(
                update={
                    "stage": RolloverStage.HANDOVER,
                    "package": package,
                    "request_id": request_id,
                }
            ),
            phase=Phase.SUBMITTING,
            prompt=prompt,
            receipt=None,
            results=results,
            submission_attempts=0,
            reconciliations=0,
            corrections=0,
            retry_at=None,
            diagnostic="Successor handover intent persisted",
        )

    async def _submit(self, state, owner):
        if not state.conversation or not state.prompt:
            return self._pause(state, owner, "Missing durable submission intent")
        cid, prompt = state.conversation.conversation_id, state.prompt
        # A persisted definitive non-submission can be used after its delay. The
        # attempt write clears it before I/O, so a crash during submit reconciles.
        if (
            state.receipt
            and state.receipt.certainty == SubmissionCertainty.NOT_SUBMITTED
            and state.retry_at is not None
        ):
            receipt = state.receipt
        else:
            receipt = await self._io(self.conversation.reconcile(cid, prompt.request_id), state)
        if receipt.conversation_id != cid or receipt.request_id != prompt.request_id:
            return self._pause(state, owner, "Mismatched reconciliation")
        submitted = receipt.certainty == SubmissionCertainty.NOT_SUBMITTED
        if submitted:
            if receipt.failure and not receipt.failure.retryable:
                raise ProviderError(receipt.failure)
            attempts = state.submission_attempts or max(
                state.reconciliations,
                1
                if state.receipt and state.receipt.certainty == SubmissionCertainty.UNCERTAIN
                else 0,
            )
            # A confirmed non-submission may still carry a provider retry restriction.
            # Persist it once per receipt so the same hint does not restart the delay.
            retry_after = receipt.failure.retry_after_seconds if receipt.failure else None
            if attempts >= state.retries.reconciliation:
                return self._commit(
                    state,
                    owner,
                    "submission.paused",
                    receipt=receipt,
                    control=Control.PAUSED,
                    retry_at=(
                        self._retry_time(state, attempts, retry_after)
                        if retry_after and state.receipt != receipt
                        else state.retry_at
                    ),
                    diagnostic="Submission attempt budget exhausted",
                )
            if retry_after and (state.receipt != receipt or state.retry_at is None):
                return self._commit(
                    state,
                    owner,
                    "submission.deferred",
                    receipt=receipt,
                    control=(
                        Control.PAUSED
                        if retry_after > state.retries.retry_max_seconds
                        else Control.ACTIVE
                    ),
                    retry_at=self._retry_time(state, state.submission_attempts + 1, retry_after),
                    diagnostic="Provider requested a submission retry delay",
                )
            # Persist before I/O, including when the acknowledgement may be lost.
            state = self._commit(
                state,
                owner,
                "submission.attempt",
                submission_attempts=attempts + 1,
                receipt=None,
                retry_at=None,
                diagnostic="Submitting persisted request",
            )
            try:
                receipt = await self._io(
                    self.conversation.submit(cid, prompt), state, submitting=True
                )
            except ProviderError as exc:
                if exc.failure.submission != SubmissionCertainty.UNCERTAIN:
                    raise
                receipt = SubmissionReceipt(
                    conversation_id=cid,
                    request_id=prompt.request_id,
                    certainty=SubmissionCertainty.UNCERTAIN,
                    failure=exc.failure,
                )
        if receipt.conversation_id != cid or receipt.request_id != prompt.request_id:
            return self._pause(state, owner, "Mismatched submission receipt")
        if receipt.certainty == SubmissionCertainty.ACCEPTED:
            return self._commit(
                state,
                owner,
                "submission.accepted",
                phase=Phase.GENERATING,
                receipt=receipt,
                reconciliations=0,
                failures=0,
                generation_polls=0,
                generation_deadline=self.now()
                + timedelta(seconds=state.retries.generation_timeout_seconds),
                retry_at=None,
            )
        if receipt.failure and receipt.certainty == SubmissionCertainty.NOT_SUBMITTED:
            if not receipt.failure.retryable:
                return self._commit(
                    state,
                    owner,
                    "submission.paused",
                    receipt=receipt,
                    control=Control.PAUSED,
                    diagnostic="Submission rejected by provider",
                )
            retry_after = receipt.failure.retry_after_seconds
            return self._commit(
                state,
                owner,
                "submission.deferred",
                receipt=receipt,
                control=(
                    Control.PAUSED
                    if retry_after is not None and retry_after > state.retries.retry_max_seconds
                    else Control.ACTIVE
                ),
                retry_at=self._retry_time(state, state.submission_attempts, retry_after),
                diagnostic="Submission rejected; retry requires reconciliation",
            )
        if receipt.failure and not receipt.failure.retryable:
            return self._commit(
                state,
                owner,
                "submission.paused",
                receipt=receipt,
                control=Control.PAUSED,
                diagnostic="Submission requires provider intervention; reconcile before resuming",
            )
        if receipt.failure and receipt.failure.retry_after_seconds is not None:
            if receipt.failure.retry_after_seconds > state.retries.retry_max_seconds:
                return self._commit(
                    state,
                    owner,
                    "submission.paused",
                    receipt=receipt,
                    control=Control.PAUSED,
                    retry_at=self.now() + timedelta(seconds=receipt.failure.retry_after_seconds),
                    diagnostic="Provider retry delay exceeds configured budget",
                )
        attempts = state.reconciliations + (
            0 if submitted and receipt.certainty == SubmissionCertainty.UNCERTAIN else 1
        )
        if attempts >= state.retries.reconciliation:
            return self._pause(
                state, owner, "Submission remains unresolved; reconcile before resuming"
            )
        return self._commit(
            state,
            owner,
            "submission.uncertain",
            receipt=receipt,
            reconciliations=attempts,
            retry_at=self._retry_time(
                state,
                attempts + 1,
                receipt.failure.retry_after_seconds if receipt.failure else None,
            ),
            diagnostic="Awaiting submission reconciliation",
        )

    async def _retrieve(self, state, owner):
        if not state.conversation or not state.prompt:
            return self._pause(state, owner, "Missing pending request")
        if not state.generation_deadline:
            checkpoint = self.store.checkpoint(state.checkpoint_id) if state.checkpoint_id else None
            start = checkpoint.created_at if checkpoint else self.now()
            return self._commit(
                state,
                owner,
                "generation.deadline.initialized",
                generation_deadline=start
                + timedelta(seconds=state.retries.generation_timeout_seconds),
            )
        if state.generation_deadline and self.now() >= state.generation_deadline:
            return self._pause(state, owner, "Conversation generation deadline expired")
        response = await self._io(
            self.conversation.retrieve(state.conversation.conversation_id, state.prompt.request_id),
            state,
        )
        if (response.conversation_id, response.request_id) != (
            state.conversation.conversation_id,
            state.prompt.request_id,
        ):
            return self._pause(state, owner, "Mismatched conversational response")
        if response.status == ResponseStatus.RUNNING:
            if state.failures or state.retry_at:
                return self._commit(state, owner, "generation.pending", failures=0, retry_at=None)
            return state
        if response.status == ResponseStatus.FAILED:
            failure = response.failure
            if failure and failure.code in (
                FailureCode.CONTEXT_EXHAUSTED,
                FailureCode.CONVERSATION_INACCESSIBLE,
            ):
                resolution = await self._io(
                    self.conversation.resolve_request(
                        state.conversation.conversation_id, state.prompt.request_id
                    ),
                    state,
                )
                if (resolution.conversation_id, resolution.request_id) != (
                    state.conversation.conversation_id,
                    state.prompt.request_id,
                ):
                    return self._pause(state, owner, "Mismatched request resolution")
                if resolution.status == RequestResolutionStatus.COMPLETED:
                    response = resolution.response
                elif resolution.status == RequestResolutionStatus.TERMINATED:
                    failures = state.rollover_failures + 1
                    if failures >= state.retries.failures:
                        return self._pause(state, owner, "Conversation rollover budget exhausted")
                    if state.rollover and state.rollover.stage == RolloverStage.HANDOVER:
                        return self._commit(
                            state,
                            owner,
                            "rollover.aborted",
                            rollover=state.rollover.model_copy(
                                update={
                                    "stage": RolloverStage.ABORTED,
                                    "reason": failure.code.value,
                                    "interrupted_request_id": state.prompt.request_id,
                                }
                            ),
                            rollover_failures=failures,
                            phase=Phase.READY,
                            prompt=None,
                            receipt=None,
                            retry_at=None,
                            generation_deadline=None,
                            diagnostic="Handover request confirmed terminated",
                        )
                    return self._commit(
                        state,
                        owner,
                        "rollover.requested",
                        rollover=self._rollover_intent(
                            state, failure.code.value, state.prompt.request_id
                        ),
                        rollover_failures=failures,
                        phase=Phase.READY,
                        prompt=None,
                        receipt=None,
                        retry_at=None,
                        generation_deadline=None,
                        diagnostic="Request confirmed terminated before rollover",
                    )
                elif resolution.status == RequestResolutionStatus.PENDING:
                    return self._commit(
                        state,
                        owner,
                        "request.recovery.pending",
                        retry_at=self._retry_time(state, 1),
                        diagnostic="Waiting for outstanding request resolution",
                    )
                else:
                    return self._pause(
                        state,
                        owner,
                        "Outstanding request outcome unknown; reconcile before rollover",
                    )
            elif failure and failure.code == FailureCode.INVALID_RESPONSE and response.text:
                pass  # The transport recovered raw text. D1 can request a corrected footer.
            elif failure:
                raise ProviderError(failure)
            else:
                return self._pause(state, owner, "Generation failed without failure details")
        state = _updated(state, failures=0, retry_at=None)
        from .contracts.response_protocol import format_agent_message

        message = (
            format_agent_message(response.text, response.report)
            if response.report
            else response.text
        )
        attempt = self.validator.validate_or_correct(
            message,
            conversation_id=state.conversation.conversation_id,
            prompt=state.prompt,
            correction_request_id=str(uuid4()),
            attempt=state.corrections + 1,
        )
        if not attempt.response:
            if not attempt.correction or state.corrections >= state.retries.corrections:
                return self._pause(state, owner, "Response correction budget exhausted")
            return self._commit(
                state,
                owner,
                "response.correction",
                phase=Phase.SUBMITTING,
                prompt=attempt.correction,
                receipt=None,
                corrections=state.corrections + 1,
                reconciliations=0,
                submission_attempts=0,
                generation_deadline=None,
                retry_at=None,
            )
        report = attempt.response.report
        if not report:
            return self._pause(state, owner, "Validated response lacks report")
        if state.rollover and state.rollover.stage == RolloverStage.HANDOVER:
            state = _updated(
                state,
                rollover=state.rollover.model_copy(update={"stage": RolloverStage.COMPLETE}),
                rollover_failures=0,
            )
        if report.state in (AgentState.BLOCKED, AgentState.FAILED):
            return self._commit(
                state,
                owner,
                "response.blocked",
                control=Control.PAUSED,
                report=report,
                blockers=report.blockers,
                diagnostic="Agent reported a blocker",
            )
        if report.context_update:
            decisions = {d.decision_id: d for d in state.decisions}
            for decision in report.context_update.decisions:
                if (
                    decision.decision_id in decisions
                    and decisions[decision.decision_id] != decision
                ):
                    return self._pause(state, owner, "Conflicting architectural decision")
                decisions[decision.decision_id] = decision
            resolved = set(report.context_update.resolved_blocker_ids)
            state = _updated(
                state,
                decisions=tuple(decisions.values()),
                progress_summary=report.context_update.progress_summary[:1024],
                blockers=tuple(b for b in state.blockers if b.blocker_id not in resolved),
            )
        proposals = {t.task_id: t for t in state.proposed_tasks}
        for task in report.next_tasks:
            previous = proposals.get(task.task_id)
            if previous and (
                previous.objective_id,
                previous.milestone_id,
                previous.criterion_ids,
            ) != (task.objective_id, task.milestone_id, task.criterion_ids):
                return self._pause(state, owner, "Conflicting proposed task identity")
            proposals[task.task_id] = task
        state = _updated(state, proposed_tasks=tuple(proposals.values()))
        candidates = (*state.candidate_evidence, *report.evidence)
        deps = [*state.deferred_dependencies, *report.github_dependencies]
        for pr in report.pull_requests:
            target = GitHubTarget(repository=pr.repository, pull_request=pr.number)
            known = any(
                isinstance(r.dependency, PullRequestChecks)
                and r.dependency.target == target
                and (not pr.head_sha or r.observation.pull_request.head_sha == pr.head_sha)
                and r.verification.outcome == CheckStatus.SUCCESS
                for r in state.results
                if r.observation.pull_request
            )
            # A post-merge response may cite the verified merge commit alongside
            # its PR. The merge commit is never a PR head or a new CI selector.
            # Reuse only independently verified evidence for this exact PR.
            if not known and state.next_event == EventKind.POST_MERGE_SUCCEEDED.value:
                known = any(
                    isinstance(r.dependency, PostMergeValidation)
                    and r.dependency.target == target
                    and r.verification.outcome == CheckStatus.SUCCESS
                    and r.observation.pull_request
                    and r.observation.pull_request.state == PullRequestState.MERGED
                    and pr.head_sha
                    in (
                        None,
                        r.observation.pull_request.head_sha,
                        r.observation.pull_request.merge_commit,
                    )
                    for r in state.results
                )
            if not known and not any(
                isinstance(d, (PullRequestChecks, PostMergeValidation)) and d.target == target
                for d in deps
            ):
                deps.append(PullRequestChecks(target=target, head_sha=pr.head_sha))
        deps = [
            d.model_copy(
                update={
                    "required_checks": tuple(
                        dict.fromkeys((*d.required_checks, *state.policy.post_merge_checks))
                    ),
                    "workflow_ids": tuple(
                        dict.fromkeys((*d.workflow_ids, *state.policy.post_merge_workflows))
                    ),
                }
            )
            if isinstance(d, PostMergeValidation)
            else d
            for d in deps
        ]
        # A successful PR review must be followed by verified merge and post-merge checks.
        if state.next_event == EventKind.CI_SUCCEEDED.value:
            ver = state.event_verification
            if ver and isinstance(ver.dependency, PullRequestChecks):
                target = ver.dependency.target
                if not state.policy.merge:
                    return self._pause(state, owner, "Merge authorization required")
                deps.append(
                    PostMergeValidation(
                        target=target,
                        required_checks=state.policy.post_merge_checks,
                        workflow_ids=state.policy.post_merge_workflows,
                    )
                )
        if state.followups:
            verification, *remaining = state.followups
            dep = verification.dependency
            if isinstance(dep, PullRequestChecks) and not state.policy.merge:
                return self._pause(
                    state, owner, "Merge authorization required before PR progression"
                )
            kind = (
                EventKind.POST_MERGE_SUCCEEDED
                if isinstance(dep, PostMergeValidation)
                else EventKind.CI_SUCCEEDED
            )
            return self._commit(
                state,
                owner,
                "github.followup",
                phase=Phase.READY,
                report=report,
                candidate_evidence=candidates,
                followups=tuple(remaining),
                deferred_dependencies=tuple(dict.fromkeys(deps)),
                next_event=kind.value,
                event_verification=verification,
                prompt=None,
                receipt=None,
                corrections=0,
            )
        deps = list(dict.fromkeys(deps))
        if deps:
            previous = {r.dependency: r for r in state.results}
            refreshed = []
            for dep in deps:
                prior = previous.get(dep)
                if prior:
                    # Remediation may reuse a PR selector. Establish the new head
                    # independently and pin it before registering another wait.
                    if not (
                        isinstance(dep, PullRequestChecks)
                        and state.next_event == EventKind.CI_FAILED.value
                        and prior.verification.outcome in FAILURE
                        and prior.observation.pull_request
                    ):
                        return self._pause(
                            state, owner, "Repeated dependency requires a new execution identity"
                        )
                    # Discover the current head without asserting the old pin.
                    # Verify the selector and then pin the independently observed SHA.
                    discovery = dep.model_copy(update={"head_sha": None})
                    observation = await self._io(self.github.observe(discovery), state)
                    await self._verified(
                        discovery, observation, state.retries.observation_max_age_seconds
                    )
                    pr = observation.pull_request
                    if (
                        not pr
                        or pr.state != PullRequestState.OPEN
                        or not pr.head_sha
                        or pr.head_sha == prior.observation.pull_request.head_sha
                    ):
                        return self._pause(
                            state, owner, "Remediation requires a verified new PR head"
                        )
                    dep = dep.model_copy(update={"head_sha": pr.head_sha})
                    if dep in previous:
                        return self._pause(state, owner, "Remediation head was already observed")
                refreshed.append(dep)
            deps = list(dict.fromkeys(refreshed))
            cycles = state.stagnant_cycles + int(bool(report.github_dependencies))
            if cycles >= state.retries.no_progress:
                return self._pause(
                    state, owner, "Repeated dependency cycles without verified progress"
                )
            return self._commit(
                state,
                owner,
                "dependencies.registered",
                phase=Phase.MONITORING,
                report=report,
                dependencies=tuple(deps),
                dependency_deadlines={
                    dep.model_dump_json(): state.dependency_deadlines.get(
                        dep.model_dump_json(),
                        self.now() + timedelta(seconds=state.retries.github_timeout_seconds),
                    )
                    for dep in deps
                },
                candidate_evidence=candidates,
                deferred_dependencies=(),
                corrections=0,
                stagnant_cycles=cycles,
                receipt=None,
                retry_at=None,
                diagnostic="Waiting for GitHub verification",
            )
        return await self._advance(state, owner, report, candidates)

    async def _verified(self, dependency, observation, max_age_seconds):
        observation = GitHubObservation.model_validate(observation.model_dump())
        if observation.dependency != dependency:
            raise ValueError("Observation does not match registered dependency")
        age = (self.now() - observation.observed_at).total_seconds()
        if age > max_age_seconds or age < -30:
            raise ValueError("GitHub observation is stale or has an invalid timestamp")
        verification = self.verifier.verify(dependency, observation)
        if verification.dependency != dependency:
            raise ValueError("Verifier returned a different dependency")
        if verification.outcome == CheckStatus.SUCCESS:
            pr = observation.pull_request
            if isinstance(dependency, PostMergeValidation):
                if (
                    not pr
                    or pr.state != PullRequestState.MERGED
                    or pr.merge_status != MergeStatus.MERGED
                    or not pr.merge_commit
                ):
                    raise ValueError("Post-merge success requires a verified merge commit")
            if isinstance(dependency, PullRequestChecks) and (not pr or not pr.head_sha):
                raise ValueError("PR success requires a current head")
        return verification

    async def _monitor(self, state, owner, *, incoming=None, event_id=None):
        if any(d.model_dump_json() not in state.dependency_deadlines for d in state.dependencies):
            checkpoint = self.store.checkpoint(state.checkpoint_id) if state.checkpoint_id else None
            start = checkpoint.created_at if checkpoint else self.now()
            deadlines = dict(state.dependency_deadlines)
            for dep in state.dependencies:
                deadlines.setdefault(
                    dep.model_dump_json(),
                    start + timedelta(seconds=state.retries.github_timeout_seconds),
                )
            return self._commit(
                state,
                owner,
                "github.deadlines.initialized",
                dependency_deadlines=deadlines,
                event_id=event_id,
            )
        observations = []
        results = []
        expired = None
        try:
            for dependency in state.dependencies:
                observation = (
                    incoming
                    if incoming and incoming.dependency == dependency
                    else await self._io(self.github.observe(dependency), state)
                )
                verification = await self._verified(
                    dependency, observation, state.retries.observation_max_age_seconds
                )
                observations.append((dependency, observation, verification))
                deadline = state.dependency_deadlines.get(dependency.model_dump_json())
                if verification.outcome not in TERMINAL and deadline and self.now() >= deadline:
                    expired = expired or dependency
                if verification.outcome in TERMINAL:
                    results.append(
                        DependencyResult(
                            dependency=dependency,
                            observation=observation,
                            verification=verification,
                        )
                    )
                    if verification.outcome in FAILURE:
                        break
        except (ValueError, KeyError) as exc:
            return self._pause(state, owner, f"Invalid GitHub evidence: {str(exc)[:300]}")
        if expired and not any(r.verification.outcome in FAILURE for r in results):
            return self._dependency_deadline(state, owner, expired, event_id)
        signature = tuple(
            hashlib.sha256(
                (dep.model_dump_json() + ver.model_dump_json(exclude={"evaluated_at"})).encode()
            ).hexdigest()
            for dep, _, ver in observations
        )
        if not any(r.verification.outcome in FAILURE for r in results) and len(results) != len(
            state.dependencies
        ):
            uncertain = any(
                ver.outcome
                in (
                    CheckStatus.MISSING,
                    CheckStatus.UNCERTAIN,
                    CheckStatus.NEUTRAL,
                    CheckStatus.SKIPPED,
                )
                for _, _, ver in observations
            )
            failures = state.failures + 1 if uncertain else 0
            if failures >= state.retries.failures:
                return self._pause(state, owner, "GitHub evidence remains missing or uncertain")
            if signature == state.observation_signatures and not event_id and not uncertain:
                return state
            return self._commit(
                state,
                owner,
                "github.observed",
                event_id=event_id,
                observation_signatures=signature,
                failures=failures,
                diagnostic="Waiting for independently verified GitHub outcomes",
            )
        if not results:
            return self._pause(state, owner, "No registered dependencies")
        # Failures take precedence. Remaining dependencies are rechecked after remediation.
        failed = [r for r in results if r.verification.outcome in FAILURE]
        selected = failed[0] if failed else results[0]
        ordered = [selected] + [r for r in results if r is not selected]
        try:
            routes = [self._route(r) for r in ordered]
        except ValueError as exc:
            return self._pause(state, owner, str(exc))
        kind, verification = routes[0]
        if (
            kind == EventKind.CI_SUCCEEDED
            and isinstance(verification.dependency, PullRequestChecks)
            and not state.policy.merge
        ):
            return self._pause(state, owner, "Merge authorization required before PR progression")
        accumulated = {r.dependency.model_dump_json(): r for r in (*state.results, *results)}
        attempts = state.github_failures + 1 if failed else 0
        if attempts >= state.retries.failures:
            return self._pause(state, owner, "GitHub remediation budget exhausted")
        # Successful outcomes each receive their own follow-up. After a failure,
        # re-observe the remaining dependencies following the corrective response.
        followups = tuple(v for _, v in routes[1:]) if not failed else ()
        deferred = (
            tuple(d for d in state.dependencies if d != selected.dependency) if failed else ()
        )
        deadlines = dict(state.dependency_deadlines)
        if not failed:
            for dep in state.dependencies:
                deadlines.pop(dep.model_dump_json(), None)
        else:
            deadlines.pop(selected.dependency.model_dump_json(), None)
        return self._commit(
            state,
            owner,
            "github.verified",
            event_id=event_id,
            phase=Phase.READY,
            dependencies=(),
            results=tuple(accumulated.values()),
            next_event=kind.value,
            event_verification=verification,
            followups=followups,
            deferred_dependencies=deferred,
            dependency_deadlines=deadlines,
            github_failures=attempts,
            failures=0,
            retry_at=None,
            observation_signatures=(),
            diagnostic=f"Verified {verification.outcome.value}: {verification.dependency.kind}",
        )

    def _dependency_deadline(self, state, owner, dependency, event_id):
        attempts = state.github_failures + 1
        if attempts >= state.retries.failures:
            return self._pause(state, owner, "GitHub waiting deadline budget exhausted")
        deadlines = dict(state.dependency_deadlines)
        deadlines.pop(dependency.model_dump_json(), None)
        return self._commit(
            state,
            owner,
            "github.deadline",
            event_id=event_id,
            phase=Phase.READY,
            dependencies=(),
            dependency_deadlines=deadlines,
            deferred_dependencies=tuple(d for d in state.dependencies if d != dependency),
            next_event=EventKind.DEPENDENCY_DEADLINE.value,
            event_verification=None,
            event_detail="Pending dependency (outcome unverified): " + dependency.model_dump_json(),
            github_failures=attempts,
            observation_signatures=(),
            diagnostic="GitHub observation deadline expired",
        )

    @staticmethod
    def _route(result):
        dep, observation, verification = result.dependency, result.observation, result.verification
        outcome = verification.outcome
        if outcome == CheckStatus.FAILURE:
            kind = (
                EventKind.POST_MERGE_FAILED
                if isinstance(dep, PostMergeValidation)
                else EventKind.CI_FAILED
            )
        elif outcome == CheckStatus.CANCELLED:
            kind = EventKind.WORKFLOW_CANCELLED
        elif outcome == CheckStatus.TIMED_OUT:
            kind = EventKind.WORKFLOW_TIMED_OUT
        elif isinstance(dep, PostMergeValidation):
            kind = EventKind.POST_MERGE_SUCCEEDED
        else:
            kind = EventKind.CI_SUCCEEDED
        if isinstance(dep, PullRequestChecks) and not dep.head_sha:
            sha = observation.pull_request.head_sha if observation.pull_request else None
            if not sha:
                raise ValueError("PR outcome has no head identity")
            dep = dep.model_copy(update={"head_sha": sha})
        if isinstance(dep, (WorkflowRun, WorkflowJob)):
            executions = observation.runs if isinstance(dep, WorkflowRun) else observation.jobs
            if len(executions) != 1:
                raise ValueError("Workflow outcome requires one verified execution")
            identity = executions[0].execution
            dep = dep.model_copy(
                update={"head_sha": identity.head_sha, "attempt": identity.attempt}
            )
        if isinstance(dep, PostMergeValidation):
            sha = observation.pull_request.merge_commit if observation.pull_request else None
            if not sha:
                raise ValueError("Post-merge outcome requires a merge commit")
            dep = dep.model_copy(update={"merge_commit": sha})
        return kind, verification.model_copy(update={"dependency": dep})

    async def handle(self, event):
        """Apply an independently verified GitHub notification once per event ID."""
        from .contracts.v1 import GitHubObserved

        if not isinstance(event.payload, GitHubObserved):
            raise ValueError("Only GitHub observations may be externally injected")
        state = self.store.load(event.execution_id)
        owner = str(uuid4())
        self.store.acquire(state.product, owner, state.retries.lease_seconds)
        heartbeat = asyncio.create_task(
            self._heartbeat(state.product, owner, state.retries.lease_seconds)
        )
        try:
            state = self.store.load(event.execution_id)
            if self.store.has_event(event.execution_id, event.event_id):
                return state
            if state.control != Control.ACTIVE or state.phase != Phase.MONITORING:
                return state
            observation = event.payload.observation
            if observation.dependency not in state.dependencies:
                raise ValueError("Event does not match an outstanding dependency")
            # Notifications wake the coordinator. Fetch current evidence before deciding.
            return await self._monitor(state, owner, event_id=event.event_id)
        finally:
            await self._release(heartbeat, state.product, owner)

    async def _advance(self, state, owner, report, candidates):
        roadmap = self.store.roadmap(state.product)
        milestone, unresolved = self._planning(state, roadmap)
        if not milestone:
            return self._commit(state, owner, "completed", phase=Phase.COMPLETE)
        allowed = {c.criterion_id for c in unresolved}
        verified_sources = set()
        verified_observations = []
        required_targets = {
            r.dependency.target
            for r in state.results
            if isinstance(r.dependency, PullRequestChecks)
        }
        verified_merges = {}
        for result in state.results:
            if result.verification.outcome == CheckStatus.SUCCESS:
                # A PR's acceptance requires its verified post-merge result.
                if isinstance(result.dependency, PullRequestChecks):
                    continue
                original_sources = dependency_sources(result.observation)
                if not isinstance(result.dependency, PostMergeValidation) and not any(
                    (e.source, e.head_sha) in original_sources for e in candidates
                ):
                    continue
                try:
                    fresh = await self._io(self.github.observe(result.dependency), state)
                    checked = await self._verified(
                        result.dependency, fresh, state.retries.observation_max_age_seconds
                    )
                except (ValueError, KeyError) as exc:
                    return self._pause(
                        state, owner, f"Evidence could not be refreshed: {str(exc)[:200]}"
                    )
                if (
                    checked.outcome == CheckStatus.SUCCESS
                    and dependency_sources(fresh) == original_sources
                    and self._same_execution(result.observation, fresh)
                ):
                    verified_sources.update(original_sources)
                    verified_observations.append(fresh)
                    if isinstance(result.dependency, PostMergeValidation):
                        verified_merges[result.dependency.target] = fresh.pull_request.merge_commit
        if not required_targets <= verified_merges.keys():
            return self._pause(state, owner, "Required post-merge validation is missing or stale")
        existing = {e.criterion_id for e in self.store.evidence(state.execution_id)}
        accepted = []
        seen_ids = {e.evidence_id for e in self.store.evidence(state.execution_id)}
        for evidence in candidates:
            if (
                evidence.result == EvidenceResult.PASSED
                and evidence.criterion_id in allowed
                and evidence.criterion_id not in existing
                and evidence.evidence_id not in seen_ids
                and self._authorized_evidence(
                    state.policy.evidence_rules.get(evidence.criterion_id),
                    evidence,
                    verified_observations,
                )
                and evidence.head_sha
                and (not required_targets or evidence.head_sha in verified_merges.values())
                and (evidence.source, evidence.head_sha) in verified_sources
            ):
                accepted.append(evidence)
                existing.add(evidence.criterion_id)
                seen_ids.add(evidence.evidence_id)
        if report.state == AgentState.COMPLETE and not allowed <= existing:
            return self._pause(state, owner, "Unsupported milestone completion claim")
        tasks = list(roadmap.tasks)
        active = {t.task_id: t for t in tasks}
        for task in state.proposed_tasks:
            # A proposal can become obsolete while its evidence is being verified.
            # Drop it only when its scope is known and every criterion is satisfied.
            if (
                task.objective_id == milestone.objective_id
                and task.milestone_id == milestone.milestone_id
                and task.criterion_ids
                and set(task.criterion_ids) <= existing
                and set(task.criterion_ids)
                <= {c.criterion_id for c in milestone.acceptance_criteria}
            ):
                continue
            if (
                task.objective_id != milestone.objective_id
                or task.milestone_id != milestone.milestone_id
                or not task.criterion_ids
                or not set(task.criterion_ids) <= allowed - existing
            ):
                return self._pause(
                    state, owner, "Proposed task is outside outstanding acceptance scope"
                )
            if task.task_id in active:
                original = active[task.task_id]
                if (task.objective_id, task.milestone_id, task.criterion_ids) != (
                    original.objective_id,
                    original.milestone_id,
                    original.criterion_ids,
                ):
                    return self._pause(state, owner, "Conflicting stable task identity")
                continue
            if task.task_id in roadmap.completed_dependency_ids or self.store.is_completed_task(
                state.product, task.task_id
            ):
                return self._pause(state, owner, "Completed tasks cannot be reopened")
            active[task.task_id] = task
            tasks.append(task)
        archive = tuple(t for t in tasks if t.criterion_ids and set(t.criterion_ids) <= existing)
        archived_ids = {t.task_id for t in archive}
        remaining = tuple(t for t in tasks if t.task_id not in archived_ids)
        referenced = {dependency for task in remaining for dependency in task.depends_on}
        known_completed = set(roadmap.completed_dependency_ids) | archived_ids
        known_completed.update(
            dependency
            for dependency in referenced - known_completed - {t.task_id for t in remaining}
            if self.store.is_completed_task(state.product, dependency)
        )
        completed = tuple(sorted(known_completed & referenced))
        changed = remaining != roadmap.tasks or completed != roadmap.completed_dependency_ids
        new_roadmap = None
        if changed:
            try:
                new_roadmap = ActiveRoadmap.model_validate(
                    {
                        **roadmap.model_dump(),
                        "revision": roadmap.revision + 1,
                        "tasks": remaining,
                        "completed_dependency_ids": completed,
                    }
                )
            except ValueError:
                return self._pause(state, owner, "Proposed task dependencies are invalid")
        current = new_roadmap or roadmap
        progressed = bool(accepted or archive)
        stagnant = 0 if progressed else state.stagnant_cycles + 1
        reassessed = False if progressed else state.reassessed_stagnation
        if stagnant >= state.retries.no_progress:
            if reassessed:
                return self._pause(state, owner, "Repeated cycles without verified progress")
            next_event = EventKind.STRATEGIC_REASSESSMENT
            reassessed = True
            stagnant = 0
        elif progressed or state.next_event == EventKind.POST_MERGE_SUCCEEDED.value:
            next_event = EventKind.STRATEGIC_REASSESSMENT
        else:
            next_event = EventKind.INITIAL
        eligible = [
            t
            for t in current.tasks
            if t.milestone_id == milestone.milestone_id
            and t.status != TaskStatus.BLOCKED
            and t.criterion_ids
            and set(t.criterion_ids) <= allowed - existing
            and set(t.depends_on) <= set(completed)
        ]
        ranks = {"high": 0, "normal": 1, "low": 2}
        eligible.sort(key=lambda t: (ranks[t.priority.value], t.task_id))
        if not eligible and not progressed and next_event != EventKind.STRATEGIC_REASSESSMENT:
            return self._pause(state, owner, "No executable task advances outstanding criteria")
        return self._finish(
            state,
            owner,
            report,
            new_roadmap,
            accepted,
            archive,
            next_event,
            eligible,
            stagnant,
            reassessed,
            progressed,
        )

    @staticmethod
    def _authorized_evidence(rule, evidence, observations):
        if not rule or not evidence.head_sha:
            return False
        for observation in observations:
            if (evidence.source, evidence.head_sha) not in dependency_sources(observation):
                continue
            dep = observation.dependency
            repository = (
                dep.target.repository
                if isinstance(dep, (PullRequestChecks, PostMergeValidation))
                else dep.repository
            )
            if repository.casefold() not in {r.casefold() for r in rule.repositories}:
                continue
            if isinstance(dep, (WorkflowRun, WorkflowJob)) and not rule.workflow_ids:
                continue
            if any(
                not (matches := [c for c in observation.checks if c.name == name])
                or any(
                    c.status != CheckStatus.SUCCESS or c.head_sha != evidence.head_sha
                    for c in matches
                )
                for name in rule.checks
            ):
                continue
            if rule.workflow_ids and not any(
                run.workflow_id in rule.workflow_ids
                and run.status == CheckStatus.SUCCESS
                and run.execution.head_sha == evidence.head_sha
                and (
                    not isinstance(dep, (WorkflowRun, WorkflowJob))
                    or (
                        run.execution.run_id == dep.run_id
                        and (not dep.attempt or run.execution.attempt == dep.attempt)
                    )
                )
                for run in observation.runs
            ):
                continue
            return True
        return False

    @staticmethod
    def _same_execution(previous, current):
        def identities(observation):
            return {
                (
                    item.execution.repository,
                    item.execution.run_id,
                    item.execution.attempt,
                    item.execution.head_sha,
                )
                for item in (*observation.runs, *observation.jobs)
            }

        return identities(previous) == identities(current)

    def _finish(
        self,
        state,
        owner,
        report,
        roadmap,
        accepted,
        archive,
        next_event,
        eligible,
        stagnant,
        reassessed,
        progressed,
    ):
        return self._commit(
            state,
            owner,
            "roadmap.verified" if progressed else "response.processed",
            roadmap=roadmap,
            evidence=tuple(accepted),
            archive=archive,
            phase=Phase.READY,
            next_event=next_event.value,
            event_verification=None,
            task_id=eligible[0].task_id if eligible else None,
            prompt=None,
            receipt=None,
            report=report,
            candidate_evidence=(),
            proposed_tasks=(),
            results=() if progressed else state.results,
            stagnant_cycles=stagnant,
            reassessed_stagnation=reassessed,
            corrections=0,
            diagnostic="Verified progress" if progressed else "Response processed",
            rollover=(
                self._rollover_intent(state, "agent_requested")
                if report.next_action == NextAction.ROLLOVER
                else state.rollover
            ),
        )

    async def run(self, execution_id: str, *, interval: float = 5, max_steps: int | None = None):
        import asyncio

        if interval < 0 or (max_steps is not None and max_steps < 1):
            raise ValueError("invalid run limits")
        steps = 0
        while True:
            state = await self.tick(execution_id)
            steps += 1
            if state.control != Control.ACTIVE or state.phase == Phase.COMPLETE:
                return state
            if max_steps is not None and steps >= max_steps:
                return state
            delay = max(0, (state.retry_at - self.now()).total_seconds()) if state.retry_at else 0
            await asyncio.sleep(max(interval, delay))
