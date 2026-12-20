import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "d6_target_preflight", Path(__file__).parents[1] / "scripts/d6_target_preflight.py"
)
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)


def test_inventory_checks_both_targets_and_keeps_pr_heads():
    def fetch(endpoint):
        repo = next(repo for repo in preflight.TARGETS if endpoint.startswith(f"repos/{repo}"))
        suffix = endpoint.removeprefix(f"repos/{repo}")
        if not suffix:
            return {"full_name": repo, "default_branch": preflight.TARGETS[repo]}
        if suffix.startswith("/commits/"):
            return {"sha": "a" * 40}
        return [
            {
                "number": 7,
                "head": {"sha": "b" * 40},
                "base": {"ref": "main"},
                "html_url": f"https://github.com/{repo}/pull/7",
                "draft": False,
            }
        ]

    result = preflight.inventory(fetch)
    assert set(result["targets"]) == set(preflight.TARGETS)
    assert result["qualification_verdict"] == "INCOMPLETE"
    assert all(
        t["open_pull_requests"][0]["head_sha"] == "b" * 40 for t in result["targets"].values()
    )


def test_inventory_refuses_changed_default_branch():
    with pytest.raises(ValueError, match="Default branch changed"):
        preflight.inventory(
            lambda endpoint: {
                "full_name": endpoint.removeprefix("repos/"),
                "default_branch": "unexpected",
            }
        )
