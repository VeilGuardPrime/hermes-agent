"""Private durable observation state for delegated-child execution.

This isolated Stage 4 slice prepares bounded candidates and implements the
one-shot intent, start, dispatch, proof, timeout, and finalization phases. The
producer wiring remains deliberately deferred.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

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
    TransitionResult,
)
from agent.redact import redact_sensitive_text

logger = logging.getLogger(__name__)

_OBSERVER_SQLITE_LOCK_TIMEOUT_SECONDS = 0.150
_CANONICAL_OBJECT_MAX_BYTES = 2 * 1024
_CORRELATION_MAX_CHARS = 128
_CORRELATION_MAX_BYTES = 256
_OBJECTIVE_MAX_CHARS = 512
_OBJECTIVE_MAX_BYTES = 1024
_TASK_INDEX_MAX = 2_147_483_647
_RESULT_ENUM_MAX_CHARS = 32
_RESULT_METADATA_MAX_BYTES = 512
_PRODUCER = "delegate_task"
_SCHEMA = 1
_EFFECT_CONTRACT = "non_idempotent"
_REDACTED_SECRET_SENTINEL = "«redacted-secret»"
# Extend a token through the scan boundary, complete URL userinfo/query forms,
# close either quote style, and terminate an incomplete private-key block. The
# suffix is fixed, public, and deliberately contains no credential material.
_REDACTION_COMPLETION_SUFFIX = (
    "0" * 64 + "@observer.invalid/?safe=1&safe2=1\"'\n" + "-----END PRIVATE KEY-----"
)
_SENSITIVE_ASSIGNMENT_RE = re.compile(
    r"(?:api[_. -]?key|token|secret|password|passwd|credentials?|"
    r"auth(?:entication|orization)?)"
    r"\s*(?:=|:)\s*['\"]?",
    re.IGNORECASE,
)


class FinalizationProof(str, Enum):
    """Observer-private source-boundary proof states reserved for later tasks."""

    CALLABLE_EXITED = "callable_exited"
    INNER_SUBMIT_REJECTED = "inner_submit_rejected"
    HOST_WAIT_TIMEOUT = "host_wait_timeout"


@dataclass(frozen=True, slots=True)
class _CandidateIds:
    run_id: str
    step_id: str
    owner_generation: str
    run_started_event_id: str
    step_started_event_id: str
    dispatch_event_id: str
    result_event_id: str
    evidence_id: str
    terminal_run_event_id: str
    terminal_step_event_id: str


@dataclass(frozen=True, slots=True)
class _CandidateState:
    """Structurally immutable authoritative state for one prepared candidate."""

    db_path: Path
    ids: _CandidateIds
    owner_pid: int
    owner_process_start_time: int
    objective: str
    observed_at: str
    session_id: str | None
    run_metadata: tuple[tuple[str, object], ...]
    step_metadata: tuple[tuple[str, object], ...]


@dataclass(frozen=True, slots=True)
class _ResultSnapshot:
    """Bounded immutable fields captured once at proof registration."""

    status: str
    api_calls: int | None
    duration_seconds: int | float | None
    exit_reason: str | None


def _new_id(prefix: str) -> str:
    return f"{prefix}:{uuid4().hex}"


def _canonical_object_size(value: object) -> int:
    return len(
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )


def _collapse_controls(value: str) -> str:
    collapsed = "".join(
        " " if unicodedata.category(character) in {"Cc", "Cf"} else character
        for character in value
    )
    return " ".join(collapsed.split())


def _truncate_utf8(value: str, *, max_chars: int, max_bytes: int) -> str:
    value = value[:max_chars]
    encoded = value.encode("utf-8")
    if len(encoded) <= max_bytes:
        return value
    return encoded[:max_bytes].decode("utf-8", errors="ignore")


def _has_sensitive_assignment_before_cutoff(
    raw_prefix: str, *, retain_chars: int
) -> bool:
    """Detect assignment markers that start inside the retained raw region."""
    # Keep character positions stable while making control-separated config
    # forms visible to the detector. raw_prefix is capped at 2 * retain_chars.
    scan_prefix = "".join(
        " " if unicodedata.category(character) in {"Cc", "Cf"} else character
        for character in raw_prefix
    )
    return any(
        match.start() < retain_chars
        for match in _SENSITIVE_ASSIGNMENT_RE.finditer(scan_prefix)
    )


def _redact_bounded_prefix(value: str, *, retain_chars: int) -> str:
    """Fail closed when a fixed prefix or its completed boundary is sensitive."""
    raw_prefix = value[: retain_chars * 2]
    probe = raw_prefix + _REDACTION_COMPLETION_SUFFIX
    redacted = redact_sensitive_text(
        probe,
        force=True,
        redact_url_credentials=True,
    )
    if not isinstance(redacted, str):
        raise TypeError("redaction must return a string")
    if redacted != probe or _has_sensitive_assignment_before_cutoff(
        raw_prefix, retain_chars=retain_chars
    ):
        return _REDACTED_SECRET_SENTINEL
    return raw_prefix


def _safe_string(
    value: object,
    *,
    max_chars: int = _CORRELATION_MAX_CHARS,
    max_bytes: int = _CORRELATION_MAX_BYTES,
) -> str:
    if not isinstance(value, str):
        raise TypeError("observer strings must be scalar strings")
    # This ordering is security-sensitive: the selected raw prefix is fully
    # redacted before collapse or final truncation. The discarded tail is never
    # examined, and redaction shortening cannot pull any of it into persistence.
    redacted = _redact_bounded_prefix(value, retain_chars=max_chars)
    collapsed = _collapse_controls(redacted)
    return _truncate_utf8(collapsed, max_chars=max_chars, max_bytes=max_bytes)


def _optional_safe_string(value: object) -> str | None:
    if value is None:
        return None
    bounded = _safe_string(value)
    return bounded or None


class DelegationDurableObserver:
    """One-shot, fail-open durable observer for one accepted delegated child."""

    __slots__ = (
        "_active",
        "_dispatch_attempted",
        "_dispatch_succeeded",
        "_finalize_attempted",
        "_intent_attempted",
        "_intent_succeeded",
        "_lock",
        "_proof",
        "_proof_result",
        "_proof_snapshot",
        "_start_attempted",
        "_start_succeeded",
        "_state",
    )

    def __init__(self, *, state: _CandidateState) -> None:
        self._state = state
        self._lock = threading.RLock()
        self._active = True
        self._intent_attempted = False
        self._intent_succeeded = False
        self._start_attempted = False
        self._start_succeeded = False
        self._dispatch_attempted = False
        self._dispatch_succeeded = False
        self._finalize_attempted = False
        self._proof: FinalizationProof | None = None
        self._proof_result: Mapping[str, Any] | None = None
        self._proof_snapshot: _ResultSnapshot | None = None

    @property
    def db_path(self) -> Path:
        return self._state.db_path

    @property
    def _ids(self) -> _CandidateIds:
        return self._state.ids

    @property
    def run_id(self) -> str:
        return self._state.ids.run_id

    @property
    def step_id(self) -> str:
        return self._state.ids.step_id

    @property
    def owner(self) -> ExecutionOwner:
        state = self._state
        return ExecutionOwner(
            pid=state.owner_pid,
            process_start_time=state.owner_process_start_time,
            generation=state.ids.owner_generation,
        )

    def _run_record_snapshot(self) -> RunRecord:
        state = self._state
        return RunRecord(
            id=state.ids.run_id,
            objective=state.objective,
            state=RunState.CREATED,
            created_at=state.observed_at,
            updated_at=state.observed_at,
            session_id=state.session_id,
            metadata=dict(state.run_metadata),
        )

    @property
    def run_record(self) -> RunRecord:
        return self._run_record_snapshot()

    def _step_record_snapshot(self) -> StepRecord:
        state = self._state
        return StepRecord(
            id=state.ids.step_id,
            run_id=state.ids.run_id,
            ordinal=0,
            name="delegated child",
            state=StepState.PENDING,
            created_at=state.observed_at,
            updated_at=state.observed_at,
            idempotency_key=None,
            metadata=dict(state.step_metadata),
        )

    @property
    def step_record(self) -> StepRecord:
        return self._step_record_snapshot()

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    @classmethod
    def prepare_candidate(
        cls,
        *,
        db_path: Path | str,
        subagent_id: object,
        aggregate_delegation_id: object,
        task_index: object,
        goal: object,
        background_requested: object,
        process_pid: object,
        process_start_time: object,
        parent_session_id: object = None,
        child_session_id: object = None,
        parent_subagent_id: object = None,
        role: object = "leaf",
    ) -> DelegationDurableObserver | None:
        """Prepare private stable state without touching a DB or filesystem."""
        try:
            if type(process_pid) is not int or process_pid <= 0:
                return None
            if type(process_start_time) is not int or process_start_time <= 0:
                return None
            if type(task_index) is not int or not 0 <= task_index <= _TASK_INDEX_MAX:
                return None
            if type(background_requested) is not bool:
                return None
            if role not in {"leaf", "orchestrator"}:
                return None
            if not isinstance(db_path, (str, Path)):
                return None

            bounded_subagent_id = _safe_string(subagent_id)
            bounded_aggregate_id = _safe_string(aggregate_delegation_id)
            if not bounded_subagent_id or not bounded_aggregate_id:
                return None
            bounded_parent_session = _optional_safe_string(parent_session_id)
            bounded_child_session = _optional_safe_string(child_session_id)
            bounded_parent_subagent = _optional_safe_string(parent_subagent_id)
            if isinstance(goal, str):
                objective = _safe_string(
                    goal,
                    max_chars=_OBJECTIVE_MAX_CHARS,
                    max_bytes=_OBJECTIVE_MAX_BYTES,
                )
            else:
                objective = ""
            objective = objective or "delegated child"

            run_metadata = {
                "aggregate_delegation_id": bounded_aggregate_id,
                "background_requested": background_requested,
                "child_session_id": bounded_child_session,
                "effect_contract": _EFFECT_CONTRACT,
                "parent_session_id": bounded_parent_session,
                "parent_subagent_id": bounded_parent_subagent,
                "producer": _PRODUCER,
                "role": role,
                "schema": _SCHEMA,
                "subagent_id": bounded_subagent_id,
                "task_index": task_index,
            }
            step_metadata = {
                "aggregate_delegation_id": bounded_aggregate_id,
                "effect_contract": _EFFECT_CONTRACT,
                "producer": _PRODUCER,
                "subagent_id": bounded_subagent_id,
            }
            ids = _CandidateIds(
                run_id=_new_id("delegation-child"),
                step_id=_new_id("delegation-step"),
                owner_generation=uuid4().hex,
                run_started_event_id=_new_id("delegation-run-started"),
                step_started_event_id=_new_id("delegation-step-started"),
                dispatch_event_id=_new_id("effect-dispatched"),
                result_event_id=_new_id("effect-result"),
                evidence_id=_new_id("delegation-evidence"),
                terminal_run_event_id=_new_id("delegation-run-terminal"),
                terminal_step_event_id=_new_id("delegation-step-terminal"),
            )
            observed_at = datetime.now(timezone.utc).isoformat()
            owner = ExecutionOwner(
                pid=process_pid,
                process_start_time=process_start_time,
                generation=ids.owner_generation,
            )
            run_record = RunRecord(
                id=ids.run_id,
                objective=objective,
                state=RunState.CREATED,
                created_at=observed_at,
                updated_at=observed_at,
                session_id=bounded_parent_session,
                metadata=run_metadata,
            )
            step_record = StepRecord(
                id=ids.step_id,
                run_id=ids.run_id,
                ordinal=0,
                name="delegated child",
                state=StepState.PENDING,
                created_at=observed_at,
                updated_at=observed_at,
                idempotency_key=None,
                metadata=step_metadata,
            )
            if (
                _canonical_object_size(asdict(run_record))
                >= _CANONICAL_OBJECT_MAX_BYTES
                or _canonical_object_size(asdict(step_record))
                >= _CANONICAL_OBJECT_MAX_BYTES
            ):
                return None
            return cls(
                state=_CandidateState(
                    db_path=Path(db_path),
                    ids=ids,
                    owner_pid=owner.pid,
                    owner_process_start_time=process_start_time,
                    objective=run_record.objective,
                    observed_at=observed_at,
                    session_id=run_record.session_id,
                    run_metadata=tuple(run_metadata.items()),
                    step_metadata=tuple(step_metadata.items()),
                )
            )
        except Exception:
            # Candidate preparation is a fail-open privacy boundary. In
            # particular, never include raw dynamic values in this log.
            logger.warning(
                "delegation observer candidate disabled (%s)", "sanitization_error"
            )
            return None

    def _disable_locked(self, boundary: str, error: Exception | None = None) -> None:
        if not self._active:
            return
        self._active = False
        self._proof = None
        self._proof_result = None
        self._proof_snapshot = None
        error_class = type(error).__name__ if error is not None else "DeferredBoundary"
        logger.warning("delegation observer disabled at %s (%s)", boundary, error_class)

    def create_intent(self) -> None:
        """Persist CREATED run then PENDING step through one ledger connection."""
        with self._lock:
            self._create_intent_locked()

    def _create_intent_locked(self) -> None:
        if not self._active or self._intent_attempted:
            return
        self._intent_attempted = True
        ledger: DurableRunLedger | None = None
        failure: Exception | None = None
        boundary = "intent.open"
        try:
            ledger = DurableRunLedger(
                self._state.db_path,
                timeout=_OBSERVER_SQLITE_LOCK_TIMEOUT_SECONDS,
            )
            boundary = "intent.run"
            ledger.create_run(self._run_record_snapshot())
            boundary = "intent.step"
            ledger.create_step(self._step_record_snapshot())
        except Exception as error:
            failure = error
        finally:
            if ledger is not None:
                try:
                    ledger.close()
                except Exception as error:
                    if failure is None:
                        failure = error
                        boundary = "intent.close"
        if failure is not None:
            self._disable_locked(boundary, failure)
        else:
            self._intent_succeeded = True

    def start_and_claim(self) -> None:
        """Start run then step and claim ownership on one bounded connection."""
        with self._lock:
            self._start_and_claim_locked()

    def _start_and_claim_locked(self) -> None:
        if not self._active or self._start_attempted:
            return
        self._start_attempted = True
        if not self._intent_succeeded:
            self._disable_locked("start.without_intent")
            return
        ledger: DurableRunLedger | None = None
        failure: Exception | None = None
        boundary = "start.open"
        try:
            ledger = DurableRunLedger(
                self._state.db_path,
                timeout=_OBSERVER_SQLITE_LOCK_TIMEOUT_SECONDS,
            )
            boundary = "start.run"
            run_result = ledger.transition_run(
                RunState.CREATED,
                RunState.RUNNING,
                EventRecord(
                    id=self._ids.run_started_event_id,
                    run_id=self.run_id,
                    kind="delegation.run.started",
                    state=EventState.COMMITTED,
                    occurred_at=self._state.observed_at,
                ),
            )
            if run_result not in {TransitionResult.APPLIED, TransitionResult.NO_OP}:
                raise RuntimeError("run start transition conflict")
            boundary = "start.step"
            step_result = ledger.transition_step(
                self.step_id,
                StepState.PENDING,
                StepState.RUNNING,
                EventRecord(
                    id=self._ids.step_started_event_id,
                    run_id=self.run_id,
                    step_id=self.step_id,
                    kind="delegation.step.started",
                    state=EventState.COMMITTED,
                    occurred_at=self._state.observed_at,
                ),
            )
            if step_result not in {TransitionResult.APPLIED, TransitionResult.NO_OP}:
                raise RuntimeError("step start transition conflict")
            boundary = "start.claim"
            claim_result = ledger.claim_step_ownership(
                self.run_id, self.step_id, self.owner
            )
            if claim_result not in {OwnershipResult.APPLIED, OwnershipResult.NO_OP}:
                raise RuntimeError("step ownership conflict")
        except Exception as error:
            failure = error
        finally:
            if ledger is not None:
                try:
                    ledger.close()
                except Exception as error:
                    if failure is None:
                        failure = error
                        boundary = "start.close"
        if failure is not None:
            self._disable_locked(boundary, failure)
        else:
            self._start_succeeded = True

    def record_dispatch(self) -> None:
        """Append the stable dispatch observation on one bounded connection."""
        with self._lock:
            self._record_dispatch_locked()

    def _record_dispatch_locked(self) -> None:
        if not self._active or self._dispatch_attempted:
            return
        self._dispatch_attempted = True
        if not self._start_succeeded:
            self._disable_locked("dispatch.without_start")
            return
        ledger: DurableRunLedger | None = None
        failure: Exception | None = None
        boundary = "dispatch.open"
        try:
            ledger = DurableRunLedger(
                self._state.db_path,
                timeout=_OBSERVER_SQLITE_LOCK_TIMEOUT_SECONDS,
            )
            boundary = "dispatch.event"
            ledger.append_event(
                EventRecord(
                    id=self._ids.dispatch_event_id,
                    run_id=self.run_id,
                    step_id=self.step_id,
                    kind="effect.dispatched",
                    state=EventState.OBSERVED,
                    occurred_at=self._state.observed_at,
                    payload={
                        "effect_contract": _EFFECT_CONTRACT,
                        "effect_id": self._ids.dispatch_event_id,
                        "effect_kind": "delegated_child",
                        "idempotency_key": None,
                    },
                )
            )
        except Exception as error:
            failure = error
        finally:
            if ledger is not None:
                try:
                    ledger.close()
                except Exception as error:
                    if failure is None:
                        failure = error
                        boundary = "dispatch.close"
        if failure is not None:
            self._disable_locked(boundary, failure)
        else:
            self._dispatch_succeeded = True

    @staticmethod
    def _bounded_result_enum(value: object) -> str:
        if not isinstance(value, str) or str.__len__(value) > _RESULT_ENUM_MAX_CHARS:
            return ""
        return str.lower(str.strip(value))

    @classmethod
    def _snapshot_result(cls, normalized_result: Mapping[str, Any]) -> _ResultSnapshot:
        status = cls._bounded_result_enum(normalized_result.get("status"))

        raw_api_calls = normalized_result.get("api_calls")
        api_calls = (
            raw_api_calls
            if type(raw_api_calls) is int and 0 <= raw_api_calls <= _TASK_INDEX_MAX
            else None
        )

        raw_duration = normalized_result.get("duration_seconds")
        duration: int | float | None = None
        if type(raw_duration) in {int, float}:
            numeric_duration = float(cast(int | float, raw_duration))
            if (
                math.isfinite(numeric_duration)
                and 0 <= numeric_duration <= _TASK_INDEX_MAX
            ):
                duration = raw_duration

        exit_reason = cls._bounded_result_enum(normalized_result.get("exit_reason"))
        if exit_reason not in {
            "completed",
            "success",
            "failed",
            "error",
            "interrupted",
            "cancelled",
            "canceled",
            "unknown",
            "stalled",
        }:
            exit_reason = ""

        return _ResultSnapshot(
            status=status,
            api_calls=api_calls,
            duration_seconds=duration,
            exit_reason=exit_reason or None,
        )

    def _register_proof_locked(
        self, normalized_result: Mapping[str, Any], proof: FinalizationProof
    ) -> None:
        if not self._active or self._finalize_attempted:
            return
        if not self._dispatch_succeeded or not isinstance(normalized_result, Mapping):
            self._disable_locked("proof.invalid_source")
            return
        if self._proof_result is not None:
            if self._proof_result is normalized_result and self._proof is proof:
                return
            self._disable_locked("proof.conflict")
            return
        try:
            snapshot = self._snapshot_result(normalized_result)
        except Exception as error:
            self._disable_locked("proof.snapshot", error)
            return
        self._proof_result = normalized_result
        self._proof = proof
        self._proof_snapshot = snapshot

    def register_callable_exited(self, normalized_result: Mapping[str, Any]) -> None:
        """Register exact result identity after the callable has exited."""
        with self._lock:
            self._register_proof_locked(
                normalized_result, FinalizationProof.CALLABLE_EXITED
            )

    def register_inner_submit_rejected(
        self, normalized_result: Mapping[str, Any]
    ) -> None:
        """Register exact local pre-entry inner-submit rejection identity."""
        with self._lock:
            self._register_proof_locked(
                normalized_result, FinalizationProof.INNER_SUBMIT_REJECTED
            )

    def register_host_wait_timeout(self, normalized_result: Mapping[str, Any]) -> None:
        """Register exact host-timeout result identity without implying exit."""
        with self._lock:
            self._register_proof_locked(
                normalized_result, FinalizationProof.HOST_WAIT_TIMEOUT
            )

    @staticmethod
    def _result_metadata(snapshot: _ResultSnapshot, status: str) -> dict[str, Any]:
        metadata: dict[str, Any] = {"status": status}
        if snapshot.api_calls is not None:
            metadata["api_calls"] = snapshot.api_calls
        if snapshot.duration_seconds is not None:
            metadata["duration_seconds"] = snapshot.duration_seconds
        if snapshot.exit_reason is not None:
            metadata["exit_reason"] = snapshot.exit_reason
        if _canonical_object_size(metadata) >= _RESULT_METADATA_MAX_BYTES:
            raise ValueError("result metadata exceeds canonical size bound")
        return metadata

    @staticmethod
    def _classify_result(
        snapshot: _ResultSnapshot, proof: FinalizationProof
    ) -> tuple[EventState, EvidenceState, RunState, StepState, str, str]:
        if proof is FinalizationProof.INNER_SUBMIT_REJECTED:
            return (
                EventState.REJECTED,
                EvidenceState.VERIFIED,
                RunState.FAILED,
                StepState.FAILED,
                "inner_submit_rejected",
                "inner callable submission rejected",
            )
        if snapshot.status in {"completed", "success"}:
            return (
                EventState.COMMITTED,
                EvidenceState.VERIFIED,
                RunState.COMPLETED,
                StepState.SUCCEEDED,
                "success",
                "normalized success report verified",
            )
        if snapshot.status in {"failed", "error"}:
            return (
                EventState.REJECTED,
                EvidenceState.VERIFIED,
                RunState.FAILED,
                StepState.FAILED,
                "failed",
                "normalized failure report verified",
            )
        if snapshot.status in {"interrupted", "cancelled", "canceled"}:
            return (
                EventState.INTERRUPTED,
                EvidenceState.CAPTURED,
                RunState.CANCELLED,
                StepState.CANCELLED,
                "cancelled",
                "normalized interruption report captured",
            )
        return (
            EventState.UNKNOWN,
            EvidenceState.UNKNOWN,
            RunState.UNKNOWN,
            StepState.UNKNOWN,
            "unknown",
            "normalized outcome unknown",
        )

    def finalize(
        self,
        normalized_result: Mapping[str, Any],
        private_proof: FinalizationProof,
    ) -> None:
        """Consume exact private proof and persist its truthful terminal prefix."""
        with self._lock:
            self._finalize_locked(normalized_result, private_proof)

    def _finalize_locked(
        self,
        normalized_result: Mapping[str, Any],
        private_proof: FinalizationProof,
    ) -> None:
        if not self._active or self._finalize_attempted:
            return
        if (
            not isinstance(normalized_result, Mapping)
            or not isinstance(private_proof, FinalizationProof)
            or self._proof_result is not normalized_result
            or self._proof is not private_proof
            or self._proof_snapshot is None
        ):
            self._disable_locked("finalize.proof_conflict")
            return
        self._finalize_attempted = True
        snapshot = self._proof_snapshot
        self._proof_result = None
        self._proof = None
        self._proof_snapshot = None
        if private_proof is FinalizationProof.HOST_WAIT_TIMEOUT:
            self._record_wait_timeout_phase_locked()
            if self._active:
                self._active = False
            return

        try:
            (
                result_state,
                evidence_state,
                target_run_state,
                target_step_state,
                status,
                summary,
            ) = self._classify_result(snapshot, private_proof)
            metadata = self._result_metadata(snapshot, status)
        except Exception as error:
            self._disable_locked("finalize.classify", error)
            return
        ledger: DurableRunLedger | None = None
        failure: Exception | None = None
        boundary = "finalize.open"
        try:
            ledger = DurableRunLedger(
                self._state.db_path,
                timeout=_OBSERVER_SQLITE_LOCK_TIMEOUT_SECONDS,
            )
            boundary = "finalize.result"
            ledger.append_event(
                EventRecord(
                    id=self._ids.result_event_id,
                    run_id=self.run_id,
                    step_id=self.step_id,
                    kind="effect.result",
                    state=result_state,
                    occurred_at=self._state.observed_at,
                    payload={
                        "dispatch_event_id": self._ids.dispatch_event_id,
                        **metadata,
                    },
                )
            )
            boundary = "finalize.evidence"
            ledger.add_evidence(
                EvidenceRecord(
                    id=self._ids.evidence_id,
                    run_id=self.run_id,
                    step_id=self.step_id,
                    event_id=self._ids.result_event_id,
                    kind="effect.verification",
                    state=evidence_state,
                    captured_at=self._state.observed_at,
                    summary=summary,
                    metadata=metadata,
                )
            )
            boundary = "finalize.transition"
            transition = ledger.transition_one_step_run(
                run_id=self.run_id,
                step_id=self.step_id,
                expected_run_state=RunState.RUNNING,
                expected_step_state=StepState.RUNNING,
                target_run_state=target_run_state,
                target_step_state=target_step_state,
                run_event=EventRecord(
                    id=self._ids.terminal_run_event_id,
                    run_id=self.run_id,
                    kind=f"delegation.run.{target_run_state.value}",
                    state=result_state,
                    occurred_at=self._state.observed_at,
                    payload={"result_event_id": self._ids.result_event_id},
                ),
                step_event=EventRecord(
                    id=self._ids.terminal_step_event_id,
                    run_id=self.run_id,
                    step_id=self.step_id,
                    kind=f"delegation.step.{target_step_state.value}",
                    state=result_state,
                    occurred_at=self._state.observed_at,
                    payload={"result_event_id": self._ids.result_event_id},
                ),
            )
            if transition not in {TransitionResult.APPLIED, TransitionResult.NO_OP}:
                raise RuntimeError("terminal transition conflict")
        except Exception as error:
            failure = error
        finally:
            if ledger is not None:
                try:
                    ledger.close()
                except Exception as error:
                    if failure is None:
                        failure = error
                        boundary = "finalize.close"
        if failure is not None:
            self._disable_locked(boundary, failure)
        else:
            self._active = False

    def record_wait_timeout(self, normalized_result: Mapping[str, Any]) -> None:
        """Finalize an exact registered host-timeout result identity."""
        with self._lock:
            self._finalize_locked(
                normalized_result, FinalizationProof.HOST_WAIT_TIMEOUT
            )

    def _record_wait_timeout_phase_locked(self) -> None:
        ledger: DurableRunLedger | None = None
        failure: Exception | None = None
        boundary = "wait_timeout.open"
        try:
            ledger = DurableRunLedger(
                self._state.db_path,
                timeout=_OBSERVER_SQLITE_LOCK_TIMEOUT_SECONDS,
            )
            boundary = "wait_timeout.event"
            ledger.append_event(
                EventRecord(
                    id=self._ids.result_event_id,
                    run_id=self.run_id,
                    step_id=self.step_id,
                    kind="delegation.wait.timeout",
                    state=EventState.UNKNOWN,
                    occurred_at=self._state.observed_at,
                    payload={"dispatch_event_id": self._ids.dispatch_event_id},
                )
            )
        except Exception as error:
            failure = error
        finally:
            if ledger is not None:
                try:
                    ledger.close()
                except Exception as error:
                    if failure is None:
                        failure = error
                        boundary = "wait_timeout.close"
        if failure is not None:
            self._disable_locked(boundary, failure)
