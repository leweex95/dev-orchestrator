"""Read-only inventory of the two authorized D6 qualification targets."""

import argparse
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path

TARGETS = {
    "leweex95/career-radar": "master",
    "leweex95/psyche": "main",
}


def github_json(endpoint):
    result = subprocess.run(
        ["gh", "api", endpoint], capture_output=True, text=True, check=True, timeout=60
    )
    return json.loads(result.stdout)


def inventory(fetch=github_json):
    targets = {}
    for repo, expected_branch in TARGETS.items():
        metadata = fetch(f"repos/{repo}")
        if metadata["full_name"].casefold() != repo.casefold():
            raise ValueError(f"Unexpected repository identity: {repo}")
        if metadata["default_branch"] != expected_branch:
            raise ValueError(f"Default branch changed: {repo}")
        commit = fetch(f"repos/{repo}/commits/{expected_branch}")["sha"]
        pulls = []
        page = 1
        while True:
            batch = fetch(f"repos/{repo}/pulls?state=open&per_page=100&page={page}")
            pulls.extend(
                {
                    "number": p["number"],
                    "head_sha": p["head"]["sha"],
                    "base": p["base"]["ref"],
                    "url": p["html_url"],
                    "draft": p["draft"],
                }
                for p in batch
            )
            if len(batch) < 100:
                break
            page += 1
        targets[repo] = {
            "default_branch": expected_branch,
            "head_sha": commit,
            "open_pull_requests": pulls,
        }
    return {
        "observed_at": datetime.now(UTC).isoformat(),
        "targets": targets,
        "qualification_verdict": "INCOMPLETE",
        "scope": "Read-only inventory; no development or qualification credit.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = inventory()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
