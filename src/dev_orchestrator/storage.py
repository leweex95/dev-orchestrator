"""SQLite transactional state, planning and append-only execution journal."""

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from .contracts.roadmap_v1 import ActiveRoadmap, ExecutionCheckpoint
from .contracts.storage import RevisionConflict
from .contracts.work_v1 import AcceptanceEvidence, ProductObjective, RoadmapTask
from .engine_models import EngineState


class OwnershipError(RuntimeError):
    """Another executor owns this project."""


class SQLiteStore:
    """One database may contain multiple executions, each with a separate project lease."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS projects (
                    product TEXT PRIMARY KEY, objectives TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS roadmaps (
                    product TEXT PRIMARY KEY, revision INTEGER NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS executions (
                    id TEXT PRIMARY KEY, product TEXT NOT NULL, revision INTEGER NOT NULL,
                    data TEXT NOT NULL);
                CREATE UNIQUE INDEX IF NOT EXISTS one_execution_per_product ON executions(product);
                CREATE TABLE IF NOT EXISTS leases (
                    product TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS journal (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT, execution TEXT NOT NULL,
                    event_id TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL,
                    UNIQUE(execution, event_id));
                CREATE TABLE IF NOT EXISTS checkpoints (
                    id TEXT PRIMARY KEY, execution TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS evidence (
                    id TEXT PRIMARY KEY, execution TEXT NOT NULL, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS archive (
                    product TEXT NOT NULL, task TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(product, task));
                CREATE TABLE IF NOT EXISTS completed_tasks (
                    product TEXT NOT NULL, task TEXT NOT NULL, PRIMARY KEY(product, task));
                CREATE TABLE IF NOT EXISTS requests (
                    execution TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(execution, id));
                CREATE TABLE IF NOT EXISTS dependencies (
                    execution TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(execution, id));
                CREATE TABLE IF NOT EXISTS objectives (
                    product TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(product, id));
                CREATE TABLE IF NOT EXISTS milestones (
                    product TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(product, id));
                CREATE TABLE IF NOT EXISTS tasks (
                    product TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(product, id));
                CREATE TABLE IF NOT EXISTS blockers (
                    execution TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(execution, id));
                CREATE TABLE IF NOT EXISTS conversations (
                    execution TEXT NOT NULL, generation INTEGER NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(execution, generation));
                CREATE TABLE IF NOT EXISTS rollovers (
                    execution TEXT NOT NULL, generation INTEGER NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(execution, generation));
                CREATE TABLE IF NOT EXISTS objective_revisions (
                    product TEXT NOT NULL, revision INTEGER NOT NULL, data TEXT NOT NULL,
                    PRIMARY KEY(product, revision));
            """)

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.path, timeout=10)
        try:
            db.execute("PRAGMA busy_timeout=10000")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def initialize(self, state: EngineState, roadmap: ActiveRoadmap) -> None:
        if state.product != roadmap.product or state.revision != 0:
            raise ValueError("invalid initial state")
        objectives = json.dumps(
            [o.model_dump(mode="json") for o in roadmap.objectives], sort_keys=True
        )
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM executions WHERE product=?", (state.product,)).fetchone():
                raise RevisionConflict("Project already has an execution; resume it")
            existing = db.execute(
                "SELECT objectives FROM projects WHERE product=?", (state.product,)
            ).fetchone()
            db.execute("INSERT OR IGNORE INTO projects VALUES (?,?)", (state.product, objectives))
            row = db.execute(
                "SELECT data FROM roadmaps WHERE product=?", (state.product,)
            ).fetchone()
            if row and row[0] != roadmap.model_dump_json():
                raise RevisionConflict("project already has a different roadmap")
            if existing and not row and existing[0] != objectives:
                raise ValueError("original objectives cannot be changed")
            db.execute(
                "INSERT OR IGNORE INTO roadmaps VALUES (?,?,?)",
                (state.product, roadmap.revision, roadmap.model_dump_json()),
            )
            db.execute(
                "INSERT INTO executions VALUES (?,?,?,?)",
                (state.execution_id, state.product, 0, state.model_dump_json()),
            )
            self._planning_rows(db, roadmap)
            db.executemany(
                "INSERT OR IGNORE INTO completed_tasks VALUES (?,?)",
                ((roadmap.product, task) for task in roadmap.completed_dependency_ids),
            )
            self._journal(db, state.execution_id, "initialized", {"product": state.product})

    @staticmethod
    def _planning_rows(db, roadmap):
        for table, collection, key in (
            ("objectives", roadmap.objectives, "objective_id"),
            ("milestones", roadmap.milestones, "milestone_id"),
            ("tasks", roadmap.tasks, "task_id"),
        ):
            db.execute(f"DELETE FROM {table} WHERE product=?", (roadmap.product,))
            db.executemany(
                f"INSERT INTO {table} VALUES (?,?,?)",
                (
                    (roadmap.product, getattr(item, key), item.model_dump_json())
                    for item in collection
                ),
            )

    @staticmethod
    def _journal(db, execution, kind, data, event_id=None):
        db.execute(
            "INSERT INTO journal(execution,event_id,kind,data) VALUES (?,?,?,?)",
            (execution, event_id or str(uuid4()), kind, json.dumps(data, sort_keys=True)),
        )

    def load(self, execution_id: str) -> EngineState:
        with self.transaction() as db:
            row = db.execute("SELECT data FROM executions WHERE id=?", (execution_id,)).fetchone()
        if not row:
            raise KeyError(execution_id)
        return EngineState.model_validate_json(row[0])

    def roadmap(self, product: str) -> ActiveRoadmap:
        with self.transaction() as db:
            row = db.execute("SELECT data FROM roadmaps WHERE product=?", (product,)).fetchone()
        if not row:
            raise KeyError(product)
        return ActiveRoadmap.model_validate_json(row[0])

    def original_objectives(self, product: str) -> tuple[ProductObjective, ...]:
        with self.transaction() as db:
            row = db.execute(
                "SELECT objectives FROM projects WHERE product=?", (product,)
            ).fetchone()
        if not row:
            raise KeyError(product)
        return tuple(ProductObjective.model_validate(item) for item in json.loads(row[0]))

    def is_completed_task(self, product: str, task_id: str) -> bool:
        with self.transaction() as db:
            return bool(
                db.execute(
                    "SELECT 1 FROM completed_tasks WHERE product=? AND task=?", (product, task_id)
                ).fetchone()
                or db.execute(
                    "SELECT 1 FROM archive WHERE product=? AND task=?", (product, task_id)
                ).fetchone()
            )

    def acquire(self, product: str, owner: str, seconds: int) -> None:
        with self.transaction() as db:
            row = db.execute(
                "SELECT owner,expires FROM leases WHERE product=?", (product,)
            ).fetchone()
            if row and row[0] != owner and row[1] > time.time():
                raise OwnershipError(product)
            db.execute(
                "INSERT OR REPLACE INTO leases VALUES (?,?,?)",
                (product, owner, time.time() + seconds),
            )

    def release(self, product: str, owner: str) -> None:
        with self.transaction() as db:
            db.execute("DELETE FROM leases WHERE product=? AND owner=?", (product, owner))

    def commit(
        self,
        state: EngineState,
        *,
        owner: str,
        kind: str,
        data: dict | None = None,
        roadmap: ActiveRoadmap | None = None,
        checkpoint: ExecutionCheckpoint | None = None,
        evidence: tuple[AcceptanceEvidence, ...] = (),
        archive: tuple[RoadmapTask, ...] = (),
        event_id: str | None = None,
        objective_change_authorized: bool = False,
    ) -> EngineState:
        updated = state.model_copy(update={"revision": state.revision + 1})
        with self.transaction() as db:
            lease = db.execute(
                "SELECT owner,expires FROM leases WHERE product=?", (state.product,)
            ).fetchone()
            if not lease or lease[0] != owner or lease[1] <= time.time():
                raise OwnershipError(state.product)
            if (
                event_id
                and db.execute(
                    "SELECT 1 FROM journal WHERE execution=? AND event_id=?",
                    (state.execution_id, event_id),
                ).fetchone()
            ):
                raise RevisionConflict("duplicate event")
            changed = db.execute(
                "UPDATE executions SET revision=?,data=? WHERE id=? AND revision=?",
                (updated.revision, updated.model_dump_json(), state.execution_id, state.revision),
            )
            if changed.rowcount != 1:
                raise RevisionConflict("execution revision changed")
            if roadmap:
                previous = db.execute(
                    "SELECT data FROM roadmaps WHERE product=?", (state.product,)
                ).fetchone()[0]
                previous_roadmap = ActiveRoadmap.model_validate_json(previous)
                db.executemany(
                    "INSERT OR IGNORE INTO completed_tasks VALUES (?,?)",
                    (
                        (state.product, task)
                        for task in (
                            *previous_roadmap.completed_dependency_ids,
                            *roadmap.completed_dependency_ids,
                            *(task.task_id for task in archive),
                        )
                    ),
                )
                original = json.dumps(
                    [
                        o.model_dump(mode="json")
                        for o in ActiveRoadmap.model_validate_json(previous).objectives
                    ],
                    sort_keys=True,
                )
                objectives = json.dumps(
                    [o.model_dump(mode="json") for o in roadmap.objectives], sort_keys=True
                )
                if (
                    objectives != original and not objective_change_authorized
                ) or roadmap.product != state.product:
                    raise ValueError("original objectives cannot be changed")
                if objectives != original:
                    db.execute(
                        "INSERT INTO objective_revisions VALUES (?,?,?)",
                        (state.product, roadmap.revision, objectives),
                    )
                changed = db.execute(
                    "UPDATE roadmaps SET revision=?,data=? WHERE product=? AND revision=?",
                    (
                        roadmap.revision,
                        roadmap.model_dump_json(),
                        state.product,
                        roadmap.revision - 1,
                    ),
                )
                if changed.rowcount != 1:
                    raise RevisionConflict("roadmap revision changed")
                self._planning_rows(db, roadmap)
            if checkpoint:
                db.execute(
                    "INSERT INTO checkpoints VALUES (?,?,?)",
                    (checkpoint.checkpoint_id, state.execution_id, checkpoint.model_dump_json()),
                )
            for item in evidence:
                db.execute(
                    "INSERT INTO evidence VALUES (?,?,?)",
                    (item.evidence_id, state.execution_id, item.model_dump_json()),
                )
            for task in archive:
                db.execute(
                    "INSERT INTO archive VALUES (?,?,?)",
                    (state.product, task.task_id, task.model_dump_json()),
                )
            if state.prompt:
                db.execute(
                    "INSERT OR REPLACE INTO requests VALUES (?,?,?)",
                    (
                        state.execution_id,
                        state.prompt.request_id,
                        json.dumps(
                            {
                                "prompt": state.prompt.model_dump(mode="json"),
                                "receipt": state.receipt.model_dump(mode="json")
                                if state.receipt
                                else None,
                                "phase": state.phase.value,
                            }
                        ),
                    ),
                )
            db.execute("DELETE FROM blockers WHERE execution=?", (state.execution_id,))
            db.executemany(
                "INSERT INTO blockers VALUES (?,?,?)",
                ((state.execution_id, b.blocker_id, b.model_dump_json()) for b in state.blockers),
            )
            if state.conversation:
                db.execute(
                    "INSERT OR REPLACE INTO conversations VALUES (?,?,?)",
                    (
                        state.execution_id,
                        state.conversation_generation,
                        state.conversation.model_dump_json(),
                    ),
                )
            if state.rollover:
                db.execute(
                    "INSERT OR REPLACE INTO rollovers VALUES (?,?,?)",
                    (
                        state.execution_id,
                        state.rollover.generation,
                        state.rollover.model_dump_json(),
                    ),
                )
            for dep in state.dependencies:
                encoded = dep.model_dump_json()
                db.execute(
                    "INSERT OR REPLACE INTO dependencies VALUES (?,?,?)",
                    (state.execution_id, encoded, encoded),
                )
            journal_data = dict(data or {})
            if kind == "github.verified":
                journal_data["results"] = [r.model_dump(mode="json") for r in state.results]
            if kind in ("response.processed", "roadmap.verified", "dependencies.registered"):
                journal_data["report"] = (
                    state.report.model_dump(mode="json") if state.report else None
                )
            if state.prompt:
                journal_data["request_id"] = state.prompt.request_id
            self._journal(db, state.execution_id, kind, journal_data, event_id)
        return updated

    def journal(self, execution_id: str, *, after: int = 0, limit: int = 100) -> list[dict]:
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        with self.transaction() as db:
            rows = db.execute(
                "SELECT sequence,event_id,kind,data FROM journal WHERE execution=? "
                + "AND sequence>? ORDER BY sequence LIMIT ?",
                (execution_id, after, limit),
            ).fetchall()
        return [dict(sequence=s, event_id=i, kind=k, data=json.loads(d)) for s, i, k, d in rows]

    def checkpoint(self, checkpoint_id: str) -> ExecutionCheckpoint | None:
        with self.transaction() as db:
            row = db.execute("SELECT data FROM checkpoints WHERE id=?", (checkpoint_id,)).fetchone()
        return ExecutionCheckpoint.model_validate_json(row[0]) if row else None

    def rollover_history(self, execution_id: str) -> list[dict]:
        """Return persisted predecessor/successor records in generation order."""
        with self.transaction() as db:
            rows = db.execute(
                "SELECT data FROM rollovers WHERE execution=? ORDER BY generation", (execution_id,)
            ).fetchall()
        return [json.loads(row[0]) for row in rows]

    def evidence(self, execution_id: str) -> tuple[AcceptanceEvidence, ...]:
        with self.transaction() as db:
            rows = db.execute(
                "SELECT data FROM evidence WHERE execution=? ORDER BY id", (execution_id,)
            ).fetchall()
        return tuple(AcceptanceEvidence.model_validate_json(r[0]) for r in rows)

    def report(self, execution_id: str) -> dict:
        state = self.load(execution_id)
        with self.transaction() as db:
            counts = {
                table: db.execute(
                    f"SELECT count(*) FROM {table} WHERE execution=?", (execution_id,)
                ).fetchone()[0]
                for table in ("journal", "requests", "dependencies", "checkpoints", "evidence")
            }
            counts["archived_tasks"] = db.execute(
                "SELECT count(*) FROM archive WHERE product=?", (state.product,)
            ).fetchone()[0]
        return {"state": state.model_dump(mode="json"), "counts": counts}

    def has_event(self, execution_id: str, event_id: str) -> bool:
        with self.transaction() as db:
            return (
                db.execute(
                    "SELECT 1 FROM journal WHERE execution=? AND event_id=?",
                    (execution_id, event_id),
                ).fetchone()
                is not None
            )
