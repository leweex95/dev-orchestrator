import json
import subprocess

import pytest

from dev_orchestrator.patch_executor import PatchAuthorization, PatchExecutor, allowed_path


def authorization():
    return PatchAuthorization("owner/repo", "main", ("src", "tests"), (("pytest",),))


@pytest.mark.parametrize(
    "path",
    ["../secret", "src/../secret", ".git/config", "src\\secret", "C:/secret", "src-other/file"],
)
def test_path_scope_rejects_escape(path):
    assert not allowed_path(path, authorization().paths)


def test_merge_requires_exact_head_and_passing_checks(tmp_path):
    executor = PatchExecutor(tmp_path)
    head = "a" * 40
    calls = []

    def command(args, cwd=None, data=None):
        calls.append(args)
        if args[2] == "view":
            return json.dumps(
                {
                    "headRefOid": head,
                    "baseRefName": "main",
                    "state": "OPEN",
                    "isDraft": False,
                    "reviewDecision": "APPROVED",
                }
            )
        if args[2] == "checks":
            return json.dumps([{"name": "ci", "bucket": "fail"}])
        raise AssertionError("Unexpected merge")

    executor.command = command
    with pytest.raises(ValueError, match="Required check"):
        executor.merge(authorization(), 1, head, ("ci",))
    assert len(calls) == 2
    with pytest.raises(ValueError, match="not eligible"):
        executor.merge(authorization(), 1, "b" * 40, ("ci",))


def test_executor_rejects_patch_outside_scope(tmp_path):
    source = tmp_path / "source"
    source.mkdir()

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=source, check=True, capture_output=True, text=True
        ).stdout

    git("init", "-b", "main")
    (source / "readme.txt").write_text("before\n")
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "seed")
    (source / "readme.txt").write_text("after\n")
    patch = git("diff")
    executor = PatchExecutor(tmp_path / "work")
    original = executor.command

    def command(args, cwd=None, data=None):
        if args[:3] == ["gh", "pr", "list"]:
            return "[]"
        if args[:2] == ["git", "clone"]:
            return original(["git", "clone", "--no-checkout", str(source), args[-1]])
        return original(args, cwd, data)

    executor.command = command
    with pytest.raises(ValueError, match="outside authorized"):
        executor.execute(authorization(), "request-1", patch)
