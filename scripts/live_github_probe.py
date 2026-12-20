"""Opt-in independent GitHub monitor probe for the disposable D5 fixture."""

import asyncio
import base64
import json

from live_d5 import REPO, WORKFLOW, api

from dev_orchestrator.contracts.github_v1 import (
    CheckSelection,
    CheckStatus,
    GitHubTarget,
    PostMergeValidation,
    PullRequestChecks,
)
from dev_orchestrator.contracts.v1 import ProviderError
from dev_orchestrator.github_monitor import GitHubMonitorConfig, GitHubREST, ReadOnlyGitHubMonitor
from dev_orchestrator.github_verifier import DeterministicGitHubVerifier

FAILING = (
    "import unittest\nclass Probe(unittest.TestCase):\n"
    " def test_value(self): self.assertEqual(0, 1)\n"
)
PASSING = FAILING.replace("assertEqual(0, 1)", "assertEqual(1, 1)")


async def main():
    branch = "d5-independent-monitor-probe"
    existing = api(f"pulls?state=all&head=leweex95:{branch}")
    if not existing:
        head = api("git/ref/heads/master")["object"]["sha"]
        api("git/refs", "POST", {"ref": f"refs/heads/{branch}", "sha": head})

    def publish(source, sha=None):
        data = {
            "message": "Exercise independent D5 CI monitor probe",
            "content": base64.b64encode(source.encode()).decode(),
            "branch": branch,
        }
        if sha:
            data["sha"] = sha
        return api("contents/test_probe.py", "PUT", data)

    if existing:
        pr = existing[0]
        if pr["state"] != "open" or pr["head"]["ref"] != branch or pr["base"]["ref"] != "master":
            raise ValueError("Existing probe is not the expected open PR")
        blob = api(f"contents/test_probe.py?ref={branch}")
        source = base64.b64decode(blob["content"]).decode()
        if source != FAILING:
            raise ValueError("Existing probe has unexpected content")
    else:
        publish(FAILING)
        pr = api(
            "pulls",
            "POST",
            {
                "title": "Independent D5 monitor probe",
                "head": branch,
                "base": "master",
                "body": "Disposable CI failure and recovery probe.",
            },
        )
    target = GitHubTarget(repository=REPO, pull_request=pr["number"])
    monitor = ReadOnlyGitHubMonitor(
        GitHubREST(
            GitHubMonitorConfig(
                required_pr_checks={REPO: ("ci",)},
            )
        )
    )
    verifier = DeterministicGitHubVerifier(
        {
            REPO: {"ci": CheckSelection(workflow_id=WORKFLOW, event="pull_request")},
        }
    )

    async def wait(dependency, expected):
        for _ in range(60):
            try:
                observation = await monitor.observe(dependency)
            except ProviderError as exc:
                print(f"Observation unavailable: {exc.failure.code}", flush=True)
                await asyncio.sleep(10)
                continue
            result = verifier.verify(dependency, observation)
            if result.outcome == expected:
                print(
                    json.dumps(
                        {
                            "outcome": result.outcome,
                            "head": observation.pull_request.head_sha,
                            "merge": observation.pull_request.merge_commit,
                            "runs": [r.url for r in observation.runs],
                            "checks": [c.url for c in observation.checks],
                        }
                    ),
                    flush=True,
                )
                return observation
            await asyncio.sleep(10)
        raise TimeoutError(f"GitHub did not reach {expected}")

    print(f"PR https://github.com/{REPO}/pull/{pr['number']}", flush=True)
    failed = await wait(PullRequestChecks(target=target), CheckStatus.FAILURE)
    blob = api(f"contents/test_probe.py?ref={branch}")
    publish(PASSING, blob["sha"])
    passed = await wait(PullRequestChecks(target=target), CheckStatus.SUCCESS)
    if passed.pull_request.head_sha == failed.pull_request.head_sha:
        raise ValueError("Expected a new commit after remediation")
    from live_d5 import merge_verified

    merge_verified(pr["number"], passed.pull_request.head_sha, allowed_file="test_probe.py")
    await wait(PostMergeValidation(target=target, workflow_ids=(WORKFLOW,)), CheckStatus.SUCCESS)


if __name__ == "__main__":
    asyncio.run(main())
