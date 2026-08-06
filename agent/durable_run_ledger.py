"""Passive SQLite storage foundation for durable, resumable agent runs.

This module owns data only. It does not hook the agent loop, execute tools,
recover work, enforce transitions, or expose UI. Callers provide identifiers
and timestamps so writes and tests remain deterministic.
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from numbers import Real
from pathlib import Path
from typing import Any, Optional, cast

from hermes_constants import get_hermes_home


_SCHEMA_VERSION = 3
# SQLite stores PRAGMA busy_timeout in a signed 32-bit millisecond integer.
_SQLITE_MAX_BUSY_TIMEOUT_MS = 2_147_483_647


class RunState(str, Enum):
    CREATED = "created"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    UNKNOWN = "unknown"


class StepState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    UNKNOWN = "unknown"


class EventState(str, Enum):
    OBSERVED = "observed"
    COMMITTED = "committed"
    REJECTED = "rejected"
    INTERRUPTED = "interrupted"
    UNKNOWN = "unknown"


class EvidenceState(str, Enum):
    CAPTURED = "captured"
    VERIFIED = "verified"
    REJECTED = "rejected"
    UNKNOWN = "unknown"


class TransitionResult(str, Enum):
    """Outcome of a guarded event-plus-projection transaction."""

    APPLIED = "applied"
    NO_OP = "no_op"
    CONFLICT = "conflict"


class OwnershipResult(str, Enum):
    """Outcome of an exact, guarded ownership claim or release."""

    APPLIED = "applied"
    NO_OP = "no_op"
    CONFLICT = "conflict"


_RUN_TRANSITIONS = frozenset(
    {
        (RunState.CREATED, RunState.RUNNING),
        (RunState.CREATED, RunState.CANCELLED),
        (RunState.RUNNING, RunState.PAUSED),
        (RunState.RUNNING, RunState.COMPLETED),
        (RunState.RUNNING, RunState.FAILED),
        (RunState.RUNNING, RunState.CANCELLED),
        (RunState.RUNNING, RunState.INTERRUPTED),
        (RunState.RUNNING, RunState.UNKNOWN),
        (RunState.PAUSED, RunState.RUNNING),
        (RunState.PAUSED, RunState.CANCELLED),
        (RunState.PAUSED, RunState.INTERRUPTED),
        (RunState.INTERRUPTED, RunState.RUNNING),
        (RunState.INTERRUPTED, RunState.CANCELLED),
        (RunState.INTERRUPTED, RunState.UNKNOWN),
    }
)
_RUN_UNKNOWN_RESOLUTIONS = frozenset(
    {
        (RunState.UNKNOWN, RunState.COMPLETED),
        (RunState.UNKNOWN, RunState.FAILED),
        (RunState.UNKNOWN, RunState.CANCELLED),
        (RunState.UNKNOWN, RunState.INTERRUPTED),
    }
)
_STEP_TRANSITIONS = frozenset(
    {
        (StepState.PENDING, StepState.RUNNING),
        (StepState.PENDING, StepState.SKIPPED),
        (StepState.PENDING, StepState.CANCELLED),
        (StepState.RUNNING, StepState.SUCCEEDED),
        (StepState.RUNNING, StepState.FAILED),
        (StepState.RUNNING, StepState.CANCELLED),
        (StepState.RUNNING, StepState.INTERRUPTED),
        (StepState.RUNNING, StepState.UNKNOWN),
        (StepState.INTERRUPTED, StepState.RUNNING),
        (StepState.INTERRUPTED, StepState.CANCELLED),
        (StepState.INTERRUPTED, StepState.UNKNOWN),
    }
)
_STEP_UNKNOWN_RESOLUTIONS = frozenset(
    {
        (StepState.UNKNOWN, StepState.SUCCEEDED),
        (StepState.UNKNOWN, StepState.FAILED),
        (StepState.UNKNOWN, StepState.CANCELLED),
        (StepState.UNKNOWN, StepState.INTERRUPTED),
    }
)
_ONE_STEP_RUN_TRANSITIONS = frozenset(
    {
        (RunState.RUNNING, StepState.RUNNING, RunState.COMPLETED, StepState.SUCCEEDED),
        (RunState.RUNNING, StepState.RUNNING, RunState.FAILED, StepState.FAILED),
        (
            RunState.RUNNING,
            StepState.RUNNING,
            RunState.CANCELLED,
            StepState.CANCELLED,
        ),
        (RunState.RUNNING, StepState.RUNNING, RunState.UNKNOWN, StepState.UNKNOWN),
    }
)

_TRANSITION_PAYLOAD_KEY = "_durable_transition"


@dataclass(frozen=True)
class RunRecord:
    id: str
    objective: str
    state: RunState
    created_at: str
    updated_at: str
    session_id: Optional[str] = None
    parent_run_id: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExecutionOwner:
    """Process identity plus a unique claim generation.

    ``process_start_time`` is required for new claims because a PID alone can
    name an unrelated process after PID reuse. It remains optional in the type
    so migrated rows and recovery probes can represent unavailable evidence.
    """

    pid: int
    process_start_time: Optional[int]
    generation: str


@dataclass(frozen=True)
class StepRecord:
    id: str
    run_id: str
    ordinal: int
    name: str
    state: StepState
    created_at: str
    updated_at: str
    idempotency_key: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)
    owner: Optional[ExecutionOwner] = None


@dataclass(frozen=True)
class EventRecord:
    id: str
    run_id: str
    kind: str
    state: EventState
    occurred_at: str
    step_id: Optional[str] = None
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class EvidenceRecord:
    id: str
    run_id: str
    kind: str
    state: EvidenceState
    captured_at: str
    summary: str
    step_id: Optional[str] = None
    event_id: Optional[str] = None
    uri: Optional[str] = None
    digest: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RunSnapshot:
    run: RunRecord
    steps: tuple[StepRecord, ...]
    events: tuple[EventRecord, ...]
    evidence: tuple[EvidenceRecord, ...]


def _enum_values(enum_type: type[Enum]) -> str:
    return ", ".join(f"'{member.value}'" for member in enum_type)


_MIGRATION_1 = (
    f"""CREATE TABLE durable_runs (
        id TEXT PRIMARY KEY,
        objective TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ({_enum_values(RunState)})),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        session_id TEXT,
        parent_run_id TEXT REFERENCES durable_runs(id),
        metadata_json TEXT NOT NULL DEFAULT '{{}}'
    )""",
    f"""CREATE TABLE durable_run_steps (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES durable_runs(id) ON DELETE CASCADE,
        ordinal INTEGER NOT NULL CHECK (ordinal >= 0),
        name TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ({_enum_values(StepState)})),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        idempotency_key TEXT,
        metadata_json TEXT NOT NULL DEFAULT '{{}}',
        UNIQUE (run_id, id),
        UNIQUE (run_id, ordinal)
    )""",
    f"""CREATE TABLE durable_run_events (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES durable_runs(id) ON DELETE CASCADE,
        step_id TEXT,
        kind TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ({_enum_values(EventState)})),
        occurred_at TEXT NOT NULL,
        payload_json TEXT NOT NULL DEFAULT '{{}}',
        UNIQUE (run_id, id),
        FOREIGN KEY (run_id, step_id)
            REFERENCES durable_run_steps(run_id, id)
    )""",
    f"""CREATE TABLE durable_run_evidence (
        id TEXT PRIMARY KEY,
        run_id TEXT NOT NULL REFERENCES durable_runs(id) ON DELETE CASCADE,
        step_id TEXT,
        event_id TEXT,
        kind TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ({_enum_values(EvidenceState)})),
        captured_at TEXT NOT NULL,
        summary TEXT NOT NULL,
        uri TEXT,
        digest TEXT,
        metadata_json TEXT NOT NULL DEFAULT '{{}}',
        FOREIGN KEY (run_id, step_id)
            REFERENCES durable_run_steps(run_id, id),
        FOREIGN KEY (run_id, event_id)
            REFERENCES durable_run_events(run_id, id)
    )""",
    "CREATE INDEX idx_durable_runs_session ON durable_runs(session_id, created_at, id)",
    "CREATE INDEX idx_durable_run_steps_run ON durable_run_steps(run_id, ordinal, id)",
    "CREATE INDEX idx_durable_run_events_run ON durable_run_events(run_id, occurred_at, id)",
    "CREATE INDEX idx_durable_run_evidence_run ON durable_run_evidence(run_id, captured_at, id)",
)

_MIGRATION_2 = (
    """ALTER TABLE durable_run_events
       ADD COLUMN transition_generated INTEGER NOT NULL DEFAULT 0
       CHECK (transition_generated IN (0, 1))""",
)

_MIGRATION_3 = (
    "ALTER TABLE durable_run_steps ADD COLUMN owner_pid INTEGER",
    "ALTER TABLE durable_run_steps ADD COLUMN owner_process_start_time INTEGER",
    "ALTER TABLE durable_run_steps ADD COLUMN owner_generation TEXT",
)

_MIGRATIONS = {1: _MIGRATION_1, 2: _MIGRATION_2, 3: _MIGRATION_3}


def _json_dump(value: Mapping[str, Any]) -> str:
    """Return one canonical JSON representation for stable persistence."""
    if not isinstance(value, Mapping):
        raise ValueError("ledger JSON fields must contain an object")
    return json.dumps(
        value,
        allow_nan=False,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _json_load(value: str) -> Mapping[str, Any]:
    loaded = json.loads(value)
    if not isinstance(loaded, dict):
        raise ValueError("ledger JSON fields must contain an object")
    return loaded


class DurableRunLedger:
    """Small profile-local ledger with explicit, versioned schema migration."""

    def __init__(self, db_path: Optional[Path] = None, *, timeout: object = 5.0):
        timeout_seconds, busy_timeout_ms = self._validate_timeout(timeout)
        self.db_path = Path(db_path or (get_hermes_home() / "durable_runs.db"))
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, timeout=timeout_seconds)
        self._conn.row_factory = sqlite3.Row
        try:
            from hermes_state import apply_wal_with_fallback

            apply_wal_with_fallback(self._conn, db_label="durable_runs.db")
            self._conn.execute(f"PRAGMA busy_timeout={busy_timeout_ms}")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._migrate()
        except BaseException:
            self._conn.close()
            raise

    @staticmethod
    def _validate_timeout(timeout: object) -> tuple[float, int]:
        """Validate seconds and return SQLite's bounded millisecond timeout."""
        numeric_timeout = cast(Any, timeout)
        if isinstance(timeout, bool):
            raise TypeError("timeout must be a finite positive number")
        if not isinstance(timeout, Real):
            # Keep unsupported numeric types as TypeError, but normalize a
            # finite-looking value whose float conversion overflows to the
            # same deterministic ValueError as an oversized Real.
            try:
                converted = float(numeric_timeout)
            except TypeError:
                raise TypeError("timeout must be a finite positive number") from None
            except (OverflowError, ValueError):
                raise ValueError("timeout exceeds SQLite's maximum") from None
            if not math.isfinite(converted):
                raise ValueError("timeout exceeds SQLite's maximum")
            raise TypeError("timeout must be a finite positive number")
        try:
            busy_timeout_ms = math.ceil(numeric_timeout * 1000)
        except (OverflowError, TypeError, ValueError):
            raise ValueError("timeout must produce a bounded millisecond value") from None
        if not 1 <= busy_timeout_ms <= _SQLITE_MAX_BUSY_TIMEOUT_MS:
            raise ValueError("timeout must produce a bounded millisecond value")
        try:
            timeout_seconds = float(numeric_timeout)
        except (OverflowError, ValueError):
            raise ValueError("timeout exceeds SQLite's maximum") from None
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("timeout must be a finite positive number")
        return timeout_seconds, busy_timeout_ms

    def __enter__(self) -> "DurableRunLedger":
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.close()

    def close(self) -> None:
        self._conn.close()

    def _migrate(self) -> None:
        # Serialize the version read and the full migration chain. Reading the
        # version before taking the write lock lets two first-openers both see
        # version 0 and race to create the same tables.
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            current = int(self._conn.execute("PRAGMA user_version").fetchone()[0])
            if current > _SCHEMA_VERSION:
                raise RuntimeError(
                    f"durable run ledger has newer schema version {current}; "
                    f"this build supports {_SCHEMA_VERSION}"
                )
            for version in range(current + 1, _SCHEMA_VERSION + 1):
                statements = _MIGRATIONS[version]
                for statement in statements:
                    self._conn.execute(statement)
                self._conn.execute(f"PRAGMA user_version={version}")
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise

    def create_run(self, record: RunRecord) -> None:
        with self._conn:
            self._conn.execute(
                """INSERT INTO durable_runs
                   (id, objective, state, created_at, updated_at, session_id,
                    parent_run_id, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record.id,
                    record.objective,
                    RunState(record.state).value,
                    record.created_at,
                    record.updated_at,
                    record.session_id,
                    record.parent_run_id,
                    _json_dump(record.metadata),
                ),
            )

    def create_step(self, record: StepRecord) -> None:
        if record.owner is not None and (
            StepState(record.state) is not StepState.RUNNING
            or not self._valid_owner(record.owner)
        ):
            raise ValueError(
                "new step ownership requires running state, pid, process start time, "
                "and generation"
            )
        with self._conn:
            self._conn.execute(
                """INSERT INTO durable_run_steps
                   (id, run_id, ordinal, name, state, created_at, updated_at,
                    idempotency_key, metadata_json, owner_pid,
                    owner_process_start_time, owner_generation)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record.id,
                    record.run_id,
                    record.ordinal,
                    record.name,
                    StepState(record.state).value,
                    record.created_at,
                    record.updated_at,
                    record.idempotency_key,
                    _json_dump(record.metadata),
                    record.owner.pid if record.owner is not None else None,
                    record.owner.process_start_time if record.owner is not None else None,
                    record.owner.generation if record.owner is not None else None,
                ),
            )

    @staticmethod
    def _valid_owner(owner: ExecutionOwner) -> bool:
        return (
            type(owner.pid) is int
            and owner.pid > 0
            and type(owner.process_start_time) is int
            and owner.process_start_time >= 0
            and isinstance(owner.generation, str)
            and bool(owner.generation)
        )

    def claim_step_ownership(
        self, run_id: str, step_id: str, owner: ExecutionOwner
    ) -> OwnershipResult:
        """Claim one running step, rejecting incomplete or concurrent owners."""
        if not self._valid_owner(owner):
            return OwnershipResult.CONFLICT
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                """SELECT state, owner_pid, owner_process_start_time, owner_generation
                   FROM durable_run_steps WHERE run_id = ? AND id = ?""",
                (run_id, step_id),
            ).fetchone()
            if row is None or row["state"] != StepState.RUNNING.value:
                self._conn.rollback()
                return OwnershipResult.CONFLICT
            stored = (
                row["owner_pid"],
                row["owner_process_start_time"],
                row["owner_generation"],
            )
            requested = (owner.pid, owner.process_start_time, owner.generation)
            if stored == requested:
                self._conn.commit()
                return OwnershipResult.NO_OP
            if stored != (None, None, None):
                self._conn.rollback()
                return OwnershipResult.CONFLICT
            updated = self._conn.execute(
                """UPDATE durable_run_steps
                   SET owner_pid = ?, owner_process_start_time = ?, owner_generation = ?
                   WHERE run_id = ? AND id = ? AND state = 'running'
                     AND owner_pid IS NULL
                     AND owner_process_start_time IS NULL
                     AND owner_generation IS NULL""",
                (*requested, run_id, step_id),
            )
            if updated.rowcount != 1:
                self._conn.rollback()
                return OwnershipResult.CONFLICT
            self._conn.commit()
            return OwnershipResult.APPLIED
        except BaseException:
            self._conn.rollback()
            raise

    def release_step_ownership(
        self, run_id: str, step_id: str, owner: ExecutionOwner
    ) -> OwnershipResult:
        """Release only the exact process identity and claim generation."""
        if not self._valid_owner(owner):
            return OwnershipResult.CONFLICT
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                """SELECT owner_pid, owner_process_start_time, owner_generation
                   FROM durable_run_steps WHERE run_id = ? AND id = ?""",
                (run_id, step_id),
            ).fetchone()
            if row is None:
                self._conn.rollback()
                return OwnershipResult.CONFLICT
            stored = (
                row["owner_pid"],
                row["owner_process_start_time"],
                row["owner_generation"],
            )
            if stored == (None, None, None):
                self._conn.rollback()
                return OwnershipResult.CONFLICT
            requested = (owner.pid, owner.process_start_time, owner.generation)
            if stored != requested:
                self._conn.rollback()
                return OwnershipResult.CONFLICT
            updated = self._conn.execute(
                """UPDATE durable_run_steps
                   SET owner_pid = NULL, owner_process_start_time = NULL,
                       owner_generation = NULL
                   WHERE run_id = ? AND id = ?
                     AND owner_pid = ? AND owner_process_start_time = ?
                     AND owner_generation = ?""",
                (run_id, step_id, *requested),
            )
            if updated.rowcount != 1:
                self._conn.rollback()
                return OwnershipResult.CONFLICT
            self._conn.commit()
            return OwnershipResult.APPLIED
        except BaseException:
            self._conn.rollback()
            raise

    def append_event(self, record: EventRecord) -> None:
        if not isinstance(record.payload, Mapping):
            raise ValueError("ledger JSON fields must contain an object")
        if _TRANSITION_PAYLOAD_KEY in record.payload:
            raise ValueError(f"event payload key {_TRANSITION_PAYLOAD_KEY!r} is reserved")
        payload_json = _json_dump(record.payload)
        with self._conn:
            self._insert_event(record, payload_json, transition_generated=False)

    def transition_run(
        self,
        expected_state: RunState,
        target_state: RunState,
        event: EventRecord,
        *,
        authoritative_evidence: bool = False,
    ) -> TransitionResult:
        """Atomically append ``event`` and compare-transition its run projection."""
        if type(authoritative_evidence) is not bool:
            raise TypeError("authoritative_evidence must be a bool")
        expected_state = RunState(expected_state)
        target_state = RunState(target_state)
        edge = (expected_state, target_state)
        allowed = edge in _RUN_TRANSITIONS or (
            authoritative_evidence and edge in _RUN_UNKNOWN_RESOLUTIONS
        )
        if not allowed or event.step_id is not None:
            return TransitionResult.CONFLICT
        payload_json = self._transition_payload_json(
            event,
            projection="run",
            projection_id=event.run_id,
            expected_state=expected_state.value,
            target_state=target_state.value,
            authoritative_evidence=authoritative_evidence,
        )

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            duplicate = self._duplicate_event_result(
                event,
                payload_json,
                table="durable_runs",
                projection_id=event.run_id,
                target_state=target_state.value,
            )
            if duplicate is not None:
                self._conn.commit()
                return duplicate
            current = self._conn.execute(
                "SELECT state FROM durable_runs WHERE id = ?", (event.run_id,)
            ).fetchone()
            if current is None or current["state"] != expected_state.value:
                self._conn.rollback()
                return TransitionResult.CONFLICT
            self._insert_event(event, payload_json, transition_generated=True)
            updated = self._conn.execute(
                """UPDATE durable_runs SET state = ?, updated_at = ?
                   WHERE id = ? AND state = ?""",
                (
                    target_state.value,
                    event.occurred_at,
                    event.run_id,
                    expected_state.value,
                ),
            )
            if updated.rowcount != 1:
                self._conn.rollback()
                return TransitionResult.CONFLICT
            self._conn.commit()
            return TransitionResult.APPLIED
        except BaseException:
            self._conn.rollback()
            raise

    def transition_step(
        self,
        step_id: str,
        expected_state: StepState,
        target_state: StepState,
        event: EventRecord,
        *,
        authoritative_evidence: bool = False,
    ) -> TransitionResult:
        """Atomically append ``event`` and compare-transition its step projection."""
        if type(authoritative_evidence) is not bool:
            raise TypeError("authoritative_evidence must be a bool")
        expected_state = StepState(expected_state)
        target_state = StepState(target_state)
        edge = (expected_state, target_state)
        allowed = edge in _STEP_TRANSITIONS or (
            authoritative_evidence and edge in _STEP_UNKNOWN_RESOLUTIONS
        )
        if not allowed or event.step_id != step_id:
            return TransitionResult.CONFLICT
        payload_json = self._transition_payload_json(
            event,
            projection="step",
            projection_id=step_id,
            expected_state=expected_state.value,
            target_state=target_state.value,
            authoritative_evidence=authoritative_evidence,
        )

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            duplicate = self._duplicate_event_result(
                event,
                payload_json,
                table="durable_run_steps",
                projection_id=step_id,
                target_state=target_state.value,
                run_id=event.run_id,
                require_unowned=(
                    expected_state is StepState.RUNNING
                    and target_state is not StepState.RUNNING
                ),
            )
            if duplicate is not None:
                self._conn.commit()
                return duplicate
            current = self._conn.execute(
                """SELECT state FROM durable_run_steps
                   WHERE run_id = ? AND id = ?""",
                (event.run_id, step_id),
            ).fetchone()
            if current is None or current["state"] != expected_state.value:
                self._conn.rollback()
                return TransitionResult.CONFLICT
            self._insert_event(event, payload_json, transition_generated=True)
            if expected_state is StepState.RUNNING and target_state is not StepState.RUNNING:
                updated = self._conn.execute(
                    """UPDATE durable_run_steps
                       SET state = ?, updated_at = ?, owner_pid = NULL,
                           owner_process_start_time = NULL, owner_generation = NULL
                       WHERE run_id = ? AND id = ? AND state = ?""",
                    (
                        target_state.value,
                        event.occurred_at,
                        event.run_id,
                        step_id,
                        expected_state.value,
                    ),
                )
            else:
                updated = self._conn.execute(
                    """UPDATE durable_run_steps SET state = ?, updated_at = ?
                       WHERE run_id = ? AND id = ? AND state = ?""",
                    (
                        target_state.value,
                        event.occurred_at,
                        event.run_id,
                        step_id,
                        expected_state.value,
                    ),
                )
            if updated.rowcount != 1:
                self._conn.rollback()
                return TransitionResult.CONFLICT
            self._conn.commit()
            return TransitionResult.APPLIED
        except BaseException:
            self._conn.rollback()
            raise

    def transition_one_step_run(
        self,
        *,
        run_id: str,
        step_id: str,
        expected_run_state: RunState,
        expected_step_state: StepState,
        target_run_state: RunState,
        target_step_state: StepState,
        run_event: EventRecord,
        step_event: EventRecord,
    ) -> TransitionResult:
        """Atomically transition one run and its producer-owned execution step."""
        self._validate_id("run_id", run_id)
        self._validate_id("step_id", step_id)
        if not isinstance(run_event, EventRecord) or not isinstance(
            step_event, EventRecord
        ):
            raise TypeError("run_event and step_event must be EventRecord values")
        self._validate_id("run_event id", run_event.id)
        self._validate_id("step_event id", step_event.id)
        for event_name, event in (
            ("run_event", run_event),
            ("step_event", step_event),
        ):
            for field_name in ("kind", "occurred_at"):
                value = getattr(event, field_name)
                if not isinstance(value, str):
                    raise TypeError(
                        f"{event_name} {field_name} must be a non-empty string"
                    )
                if not value:
                    raise ValueError(
                        f"{event_name} {field_name} must be a non-empty string"
                    )

        expected_run_state = RunState(expected_run_state)
        expected_step_state = StepState(expected_step_state)
        target_run_state = RunState(target_run_state)
        target_step_state = StepState(target_step_state)
        EventState(run_event.state)
        EventState(step_event.state)

        paired_edge = (
            expected_run_state,
            expected_step_state,
            target_run_state,
            target_step_state,
        )
        valid_shape = (
            run_event.id != step_event.id
            and run_event.run_id == run_id
            and run_event.step_id is None
            and step_event.run_id == run_id
            and step_event.step_id == step_id
        )
        if not valid_shape or paired_edge not in _ONE_STEP_RUN_TRANSITIONS:
            return TransitionResult.CONFLICT

        run_payload_json = self._transition_payload_json(
            run_event,
            projection="run",
            projection_id=run_id,
            expected_state=expected_run_state.value,
            target_state=target_run_state.value,
            authoritative_evidence=False,
        )
        step_payload_json = self._transition_payload_json(
            step_event,
            projection="step",
            projection_id=step_id,
            expected_state=expected_step_state.value,
            target_state=target_step_state.value,
            authoritative_evidence=False,
        )
        clears_owner = (
            expected_step_state is StepState.RUNNING
            and target_step_state is not StepState.RUNNING
        )

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            run_row = self._conn.execute(
                "SELECT state, updated_at FROM durable_runs WHERE id = ?", (run_id,)
            ).fetchone()
            step_row = self._conn.execute(
                "SELECT * FROM durable_run_steps WHERE id = ?", (step_id,)
            ).fetchone()
            run_event_row = self._conn.execute(
                "SELECT * FROM durable_run_events WHERE id = ?", (run_event.id,)
            ).fetchone()
            step_event_row = self._conn.execute(
                "SELECT * FROM durable_run_events WHERE id = ?", (step_event.id,)
            ).fetchone()

            relation_matches = step_row is not None and step_row["run_id"] == run_id
            step_state = step_row["state"] if step_row is not None else None
            owner_is_clear = step_row is not None and all(
                step_row[key] is None
                for key in (
                    "owner_pid",
                    "owner_process_start_time",
                    "owner_generation",
                )
            )
            exact_duplicate = (
                run_row is not None
                and run_row["state"] == target_run_state.value
                and run_row["updated_at"] == run_event.occurred_at
                and step_row is not None
                and relation_matches
                and step_state == target_step_state.value
                and step_row["updated_at"] == step_event.occurred_at
                and self._stored_event_matches(
                    run_event_row, run_event, run_payload_json
                )
                and self._stored_event_matches(
                    step_event_row, step_event, step_payload_json
                )
                and (not clears_owner or owner_is_clear)
            )
            if exact_duplicate:
                self._conn.commit()
                return TransitionResult.NO_OP

            can_apply = (
                run_row is not None
                and run_row["state"] == expected_run_state.value
                and relation_matches
                and step_state == expected_step_state.value
                and run_event_row is None
                and step_event_row is None
            )
            if not can_apply:
                self._conn.rollback()
                return TransitionResult.CONFLICT

            self._insert_event(run_event, run_payload_json, transition_generated=True)
            self._insert_event(step_event, step_payload_json, transition_generated=True)
            if clears_owner:
                step_updated = self._conn.execute(
                    """UPDATE durable_run_steps
                       SET state = ?, updated_at = ?, owner_pid = NULL,
                           owner_process_start_time = NULL, owner_generation = NULL
                       WHERE run_id = ? AND id = ? AND state = ?""",
                    (
                        target_step_state.value,
                        step_event.occurred_at,
                        run_id,
                        step_id,
                        expected_step_state.value,
                    ),
                )
            else:
                step_updated = self._conn.execute(
                    """UPDATE durable_run_steps SET state = ?, updated_at = ?
                       WHERE run_id = ? AND id = ? AND state = ?""",
                    (
                        target_step_state.value,
                        step_event.occurred_at,
                        run_id,
                        step_id,
                        expected_step_state.value,
                    ),
                )
            if step_updated.rowcount != 1:
                self._conn.rollback()
                return TransitionResult.CONFLICT

            run_updated = self._conn.execute(
                """UPDATE durable_runs SET state = ?, updated_at = ?
                   WHERE id = ? AND state = ?""",
                (
                    target_run_state.value,
                    run_event.occurred_at,
                    run_id,
                    expected_run_state.value,
                ),
            )
            if run_updated.rowcount != 1:
                self._conn.rollback()
                return TransitionResult.CONFLICT
            self._conn.commit()
            return TransitionResult.APPLIED
        except BaseException:
            self._conn.rollback()
            raise

    @staticmethod
    def _validate_id(name: str, value: object) -> None:
        if not isinstance(value, str):
            raise TypeError(f"{name} must be a non-empty string")
        if not value:
            raise ValueError(f"{name} must be a non-empty string")

    @staticmethod
    def _stored_event_matches(
        row: Optional[sqlite3.Row], event: EventRecord, payload_json: str
    ) -> bool:
        return bool(
            row is not None
            and row["transition_generated"] == 1
            and row["run_id"] == event.run_id
            and row["step_id"] == event.step_id
            and row["kind"] == event.kind
            and row["state"] == EventState(event.state).value
            and row["occurred_at"] == event.occurred_at
            and row["payload_json"] == payload_json
        )

    def _insert_event(
        self,
        record: EventRecord,
        payload_json: str,
        *,
        transition_generated: bool,
    ) -> None:
        self._conn.execute(
            """INSERT INTO durable_run_events
               (id, run_id, step_id, kind, state, occurred_at, payload_json,
                transition_generated)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                record.id,
                record.run_id,
                record.step_id,
                record.kind,
                EventState(record.state).value,
                record.occurred_at,
                payload_json,
                int(transition_generated),
            ),
        )

    @staticmethod
    def _transition_payload_json(
        event: EventRecord,
        *,
        projection: str,
        projection_id: str,
        expected_state: str,
        target_state: str,
        authoritative_evidence: bool,
    ) -> str:
        if not isinstance(event.payload, Mapping):
            raise ValueError("ledger JSON fields must contain an object")
        if _TRANSITION_PAYLOAD_KEY in event.payload:
            raise ValueError(f"event payload key {_TRANSITION_PAYLOAD_KEY!r} is reserved")
        payload = dict(event.payload)
        payload[_TRANSITION_PAYLOAD_KEY] = {
            "authoritative_evidence": authoritative_evidence,
            "expected_state": expected_state,
            "projection": projection,
            "projection_id": projection_id,
            "target_state": target_state,
        }
        return _json_dump(payload)

    def _duplicate_event_result(
        self,
        event: EventRecord,
        payload_json: str,
        *,
        table: str,
        projection_id: str,
        target_state: str,
        run_id: Optional[str] = None,
        require_unowned: bool = False,
    ) -> Optional[TransitionResult]:
        row = self._conn.execute(
            "SELECT * FROM durable_run_events WHERE id = ?", (event.id,)
        ).fetchone()
        if row is None:
            return None
        event_matches = (
            row["transition_generated"] == 1
            and row["run_id"] == event.run_id
            and row["step_id"] == event.step_id
            and row["kind"] == event.kind
            and row["state"] == EventState(event.state).value
            and row["occurred_at"] == event.occurred_at
            and row["payload_json"] == payload_json
        )
        if run_id is None:
            projection = self._conn.execute(
                f"SELECT state FROM {table} WHERE id = ?", (projection_id,)
            ).fetchone()
        else:
            projection = self._conn.execute(
                f"SELECT * FROM {table} WHERE run_id = ? AND id = ?",
                (run_id, projection_id),
            ).fetchone()
        projection_matches = (
            projection is not None
            and projection["state"] == target_state
            and (
                not require_unowned
                or (
                    projection["owner_pid"] is None
                    and projection["owner_process_start_time"] is None
                    and projection["owner_generation"] is None
                )
            )
        )
        if event_matches and projection_matches:
            return TransitionResult.NO_OP
        return TransitionResult.CONFLICT

    def add_evidence(self, record: EvidenceRecord) -> None:
        with self._conn:
            self._conn.execute(
                """INSERT INTO durable_run_evidence
                   (id, run_id, step_id, event_id, kind, state, captured_at,
                    summary, uri, digest, metadata_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    record.id,
                    record.run_id,
                    record.step_id,
                    record.event_id,
                    record.kind,
                    EvidenceState(record.state).value,
                    record.captured_at,
                    record.summary,
                    record.uri,
                    record.digest,
                    _json_dump(record.metadata),
                ),
            )

    def get_snapshot(self, run_id: str) -> Optional[RunSnapshot]:
        # Keep the projection and all append-only children on one SQLite read
        # snapshot. Without an explicit transaction, a concurrent writer could
        # commit between SELECTs and return an internally inconsistent view.
        self._conn.execute("BEGIN")
        try:
            run_row = self._conn.execute(
                "SELECT * FROM durable_runs WHERE id = ?", (run_id,)
            ).fetchone()
            if run_row is None:
                self._conn.commit()
                return None
            step_rows = self._conn.execute(
                "SELECT * FROM durable_run_steps WHERE run_id = ? "
                "ORDER BY ordinal, id",
                (run_id,),
            ).fetchall()
            event_rows = self._conn.execute(
                "SELECT * FROM durable_run_events WHERE run_id = ? "
                "ORDER BY occurred_at, id",
                (run_id,),
            ).fetchall()
            evidence_rows = self._conn.execute(
                "SELECT * FROM durable_run_evidence WHERE run_id = ? "
                "ORDER BY captured_at, id",
                (run_id,),
            ).fetchall()
            self._conn.commit()
        except BaseException:
            self._conn.rollback()
            raise
        return RunSnapshot(
            run=self._run_from_row(run_row),
            steps=tuple(self._step_from_row(row) for row in step_rows),
            events=tuple(self._event_from_row(row) for row in event_rows),
            evidence=tuple(self._evidence_from_row(row) for row in evidence_rows),
        )

    @staticmethod
    def _run_from_row(row: sqlite3.Row) -> RunRecord:
        return RunRecord(
            id=row["id"],
            objective=row["objective"],
            state=RunState(row["state"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            session_id=row["session_id"],
            parent_run_id=row["parent_run_id"],
            metadata=_json_load(row["metadata_json"]),
        )

    @staticmethod
    def _step_from_row(row: sqlite3.Row) -> StepRecord:
        owner = None
        if any(
            row[key] is not None
            for key in ("owner_pid", "owner_process_start_time", "owner_generation")
        ):
            owner = ExecutionOwner(
                pid=row["owner_pid"],
                process_start_time=row["owner_process_start_time"],
                generation=row["owner_generation"],
            )
        return StepRecord(
            id=row["id"],
            run_id=row["run_id"],
            ordinal=row["ordinal"],
            name=row["name"],
            state=StepState(row["state"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            idempotency_key=row["idempotency_key"],
            metadata=_json_load(row["metadata_json"]),
            owner=owner,
        )

    @staticmethod
    def _event_from_row(row: sqlite3.Row) -> EventRecord:
        return EventRecord(
            id=row["id"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            kind=row["kind"],
            state=EventState(row["state"]),
            occurred_at=row["occurred_at"],
            payload=_json_load(row["payload_json"]),
        )

    @staticmethod
    def _evidence_from_row(row: sqlite3.Row) -> EvidenceRecord:
        return EvidenceRecord(
            id=row["id"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            event_id=row["event_id"],
            kind=row["kind"],
            state=EvidenceState(row["state"]),
            captured_at=row["captured_at"],
            summary=row["summary"],
            uri=row["uri"],
            digest=row["digest"],
            metadata=_json_load(row["metadata_json"]),
        )
