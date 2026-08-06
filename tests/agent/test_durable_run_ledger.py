"""Deterministic tests for the passive durable-run ledger foundation."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from decimal import Decimal
from fractions import Fraction

import pytest

from agent.durable_run_ledger import (
    DurableRunLedger,
    EventRecord,
    EventState,
    ExecutionOwner,
    EvidenceRecord,
    EvidenceState,
    RunRecord,
    RunState,
    StepRecord,
    StepState,
    TransitionResult,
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


def _running_pair(ledger: DurableRunLedger, *, run_id="run-1", step_id="step-1"):
    ledger.create_run(replace(_run(state=RunState.RUNNING), id=run_id))
    ledger.create_step(
        StepRecord(
            id=step_id,
            run_id=run_id,
            ordinal=0,
            name="Delegated child",
            state=StepState.RUNNING,
            created_at="2026-08-04T10:00:00+00:00",
            updated_at="2026-08-04T10:00:00+00:00",
            owner=ExecutionOwner(1234, 5678, "generation-1"),
        )
    )


def _paired_events(*, run_id="run-1", step_id="step-1", suffix="terminal"):
    return (
        EventRecord(
            id=f"run-event-{suffix}",
            run_id=run_id,
            step_id=None,
            kind="delegation.run.terminal",
            state=EventState.COMMITTED,
            occurred_at="2026-08-04T10:01:00+00:00",
            payload={"producer": "delegate_task"},
        ),
        EventRecord(
            id=f"step-event-{suffix}",
            run_id=run_id,
            step_id=step_id,
            kind="delegation.step.terminal",
            state=EventState.COMMITTED,
            occurred_at="2026-08-04T10:01:01+00:00",
            payload={"producer": "delegate_task"},
        ),
    )


def _transition_pair(
    ledger: DurableRunLedger,
    target_run_state: RunState,
    target_step_state: StepState,
    *,
    run_id="run-1",
    step_id="step-1",
    events=None,
):
    run_event, step_event = events or _paired_events(run_id=run_id, step_id=step_id)
    return ledger.transition_one_step_run(
        run_id=run_id,
        step_id=step_id,
        expected_run_state=RunState.RUNNING,
        expected_step_state=StepState.RUNNING,
        target_run_state=target_run_state,
        target_step_state=target_step_state,
        run_event=run_event,
        step_event=step_event,
    )


def test_constructor_applies_default_and_short_sqlite_timeout(tmp_path, monkeypatch):
    real_connect = sqlite3.connect
    observed = []

    def capture_connect(*args, **kwargs):
        observed.append(kwargs.get("timeout"))
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", capture_connect)
    with DurableRunLedger(tmp_path / "default.db") as default:
        assert default._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    with DurableRunLedger(tmp_path / "observer.db", timeout=0.150) as observer:
        assert observer._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 150

    assert observed == [5.0, 0.150]


@pytest.mark.parametrize("timeout", [0.000_001, Fraction(1, 10_000)])
def test_constructor_rounds_positive_sub_millisecond_timeout_up_to_one_ms(
    tmp_path, timeout
):
    with DurableRunLedger(tmp_path / "sub-ms.db", timeout=timeout) as ledger:
        assert ledger._conn.execute("PRAGMA busy_timeout").fetchone()[0] == 1


def test_constructor_accepts_exact_sqlite_maximum_busy_timeout(tmp_path):
    with DurableRunLedger(tmp_path / "max.db", timeout=2_147_483.647) as ledger:
        assert (
            ledger._conn.execute("PRAGMA busy_timeout").fetchone()[0]
            == 2_147_483_647
        )


@pytest.mark.parametrize(
    "timeout",
    [
        2_147_483.648,
        1e308,
        Fraction(10**10_000, 1),
        Decimal("1e10000"),
    ],
    ids=["max-plus-one-ms", "huge-float", "huge-fraction", "huge-decimal"],
)
def test_constructor_rejects_timeout_over_sqlite_max_before_path_creation(
    tmp_path, timeout
):
    db_path = tmp_path / "missing" / "nested" / "ledger.db"

    with pytest.raises(ValueError, match="timeout"):
        DurableRunLedger(db_path, timeout=timeout)

    assert not db_path.parent.exists()


@pytest.mark.parametrize(
    "timeout",
    [
        True,
        False,
        0,
        0.0,
        -0.1,
        float("inf"),
        float("-inf"),
        float("nan"),
        "0.15",
        None,
        Decimal("0.15"),
        object(),
    ],
)
def test_constructor_rejects_invalid_sqlite_timeout_before_open(tmp_path, timeout):
    db_path = tmp_path / "missing" / "invalid.db"
    error_type = (
        TypeError
        if isinstance(timeout, (str, Decimal)) or timeout is None
        else ValueError
    )
    if type(timeout) is bool or type(timeout) is object:
        error_type = TypeError
    with pytest.raises(error_type, match="timeout"):
        DurableRunLedger(db_path, timeout=timeout)
    assert not db_path.parent.exists()


@pytest.mark.parametrize(
    ("target_run_state", "target_step_state"),
    [
        (RunState.COMPLETED, StepState.SUCCEEDED),
        (RunState.FAILED, StepState.FAILED),
        (RunState.CANCELLED, StepState.CANCELLED),
        (RunState.UNKNOWN, StepState.UNKNOWN),
    ],
)
def test_one_step_run_applies_every_producer_terminal_pair_and_exact_retry(
    tmp_path, target_run_state, target_step_state
):
    events = _paired_events(suffix=target_run_state.value)
    with DurableRunLedger(tmp_path / f"{target_run_state.value}.db") as ledger:
        _running_pair(ledger)

        first = _transition_pair(
            ledger, target_run_state, target_step_state, events=events
        )
        retry = _transition_pair(
            ledger, target_run_state, target_step_state, events=events
        )
        snapshot = ledger.get_snapshot("run-1")

    assert first is TransitionResult.APPLIED
    assert retry is TransitionResult.NO_OP
    assert snapshot is not None
    assert snapshot.run.state is target_run_state
    assert snapshot.run.updated_at == events[0].occurred_at
    assert snapshot.steps[0].state is target_step_state
    assert snapshot.steps[0].updated_at == events[1].occurred_at
    assert snapshot.steps[0].owner is None
    assert [event.id for event in snapshot.events] == sorted(
        event.id for event in events
    )


@pytest.mark.parametrize(
    ("table", "projection_id", "event_index"),
    [
        ("durable_runs", "run-1", 0),
        ("durable_run_steps", "step-1", 1),
    ],
    ids=["run-updated-at", "step-updated-at"],
)
def test_one_step_run_projection_timestamp_mismatch_conflicts_without_repair(
    tmp_path, table, projection_id, event_index
):
    events = _paired_events()
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        _running_pair(ledger)
        assert (
            _transition_pair(
                ledger, RunState.COMPLETED, StepState.SUCCEEDED, events=events
            )
            is TransitionResult.APPLIED
        )
        ledger._conn.execute(
            f"UPDATE {table} SET updated_at = 'tampered' WHERE id = ?",
            (projection_id,),
        )
        ledger._conn.commit()
        snapshot_before_retry = ledger.get_snapshot("run-1")
        assert snapshot_before_retry is not None
        if event_index == 0:
            assert snapshot_before_retry.run.updated_at != events[event_index].occurred_at
        else:
            assert (
                snapshot_before_retry.steps[0].updated_at
                != events[event_index].occurred_at
            )

        statements = []
        ledger._conn.set_trace_callback(statements.append)
        try:
            result = _transition_pair(
                ledger, RunState.COMPLETED, StepState.SUCCEEDED, events=events
            )
        finally:
            ledger._conn.set_trace_callback(None)
        snapshot_after_retry = ledger.get_snapshot("run-1")

    normalized = [statement.strip().upper() for statement in statements]
    assert result is TransitionResult.CONFLICT
    assert normalized[0] == "BEGIN IMMEDIATE"
    assert normalized[-1] == "ROLLBACK"
    assert all(
        statement.startswith(("BEGIN", "SELECT", "ROLLBACK"))
        for statement in normalized
    )
    assert snapshot_after_retry == snapshot_before_retry


@pytest.mark.parametrize(
    "mutate",
    [
        lambda run_event, step_event: (
            replace(run_event, step_id="step-1"),
            step_event,
        ),
        lambda run_event, step_event: (run_event, replace(step_event, step_id=None)),
        lambda run_event, step_event: (
            replace(run_event, run_id="other-run"),
            step_event,
        ),
        lambda run_event, step_event: (
            run_event,
            replace(step_event, run_id="other-run"),
        ),
        lambda run_event, step_event: (
            replace(run_event, id=step_event.id),
            step_event,
        ),
    ],
)
def test_one_step_run_rejects_invalid_event_shapes_without_writes(tmp_path, mutate):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        _running_pair(ledger)
        events = mutate(*_paired_events())

        result = _transition_pair(
            ledger, RunState.COMPLETED, StepState.SUCCEEDED, events=events
        )
        snapshot = ledger.get_snapshot("run-1")

    assert result is TransitionResult.CONFLICT
    assert snapshot is not None
    assert snapshot.run.state is RunState.RUNNING
    assert snapshot.steps[0].state is StepState.RUNNING
    assert snapshot.steps[0].owner is not None
    assert snapshot.events == ()


def test_one_step_run_rejects_wrong_step_run_relation(tmp_path):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(state=RunState.RUNNING))
        _running_pair(ledger, run_id="run-2", step_id="step-2")
        run_event, step_event = _paired_events(step_id="step-2")

        result = ledger.transition_one_step_run(
            run_id="run-1",
            step_id="step-2",
            expected_run_state=RunState.RUNNING,
            expected_step_state=StepState.RUNNING,
            target_run_state=RunState.COMPLETED,
            target_step_state=StepState.SUCCEEDED,
            run_event=run_event,
            step_event=step_event,
        )

        assert result is TransitionResult.CONFLICT
        run_one = ledger.get_snapshot("run-1")
        run_two = ledger.get_snapshot("run-2")
        assert run_one is not None and run_one.events == ()
        assert run_two is not None and run_two.events == ()


@pytest.mark.parametrize(
    ("expected_run", "expected_step", "target_run", "target_step"),
    [
        (RunState.CREATED, StepState.RUNNING, RunState.RUNNING, StepState.SUCCEEDED),
        (RunState.RUNNING, StepState.PENDING, RunState.COMPLETED, StepState.RUNNING),
        (RunState.RUNNING, StepState.RUNNING, RunState.PAUSED, StepState.SUCCEEDED),
        (RunState.RUNNING, StepState.RUNNING, RunState.COMPLETED, StepState.SKIPPED),
    ],
)
def test_one_step_run_illegal_or_wrong_expected_edges_conflict_without_writes(
    tmp_path, expected_run, expected_step, target_run, target_step
):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        _running_pair(ledger)
        run_event, step_event = _paired_events()
        result = ledger.transition_one_step_run(
            run_id="run-1",
            step_id="step-1",
            expected_run_state=expected_run,
            expected_step_state=expected_step,
            target_run_state=target_run,
            target_step_state=target_step,
            run_event=run_event,
            step_event=step_event,
        )
        snapshot = ledger.get_snapshot("run-1")

    assert result is TransitionResult.CONFLICT
    assert snapshot is not None
    assert snapshot.run.state is RunState.RUNNING
    assert snapshot.steps[0].state is StepState.RUNNING
    assert snapshot.events == ()


@pytest.mark.parametrize("field_name", ["run_id", "step_id", "run_event.id", "step_event.id"])
@pytest.mark.parametrize(
    ("bad_id", "error_type"),
    [("", ValueError), (1, TypeError), (True, TypeError), (None, TypeError)],
)
def test_one_step_run_validates_ids_before_transaction(
    tmp_path, field_name, bad_id, error_type
):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        _running_pair(ledger)
        before = ledger.get_snapshot("run-1")
        run_event, step_event = _paired_events()
        kwargs = {"run_id": "run-1", "step_id": "step-1"}
        if field_name == "run_event.id":
            run_event = replace(run_event, id=bad_id)
        elif field_name == "step_event.id":
            step_event = replace(step_event, id=bad_id)
        else:
            kwargs[field_name] = bad_id
        statements = []
        ledger._conn.set_trace_callback(statements.append)
        try:
            with pytest.raises(error_type, match=field_name.replace(".", " ")):
                ledger.transition_one_step_run(
                    **kwargs,
                    expected_run_state=RunState.RUNNING,
                    expected_step_state=StepState.RUNNING,
                    target_run_state=RunState.COMPLETED,
                    target_step_state=StepState.SUCCEEDED,
                    run_event=run_event,
                    step_event=step_event,
                )
        finally:
            ledger._conn.set_trace_callback(None)
        after = ledger.get_snapshot("run-1")

    assert statements == []
    assert before is not None and after == before


@pytest.mark.parametrize("event_index", [0, 1], ids=["run-event", "step-event"])
@pytest.mark.parametrize("field_name", ["kind", "occurred_at"])
@pytest.mark.parametrize(
    ("bad_value", "error_type"),
    [
        (None, TypeError),
        (True, TypeError),
        (1, TypeError),
        ([], TypeError),
        ("", ValueError),
    ],
    ids=["none", "bool", "int", "non-bindable-list", "empty"],
)
def test_one_step_run_rejects_malformed_event_scalars_before_any_sql(
    tmp_path, event_index, field_name, bad_value, error_type
):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        _running_pair(ledger)
        before = ledger.get_snapshot("run-1")
        events = list(_paired_events())
        events[event_index] = replace(events[event_index], **{field_name: bad_value})
        statements = []
        ledger._conn.set_trace_callback(statements.append)

        try:
            with pytest.raises(error_type, match=field_name):
                _transition_pair(
                    ledger,
                    RunState.COMPLETED,
                    StepState.SUCCEEDED,
                    events=tuple(events),
                )
        finally:
            ledger._conn.set_trace_callback(None)
        after = ledger.get_snapshot("run-1")

    assert statements == []
    assert before is not None and after is not None
    assert after == before
    assert after.run.state is RunState.RUNNING
    assert after.steps[0].state is StepState.RUNNING
    assert after.steps[0].owner == before.steps[0].owner
    assert after.events == ()


@pytest.mark.parametrize(
    "near_duplicate",
    [
        "one_event",
        "kind",
        "state",
        "occurred_at",
        "transition_generated",
        "envelope",
        "projection",
        "owner",
    ],
)
def test_one_step_run_near_duplicate_conflicts_without_writes(tmp_path, near_duplicate):
    events = _paired_events()
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        _running_pair(ledger)
        assert (
            _transition_pair(
                ledger, RunState.COMPLETED, StepState.SUCCEEDED, events=events
            )
            is TransitionResult.APPLIED
        )

        if near_duplicate == "one_event":
            ledger._conn.execute(
                "DELETE FROM durable_run_events WHERE id = ?", (events[1].id,)
            )
        elif near_duplicate == "kind":
            ledger._conn.execute(
                "UPDATE durable_run_events SET kind = 'changed' WHERE id = ?",
                (events[0].id,),
            )
        elif near_duplicate == "state":
            ledger._conn.execute(
                "UPDATE durable_run_events SET state = 'observed' WHERE id = ?",
                (events[0].id,),
            )
        elif near_duplicate == "occurred_at":
            ledger._conn.execute(
                "UPDATE durable_run_events SET occurred_at = 'changed' WHERE id = ?",
                (events[1].id,),
            )
        elif near_duplicate == "transition_generated":
            ledger._conn.execute(
                "UPDATE durable_run_events SET transition_generated = 0 WHERE id = ?",
                (events[1].id,),
            )
        elif near_duplicate == "envelope":
            ledger._conn.execute(
                "UPDATE durable_run_events SET payload_json = '{}' WHERE id = ?",
                (events[1].id,),
            )
        elif near_duplicate == "projection":
            ledger._conn.execute(
                "UPDATE durable_run_steps SET state = 'failed' WHERE id = 'step-1'"
            )
        else:
            ledger._conn.execute("""UPDATE durable_run_steps SET owner_pid=1,
                owner_process_start_time=2, owner_generation='stale' WHERE id='step-1'""")
        ledger._conn.commit()
        snapshot_before_retry = ledger.get_snapshot("run-1")
        before = ledger._conn.total_changes

        result = _transition_pair(
            ledger, RunState.COMPLETED, StepState.SUCCEEDED, events=events
        )

        assert result is TransitionResult.CONFLICT
        assert ledger._conn.total_changes == before
        assert ledger.get_snapshot("run-1") == snapshot_before_retry


def test_one_step_run_preexisting_event_id_conflicts_before_any_write(tmp_path):
    events = _paired_events()
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        _running_pair(ledger)
        ledger.append_event(replace(events[0], step_id=None))
        result = _transition_pair(
            ledger, RunState.COMPLETED, StepState.SUCCEEDED, events=events
        )
        snapshot = ledger.get_snapshot("run-1")

    assert result is TransitionResult.CONFLICT
    assert snapshot is not None
    assert snapshot.run.state is RunState.RUNNING
    assert snapshot.steps[0].state is StepState.RUNNING
    assert len(snapshot.events) == 1


@pytest.mark.parametrize("failure", ["second_insert", "second_update"])
def test_one_step_run_fault_rolls_back_both_events_and_projections(tmp_path, failure):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        _running_pair(ledger)
        if failure == "second_insert":
            ledger._conn.execute("""CREATE TRIGGER fail_step_event BEFORE INSERT ON durable_run_events
                WHEN NEW.step_id IS NOT NULL BEGIN SELECT RAISE(ABORT, 'second insert'); END""")
        else:
            ledger._conn.execute("""CREATE TRIGGER fail_run_update BEFORE UPDATE ON durable_runs
                BEGIN SELECT RAISE(ABORT, 'second update'); END""")
        ledger._conn.commit()

        with pytest.raises(sqlite3.IntegrityError, match=failure.replace("_", " ")):
            _transition_pair(ledger, RunState.COMPLETED, StepState.SUCCEEDED)
        snapshot = ledger.get_snapshot("run-1")

    assert snapshot is not None
    assert snapshot.run.state is RunState.RUNNING
    assert snapshot.steps[0].state is StepState.RUNNING
    assert snapshot.steps[0].owner is not None
    assert snapshot.events == ()


def test_one_step_run_two_connection_race_has_one_winner_and_exact_retry(tmp_path):
    db_path = tmp_path / "ledger.db"
    with DurableRunLedger(db_path) as setup:
        _running_pair(setup)
    barrier = threading.Barrier(2)

    def compete(targets):
        with DurableRunLedger(db_path) as ledger:
            barrier.wait()
            events = _paired_events(suffix=targets[0].value)
            return targets, events, _transition_pair(ledger, *targets, events=events)

    pairs = [
        (RunState.COMPLETED, StepState.SUCCEEDED),
        (RunState.FAILED, StepState.FAILED),
    ]
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(compete, pairs))

    assert sorted(item[2].value for item in results) == ["applied", "conflict"]
    winner = next(item for item in results if item[2] is TransitionResult.APPLIED)
    loser = next(item for item in results if item[2] is TransitionResult.CONFLICT)
    with DurableRunLedger(db_path) as ledger:
        assert (
            _transition_pair(ledger, *winner[0], events=winner[1])
            is TransitionResult.NO_OP
        )
        assert (
            _transition_pair(ledger, *loser[0], events=loser[1])
            is TransitionResult.CONFLICT
        )
