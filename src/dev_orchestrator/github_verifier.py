"""Pure, fail-closed evaluation of independently obtained GitHub observations."""

from .contracts.base_v1 import utc_now
from .contracts.github_v1 import (
    CheckStatus,
    GitHubDependency,
    GitHubObservation,
    MergeStatus,
    PostMergeValidation,
    PullRequestChecks,
    PullRequestState,
    WorkflowJob,
    WorkflowRun,
)
from .contracts.verification import GitHubVerification

FAILURES = (
    CheckStatus.FAILURE,
    CheckStatus.TIMED_OUT,
    CheckStatus.CANCELLED,
)


def combine(statuses: list[CheckStatus]) -> CheckStatus:
    """Only explicit success counts. Failures take precedence over unfinished work."""
    for status in (
        *FAILURES,
        CheckStatus.UNCERTAIN,
        CheckStatus.MISSING,
        CheckStatus.RUNNING,
        CheckStatus.PENDING,
    ):
        if status in statuses:
            return status
    if statuses and all(status == CheckStatus.SUCCESS for status in statuses):
        return CheckStatus.SUCCESS
    return CheckStatus.UNCERTAIN if statuses else CheckStatus.MISSING


class DeterministicGitHubVerifier:
    def verify(
        self, dependency: GitHubDependency, observation: GitHubObservation
    ) -> GitHubVerification:
        reasons: list[str] = []
        unmet: list[str] = []

        def result(status: CheckStatus) -> GitHubVerification:
            return GitHubVerification(
                dependency=dependency,
                outcome=status,
                evaluated_at=utc_now(),
                unmet_checks=tuple(unmet),
                reasons=tuple(reasons),
            )

        # Revalidate even objects constructed with model_copy/model_construct.
        try:
            observation = GitHubObservation.model_validate(observation.model_dump())
        except ValueError:
            reasons.append("invalid_observation")
            return result(CheckStatus.UNCERTAIN)
        if observation.dependency != dependency:
            reasons.append("dependency_mismatch")
            return result(CheckStatus.UNCERTAIN)
        if observation.outcome in (CheckStatus.MISSING, CheckStatus.UNCERTAIN) and not (
            observation.pull_request or observation.runs or observation.jobs
        ):
            reasons.append("source_" + observation.outcome.value)
            return result(observation.outcome)

        statuses: list[CheckStatus] = []
        if isinstance(dependency, (PullRequestChecks, PostMergeValidation)):
            pr = observation.pull_request
            if not pr or not pr.head_sha:
                reasons.append("missing_pr_identity")
                return result(CheckStatus.MISSING)
            if isinstance(dependency, PostMergeValidation):
                if pr.state != PullRequestState.MERGED or pr.merge_status != MergeStatus.MERGED:
                    reasons.append("merge_unverified")
                    return result(
                        CheckStatus.PENDING
                        if pr.state == PullRequestState.OPEN
                        else CheckStatus.UNCERTAIN
                    )
                sha = pr.merge_commit
            else:
                sha = pr.head_sha
            if not sha:
                reasons.append("missing_commit")
                return result(CheckStatus.MISSING)
            required = set(dependency.required_checks)
            if isinstance(dependency, PullRequestChecks):
                required.update(pr.required_checks)
            required.update(c.name for c in observation.checks if c.required is True)
            for name in sorted(required):
                matches = [c for c in observation.checks if c.name == name]
                if not matches:
                    status = CheckStatus.MISSING
                elif len(matches) != 1 or matches[0].head_sha != sha:
                    status = CheckStatus.UNCERTAIN
                else:
                    status = matches[0].status
                statuses.append(status)
                if status != CheckStatus.SUCCESS:
                    unmet.append(name)
            if isinstance(dependency, PostMergeValidation):
                for workflow_id in sorted(set(dependency.workflow_ids)):
                    runs = [r for r in observation.runs if r.workflow_id == workflow_id]
                    status = (
                        CheckStatus.MISSING
                        if not runs
                        else runs[0].status
                        if len(runs) == 1
                        and runs[0].execution.head_sha == sha
                        and pr.base_ref
                        and runs[0].event == "push"
                        and runs[0].branch == pr.base_ref
                        else CheckStatus.UNCERTAIN
                    )
                    statuses.append(status)
                    if status != CheckStatus.SUCCESS:
                        unmet.append(f"workflow:{workflow_id}")
        elif isinstance(dependency, (WorkflowRun, WorkflowJob)):
            items = observation.runs if isinstance(dependency, WorkflowRun) else observation.jobs
            if len(items) != 1:
                reasons.append("ambiguous_execution")
                return result(CheckStatus.UNCERTAIN)
            if isinstance(dependency, WorkflowJob) and (
                len(observation.runs) != 1 or observation.runs[0].execution != items[0].execution
            ):
                reasons.append("missing_or_mismatched_workflow_run")
                return result(CheckStatus.UNCERTAIN)
            statuses.append(items[0].status)
        outcome = combine(statuses)
        if not statuses:
            reasons.append("no_required_evidence")
        # A source cannot claim success when its independently evaluated evidence disagrees.
        if observation.outcome not in (
            CheckStatus.SUCCESS,
            CheckStatus.PENDING,
            CheckStatus.RUNNING,
        ):
            outcome = combine([outcome, observation.outcome])
        elif (
            observation.outcome in (CheckStatus.PENDING, CheckStatus.RUNNING)
            and outcome == CheckStatus.SUCCESS
        ):
            outcome = observation.outcome
        if outcome != CheckStatus.SUCCESS:
            reasons.append("required_evidence_" + outcome.value)
        return result(outcome)
