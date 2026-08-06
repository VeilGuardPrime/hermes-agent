"""Conservative, read-only crash classification for durable run steps.

The functions in this module inspect caller-supplied ledger and process evidence
and return proposals only. They never open or mutate a durable-run ledger.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Optional

from agent.durable_run_ledger import (
    EventRecord,
    EventState,
    EvidenceRecord,
    EvidenceState,
    ExecutionOwner,
    StepRecord,
    StepState,
)


class OwnerLiveness(str, Enum):
    LIVE = "live"
    DEAD = "dead"
    UNKNOWN = "unknown"


class EffectContract(str, Enum):
    READ_ONLY = "read_only"
    IDEMPOTENT = "idempotent"
    NON_IDEMPOTENT = "non_idempotent"


class ProcessRegistryEvidence(str, Enum):
    RUNNING = "running"
    EXITED = "exited"
    LOST = "lost"
    ABSENT = "absent"
    UNKNOWN = "unknown"


class RecoveryAction(str, Enum):
    WAIT = "wait"
    VALIDATE_AND_RERUN = "validate_and_rerun"
    RECONCILE = "reconcile"
    CONTINUE = "continue"


@dataclass(frozen=True)
class RecoveryInput:
    step: StepRecord
    events: Sequence[EventRecord]
    owner_liveness: OwnerLiveness
    effect_contract: EffectContract
    process_registry_evidence: ProcessRegistryEvidence
    checkpoint_reference: Optional[str] = None
    verification_evidence: Sequence[EvidenceRecord] = ()


@dataclass(frozen=True)
class RecoveryProposal:
    classification: StepState
    action: RecoveryAction
    reason: str
    checkpoint_reference: Optional[str] = None


def _pid_exists(pid: int) -> bool:
    from gateway.status import _pid_exists as repository_pid_exists

    return repository_pid_exists(pid)


def _process_start_time(pid: int) -> Optional[int]:
    from gateway.status import get_process_start_time

    return get_process_start_time(pid)


def classify_owner_liveness(
    owner: Optional[ExecutionOwner],
    *,
    pid_exists: Callable[[int], bool] = _pid_exists,
    process_start_time: Callable[[int], Optional[int]] = _process_start_time,
) -> OwnerLiveness:
    """Classify a local owner without ever trusting a PID by itself."""
    if owner is None or owner.pid <= 0 or not owner.generation:
        return OwnerLiveness.UNKNOWN
    if owner.process_start_time is None:
        return OwnerLiveness.UNKNOWN
    try:
        if not pid_exists(owner.pid):
            return OwnerLiveness.DEAD
        current_start_time = process_start_time(owner.pid)
    except Exception:
        return OwnerLiveness.UNKNOWN
    if current_start_time is None:
        return OwnerLiveness.UNKNOWN
    if current_start_time != owner.process_start_time:
        return OwnerLiveness.DEAD
    return OwnerLiveness.LIVE


def classify_recovery(recovery: RecoveryInput) -> RecoveryProposal:
    """Return a conservative proposal for one in-flight step without writes."""
    step_events = tuple(
        event
        for event in recovery.events
        if event.run_id == recovery.step.run_id and event.step_id == recovery.step.id
    )
    committed_results = tuple(
        event
        for event in step_events
        if event.kind == "effect.result" and event.state is EventState.COMMITTED
    )
    committed_result_ids = {event.id for event in committed_results}
    verified_result_ids = {
        evidence.event_id
        for evidence in recovery.verification_evidence
        if evidence.run_id == recovery.step.run_id
        and evidence.step_id == recovery.step.id
        and evidence.state is EvidenceState.VERIFIED
        and evidence.event_id in committed_result_ids
    }
    verified_results = tuple(
        result for result in committed_results if result.id in verified_result_ids
    )
    dispatches = tuple(
        event for event in step_events if event.kind == "effect.dispatched"
    )

    if dispatches:
        resolved_dispatch_ids = {
            dispatch_event_id
            for result in verified_results
            if isinstance(
                dispatch_event_id := result.payload.get("dispatch_event_id"), str
            )
        }
        if not all(dispatch.id in resolved_dispatch_ids for dispatch in dispatches):
            return RecoveryProposal(
                classification=StepState.UNKNOWN,
                action=RecoveryAction.RECONCILE,
                reason=(
                    "at least one dispatch lacks an explicitly linked committed "
                    "result with verified evidence; reconcile every effect before "
                    "considering replay"
                ),
                checkpoint_reference=recovery.checkpoint_reference,
            )
    if verified_results:
        return RecoveryProposal(
            classification=StepState.SUCCEEDED,
            action=RecoveryAction.CONTINUE,
            reason="verified evidence is explicitly linked to the completed result",
            checkpoint_reference=recovery.checkpoint_reference,
        )

    if (
        recovery.owner_liveness is OwnerLiveness.LIVE
        or recovery.process_registry_evidence is ProcessRegistryEvidence.RUNNING
    ):
        return RecoveryProposal(
            classification=StepState.RUNNING,
            action=RecoveryAction.WAIT,
            reason="execution still has live ownership or live process-registry evidence",
            checkpoint_reference=recovery.checkpoint_reference,
        )

    if (
        recovery.owner_liveness is OwnerLiveness.DEAD
        and recovery.effect_contract is EffectContract.READ_ONLY
    ):
        return RecoveryProposal(
            classification=StepState.INTERRUPTED,
            action=RecoveryAction.VALIDATE_AND_RERUN,
            reason="the local read-only owner is proved dead before effect dispatch",
            checkpoint_reference=recovery.checkpoint_reference,
        )

    return RecoveryProposal(
        classification=StepState.UNKNOWN,
        action=RecoveryAction.RECONCILE,
        reason="ownership or effect outcome cannot be established from durable evidence",
        checkpoint_reference=recovery.checkpoint_reference,
    )
