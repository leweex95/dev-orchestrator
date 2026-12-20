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
        minimum_active_seconds=20, maximum_wall_seconds=100, maximum_gap_seconds=15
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
            QualificationPolicy(minimum_active_seconds=1, maximum_wall_seconds=10),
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
