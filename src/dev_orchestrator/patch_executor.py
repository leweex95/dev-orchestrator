"""Bounded local execution of explicitly authorized development patches."""

import hashlib
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


@dataclass(frozen=True)
class PatchAuthorization:
    repository: str
    base: str
    paths: tuple[str, ...]
    checks: tuple[tuple[str, ...], ...]
    context_files: tuple[str, ...] = ()

    def __post_init__(self):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.repository):
            raise ValueError("Invalid repository")
        if not re.fullmatch(r"[A-Za-z0-9_/-]+", self.base) or ".." in self.base:
            raise ValueError("Invalid base")
        if not self.paths or not self.checks or any(not cmd for cmd in self.checks):
            raise ValueError("Explicit paths and verification commands are required")
        for path in self.paths:
            if not valid_path(path):
                raise ValueError("Invalid authorized path")
        if any(not allowed_path(path, self.paths) for path in self.context_files):
            raise ValueError("Context file outside authorized paths")


def valid_path(path):
    parts = path.split("/")
    return (
        bool(path)
        and "\\" not in path
        and ":" not in path
        and all(p not in ("", ".", "..", ".git") for p in parts)
    )


def allowed_path(path, allowed):
    return valid_path(path) and any(path == p or path.startswith(p + "/") for p in allowed)


class PatchExecutor:
    """Use a private checkout directory per request and a deterministic remote branch.

    The caller supplies authorization from trusted configuration, never model output.
    A retry discovers the existing PR before making any changes.
    """

    def __init__(self, directory: Path, timeout=600):
        self.directory = directory.resolve()
        self.timeout = timeout
        self.directory.mkdir(parents=True, exist_ok=True)

    def command(self, args, cwd=None, data=None):
        return subprocess.run(
            args,
            cwd=cwd,
            input=data,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=True,
            timeout=self.timeout,
        ).stdout

    def merge(
        self, auth: PatchAuthorization, number: int, head: str, required_checks: tuple[str, ...]
    ):
        """Merge only an explicitly authorized PR at its verified head."""
        if number < 1 or not re.fullmatch(r"[0-9a-f]{40}", head) or not required_checks:
            raise ValueError("A pinned head and required checks are mandatory")
        pr = json.loads(
            self.command(
                [
                    "gh",
                    "pr",
                    "view",
                    str(number),
                    "--repo",
                    auth.repository,
                    "--json",
                    "headRefOid,baseRefName,state,isDraft,reviewDecision",
                ]
            )
        )
        if pr["headRefOid"] == head and pr["baseRefName"] == auth.base and pr["state"] == "MERGED":
            return
        if (
            pr["headRefOid"] != head
            or pr["baseRefName"] != auth.base
            or pr["state"] != "OPEN"
            or pr["isDraft"]
            or pr.get("reviewDecision") in ("CHANGES_REQUESTED", "REVIEW_REQUIRED")
        ):
            raise ValueError("Pull request is not eligible for merge")
        checks = json.loads(
            self.command(
                [
                    "gh",
                    "pr",
                    "checks",
                    str(number),
                    "--repo",
                    auth.repository,
                    "--json",
                    "name,state,bucket",
                ]
            )
        )
        for name in required_checks:
            matching = [c for c in checks if c["name"] == name]
            if not matching or any(c["bucket"] != "pass" for c in matching):
                raise ValueError("Required check has not passed: " + name)
        self.command(
            [
                "gh",
                "pr",
                "merge",
                str(number),
                "--repo",
                auth.repository,
                "--merge",
                "--match-head-commit",
                head,
            ]
        )

    def execute(self, auth: PatchAuthorization, request_id: str, patch: str):
        if not request_id or not patch:
            raise ValueError("Request and patch are required")
        key = hashlib.sha256((auth.repository.casefold() + ":" + request_id).encode()).hexdigest()
        branch = "orchestrator/" + key[:32]
        pulls = json.loads(
            self.command(
                [
                    "gh",
                    "pr",
                    "list",
                    "--repo",
                    auth.repository,
                    "--head",
                    branch,
                    "--state",
                    "all",
                    "--json",
                    "number,url,headRefOid,baseRefName,state",
                ]
            )
        )
        if pulls:
            if len(pulls) != 1 or pulls[0]["baseRefName"] != auth.base:
                raise ValueError("Conflicting existing pull request")
            return pulls[0]
        # A fresh checkout avoids replaying partially applied local changes after a crash.
        checkout = self.directory / (key[:12] + "-" + uuid4().hex[:8])
        self.command(
            [
                "git",
                "clone",
                "--no-checkout",
                "https://github.com/" + auth.repository + ".git",
                str(checkout),
            ]
        )
        self.command(["git", "checkout", "-b", branch, "origin/" + auth.base], checkout)
        self.command(["git", "apply", "--check", "--index", "-"], checkout, patch)
        self.command(["git", "apply", "--index", "-"], checkout, patch)
        # Disallow renames, symlinks, submodules, binaries and mode changes.
        raw = self.command(["git", "diff", "--cached", "--raw", "--no-renames", "-z"], checkout)
        entries = raw.split("\0")
        changes = []
        for i in range(0, len(entries) - 1, 2):
            header, path = entries[i], entries[i + 1]
            fields = header.split()
            if (
                len(fields) != 5
                or fields[0] not in (":000000", ":100644")
                or fields[1] not in ("000000", "100644")
                or fields[4] not in ("A", "M", "D")
            ):
                raise ValueError("Unsupported change type")
            if not allowed_path(path, auth.paths):
                raise ValueError("Patch outside authorized paths")
            changes.append(path)
        if not changes:
            raise ValueError("Empty patch")
        original_tree = self.command(["git", "write-tree"], checkout).strip()
        for command in auth.checks:
            self.command(list(command), checkout)
        # Verification may generate files. Only the previously staged patch is committed.
        self.command(["git", "diff", "--quiet"], checkout)
        if self.command(["git", "write-tree"], checkout).strip() != original_tree:
            raise ValueError("Verification changed the staged patch")
        remote = self.command(["git", "ls-remote", "--heads", "origin", branch], checkout).strip()
        if remote:
            self.command(["git", "fetch", "origin", branch], checkout)
            staged_tree = self.command(["git", "write-tree"], checkout).strip()
            remote_tree = self.command(["git", "rev-parse", "FETCH_HEAD^{tree}"], checkout).strip()
            if staged_tree != remote_tree:
                raise ValueError("Remote branch conflicts with recovered patch")
            head = self.command(["git", "rev-parse", "FETCH_HEAD"], checkout).strip()
        else:
            self.command(["git", "commit", "-m", "Development task " + key[:12]], checkout)
            self.command(["git", "push", "origin", "HEAD:refs/heads/" + branch], checkout)
            head = self.command(["git", "rev-parse", "HEAD"], checkout).strip()
        url = self.command(
            [
                "gh",
                "pr",
                "create",
                "--repo",
                auth.repository,
                "--base",
                auth.base,
                "--head",
                branch,
                "--title",
                "Development task " + key[:12],
                "--body",
                "Authorized orchestrator task. Request: " + request_id,
            ]
        ).strip()
        return {
            "url": url,
            "headRefOid": head,
            "baseRefName": auth.base,
            "state": "OPEN",
        }
