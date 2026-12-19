"""Adapter for the shared D0 ExecutionCoordinator boundary."""

from .contracts.base_v1 import utc_now
from .contracts.roadmap_v1 import ActiveRoadmap, ContextPackage
from .contracts.v1 import ConversationReference, ExecutionState, ExecutionStatus, OrchestrationEvent
from .engine import Engine
from .engine_models import AuthorizationPolicy, Control, EngineState, Phase, RetryPolicy


def execution_view(state: EngineState) -> ExecutionState:
    if state.control == Control.STOPPED:
        status = ExecutionStatus.CANCELLED
    elif state.control == Control.PAUSED:
        status = ExecutionStatus.WAITING
    elif state.phase == Phase.COMPLETE:
        status = ExecutionStatus.COMPLETED
    elif state.phase == Phase.MONITORING:
        status = ExecutionStatus.WAITING
    else:
        status = ExecutionStatus.RUNNING
    return ExecutionState(
        execution_id=state.execution_id,
        revision=state.revision,
        status=status,
        conversation_id=state.conversation.conversation_id if state.conversation else None,
        pending_request_id=state.prompt.request_id if state.prompt else None,
        pending_prompt=state.prompt,
        pending_submission=state.receipt,
        checkpoint_id=state.checkpoint_id,
        context_package_id=state.prompt.context_package_id if state.prompt else None,
        updated_at=utc_now(),
    )


class CoordinatorAdapter:
    """Expose the durable engine through the shared asynchronous coordinator protocol."""

    def __init__(
        self,
        engine: Engine,
        roadmap: ActiveRoadmap,
        *,
        policy: AuthorizationPolicy | None = None,
        retries: RetryPolicy | None = None,
    ):
        self.engine = engine
        self.roadmap = roadmap
        self.policy = policy
        self.retries = retries

    async def start(self, state: ExecutionState, context: ContextPackage) -> ExecutionState:
        if (
            state.revision != 0
            or state.status != ExecutionStatus.NEW
            or state.execution_id != context.execution_id
            or context.checkpoint.roadmap_revision != self.roadmap.revision
        ):
            raise ValueError("Invalid initial execution context")
        return execution_view(
            self.engine.initialize(
                state.execution_id,
                self.roadmap,
                policy=self.policy,
                retries=self.retries,
                attachment=ConversationReference(conversation_id=state.conversation_id)
                if state.conversation_id
                else None,
            )
        )

    async def resume(self, execution_id: str) -> ExecutionState:
        state = self.engine.store.load(execution_id)
        if state.control == Control.PAUSED:
            state = self.engine.resume(execution_id)
        return execution_view(await self.engine.tick(state.execution_id))

    async def handle(self, event: OrchestrationEvent) -> ExecutionState:
        return execution_view(await self.engine.handle(event))

    async def cancel(self, execution_id: str) -> ExecutionState:
        return execution_view(self.engine.stop(execution_id))
