"""Deterministic tests for the passive durable-run ledger foundation."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from agent.durable_run_ledger import (
    DurableRunLedger,
    EventRecord,
    EventState,
    EvidenceRecord,
    EvidenceState,
    RunRecord,
    RunState,
    StepRecord,
    StepState,
)


def _run(*, state: RunState = RunState.CREATED) -> RunRecord:
    return RunRecord(
        id="run-1",
        objective="Produce a verified artifact",
        state=state,
        created_at="2026-08-04T10:00:00+00:00",
        updated_at="2026-08-04T10:00:00+00:00",
        session_id="session-1",
        metadata={"contract": "tests pass"},
    )


def test_fresh_database_migrates_to_current_schema(tmp_path):
    db_path = tmp_path / "durable_runs.db"

    with DurableRunLedger(db_path) as ledger:
        tables = {
            row[0]
            for row in ledger._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        version = ledger._conn.execute("PRAGMA user_version").fetchone()[0]
        foreign_keys = ledger._conn.execute("PRAGMA foreign_keys").fetchone()[0]

    assert version == 3
    assert {"durable_runs", "durable_run_steps", "durable_run_events", "durable_run_evidence"} <= tables
    assert foreign_keys == 1


def test_concurrent_first_open_serializes_schema_migration(tmp_path):
    db_path = tmp_path / "durable_runs.db"
    ready = threading.Barrier(8)

    def open_ledger(_: int) -> int:
        ready.wait()
        with DurableRunLedger(db_path) as ledger:
            return ledger._conn.execute("PRAGMA user_version").fetchone()[0]

    with ThreadPoolExecutor(max_workers=8) as executor:
        versions = list(executor.map(open_ledger, range(8)))

    assert versions == [3] * 8


def test_snapshot_round_trip_is_deterministic_and_keeps_entities_distinct(tmp_path):
    with DurableRunLedger(tmp_path / "durable_runs.db") as ledger:
        ledger.create_run(_run())
        ledger.create_step(
            StepRecord(
                id="step-2",
                run_id="run-1",
                ordinal=2,
                name="Verify",
                state=StepState.PENDING,
                created_at="2026-08-04T10:02:00+00:00",
                updated_at="2026-08-04T10:02:00+00:00",
            )
        )
        ledger.create_step(
            StepRecord(
                id="step-1",
                run_id="run-1",
                ordinal=1,
                name="Build",
                state=StepState.RUNNING,
                created_at="2026-08-04T10:01:00+00:00",
                updated_at="2026-08-04T10:01:00+00:00",
                idempotency_key="build:v1",
                metadata={"attempt": 1},
            )
        )
        ledger.append_event(
            EventRecord(
                id="event-2",
                run_id="run-1",
                step_id="step-1",
                kind="tool.returned",
                state=EventState.COMMITTED,
                occurred_at="2026-08-04T10:01:02+00:00",
                payload={"exit_code": 0},
            )
        )
        ledger.append_event(
            EventRecord(
                id="event-1",
                run_id="run-1",
                step_id="step-1",
                kind="tool.started",
                state=EventState.OBSERVED,
                occurred_at="2026-08-04T10:01:01+00:00",
            )
        )
        ordinary_provenance = ledger._conn.execute(
            "SELECT transition_generated FROM durable_run_events WHERE id = 'event-2'"
        ).fetchone()[0]
        ledger.add_evidence(
            EvidenceRecord(
                id="evidence-1",
                run_id="run-1",
                step_id="step-1",
                event_id="event-2",
                kind="test-output",
                state=EvidenceState.VERIFIED,
                captured_at="2026-08-04T10:01:03+00:00",
                summary="1 passed",
                uri="file:///tmp/report.txt",
                digest="sha256:abc",
                metadata={"scope": "targeted"},
            )
        )

        snapshot = ledger.get_snapshot("run-1")

    assert snapshot is not None
    assert snapshot.run == _run()
    assert [step.id for step in snapshot.steps] == ["step-1", "step-2"]
    assert [event.id for event in snapshot.events] == ["event-1", "event-2"]
    assert [item.id for item in snapshot.evidence] == ["evidence-1"]
    assert ordinary_provenance == 0
    assert snapshot.events[1].payload == {"exit_code": 0}
    assert snapshot.evidence[0].metadata == {"scope": "targeted"}


def test_snapshot_reads_run_children_and_evidence_in_one_transaction(tmp_path):
    with DurableRunLedger(tmp_path / "durable_runs.db") as ledger:
        ledger.create_run(_run())
        statements = []
        ledger._conn.set_trace_callback(statements.append)

        snapshot = ledger.get_snapshot("run-1")

    assert snapshot is not None
    normalized = [statement.strip().upper() for statement in statements]
    assert normalized[0] == "BEGIN"
    assert normalized[-1] == "COMMIT"
    assert sum(statement.startswith("SELECT") for statement in normalized) == 4


@pytest.mark.parametrize("run_state", [RunState.INTERRUPTED, RunState.UNKNOWN])
@pytest.mark.parametrize("step_state", [StepState.INTERRUPTED, StepState.UNKNOWN])
def test_interrupted_and_unknown_execution_are_first_class_states(
    tmp_path, run_state, step_state
):
    with DurableRunLedger(tmp_path / f"{run_state.value}-{step_state.value}.db") as ledger:
        ledger.create_run(_run(state=run_state))
        ledger.create_step(
            StepRecord(
                id="step-1",
                run_id="run-1",
                ordinal=1,
                name="Ambiguous side effect",
                state=step_state,
                created_at="2026-08-04T10:01:00+00:00",
                updated_at="2026-08-04T10:01:01+00:00",
            )
        )
        ledger.append_event(
            EventRecord(
                id="event-1",
                run_id="run-1",
                step_id="step-1",
                kind="process.lost",
                state=(
                    EventState.INTERRUPTED
                    if step_state is StepState.INTERRUPTED
                    else EventState.UNKNOWN
                ),
                occurred_at="2026-08-04T10:01:01+00:00",
            )
        )
        snapshot = ledger.get_snapshot("run-1")

    assert snapshot is not None
    assert snapshot.run.state is run_state
    assert snapshot.steps[0].state is step_state
    assert snapshot.events[0].state.value == step_state.value


def test_foreign_keys_prevent_cross_run_or_orphan_evidence(tmp_path):
    with DurableRunLedger(tmp_path / "durable_runs.db") as ledger:
        ledger.create_run(_run())
        ledger.create_step(
            StepRecord(
                id="step-1",
                run_id="run-1",
                ordinal=1,
                name="Build",
                state=StepState.RUNNING,
                created_at="2026-08-04T10:01:00+00:00",
                updated_at="2026-08-04T10:01:00+00:00",
            )
        )

        with pytest.raises(sqlite3.IntegrityError):
            ledger.add_evidence(
                EvidenceRecord(
                    id="evidence-orphan",
                    run_id="run-1",
                    step_id="missing-step",
                    event_id=None,
                    kind="test-output",
                    state=EvidenceState.CAPTURED,
                    captured_at="2026-08-04T10:01:02+00:00",
                    summary="not attachable",
                )
            )

        snapshot = ledger.get_snapshot("run-1")

    assert snapshot is not None
    assert snapshot.evidence == ()


def test_schema_migration_is_idempotent_and_refuses_newer_database(tmp_path):
    db_path = tmp_path / "durable_runs.db"
    with DurableRunLedger(db_path) as ledger:
        ledger.create_run(_run())
    with DurableRunLedger(db_path) as reopened:
        snapshot = reopened.get_snapshot("run-1")
        assert snapshot is not None
        assert snapshot.run == _run()

    future_path = tmp_path / "future.db"
    conn = sqlite3.connect(future_path)
    conn.execute("PRAGMA user_version=4")
    conn.close()

    with pytest.raises(RuntimeError, match="newer schema version 4"):
        DurableRunLedger(future_path)


@pytest.mark.parametrize(
    ("method_name", "record", "table", "record_id"),
    [
        (
            "create_run",
            RunRecord(
                id="bad-run",
                objective="bad metadata",
                state=RunState.CREATED,
                created_at="2026-08-04T10:00:00+00:00",
                updated_at="2026-08-04T10:00:00+00:00",
                metadata=[],  # type: ignore[arg-type]
            ),
            "durable_runs",
            "bad-run",
        ),
        (
            "create_step",
            StepRecord(
                id="bad-step",
                run_id="run-1",
                ordinal=1,
                name="bad metadata",
                state=StepState.PENDING,
                created_at="2026-08-04T10:00:00+00:00",
                updated_at="2026-08-04T10:00:00+00:00",
                metadata=[],  # type: ignore[arg-type]
            ),
            "durable_run_steps",
            "bad-step",
        ),
        (
            "append_event",
            EventRecord(
                id="bad-event",
                run_id="run-1",
                kind="bad.payload",
                state=EventState.OBSERVED,
                occurred_at="2026-08-04T10:00:00+00:00",
                payload=[],  # type: ignore[arg-type]
            ),
            "durable_run_events",
            "bad-event",
        ),
        (
            "add_evidence",
            EvidenceRecord(
                id="bad-evidence",
                run_id="run-1",
                kind="bad-metadata",
                state=EvidenceState.CAPTURED,
                captured_at="2026-08-04T10:00:00+00:00",
                summary="invalid",
                metadata=[],  # type: ignore[arg-type]
            ),
            "durable_run_evidence",
            "bad-evidence",
        ),
    ],
)
def test_write_apis_reject_non_object_json_before_persistence(
    tmp_path, method_name, record, table, record_id
):
    with DurableRunLedger(tmp_path / "durable_runs.db") as ledger:
        if method_name != "create_run":
            ledger.create_run(_run())

        with pytest.raises(ValueError, match="must contain an object"):
            getattr(ledger, method_name)(record)

        count = ledger._conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE id = ?", (record_id,)
        ).fetchone()[0]

    assert count == 0
