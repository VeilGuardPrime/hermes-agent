"""Private durable observation state for delegated-child execution.

This Stage 4 slice prepares bounded candidates and persists only their initial
run/step intent. Execution-boundary observation is deliberately deferred.
"""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import uuid4

from agent.durable_run_ledger import (
    DurableRunLedger,
    ExecutionOwner,
    RunRecord,
    RunState,
    StepRecord,
    StepState,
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

    __slots__ = ("_active", "_intent_attempted", "_state")

    def __init__(self, *, state: _CandidateState) -> None:
        self._state = state
        self._active = True
        self._intent_attempted = False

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

    def _disable(self, boundary: str, error: Exception | None = None) -> None:
        if not self._active:
            return
        self._active = False
        error_class = type(error).__name__ if error is not None else "DeferredBoundary"
        logger.warning("delegation observer disabled at %s (%s)", boundary, error_class)

    def create_intent(self) -> None:
        """Persist CREATED run then PENDING step through one ledger connection."""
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
            self._disable(boundary, failure)

    # Later Stage 4 tasks will replace these fail-open inactive stubs with the
    # remaining bounded connection phases and private proof-gated finalization.
    def start_and_claim(self) -> None:
        if self._active:
            self._disable("start.deferred")

    def record_dispatch(self) -> None:
        if self._active:
            self._disable("dispatch.deferred")

    def finalize(
        self,
        normalized_result: Mapping[str, Any],
        private_proof: FinalizationProof,
    ) -> None:
        del normalized_result, private_proof
        if self._active:
            self._disable("finalize.deferred")

    def record_wait_timeout(self) -> None:
        if self._active:
            self._disable("wait_timeout.deferred")
