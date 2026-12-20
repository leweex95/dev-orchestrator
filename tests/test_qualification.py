import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from test_supervisor import setup_projects

from dev_orchestrator.project_cli import verify_d5
from dev_orchestrator.qualification import (
    EvidenceChain,
    QualificationPolicy,
    assess,
    audit_live,
    baseline,
    ci_identity,
)


def heartbeat(seconds, count, session="one", kind="sample"):
    start = datetime(2026, 1, 1, tzinfo=UTC)
    return {
        "kind": kind,
        "session": session,
        "heartbeat": count,
        "time": (start + timedelta(seconds=seconds)).isoformat(),
        "monotonic": seconds,
        "ticks": {"alpha": count, "beta": count},
    }


def test_ci_identity_tracks_remediation_without_crossing_prs():
    target = {"repository": "owner/repo", "pull_request": 12}
    old = {"kind": "pr_checks", "target": target, "head_sha": "a" * 40}
    fixed = {**old, "head_sha": "b" * 40}
    other = {**fixed, "target": {**target, "pull_request": 13}}
    assert ci_identity(old) == ci_identity(fixed)
    assert ci_identity(old) != ci_identity(other)
    run = {"kind": "workflow_run", "repository": "owner/repo", "run_id": 1}
    assert ci_identity(run) != ci_identity({**run, "run_id": 2})


@pytest.mark.parametrize(
    "values, message",
    [
        ({"minimum_active_seconds": 41, "maximum_wall_seconds": 40}, "active duration"),
        (
            {
                "minimum_concurrent_seconds": 41,
                "maximum_wall_seconds": 40,
                "minimum_active_seconds": 20,
            },
            "concurrent duration",
        ),
    ],
)
def test_policy_rejects_impossible_windows_at_construction(values, message):
    with pytest.raises(ValueError, match=message):
        QualificationPolicy(**values)
    with pytest.raises(ValueError, match=message):
        QualificationPolicy.model_validate_json(json.dumps(values))


@pytest.mark.parametrize("gap", [float("inf"), float("nan")])
def test_policy_rejects_nonfinite_gap(gap):
    with pytest.raises(ValueError):
        QualificationPolicy(maximum_gap_seconds=gap)


def test_wall_limit_fails_even_when_active_thresholds_pass():
    policy = QualificationPolicy(
        minimum_active_seconds=20,
        maximum_wall_seconds=25,
        maximum_gap_seconds=15,
        minimum_concurrent_seconds=1,
    )
    entries = [heartbeat(0, 0, kind="start"), heartbeat(10, 1), heartbeat(20, 2)]
    assert assess(entries, policy, {"verified": True})["verdict"] == "PASS"
    entries.append(heartbeat(26, 3))
    result = assess(entries, policy, {"verified": True})
    assert result["active_seconds"] == 26
    assert result["verdict"] == "FAIL"
    assert "Maximum wall duration exceeded" in result["reasons"]
    assert assess(entries, policy)["verdict"] == "FAIL"


def test_recovered_chain_requires_complete_evidence_and_respects_restart_budget(tmp_path):
    path = tmp_path / "progress.jsonl"
    chain = EvidenceChain(path, "a" * 40)
    chain.append(heartbeat(0, 0, kind="start"))
    chain.append(heartbeat(10, 1))
    recovered = EvidenceChain(path, "a" * 40)
    recovered.append(heartbeat(11, 0, "two", "start"))
    recovered.append(heartbeat(21, 1, "two"))
    policy = QualificationPolicy(
        minimum_active_seconds=20,
        maximum_wall_seconds=30,
        minimum_concurrent_seconds=1,
        maximum_restarts=1,
        minimum_coverage=0.9,
    )
    entries = EvidenceChain(path, "a" * 40).entries
    assert assess(entries, policy)["verdict"] == "INCOMPLETE"
    assert assess(entries, policy, {"verified": True, "missing": ["PR"]})["verdict"] == "INCOMPLETE"
    result = assess(entries, policy, {"verified": True})
    assert result["verdict"] == "PASS"
    assert result["active_seconds"] == 20
    assert result["downtime_seconds"] == 1
    assert result["restarts"] == 1
    assert (
        assess(
            entries,
            QualificationPolicy(
                minimum_active_seconds=20,
                maximum_wall_seconds=30,
                minimum_concurrent_seconds=1,
                minimum_coverage=0.9,
            ),
            {"verified": True},
        )["verdict"]
        == "INCOMPLETE"
    )


def test_active_time_requires_advancing_heartbeats_and_live_audit():
    policy = QualificationPolicy(
        minimum_active_seconds=20,
        maximum_wall_seconds=40,
        maximum_gap_seconds=15,
        minimum_concurrent_seconds=1,
    )
    entries = [heartbeat(0, 0, kind="start"), heartbeat(10, 1), heartbeat(20, 2)]
    assert assess(entries, policy)["verdict"] == "INCOMPLETE"
    assert assess(entries, policy, {"verified": True})["verdict"] == "PASS"
    assert assess(entries, policy, {"verified": True, "failed": ["duplicate"]})["verdict"] == "FAIL"
    assert assess(entries, policy, {"verified": True, "missing": ["PR"]})["verdict"] == "INCOMPLETE"
    entries[1]["heartbeat"] = entries[2]["heartbeat"] = 0
    result = assess(entries, policy, {"verified": True})
    assert result["active_seconds"] == 0
    assert result["verdict"] == "INCOMPLETE"


def test_restart_and_sampling_gap_never_credit_downtime():
    policy = QualificationPolicy(
        minimum_active_seconds=20,
        maximum_wall_seconds=100,
        maximum_gap_seconds=15,
        minimum_concurrent_seconds=1,
    )
    entries = [
        heartbeat(0, 0, kind="start"),
        heartbeat(10, 1),
        heartbeat(30, 0, "two", "start"),
        heartbeat(40, 1, "two"),
        heartbeat(60, 2, "two"),
    ]
    result = assess(entries, policy, {"verified": True})
    assert result["active_seconds"] == 20
    assert result["downtime_seconds"] == 40
    assert result["restarts"] == 1
    assert result["sampling_gaps"] == [20, 20]
    assert result["verdict"] == "INCOMPLETE"


def test_chain_rejects_tampering_and_other_commits(tmp_path):
    path = tmp_path / "progress.jsonl"
    chain = EvidenceChain(path, "a" * 40)
    chain.append(heartbeat(0, 0, kind="start"))
    chain.append(heartbeat(10, 1))
    with pytest.raises(ValueError):
        EvidenceChain(path, "b" * 40)
    lines = path.read_text().splitlines()
    entry = json.loads(lines[1])
    entry["heartbeat"] = 100
    path.write_text(lines[0] + "\n" + json.dumps(entry) + "\n")
    with pytest.raises(ValueError):
        EvidenceChain(path, "a" * 40)


def test_empty_live_evidence_cannot_qualify(tmp_path):
    supervisor = setup_projects(tmp_path)
    audit = asyncio.run(audit_live(supervisor, baseline(supervisor), QualificationPolicy()))
    assert audit["missing"]
    assert audit["totals"]["verified_tasks"] == 0
    assert (
        assess(
            [heartbeat(0, 0, kind="start"), heartbeat(10, 1)],
            QualificationPolicy(
                minimum_active_seconds=1, maximum_wall_seconds=10, minimum_concurrent_seconds=1
            ),
            audit,
        )["verdict"]
        == "INCOMPLETE"
    )


def test_d5_gate_rejects_failed_report(tmp_path):
    import hashlib

    report = b'{"phase":"complete","control":"active","generation":0}'
    (tmp_path / "report.json").write_bytes(report)
    (tmp_path / "acceptance.json").write_text(
        json.dumps(
            {
                "accepted": True,
                "reviewed_by": "reviewer",
                "report": "report.json",
                "sha256": hashlib.sha256(report).hexdigest(),
                "merge_commit": "a" * 40,
            }
        )
    )
    with pytest.raises(ValueError, match="did not pass"):
        asyncio.run(verify_d5(tmp_path / "acceptance.json"))
