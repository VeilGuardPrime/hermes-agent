"""Deterministic ownership and read-only recovery tests for durable runs."""

from __future__ import annotations

import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

import agent.durable_run_ledger as durable_run_ledger

from agent.durable_run_ledger import (
    DurableRunLedger,
    EventRecord,
    EventState,
    EvidenceRecord,
    EvidenceState,
    ExecutionOwner,
    OwnershipResult,
    RunRecord,
    RunState,
    StepRecord,
    StepState,
)
from agent.durable_run_recovery import (
    EffectContract,
    OwnerLiveness,
    ProcessRegistryEvidence,
    RecoveryAction,
    RecoveryInput,
    classify_recovery,
    classify_owner_liveness,
)


def _run() -> RunRecord:
    return RunRecord(
        id="run-1",
        objective="Recover conservatively",
        state=RunState.RUNNING,
        created_at="2026-08-04T10:00:00+00:00",
        updated_at="2026-08-04T10:00:00+00:00",
    )


def _step(
    step_id: str = "step-1",
    *,
    contract: EffectContract = EffectContract.READ_ONLY,
    idempotency_key: str | None = None,
) -> StepRecord:
    return StepRecord(
        id=step_id,
        run_id="run-1",
        ordinal=int(step_id.rsplit("-", 1)[-1]),
        name=f"Execute {step_id}",
        state=StepState.RUNNING,
        created_at="2026-08-04T10:01:00+00:00",
        updated_at="2026-08-04T10:01:00+00:00",
        idempotency_key=idempotency_key,
        metadata={"effect_contract": contract.value},
    )


def _owner(generation: str = "generation-1") -> ExecutionOwner:
    return ExecutionOwner(pid=1234, process_start_time=5678, generation=generation)


def _dispatch(
    step_id: str = "step-1", *, dispatch_id: str | None = None
) -> EventRecord:
    return EventRecord(
        id=dispatch_id or f"dispatch-{step_id}",
        run_id="run-1",
        step_id=step_id,
        kind="effect.dispatched",
        state=EventState.OBSERVED,
        occurred_at="2026-08-04T10:02:00+00:00",
    )


_MISSING = object()


def _result(
    result_id: str,
    dispatch_event_id: object = "dispatch-step-1",
    *,
    step_id: str = "step-1",
) -> EventRecord:
    payload = (
        {} if dispatch_event_id is _MISSING else {"dispatch_event_id": dispatch_event_id}
    )
    return EventRecord(
        id=result_id,
        run_id="run-1",
        step_id=step_id,
        kind="effect.result",
        state=EventState.COMMITTED,
        occurred_at="2026-08-04T10:03:00+00:00",
        payload=payload,
    )


def _evidence(
    evidence_id: str,
    event_id: str | None,
    *,
    run_id: str = "run-1",
    step_id: str = "step-1",
    state: EvidenceState = EvidenceState.VERIFIED,
) -> EvidenceRecord:
    return EvidenceRecord(
        id=evidence_id,
        run_id=run_id,
        step_id=step_id,
        event_id=event_id,
        kind="effect.verification",
        state=state,
        captured_at="2026-08-04T10:04:00+00:00",
        summary="result verified",
    )


def test_owner_liveness_requires_pid_and_matching_process_start_time():
    assert (
        classify_owner_liveness(
            _owner(),
            pid_exists=lambda pid: pid == 1234,
            process_start_time=lambda pid: 5678 if pid == 1234 else None,
        )
        is OwnerLiveness.LIVE
    )
    assert (
        classify_owner_liveness(
            _owner(),
            pid_exists=lambda _pid: False,
            process_start_time=lambda _pid: None,
        )
        is OwnerLiveness.DEAD
    )


def test_schema_v2_migrates_unowned_step_then_accepts_complete_claim(tmp_path):
    db_path = tmp_path / "ledger.db"
    conn = sqlite3.connect(db_path)
    try:
        for statement in (
            *durable_run_ledger._MIGRATION_1,
            *durable_run_ledger._MIGRATION_2,
        ):
            conn.execute(statement)
        conn.execute("PRAGMA user_version=2")
        conn.execute(
            """INSERT INTO durable_runs
               (id, objective, state, created_at, updated_at, metadata_json)
               VALUES ('run-1', 'migrate', 'running', 't0', 't0', '{}')"""
        )
        conn.execute(
            """INSERT INTO durable_run_steps
               (id, run_id, ordinal, name, state, created_at, updated_at,
                metadata_json)
               VALUES ('step-1', 'run-1', 1, 'migrate', 'running', 't0', 't0', '{}')"""
        )
        conn.commit()
    finally:
        conn.close()

    with DurableRunLedger(db_path) as ledger:
        version = ledger._conn.execute("PRAGMA user_version").fetchone()[0]
        before = ledger.get_snapshot("run-1")
        result = ledger.claim_step_ownership("run-1", "step-1", _owner())
        after = ledger.get_snapshot("run-1")

    assert version == 3
    assert before is not None
    assert before.steps[0].owner is None
    assert result is OwnershipResult.APPLIED
    assert after is not None
    assert after.steps[0].owner == _owner()


def test_pid_reuse_is_not_treated_as_live_owner():
    assert (
        classify_owner_liveness(
            _owner(),
            pid_exists=lambda _pid: True,
            process_start_time=lambda _pid: 9999,
        )
        is OwnerLiveness.DEAD
    )


def test_missing_process_start_time_is_unknown_not_pid_only_liveness():
    owner = ExecutionOwner(pid=1234, process_start_time=None, generation="generation-1")

    assert (
        classify_owner_liveness(
            owner,
            pid_exists=lambda _pid: True,
            process_start_time=lambda _pid: 5678,
        )
        is OwnerLiveness.UNKNOWN
    )


def test_claim_and_release_require_exact_owner_generation(tmp_path):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run())
        ledger.create_step(_step())
        owner = _owner()

        assert ledger.claim_step_ownership("run-1", "step-1", owner) is OwnershipResult.APPLIED
        assert ledger.claim_step_ownership("run-1", "step-1", owner) is OwnershipResult.NO_OP
        assert (
            ledger.release_step_ownership(
                "run-1", "step-1", _owner("stale-generation")
            )
            is OwnershipResult.CONFLICT
        )
        claimed = ledger.get_snapshot("run-1")
        assert claimed is not None
        assert claimed.steps[0].owner == owner

        assert ledger.release_step_ownership("run-1", "step-1", owner) is OwnershipResult.APPLIED
        assert ledger.release_step_ownership("run-1", "step-1", owner) is OwnershipResult.CONFLICT
        released = ledger.get_snapshot("run-1")

    assert released is not None
    assert released.steps[0].owner is None


def test_unowned_step_cannot_prove_release_identity(tmp_path):
    owner_a = _owner("generation-a")
    owner_b = _owner("generation-b")
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run())
        ledger.create_step(_step())
        assert (
            ledger.claim_step_ownership("run-1", "step-1", owner_a)
            is OwnershipResult.APPLIED
        )
        assert (
            ledger.release_step_ownership("run-1", "step-1", owner_a)
            is OwnershipResult.APPLIED
        )

        unrelated_release = ledger.release_step_ownership(
            "run-1", "step-1", owner_b
        )

    assert unrelated_release is OwnershipResult.CONFLICT


def test_claim_rejects_incomplete_owner_identity_without_writes(tmp_path):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run())
        ledger.create_step(_step())
        incomplete = ExecutionOwner(
            pid=1234, process_start_time=None, generation="generation-1"
        )

        result = ledger.claim_step_ownership("run-1", "step-1", incomplete)
        snapshot = ledger.get_snapshot("run-1")

    assert result is OwnershipResult.CONFLICT
    assert snapshot is not None
    assert snapshot.steps[0].owner is None


def test_concurrent_claimants_have_exactly_one_winner(tmp_path):
    db_path = tmp_path / "ledger.db"
    with DurableRunLedger(db_path) as ledger:
        ledger.create_run(_run())
        ledger.create_step(_step())

    ready = threading.Barrier(2)

    def claim(index: int) -> OwnershipResult:
        with DurableRunLedger(db_path) as ledger:
            ready.wait()
            return ledger.claim_step_ownership(
                "run-1",
                "step-1",
                ExecutionOwner(
                    pid=1000 + index,
                    process_start_time=2000 + index,
                    generation=f"generation-{index}",
                ),
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, range(2)))

    with DurableRunLedger(db_path) as ledger:
        snapshot = ledger.get_snapshot("run-1")

    assert sorted(result.value for result in results) == ["applied", "conflict"]
    assert snapshot is not None
    assert snapshot.steps[0].owner is not None
    assert snapshot.steps[0].owner.generation in {"generation-0", "generation-1"}


def test_unclean_stop_preserves_exact_in_flight_state_and_classifier_is_read_only(
    tmp_path,
):
    db_path = tmp_path / "ledger.db"
    owner = _owner()
    with DurableRunLedger(db_path) as ledger:
        ledger.create_run(_run())
        ledger.create_step(_step("step-1"))
        ledger.create_step(
            _step(
                "step-2",
                contract=EffectContract.NON_IDEMPOTENT,
            )
        )
        assert ledger.claim_step_ownership("run-1", "step-1", owner) is OwnershipResult.APPLIED
        assert ledger.claim_step_ownership("run-1", "step-2", owner) is OwnershipResult.APPLIED
        ledger.append_event(_dispatch("step-2"))
        # Simulate SIGKILL/OOM: close the database with no release or state transition.

    with DurableRunLedger(db_path) as recovered:
        before = recovered.get_snapshot("run-1")
        assert before is not None
        assert before.run.state is RunState.RUNNING
        assert [step.state for step in before.steps] == [
            StepState.RUNNING,
            StepState.RUNNING,
        ]
        assert [step.owner for step in before.steps] == [owner, owner]
        assert [(event.id, event.state) for event in before.events] == [
            ("dispatch-step-2", EventState.OBSERVED)
        ]

        interrupted = classify_recovery(
            RecoveryInput(
                step=before.steps[0],
                events=(),
                owner_liveness=OwnerLiveness.DEAD,
                effect_contract=EffectContract.READ_ONLY,
                process_registry_evidence=ProcessRegistryEvidence.LOST,
                checkpoint_reference="checkpoint-1",
            )
        )
        unknown = classify_recovery(
            RecoveryInput(
                step=before.steps[1],
                events=before.events,
                owner_liveness=OwnerLiveness.DEAD,
                effect_contract=EffectContract.NON_IDEMPOTENT,
                process_registry_evidence=ProcessRegistryEvidence.LOST,
            )
        )
        after = recovered.get_snapshot("run-1")

    assert interrupted.classification is StepState.INTERRUPTED
    assert interrupted.action is RecoveryAction.VALIDATE_AND_RERUN
    assert interrupted.checkpoint_reference == "checkpoint-1"
    assert unknown.classification is StepState.UNKNOWN
    assert unknown.action is RecoveryAction.RECONCILE
    assert after == before


def test_live_owner_proposes_wait_without_mutation(tmp_path):
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run())
        ledger.create_step(_step())
        assert ledger.claim_step_ownership("run-1", "step-1", _owner()) is OwnershipResult.APPLIED
        before = ledger.get_snapshot("run-1")
        assert before is not None

        proposal = classify_recovery(
            RecoveryInput(
                step=before.steps[0],
                events=(),
                owner_liveness=OwnerLiveness.LIVE,
                effect_contract=EffectContract.READ_ONLY,
                process_registry_evidence=ProcessRegistryEvidence.RUNNING,
            )
        )
        after = ledger.get_snapshot("run-1")

    assert proposal.classification is StepState.RUNNING
    assert proposal.action is RecoveryAction.WAIT
    assert after == before


def test_unknown_non_idempotent_effect_never_recommends_replay():
    proposal = classify_recovery(
        RecoveryInput(
            step=_step(contract=EffectContract.NON_IDEMPOTENT),
            events=(_dispatch(),),
            owner_liveness=OwnerLiveness.DEAD,
            effect_contract=EffectContract.NON_IDEMPOTENT,
            process_registry_evidence=ProcessRegistryEvidence.LOST,
        )
    )

    assert proposal.classification is StepState.UNKNOWN
    assert proposal.action is RecoveryAction.RECONCILE
    assert proposal.action is not RecoveryAction.VALIDATE_AND_RERUN


def test_dispatched_read_only_effect_with_dead_owner_requires_reconciliation():
    proposal = classify_recovery(
        RecoveryInput(
            step=_step(contract=EffectContract.READ_ONLY),
            events=(_dispatch(),),
            owner_liveness=OwnerLiveness.DEAD,
            effect_contract=EffectContract.READ_ONLY,
            process_registry_evidence=ProcessRegistryEvidence.LOST,
        )
    )

    assert proposal.classification is StepState.UNKNOWN
    assert proposal.action is RecoveryAction.RECONCILE


@pytest.mark.parametrize(
    "contract", [EffectContract.IDEMPOTENT, EffectContract.NON_IDEMPOTENT]
)
def test_only_no_dispatch_read_only_dead_owner_may_validate_and_rerun(contract):
    proposal = classify_recovery(
        RecoveryInput(
            step=_step(contract=contract),
            events=(),
            owner_liveness=OwnerLiveness.DEAD,
            effect_contract=contract,
            process_registry_evidence=ProcessRegistryEvidence.LOST,
        )
    )

    assert proposal.classification is StepState.UNKNOWN
    assert proposal.action is RecoveryAction.RECONCILE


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
def test_non_running_snapshot_has_no_live_owner_for_recovery(tmp_path, target):
    owner = _owner()
    with DurableRunLedger(tmp_path / "ledger.db") as ledger:
        ledger.create_run(_run())
        ledger.create_step(_step())
        assert (
            ledger.claim_step_ownership("run-1", "step-1", owner)
            is OwnershipResult.APPLIED
        )
        assert (
            ledger.transition_step(
                "step-1",
                StepState.RUNNING,
                target,
                EventRecord(
                    id=f"transition-{target.value}",
                    run_id="run-1",
                    step_id="step-1",
                    kind="projection.transitioned",
                    state=EventState.COMMITTED,
                    occurred_at="2026-08-04T10:03:00+00:00",
                ),
            )
            is durable_run_ledger.TransitionResult.APPLIED
        )
        snapshot = ledger.get_snapshot("run-1")

    assert snapshot is not None
    step = snapshot.steps[0]
    assert step.owner is None
    liveness = classify_owner_liveness(step.owner)
    proposal = classify_recovery(
        RecoveryInput(
            step=step,
            events=snapshot.events,
            owner_liveness=liveness,
            effect_contract=EffectContract.READ_ONLY,
            process_registry_evidence=ProcessRegistryEvidence.ABSENT,
        )
    )
    assert liveness is OwnerLiveness.UNKNOWN
    assert proposal.classification is not StepState.RUNNING
    assert proposal.action is not RecoveryAction.WAIT


def _classify_effects(
    events: tuple[EventRecord, ...],
    evidence: tuple[EvidenceRecord, ...],
) -> tuple[StepState, RecoveryAction]:
    proposal = classify_recovery(
        RecoveryInput(
            step=_step(contract=EffectContract.READ_ONLY),
            events=events,
            verification_evidence=evidence,
            owner_liveness=OwnerLiveness.LIVE,
            effect_contract=EffectContract.READ_ONLY,
            process_registry_evidence=ProcessRegistryEvidence.RUNNING,
        )
    )
    return proposal.classification, proposal.action


def test_old_verified_result_cannot_mask_new_unresolved_dispatch():
    old_dispatch = _dispatch(dispatch_id="dispatch-old")
    old_result = _result("result-old", "dispatch-old")
    new_dispatch = _dispatch(dispatch_id="dispatch-new")

    outcome = _classify_effects(
        (old_dispatch, old_result, new_dispatch),
        (_evidence("evidence-old", "result-old"),),
    )

    assert outcome == (StepState.UNKNOWN, RecoveryAction.RECONCILE)


def test_one_resolved_dispatch_cannot_mask_another_unresolved_dispatch():
    dispatch_a = _dispatch(dispatch_id="dispatch-a")
    dispatch_b = _dispatch(dispatch_id="dispatch-b")

    outcome = _classify_effects(
        (dispatch_a, dispatch_b, _result("result-a", "dispatch-a")),
        (_evidence("evidence-a", "result-a"),),
    )

    assert outcome == (StepState.UNKNOWN, RecoveryAction.RECONCILE)


def test_every_dispatch_with_a_verified_linked_result_may_succeed():
    dispatch_a = _dispatch(dispatch_id="dispatch-a")
    dispatch_b = _dispatch(dispatch_id="dispatch-b")

    outcome = _classify_effects(
        (
            dispatch_a,
            dispatch_b,
            _result("result-a", "dispatch-a"),
            _result("result-b", "dispatch-b"),
        ),
        (
            _evidence("evidence-a", "result-a"),
            _evidence("evidence-b", "result-b"),
        ),
    )

    assert outcome == (StepState.SUCCEEDED, RecoveryAction.CONTINUE)


@pytest.mark.parametrize("dispatch_event_id", ["dispatch-wrong", None, 7, _MISSING])
def test_result_with_wrong_or_malformed_dispatch_link_does_not_resolve_dispatch(
    dispatch_event_id,
):
    outcome = _classify_effects(
        (_dispatch(), _result("result-1", dispatch_event_id)),
        (_evidence("evidence-1", "result-1"),),
    )

    assert outcome == (StepState.UNKNOWN, RecoveryAction.RECONCILE)


@pytest.mark.parametrize("evidence_event_id", ["result-wrong", None])
def test_evidence_must_reference_the_exact_result(evidence_event_id):
    outcome = _classify_effects(
        (_dispatch(), _result("result-1")),
        (_evidence("evidence-1", evidence_event_id),),
    )

    assert outcome == (StepState.UNKNOWN, RecoveryAction.RECONCILE)


@pytest.mark.parametrize(
    "evidence",
    [
        _evidence("captured", "result-1", state=EvidenceState.CAPTURED),
        _evidence("wrong-run", "result-1", run_id="run-other"),
        _evidence("wrong-step", "result-1", step_id="step-2"),
    ],
)
def test_evidence_must_be_verified_for_the_recovery_run_and_step(evidence):
    outcome = _classify_effects(
        (_dispatch(), _result("result-1")),
        (evidence,),
    )

    assert outcome == (StepState.UNKNOWN, RecoveryAction.RECONCILE)


def test_no_dispatch_linked_result_and_evidence_may_succeed():
    outcome = _classify_effects(
        (_result("result-1"),),
        (_evidence("evidence-1", "result-1"),),
    )

    assert outcome == (StepState.SUCCEEDED, RecoveryAction.CONTINUE)


def test_no_dispatch_unrelated_step_evidence_is_not_success():
    outcome = _classify_effects(
        (_result("result-1"),),
        (_evidence("evidence-1", "result-unrelated"),),
    )

    assert outcome != (StepState.SUCCEEDED, RecoveryAction.CONTINUE)


@pytest.mark.parametrize("reverse_events", [False, True])
@pytest.mark.parametrize("reverse_evidence", [False, True])
def test_recovery_correlation_is_independent_of_input_order(
    reverse_events, reverse_evidence
):
    events = (
        _dispatch(dispatch_id="dispatch-a"),
        _dispatch(dispatch_id="dispatch-b"),
        _result("result-a", "dispatch-a"),
        _result("result-b", "dispatch-b"),
    )
    evidence = (
        _evidence("evidence-a", "result-a"),
        _evidence("evidence-b", "result-b"),
    )

    ordered_events = tuple(reversed(events)) if reverse_events else events
    ordered_evidence = tuple(reversed(evidence)) if reverse_evidence else evidence

    assert _classify_effects(ordered_events, ordered_evidence) == (
        StepState.SUCCEEDED,
        RecoveryAction.CONTINUE,
    )

    unresolved_events = events + (_dispatch(dispatch_id="dispatch-unresolved"),)
    ordered_unresolved = (
        tuple(reversed(unresolved_events)) if reverse_events else unresolved_events
    )
    assert _classify_effects(ordered_unresolved, ordered_evidence) == (
        StepState.UNKNOWN,
        RecoveryAction.RECONCILE,
    )
