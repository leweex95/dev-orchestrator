"""Build a prompt containing a bounded, validated rollover package."""

from .contracts.roadmap_v1 import ContextPackage
from .contracts.v1 import Prompt


def make_handoff_prompt(request_id: str, package: ContextPackage, instruction: str) -> Prompt:
    """Include the full package so the new conversation can recover its context."""
    return Prompt(
        request_id=request_id,
        context_package_id=package.package_id,
        text=f"{instruction}\n\nDevelopment context package (JSON):\n{package.model_dump_json()}",
    )
