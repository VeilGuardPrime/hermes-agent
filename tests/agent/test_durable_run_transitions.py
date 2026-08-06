"""Transition-contract tests for the passive durable-run ledger."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import product

import pytest

import agent.durable_run_ledger as durable_run_ledger
from agent.durable_run_ledger import (
    DurableRunLedger,
    EventRecord,
    EventState,
    ExecutionOwner,
    RunRecord,
    RunState,
    StepRecord,
    StepState,
    TransitionResult,
)

_RUN_ALLOWED = {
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
_RUN_UNKNOWN_RESOLUTIONS = {
    (RunState.UNKNOWN, RunState.COMPLETED),
    (RunState.UNKNOWN, RunState.FAILED),
    (RunState.UNKNOWN, RunState.CANCELLED),
    (RunState.UNKNOWN, RunState.INTERRUPTED),
}
_STEP_ALLOWED = {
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
_STEP_UNKNOWN_RESOLUTIONS = {
    (StepState.UNKNOWN, StepState.SUCCEEDED),
    (StepState.UNKNOWN, StepState.FAILED),
    (StepState.UNKNOWN, StepState.CANCELLED),
    (StepState.UNKNOWN, StepState.INTERRUPTED),
}


def _run(state: RunState) -> RunRecord:
    return RunRecord(
        id="run-1",
        objective="Exercise transition contract",
        state=state,
        created_at="2026-08-04T10:00:00+00:00",
        updated_at="2026-08-04T10:00:00+00:00",
    )


def _step(state: StepState) -> StepRecord:
    return StepRecord(
        id="step-1",
        run_id="run-1",
        ordinal=1,
        name="Transition",
        state=state,
        created_at="2026-08-04T10:00:00+00:00",
        updated_at="2026-08-04T10:00:00+00:00",
    )


def _event(event_id: str = "event-1", *, step_id: str | None = None) -> EventRecord:
    return EventRecord(
        id=event_id,
        run_id="run-1",
        step_id=step_id,
        kind="projection.transitioned",
        state=EventState.COMMITTED,
        occurred_at="2026-08-04T10:01:00+00:00",
        payload={"reason": "test"},
    )


def _create_schema_v1_database_with_forged_event(db_path) -> None:
    forged_payload = durable_run_ledger._json_dump(
        {
            "reason": "test",
            "_durable_transition": {
                "authoritative_evidence": False,
                "expected_state": "created",
                "projection": "run",
                "projection_id": "run-forged",
                "target_state": "running",
            },
        }
    )
    conn = sqlite3.connect(db_path)
    try:
        for statement in durable_run_ledger._MIGRATION_1:
            conn.execute(statement)
        conn.execute("PRAGMA user_version=1")
        conn.execute(
            """INSERT INTO durable_runs
               (id, objective, state, created_at, updated_at, metadata_json)
               VALUES ('run-forged', 'Forged legacy event', 'running', 't0', 't0', '{}'),
                      ('run-legit', 'Legitimate transition', 'created', 't0', 't0', '{}')"""
        )
        conn.execute(
            """INSERT INTO durable_run_events
               (id, run_id, kind, state, occurred_at, payload_json)
               VALUES ('event-forged', 'run-forged', 'projection.transitioned',
                       'committed', '2026-08-04T10:01:00+00:00', ?)""",
            (forged_payload,),
        )
        conn.commit()
    finally:
        conn.close()


def test_schema_v1_forged_transition_event_cannot_spoof_idempotent_retry(tmp_path):
    db_path = tmp_path / "ledger.db"
    _create_schema_v1_database_with_forged_event(db_path)
    forged_event = replace(_event("event-forged"), run_id="run-forged")
    legitimate_event = replace(_event("event-legit"), run_id="run-legit")

    with DurableRunLedger(db_path) as ledger:
        version = ledger._conn.execute("PRAGMA user_version").fetchone()[0]
        legacy_provenance = ledger._conn.execute(
            "SELECT transition_generated FROM durable_run_events WHERE id = 'event-forged'"
        ).fetchone()[0]
        projection_before = tuple(
            ledger._conn.execute(
                "SELECT state, updated_at FROM durable_runs WHERE id = 'run-forged'"
            ).fetchone()
        )
        event_before = tuple(
            ledger._conn.execute(
                "SELECT * FROM durable_run_events WHERE id = 'event-forged'"
            ).fetchone()
        )

        forged_result = ledger.transition_run(
            RunState.CREATED,
            RunState.RUNNING,
            forged_event,
        )
        forged_snapshot = ledger.get_snapshot("run-forged")
        projection_after = tuple(
            ledger._conn.execute(
                "SELECT state, updated_at FROM durable_runs WHERE id = 'run-forged'"
            ).fetchone()
        )
        event_after = tuple(
            ledger._conn.execute(
                "SELECT * FROM durable_run_events WHERE id = 'event-forged'"
            ).fetchone()
        )
        first = ledger.transition_run(
            RunState.CREATED,
            RunState.RUNNING,
            legitimate_event,
        )
        retry = ledger.transition_run(
            RunState.CREATED,
            RunState.RUNNING,
            legitimate_event,
        )
        legitimate_provenance = ledger._conn.execute(
            "SELECT transition_generated FROM durable_run_events WHERE id = 'event-legit'"
        ).fetchone()[0]

    assert version == 3
    assert legacy_provenance == 0
    assert forged_result is TransitionResult.CONFLICT
    assert projection_after == projection_before
    assert event_after == event_before
    assert forged_snapshot is not None
    assert forged_snapshot.run.state is RunState.RUNNING
    assert forged_snapshot.run.updated_at == "t0"
    assert [event.id for event in forged_snapshot.events] == ["event-forged"]
    assert first is TransitionResult.APPLIED
    assert retry is TransitionResult.NO_OP
    assert legitimate_provenance == 1


@pytest.mark.parametrize(
    ("source", "target"),
    sorted(_RUN_ALLOWED, key=lambda edge: (edge[0].value, edge[1].value)),
)
def test_allowed_run_transitions_are_applied(tmp_path, source, target):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(source))

        result = ledger.transition_run(source, target, _event())
        snapshot = ledger.get_snapshot("run-1")

    assert result is TransitionResult.APPLIED
    assert snapshot is not None
    assert snapshot.run.state is target
    assert snapshot.run.updated_at == "2026-08-04T10:01:00+00:00"
    assert [event.id for event in snapshot.events] == ["event-1"]


@pytest.mark.parametrize(
    ("source", "target"),
    [
        edge
        for edge in product(RunState, RunState)
        if edge not in _RUN_ALLOWED and edge not in _RUN_UNKNOWN_RESOLUTIONS
    ],
)
def test_forbidden_run_transitions_conflict_without_writes(tmp_path, source, target):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(source))

        result = ledger.transition_run(source, target, _event())
        snapshot = ledger.get_snapshot("run-1")

    assert result is TransitionResult.CONFLICT
    assert snapshot is not None
    assert snapshot.run.state is source
    assert snapshot.events == ()


@pytest.mark.parametrize(
    ("source", "target"),
    sorted(_STEP_ALLOWED, key=lambda edge: (edge[0].value, edge[1].value)),
)
def test_allowed_step_transitions_are_applied(tmp_path, source, target):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.RUNNING))
        ledger.create_step(_step(source))

        result = ledger.transition_step("step-1", source, target, _event(step_id="step-1"))
        snapshot = ledger.get_snapshot("run-1")

    assert result is TransitionResult.APPLIED
    assert snapshot is not None
    assert snapshot.steps[0].state is target
    assert snapshot.steps[0].updated_at == "2026-08-04T10:01:00+00:00"
    assert [event.id for event in snapshot.events] == ["event-1"]


@pytest.mark.parametrize(
    "target",
    [
        StepState.SUCCEEDED,
        StepState.FAILED,
        StepState.CANCELLED,
        StepState.INTERRUPTED,
        StepState.UNKNOWN,
    ],
)
def test_every_running_exit_atomically_clears_ownership_and_retry_is_no_op(
    tmp_path, target
):
    owner = ExecutionOwner(
        pid=1234,
        process_start_time=5678,
        generation="generation-1",
    )
    event = _event(step_id="step-1")
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.RUNNING))
        ledger.create_step(replace(_step(StepState.RUNNING), owner=owner))

        first = ledger.transition_step("step-1", StepState.RUNNING, target, event)
        retry = ledger.transition_step("step-1", StepState.RUNNING, target, event)
        snapshot = ledger.get_snapshot("run-1")

    assert first is TransitionResult.APPLIED
    assert retry is TransitionResult.NO_OP
    assert snapshot is not None
    assert snapshot.steps[0].state is target
    assert snapshot.steps[0].owner is None
    assert len(snapshot.events) == 1


def test_running_exit_retry_conflicts_if_cleared_owner_projection_does_not_match(
    tmp_path,
):
    event = _event(step_id="step-1")
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.RUNNING))
        ledger.create_step(_step(StepState.RUNNING))
        assert (
            ledger.transition_step(
                "step-1", StepState.RUNNING, StepState.SUCCEEDED, event
            )
            is TransitionResult.APPLIED
        )
        with ledger._conn:
            ledger._conn.execute(
                """UPDATE durable_run_steps
                   SET owner_pid = 1234, owner_process_start_time = 5678,
                       owner_generation = 'legacy-stale-owner'
                   WHERE run_id = 'run-1' AND id = 'step-1'"""
            )

        retry = ledger.transition_step(
            "step-1", StepState.RUNNING, StepState.SUCCEEDED, event
        )
        snapshot = ledger.get_snapshot("run-1")

    assert retry is TransitionResult.CONFLICT
    assert snapshot is not None
    assert snapshot.steps[0].owner is not None
    assert len(snapshot.events) == 1


@pytest.mark.parametrize(
    ("source", "target"),
    [
        edge
        for edge in product(StepState, StepState)
        if edge not in _STEP_ALLOWED and edge not in _STEP_UNKNOWN_RESOLUTIONS
    ],
)
def test_forbidden_step_transitions_conflict_without_writes(tmp_path, source, target):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.RUNNING))
        ledger.create_step(_step(source))

        result = ledger.transition_step("step-1", source, target, _event(step_id="step-1"))
        snapshot = ledger.get_snapshot("run-1")

    assert result is TransitionResult.CONFLICT
    assert snapshot is not None
    assert snapshot.steps[0].state is source
    assert snapshot.events == ()


@pytest.mark.parametrize("source,target", sorted(_RUN_UNKNOWN_RESOLUTIONS, key=str))
def test_unknown_run_requires_explicit_authoritative_evidence(tmp_path, source, target):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(source))
        assert (
            ledger.transition_run(
                source, target, _event(), authoritative_evidence=False
            )
            is TransitionResult.CONFLICT
        )

        result = ledger.transition_run(
            source,
            target,
            _event(),
            authoritative_evidence=True,
        )

    assert result is TransitionResult.APPLIED


@pytest.mark.parametrize("source,target", sorted(_STEP_UNKNOWN_RESOLUTIONS, key=str))
def test_unknown_step_requires_explicit_authoritative_evidence(tmp_path, source, target):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.RUNNING))
        ledger.create_step(_step(source))
        assert (
            ledger.transition_step(
                "step-1",
                source,
                target,
                _event(step_id="step-1"),
                authoritative_evidence=False,
            )
            is TransitionResult.CONFLICT
        )

        result = ledger.transition_step(
            "step-1",
            source,
            target,
            _event(step_id="step-1"),
            authoritative_evidence=True,
        )

    assert result is TransitionResult.APPLIED


def test_append_event_rejects_forged_transition_envelope_without_spoofing_retry(
    tmp_path,
):
    forged = replace(
        _event(),
        payload={
            "reason": "test",
            "_durable_transition": {
                "authoritative_evidence": False,
                "expected_state": "created",
                "projection": "run",
                "projection_id": "run-1",
                "target_state": "running",
            },
        },
    )
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.CREATED))
        statements = []
        ledger._conn.set_trace_callback(statements.append)

        with pytest.raises(ValueError, match="'_durable_transition' is reserved"):
            ledger.append_event(forged)

        assert statements == []
        result = ledger.transition_run(
            RunState.CREATED,
            RunState.RUNNING,
            _event(),
        )
        snapshot = ledger.get_snapshot("run-1")

    assert result is TransitionResult.APPLIED
    assert snapshot is not None
    assert snapshot.run.state is RunState.RUNNING
    assert [event.id for event in snapshot.events] == ["event-1"]


@pytest.mark.parametrize("authoritative_evidence", ["yes", 1])
def test_run_transition_rejects_non_bool_authority_without_writes(
    tmp_path, authoritative_evidence
):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.UNKNOWN))
        statements = []
        ledger._conn.set_trace_callback(statements.append)

        with pytest.raises(TypeError, match="authoritative_evidence must be a bool"):
            ledger.transition_run(
                RunState.UNKNOWN,
                RunState.COMPLETED,
                _event(),
                authoritative_evidence=authoritative_evidence,
            )

        assert statements == []
        snapshot = ledger.get_snapshot("run-1")

    assert snapshot is not None
    assert snapshot.run.state is RunState.UNKNOWN
    assert snapshot.events == ()


@pytest.mark.parametrize("authoritative_evidence", ["yes", 1])
def test_step_transition_rejects_non_bool_authority_without_writes(
    tmp_path, authoritative_evidence
):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.RUNNING))
        ledger.create_step(_step(StepState.UNKNOWN))
        statements = []
        ledger._conn.set_trace_callback(statements.append)

        with pytest.raises(TypeError, match="authoritative_evidence must be a bool"):
            ledger.transition_step(
                "step-1",
                StepState.UNKNOWN,
                StepState.SUCCEEDED,
                _event(step_id="step-1"),
                authoritative_evidence=authoritative_evidence,
            )

        assert statements == []
        snapshot = ledger.get_snapshot("run-1")

    assert snapshot is not None
    assert snapshot.steps[0].state is StepState.UNKNOWN
    assert snapshot.events == ()


def test_identical_duplicate_event_and_transition_is_idempotent_no_op(tmp_path):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.CREATED))
        event = _event()

        first = ledger.transition_run(RunState.CREATED, RunState.RUNNING, event)
        second = ledger.transition_run(RunState.CREATED, RunState.RUNNING, event)
        snapshot = ledger.get_snapshot("run-1")

    assert first is TransitionResult.APPLIED
    assert second is TransitionResult.NO_OP
    assert snapshot is not None
    assert snapshot.run.state is RunState.RUNNING
    assert len(snapshot.events) == 1


@pytest.mark.parametrize(
    "retry",
    [
        replace(_event(), run_id="run-2"),
        replace(_event(), step_id="step-1"),
        replace(_event(), kind="different.kind"),
        replace(_event(), state=EventState.OBSERVED),
        replace(_event(), occurred_at="2026-08-04T10:02:00+00:00"),
        replace(_event(), payload={"reason": "different"}),
    ],
)
def test_duplicate_event_id_with_any_stored_field_mismatch_conflicts(tmp_path, retry):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.CREATED))
        assert (
            ledger.transition_run(RunState.CREATED, RunState.RUNNING, _event())
            is TransitionResult.APPLIED
        )

        result = ledger.transition_run(RunState.CREATED, RunState.RUNNING, retry)
        snapshot = ledger.get_snapshot("run-1")

    assert result is TransitionResult.CONFLICT
    assert snapshot is not None
    assert len(snapshot.events) == 1


def test_duplicate_event_id_with_different_requested_transition_conflicts(tmp_path):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.RUNNING))
        event = _event()
        assert (
            ledger.transition_run(RunState.RUNNING, RunState.CANCELLED, event)
            is TransitionResult.APPLIED
        )

        result = ledger.transition_run(RunState.CREATED, RunState.CANCELLED, event)

    assert result is TransitionResult.CONFLICT


def test_identical_duplicate_step_event_and_transition_is_idempotent_no_op(tmp_path):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.RUNNING))
        ledger.create_step(_step(StepState.PENDING))
        event = _event(step_id="step-1")

        first = ledger.transition_step(
            "step-1", StepState.PENDING, StepState.RUNNING, event
        )
        second = ledger.transition_step(
            "step-1", StepState.PENDING, StepState.RUNNING, event
        )
        snapshot = ledger.get_snapshot("run-1")

    assert first is TransitionResult.APPLIED
    assert second is TransitionResult.NO_OP
    assert snapshot is not None
    assert snapshot.steps[0].state is StepState.RUNNING
    assert len(snapshot.events) == 1


def test_failure_after_event_insert_rolls_back_event_and_projection(tmp_path):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.CREATED))
        ledger._conn.execute(
            """CREATE TRIGGER fail_projection_update
               BEFORE UPDATE ON durable_runs
               BEGIN SELECT RAISE(ABORT, 'injected projection failure'); END"""
        )

        with pytest.raises(sqlite3.IntegrityError, match="injected projection failure"):
            ledger.transition_run(RunState.CREATED, RunState.RUNNING, _event())
        snapshot = ledger.get_snapshot("run-1")

    assert snapshot is not None
    assert snapshot.run.state is RunState.CREATED
    assert snapshot.events == ()


def test_running_exit_failure_rolls_back_event_state_time_and_owner_clear(tmp_path):
    owner = ExecutionOwner(
        pid=1234,
        process_start_time=5678,
        generation="generation-1",
    )
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run(RunState.RUNNING))
        ledger.create_step(replace(_step(StepState.RUNNING), owner=owner))
        ledger._conn.execute(
            """CREATE TRIGGER fail_step_projection_update
               BEFORE UPDATE ON durable_run_steps
               BEGIN SELECT RAISE(ABORT, 'injected step projection failure'); END"""
        )

        with pytest.raises(
            sqlite3.IntegrityError, match="injected step projection failure"
        ):
            ledger.transition_step(
                "step-1",
                StepState.RUNNING,
                StepState.SUCCEEDED,
                _event(step_id="step-1"),
            )
        snapshot = ledger.get_snapshot("run-1")

    assert snapshot is not None
    assert snapshot.steps[0].state is StepState.RUNNING
    assert snapshot.steps[0].updated_at == "2026-08-04T10:00:00+00:00"
    assert snapshot.steps[0].owner == owner
    assert snapshot.events == ()


def test_concurrent_compare_and_transition_has_exactly_one_winner(tmp_path):
    db_path = tmp_path / "ledger.db"
    with DurableRunLedger(db_path) as ledger:
        ledger.create_run(_run(RunState.CREATED))

    ready = threading.Barrier(2)

    def claim(index: int) -> TransitionResult:
        with DurableRunLedger(db_path) as ledger:
            ready.wait()
            return ledger.transition_run(
                RunState.CREATED,
                RunState.RUNNING,
                _event(f"event-{index}"),
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, range(2)))

    with DurableRunLedger(db_path) as ledger:
        snapshot = ledger.get_snapshot("run-1")

    assert sorted(result.value for result in results) == ["applied", "conflict"]
    assert snapshot is not None
    assert snapshot.run.state is RunState.RUNNING
    assert len(snapshot.events) == 1
