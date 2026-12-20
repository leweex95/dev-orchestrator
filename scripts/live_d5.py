"""Opt-in Windows D5 acceptance driver. Never run against a production repository.

The test tool bridge applies only three literal fixture values, and merges only
its own PRs after fresh independent verification. ChatGPT supplies the report
and chooses the requested fixture value. No response code is executed locally.
"""

import argparse
import asyncio
import base64
import json
import re
import subprocess
from pathlib import Path

from dev_orchestrator.agent import AgentServices
from dev_orchestrator.contracts.base_v1 import utc_now
from dev_orchestrator.contracts.response_protocol import (
    RESPONSE_INSTRUCTIONS,
    format_agent_message,
)
from dev_orchestrator.contracts.roadmap_v1 import ActiveRoadmap
from dev_orchestrator.contracts.v1 import (
    AgentReport,
    AgentState,
    ConversationReference,
    FailureCode,
    NextAction,
    OutcomeActions,
    ProviderError,
    ProviderFailure,
    ReferencedPullRequest,
)
from dev_orchestrator.engine import Engine
from dev_orchestrator.engine_models import AuthorizationPolicy, RetryPolicy, RolloverStage
from dev_orchestrator.github_monitor import GitHubMonitorConfig, GitHubREST, ReadOnlyGitHubMonitor
from dev_orchestrator.github_verifier import DeterministicGitHubVerifier
from dev_orchestrator.providers.textgenhub import TextGenHubProvider
from dev_orchestrator.storage import SQLiteStore

REPO = "leweex95/dev-orchestrator-d5-live-fixture"
WORKFLOW = 460447765
PR_OFFSET = 1
QUALIFICATION = False


def api(path, method="GET", data=None):
    command = ["gh", "api", "--method", method, f"repos/{REPO}/{path}"]
    if data is not None:
        command.extend(["--input", "-"])
    result = subprocess.run(
        command,
        input=json.dumps(data) if data is not None else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=True,
    )
    return json.loads(result.stdout)


def apply_fixture(number, value):
    branch = f"d5-task-{number}"
    refs = api(f"git/matching-refs/heads/{branch}")
    if not any(r["ref"] == f"refs/heads/{branch}" for r in refs):
        main = api("git/ref/heads/master")["object"]["sha"]
        api("git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": main})
    current = api(f"contents/feature.py?ref={branch}")
    content = f"value = {value}\n" if value != 1 else "value = 1  # CI remediation\n"
    if base64.b64decode(current["content"]).decode("utf-8").replace("\r\n", "\n") != content:
        api(
            "contents/feature.py",
            "PUT",
            {
                "message": f"D5 task {number}: set fixture value {value}",
                "content": base64.b64encode(content.encode()).decode(),
                "branch": branch,
                "sha": current["sha"],
            },
        )
    prs = api(f"pulls?state=all&head=leweex95:{branch}")
    if not prs:
        pr = api(
            "pulls",
            "POST",
            {
                "title": f"D5 acceptance task {number}",
                "head": branch,
                "base": "master",
                "body": "Disposable D5 live acceptance fixture.",
            },
        )
    else:
        pr = prs[0]
    return pr["number"]


def merge_verified(number, expected_sha, *, allowed_file="feature.py"):
    pr = api(f"pulls/{number}")
    if pr["merged"]:
        return
    if pr["head"]["sha"] != expected_sha or pr["state"] != "open":
        raise ValueError("PR head changed before authorized merge")
    files = api(f"pulls/{number}/files")
    if len(files) != 1 or files[0]["filename"] != allowed_file:
        raise ValueError("Unexpected PR changes")
    runs = api(f"actions/runs?head_sha={expected_sha}&per_page=100")["workflow_runs"]
    matches = [
        r
        for r in runs
        if r["workflow_id"] == WORKFLOW
        and r["event"] == "pull_request"
        and r["head_sha"] == expected_sha
        and any(p["number"] == number for p in r["pull_requests"])
    ]
    if (
        not matches
        or max(matches, key=lambda r: (r["id"], r["run_attempt"]))["conclusion"] != "success"
    ):
        raise ValueError("Current PR workflow is not independently successful")
    api(f"pulls/{number}/merge", "PUT", {"sha": expected_sha, "merge_method": "merge"})
    if not api(f"pulls/{number}")["merged"]:
        raise ValueError("Merge not verified")


class AcceptanceTransport(TextGenHubProvider):
    def __init__(self, path, session, store):
        super().__init__(path, session=session)
        self.store = store

    def directive(self, state):
        if state.rollover and state.rollover.stage == RolloverStage.HANDOVER:
            return (
                "Acknowledge this handover with ready_for_next_task and continue. "
                "Include the supplied T2 in next_tasks. Do not edit files."
            )
        event = state.next_event
        number = 2 if state.task_id == "T2" else 1
        pr_number = number + PR_OFFSET
        if event == "ci_failed":
            action = f"Fix the controlled failing CI for PR #{pr_number}. Output D5_FILE_VALUE=1."
        elif event == "ci_succeeded":
            action = (
                "Review the verified PR and authorize its merge in your report using "
                "ready_for_next_task and continue. The test bridge will merge the verified head. "
                "Do not include a PR or dependency in this response."
            )
        elif event == "post_merge_succeeded":
            dep = state.event_verification.dependency
            criterion = "C1" if dep.target.pull_request == 1 + PR_OFFSET else "C2"
            action = (
                f"Record passed evidence for {criterion} from "
                f"https://github.com/{REPO}/pull/{dep.target.pull_request}, "
                f"head_sha {dep.merge_commit}, observed_at {utc_now().isoformat()}, "
                f"evidence_id evidence-{criterion}. Put the merge SHA only in evidence. "
                "Do not include pull_requests or github_dependencies. "
                + (
                    "Request rollover using next_action rollover and state ready_for_next_task."
                    if criterion == "C1"
                    else "Mark milestone_complete and next_action complete."
                )
            )
        else:
            value = 2 if number == 2 else 0
            action = (
                f"Implement task T{number} using the test bridge. Output D5_FILE_VALUE={value} "
                f"as a separate line before the footer. The bridge creates PR #{pr_number}. "
                f"Include pull_requests with repository {REPO}, number {pr_number}, "
                f"url https://github.com/{REPO}/pull/{pr_number}, and report "
                "waiting_for_dependencies with next_action wait and outcome_actions "
                "success/failure/cancelled/timed_out."
            )
        return action

    async def submit(self, conversation_id, prompt):
        state = self.store.load("d5-live")
        print(
            f"submit event={state.next_event} task={state.task_id} "
            f"generation={state.conversation_generation}",
            flush=True,
        )
        # A retry must reproduce the same bytes. Store the extra instructions
        # before calling the transport, including the timestamp used in evidence.
        path = self.database.parent / f"directive-{prompt.request_id}.txt"
        if not path.exists():
            path.write_text(self.directive(state), encoding="utf-8")
        # This fixture has a deliberately small, complete task context.
        text = (
            f"request_id={prompt.request_id}; objective_id={prompt.objective_id}; "
            f"milestone_id={prompt.milestone_id}; task_id={prompt.task_id}.\n"
            "Objective: verify two fixture changes through CI and authorized merge. "
            "Only the dedicated fixture may be modified. Preserve C1 and C2.\n"
            + path.read_text("utf-8")
            + "\n"
            + RESPONSE_INSTRUCTIONS
        )
        task = next(t for t in self.store.roadmap(state.product).tasks if t.task_id == "T2")
        if state.corrections and QUALIFICATION:
            number = 2 if state.task_id == "T2" else 1
            pr_number = number + PR_OFFSET
            fields = dict(
                schema_version="1.0",
                request_id=prompt.request_id,
                objective_id=prompt.objective_id,
                milestone_id=prompt.milestone_id,
                state=AgentState.READY,
                next_action=NextAction.CONTINUE,
                summary="Fixture task response",
                rationale="Verify the development lifecycle",
            )
            if state.rollover and state.rollover.stage == RolloverStage.HANDOVER:
                fields["next_tasks"] = (task,)
            elif state.next_event in ("initial", "strategic_reassessment"):
                fields.update(
                    state=AgentState.WAITING,
                    next_action=NextAction.WAIT,
                    pull_requests=(
                        ReferencedPullRequest(
                            repository=REPO,
                            number=pr_number,
                            url=f"https://github.com/{REPO}/pull/{pr_number}",
                        ),
                    ),
                    outcome_actions=OutcomeActions(
                        success="Review and merge",
                        failure="Fix CI",
                        cancelled="Assess",
                        timed_out="Assess",
                    ),
                )
            elif state.next_event == "ci_succeeded":
                fields["next_action"] = NextAction.CONTINUE
            example = AgentReport(**fields)
            text = (
                prompt.text + "\nCorrect only the structured response. Do not execute work. "
                "Preserve the previous fixture value line and any evidence. "
                "Use this valid example for field structure and correlation.\n"
                + format_agent_message("Corrected response", example)
            )
        elif state.corrections:
            text = prompt.text
            if state.next_event == "initial" and state.task_id == "T2":
                example = AgentReport(
                    schema_version="1.0",
                    request_id=prompt.request_id,
                    objective_id=prompt.objective_id,
                    milestone_id=prompt.milestone_id,
                    state=AgentState.WAITING,
                    next_action=NextAction.WAIT,
                    summary="Second fixture change requested",
                    rationale="Verify continuation",
                    pull_requests=(
                        ReferencedPullRequest(
                            repository=REPO, number=3, url=f"https://github.com/{REPO}/pull/3"
                        ),
                    ),
                    outcome_actions=OutcomeActions(
                        success="Review and merge",
                        failure="Fix CI",
                        cancelled="Assess",
                        timed_out="Assess",
                    ),
                )
                text += (
                    "\nCorrect the previously reported response using this valid example. "
                    "Preserve the previously reported D5_FILE_VALUE=2 line. "
                    "Copy the exact field structure and correlation IDs. Do not execute work.\n"
                    + format_agent_message("D5_FILE_VALUE=2", example)
                )
            else:
                text += (
                    "\nFor a ready handover response include this existing task in next_tasks. "
                    "Correct the response only.\n" + task.model_dump_json()
                )
        elif state.rollover and state.rollover.stage == RolloverStage.HANDOVER:
            text += "\nInclude this existing task in next_tasks.\n" + task.model_dump_json()
        return await super().submit(conversation_id, prompt.model_copy(update={"text": text}))

    async def retrieve(self, conversation_id, request_id):
        if QUALIFICATION:
            marker = self.database.parent / "temporary-outage-injected"
            if not marker.exists():
                marker.write_text(request_id, encoding="utf-8")
                print("qualification temporary outage injected", flush=True)
                raise ProviderError(
                    ProviderFailure(
                        code=FailureCode.UNAVAILABLE,
                        message="Controlled temporary outage",
                        retryable=True,
                        retry_after_seconds=2,
                    )
                )
        response = await super().retrieve(conversation_id, request_id)
        if response.status != "completed":
            return response
        state = self.store.load("d5-live")
        # Validate before performing any external action. Malformed responses
        # return unchanged for D1's bounded correction path.
        try:
            validated = AgentServices().validate(
                response.text, conversation_id=conversation_id, prompt=state.prompt
            )
        except ValueError:
            return response
        print(
            f"validated event={state.next_event} task={state.task_id} "
            f"generation={state.conversation_generation}",
            flush=True,
        )
        if state.rollover and state.rollover.stage == RolloverStage.HANDOVER:
            return response
        if state.next_event in ("ci_succeeded",):
            dep = state.event_verification.dependency
            if validated.report.state != "ready_for_next_task":
                raise ValueError("Agent did not authorize test merge")
            merge_verified(dep.target.pull_request, dep.head_sha)
        elif state.next_event in ("ci_failed", "initial", "strategic_reassessment"):
            matches = re.findall(r"^D5_FILE_VALUE=([012])\s*$", validated.text, re.MULTILINE)
            if not matches:
                return response
            number = 2 if state.task_id == "T2" else 1
            expected = 1 if state.next_event == "ci_failed" else (2 if number == 2 else 0)
            if matches != [str(expected)]:
                raise ValueError("Unexpected fixture value")
            actual = apply_fixture(number, expected)
            if actual != number + PR_OFFSET:
                raise ValueError("Unexpected PR number")
        return response


def main():
    global REPO, WORKFLOW, PR_OFFSET, QUALIFICATION
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--session", type=int, default=4)
    parser.add_argument("--conversation-url")
    parser.add_argument("--steps", type=int)
    parser.add_argument("--qualification", action="store_true")
    parser.add_argument("--repository")
    parser.add_argument("--workflow-id", type=int)
    parser.add_argument("--resume-remediation", action="store_true")
    parser.add_argument("--recover-correction", action="store_true")
    parser.add_argument("--resume-submission", action="store_true")
    args = parser.parse_args()
    if args.qualification:
        if not args.repository or not args.workflow_id:
            parser.error("Qualification requires --repository and --workflow-id")
        if any((args.resume_remediation, args.recover_correction, args.resume_submission)):
            parser.error("Manual recovery is forbidden during qualification")
        REPO, WORKFLOW, PR_OFFSET, QUALIFICATION = args.repository, args.workflow_id, 0, True
    args.directory.mkdir(parents=True, exist_ok=True)
    store = SQLiteStore(args.directory / "execution.sqlite")
    services = AgentServices()
    config = GitHubMonitorConfig(
        required_pr_checks={REPO: ("ci",)},
    )
    monitor = ReadOnlyGitHubMonitor(GitHubREST(config))
    engine = Engine(
        store,
        AcceptanceTransport(args.directory / "transport.sqlite", args.session, store),
        monitor,
        DeterministicGitHubVerifier(),
        services,
        services,
    )
    if args.conversation_url:
        previous = api("pulls?state=all")
        if QUALIFICATION and previous:
            raise ValueError("Qualification requires a fresh disposable repository")
        if not QUALIFICATION and (
            len(previous) != 1
            or not previous[0]["merged_at"]
            or (previous[0]["head"]["ref"] != "d5-independent-monitor-probe")
        ):
            raise ValueError("Fixture must contain only the completed independent monitor probe")
        roadmap = ActiveRoadmap.model_validate_json(
            (Path(__file__).parent / "d5-roadmap.json").read_text("utf-8")
        )
        roadmap = roadmap.model_copy(update={"product": "d5-live"})
        policy = AuthorizationPolicy(
            merge=True,
            post_merge_workflows=(WORKFLOW,),
            rollover_repositories=(REPO,),
            evidence_rules={
                c: {"repositories": [REPO], "workflow_ids": [WORKFLOW]} for c in ("C1", "C2")
            },
        )
        engine.initialize(
            "d5-live",
            roadmap,
            policy=policy,
            retries=RetryPolicy(
                transport_timeout_seconds=360,
                generation_timeout_seconds=7200,
                failures=12,
                retry_initial_seconds=5,
                retry_max_seconds=60,
            ),
            attachment=ConversationReference(url=args.conversation_url),
        )
    if args.resume_remediation:
        paused = store.load("d5-live")
        if (
            paused.control != "paused"
            or paused.diagnostic != ("Repeated dependency requires a new execution identity")
            or paused.phase != "generating"
        ):
            raise ValueError("Execution is not paused at the expected remediation boundary")
        engine.resume("d5-live")
    if args.recover_correction:
        engine.retry_correction(
            "d5-live", reason="Corrected fixture handover response instructions"
        )
    if args.resume_submission:
        paused = store.load("d5-live")
        if paused.control != "paused" or paused.phase != "submitting":
            raise ValueError("Execution is not paused at the submission boundary")
        engine.resume("d5-live")
    state = asyncio.run(engine.run("d5-live", interval=15, max_steps=args.steps))
    print(
        json.dumps(
            {
                "phase": state.phase,
                "control": state.control,
                "event": state.next_event,
                "task": state.task_id,
                "generation": state.conversation_generation,
                "diagnostic": state.diagnostic,
            }
        )
    )


if __name__ == "__main__":
    main()
