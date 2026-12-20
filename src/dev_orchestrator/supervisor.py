"""Durable multi-project supervision. One project owns each declared repository."""

import asyncio
import json
import sqlite3
import sys
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import Field, model_validator

from .contracts.agent_services import EventKind
from .contracts.base_v1 import Contract, Identifier, Repository, utc_now
from .contracts.github_v1 import CheckStatus, PullRequestChecks
from .contracts.v1 import FailureCode, ProviderError, ProviderFailure
from .engine_models import Control, Phase
from .storage import OwnershipError, SQLiteStore


class Window(Contract):
    timezone: str = "UTC"
    start_hour: Annotated[int, Field(ge=0, le=23)] = 0
    end_hour: Annotated[int, Field(ge=0, le=23)] = 0

    @model_validator(mode="after")
    def valid_zone(self):
        if self.timezone != "UTC":
            ZoneInfo(self.timezone)
        return self

    def contains(self, now: datetime) -> bool:
        hour = now.astimezone(UTC if self.timezone == "UTC" else ZoneInfo(self.timezone)).hour
        if self.start_hour == self.end_hour:
            return True
        if self.start_hour < self.end_hour:
            return self.start_hour <= hour < self.end_hour
        return hour >= self.start_hour or hour < self.end_hour


class Project(Contract):
    execution_id: Identifier
    repositories: tuple[Repository, ...]
    factory: str
    account: Identifier = "default"
    window: Window = Field(default_factory=Window)

    @model_validator(mode="after")
    def validate_project(self):
        if not self.repositories or ":" not in self.factory:
            raise ValueError("Repositories and module:factory are required")
        return self


class AccountLimits(Contract):
    max_active_generations: Annotated[int, Field(ge=1, le=100)] = 2
    max_concurrent_calls: Annotated[int, Field(ge=1, le=100)] = 2
    max_submission_attempts: Annotated[int, Field(ge=1, le=20)] = 3
    retry_budget: Annotated[int, Field(ge=0, le=10000)] = 100


class Supervisor:
    """All supervisors for an account must share one local state directory."""

    def __init__(self, directory: Path):
        self.directory = directory.resolve()
        self.directory.mkdir(parents=True, exist_ok=True)
        self.store = SQLiteStore(self.directory / "engine.sqlite")
        self.registry = self.directory / "supervisor.sqlite"
        with self.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, config TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS repos(repo TEXT PRIMARY KEY, project TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS rounds(id INTEGER PRIMARY KEY, project TEXT,
                    timestamp TEXT, outcome TEXT);
                CREATE TABLE IF NOT EXISTS restrictions(account TEXT PRIMARY KEY, until TEXT);
                CREATE TABLE IF NOT EXISTS account_limits(account TEXT PRIMARY KEY, config TEXT);
                CREATE TABLE IF NOT EXISTS generation_slots(project TEXT PRIMARY KEY, account TEXT);
                CREATE TABLE IF NOT EXISTS attempts(account TEXT, project TEXT, request TEXT,
                    count INTEGER, PRIMARY KEY(account, project, request));
                CREATE TABLE IF NOT EXISTS service_order(project TEXT PRIMARY KEY, turn INTEGER);
            """)

    @contextmanager
    def transaction(self):
        db = sqlite3.connect(self.registry, timeout=10)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def register(self, project: Project):
        state = self.store.load(project.execution_id)
        scope = {r.casefold() for r in project.repositories}
        permitted = set(state.policy.rollover_repositories)
        for rule in state.policy.evidence_rules.values():
            permitted.update(rule.repositories)
        if not {r.casefold() for r in permitted} <= scope:
            raise ValueError("Authorization policy includes an unassigned repository")
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM projects WHERE id=?", (project.execution_id,)).fetchone():
                raise ValueError("Project already registered")
            db.execute(
                "INSERT INTO projects VALUES (?,?)",
                (project.execution_id, project.model_dump_json()),
            )
            for repo in set(r.casefold() for r in project.repositories):
                try:
                    db.execute("INSERT INTO repos VALUES (?,?)", (repo, project.execution_id))
                except sqlite3.IntegrityError as exc:
                    raise ValueError(f"Repository already assigned: {repo}") from exc

    def projects(self):
        with self.transaction() as db:
            return [
                Project.model_validate_json(row[0])
                for row in db.execute("SELECT config FROM projects ORDER BY id")
            ]

    @contextmanager
    def guard(self):
        # SQLite releases the OS lock on process death. Separate DB from engine writes.
        db = sqlite3.connect(self.directory / "runner-lock.sqlite", timeout=0)
        try:
            try:
                db.execute("BEGIN EXCLUSIVE")
            except sqlite3.OperationalError as exc:
                raise OwnershipError("Another supervisor is running") from exc
            yield
        finally:
            db.rollback()
            db.close()

    def record(self, project, outcome):
        with self.transaction() as db:
            db.execute(
                "INSERT INTO rounds(project,timestamp,outcome) VALUES (?,?,?)",
                (project, utc_now().isoformat(), outcome),
            )
        if outcome.startswith(("blocker:", "error:")):
            print(f"{project}: {outcome}", file=sys.stderr, flush=True)

    def status(self):
        return {p.execution_id: self.store.report(p.execution_id) for p in self.projects()}

    def diagnostics(self):
        with self.transaction() as db:
            slots = dict(db.execute("SELECT project,account FROM generation_slots"))
            retries = dict(
                db.execute("SELECT account,coalesce(sum(count-1),0) FROM attempts GROUP BY account")
            )
        accounts = {p.account for p in self.projects()}
        return {
            "generation_slots": slots,
            "accounts": {
                a: {
                    "limits": self.limits(a).model_dump(mode="json"),
                    "cooldown_until": self.cooldown(a),
                    "retries_used": retries.get(a, 0),
                }
                for a in sorted(accounts)
            },
            "projects": {
                p.execution_id: self.store.load(p.execution_id).diagnostic for p in self.projects()
            },
        }

    def cooldown(self, account):
        with self.transaction() as db:
            row = db.execute(
                "SELECT until FROM restrictions WHERE account=?", (account,)
            ).fetchone()
        return datetime.fromisoformat(row[0]) if row else None

    def restrict(self, account, seconds):
        until = utc_now() + timedelta(seconds=seconds)
        with self.transaction() as db:
            db.execute(
                "INSERT INTO restrictions VALUES (?,?) ON CONFLICT(account) DO UPDATE "
                "SET until=max(until,excluded.until)",
                (account, until.isoformat()),
            )

    def configure_account(self, account, limits):
        with self.transaction() as db:
            db.execute(
                "INSERT INTO account_limits VALUES (?,?) ON CONFLICT(account) "
                "DO UPDATE SET config=excluded.config",
                (account, limits.model_dump_json()),
            )

    def limits(self, account):
        with self.transaction() as db:
            row = db.execute(
                "SELECT config FROM account_limits WHERE account=?", (account,)
            ).fetchone()
        return AccountLimits.model_validate_json(row[0]) if row else AccountLimits()

    def reserve_generation(self, account, project):
        with self.transaction() as db:
            if db.execute("SELECT 1 FROM generation_slots WHERE project=?", (project,)).fetchone():
                return True
            row = db.execute(
                "SELECT config FROM account_limits WHERE account=?", (account,)
            ).fetchone()
            limit = AccountLimits.model_validate_json(row[0]) if row else AccountLimits()
            count = db.execute(
                "SELECT count(*) FROM generation_slots WHERE account=?", (account,)
            ).fetchone()[0]
            if count >= limit.max_active_generations:
                return False
            db.execute("INSERT INTO generation_slots VALUES (?,?)", (project, account))
            return True

    def release_generation(self, project):
        with self.transaction() as db:
            db.execute("DELETE FROM generation_slots WHERE project=?", (project,))

    def scheduling_order(self, projects):
        with self.transaction() as db:
            turns = dict(db.execute("SELECT project,turn FROM service_order"))
        return sorted(projects, key=lambda p: (turns.get(p.execution_id, 0), p.execution_id))

    def served(self, project):
        with self.transaction() as db:
            db.execute(
                "INSERT INTO service_order VALUES (?,(SELECT coalesce(max(turn),0)+1 "
                "FROM service_order)) ON CONFLICT(project) DO UPDATE SET turn=excluded.turn",
                (project,),
            )

    def charge_submission(self, account, project, request):
        with self.transaction() as db:
            row = db.execute(
                "SELECT config FROM account_limits WHERE account=?", (account,)
            ).fetchone()
            limits = AccountLimits.model_validate_json(row[0]) if row else AccountLimits()
            row = db.execute(
                "SELECT count FROM attempts WHERE account=? AND project=? AND request=?",
                (account, project, request),
            ).fetchone()
            count = row[0] if row else 0
            retries = db.execute(
                "SELECT coalesce(sum(count-1),0) FROM attempts WHERE account=?", (account,)
            ).fetchone()[0]
            if count >= limits.max_submission_attempts or (
                count and retries >= limits.retry_budget
            ):
                return False
            db.execute(
                "INSERT INTO attempts VALUES (?,?,?,1) ON CONFLICT(account,project,request) "
                "DO UPDATE SET count=count+1",
                (account, project, request),
            )
            return True

    async def run(
        self, factory_loader, *, rounds=None, interval=5, now=utc_now, locked=False, on_tick=None
    ):
        if interval < 0 or (rounds is not None and rounds < 1):
            raise ValueError("Invalid run limits")
        with nullcontext() if locked else self.guard():
            engines = {}
            development_providers = {}
            account_locks = {}
            supervisor = self

            class AccountProvider:
                def __init__(self, provider, account, project):
                    self.provider = provider
                    self.account = account
                    self.project = project

                def __getattr__(self, name):
                    async def call(*args, **kwargs):
                        if self.account not in account_locks:
                            account_locks[self.account] = asyncio.Semaphore(
                                supervisor.limits(self.account).max_concurrent_calls
                            )
                        async with account_locks[self.account]:
                            until = supervisor.cooldown(self.account)
                            if until and (delay := (until - utc_now()).total_seconds()) > 0:
                                raise ProviderError(
                                    ProviderFailure(
                                        code=FailureCode.RATE_LIMITED,
                                        message="Account cooldown",
                                        retryable=True,
                                        retry_after_seconds=delay,
                                    )
                                )
                            try:
                                if name == "submit" and not supervisor.charge_submission(
                                    self.account, self.project, args[1].request_id
                                ):
                                    raise ProviderError(
                                        ProviderFailure(
                                            code=FailureCode.CONFLICT,
                                            message="Account retry budget exhausted",
                                            retryable=False,
                                        )
                                    )
                                result = await getattr(self.provider, name)(*args, **kwargs)
                                failure = getattr(result, "failure", None)
                                if failure and failure.code == FailureCode.RATE_LIMITED:
                                    supervisor.restrict(
                                        self.account, failure.retry_after_seconds or 60
                                    )
                                return result
                            except ProviderError as exc:
                                if exc.failure.code == FailureCode.RATE_LIMITED:
                                    supervisor.restrict(
                                        self.account, exc.failure.retry_after_seconds or 60
                                    )
                                raise

                    return call

            count = 0
            while True:
                projects = self.scheduling_order(self.projects())

                async def step(project):
                    key = project.execution_id
                    state = self.store.load(key)
                    if state.control != Control.ACTIVE or state.phase == Phase.COMPLETE:
                        return
                    scope = {r.casefold() for r in project.repositories}
                    for dep in state.dependencies:
                        repo = dep.target.repository if hasattr(dep, "target") else dep.repository
                        if repo.casefold() not in scope:
                            raise ValueError("Dependency outside assigned repositories")
                    if not project.window.contains(now()):
                        return
                    until = self.cooldown(project.account)
                    if until and utc_now() < until and state.phase != Phase.MONITORING:
                        return
                    if state.phase in (Phase.SUBMITTING, Phase.GENERATING):
                        if not self.reserve_generation(project.account, key):
                            return
                    try:
                        self.served(key)
                        if key not in engines:
                            engines[key] = factory_loader(project.factory)(self.store)
                            if (
                                getattr(engines[key], "provider_account", project.account)
                                != project.account
                            ):
                                del engines[key]
                                raise ValueError("Project account does not match provider account")
                            from .providers.development import DevelopmentProvider

                            provider = engines[key].conversation
                            if isinstance(provider, DevelopmentProvider):
                                provider.bind_project(project)
                                development_providers[key] = provider
                            engines[key].conversation = AccountProvider(
                                engines[key].conversation, project.account, key
                            )
                        verification = state.event_verification
                        if (
                            key in development_providers
                            and state.policy.merge
                            and state.next_event == EventKind.CI_SUCCEEDED.value
                            and verification
                            and verification.outcome == CheckStatus.SUCCESS
                            and isinstance(verification.dependency, PullRequestChecks)
                            and verification.dependency.head_sha
                        ):
                            dep = verification.dependency
                            await development_providers[key].merge_verified(
                                dep.target, dep.head_sha
                            )
                        before = state.revision
                        state = await engines[key].tick(key)
                        if state.phase not in (Phase.SUBMITTING, Phase.GENERATING):
                            self.release_generation(key)
                        if state.control == Control.PAUSED:
                            self.record(key, "blocker: " + state.diagnostic)
                        elif state.revision != before:
                            self.record(key, state.phase.value)
                        # Polling an unchanged state is not development progress.
                        return state.revision != before
                    except OwnershipError:
                        self.record(key, "ownership busy")
                    except Exception as exc:
                        self.record(key, "error: " + type(exc).__name__)
                        raise

                if rounds is None:
                    pending = {}
                    try:
                        while True:
                            projects = self.scheduling_order(self.projects())
                            for project in projects:
                                key = project.execution_id
                                if key in pending and pending[key].done():
                                    task = pending.pop(key)
                                    try:
                                        if task.result() and on_tick:
                                            on_tick(key)
                                    except Exception:
                                        self.pause_failed(key)
                                if key not in pending:
                                    pending[key] = asyncio.create_task(step(project))
                            if (
                                projects
                                and all(
                                    (s := self.store.load(p.execution_id)).control != Control.ACTIVE
                                    or s.phase == Phase.COMPLETE
                                    for p in projects
                                )
                                and all(t.done() for t in pending.values())
                            ):
                                return
                            await asyncio.sleep(interval)
                    finally:
                        for task in pending.values():
                            task.cancel()
                        await asyncio.gather(*pending.values(), return_exceptions=True)

                results = await asyncio.gather(*(step(p) for p in projects), return_exceptions=True)
                # Isolate unexpected failures and pause affected projects.
                for project, result in zip(projects, results, strict=True):
                    if isinstance(result, Exception):
                        self.pause_failed(project.execution_id)
                count += 1
                if rounds is not None and count >= rounds:
                    return
                if projects and all(
                    (s := self.store.load(p.execution_id)).control != Control.ACTIVE
                    or s.phase == Phase.COMPLETE
                    for p in projects
                ):
                    return
                await asyncio.sleep(interval)

    def pause_failed(self, key):
        from .engine import Engine

        try:
            Engine(self.store, None, None, None, None, None).pause(key)
        except OwnershipError:
            pass

    def report(self):
        output = {}
        for p in self.projects():
            state = self.store.load(p.execution_id)
            with self.store.transaction() as db:
                events = [
                    (kind, json.loads(data))
                    for kind, data in db.execute(
                        "SELECT kind,data FROM journal WHERE execution=? ORDER BY sequence",
                        (p.execution_id,),
                    )
                ]
                tasks = db.execute(
                    "SELECT COUNT(*) FROM archive WHERE product=?", (state.product,)
                ).fetchone()[0]
                requests = db.execute(
                    "SELECT COUNT(*) FROM requests WHERE execution=?", (p.execution_id,)
                ).fetchone()[0]
            failed = set()
            resolved = set()
            accepted_requests = set()
            duplicates = 0
            for kind, data in events:
                if kind == "submission.accepted" and (request := data.get("request_id")):
                    duplicates += int(request in accepted_requests)
                    accepted_requests.add(request)
                if kind == "github.verified":
                    for result in data.get("results", []):
                        dep = result["dependency"]
                        key = (
                            dep.get("repository"),
                            dep.get("run_id"),
                            json.dumps(dep.get("target"), sort_keys=True),
                            dep.get("job_id"),
                        )
                        outcome = result["verification"]["outcome"]
                        if outcome in {"failure", "cancelled", "timed_out"}:
                            failed.add(key)
                        elif outcome == "success" and key in failed:
                            resolved.add(key)
            generations = self.store.rollover_history(p.execution_id)
            output[p.execution_id] = {
                "verified_tasks": tasks,
                "merged_prs": len({(t.repository, t.pull_request) for t in state.merged_targets}),
                "acceptance_criteria": len(
                    {
                        e.criterion_id
                        for e in self.store.evidence(p.execution_id)
                        if e.result.value == "passed"
                    }
                ),
                "ci_failures_resolved": len(resolved),
                "conversation_recoveries": sum(r.get("stage") == "complete" for r in generations),
                "duplicate_requests": duplicates,
                "manual_interventions": sum(
                    k in {"control", "blockers.resolved", "correction.reopened"} for k, _ in events
                ),
                "unresolved_blockers": len(state.blockers) + int(state.control == Control.PAUSED),
                "requests": requests,
                "status": state.control.value,
            }
        return output
