"""Task 3 tests for delegation durable-observer candidates and intent."""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import asdict, fields
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest

from agent.durable_run_delegation_observer import (
    _CANONICAL_OBJECT_MAX_BYTES,
    _OBSERVER_SQLITE_LOCK_TIMEOUT_SECONDS,
    _REDACTION_COMPLETION_SUFFIX,
    _REDACTED_SECRET_SENTINEL,
    DelegationDurableObserver,
)
from agent.durable_run_ledger import DurableRunLedger, RunState, StepState


_UUID_ID = re.compile(r"^[a-z-]+:[0-9a-f]{32}$")


def _candidate(tmp_path: Path, **overrides: object) -> DelegationDurableObserver | None:
    values: dict[str, object] = {
        "db_path": tmp_path / "profile" / "durable_runs.db",
        "subagent_id": "short-child",
        "aggregate_delegation_id": "short-aggregate",
        "task_index": 3,
        "goal": "build the requested artifact",
        "background_requested": True,
        "process_pid": 4321,
        "process_start_time": 987654,
        "parent_session_id": "parent-session",
        "child_session_id": "child-session",
        "parent_subagent_id": "parent-child",
        "role": "leaf",
    }
    values.update(overrides)
    return DelegationDurableObserver.prepare_candidate(**values)  # type: ignore[arg-type]


def _require_candidate(
    tmp_path: Path, **overrides: object
) -> DelegationDurableObserver:
    candidate = _candidate(tmp_path, **overrides)
    assert candidate is not None
    return candidate


def _canonical_size(value: object) -> int:
    return len(
        json.dumps(
            value,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    )


def test_prepare_candidate_has_zero_filesystem_and_database_footprint(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "missing" / "profile" / "durable_runs.db"

    def forbidden(*args, **kwargs):
        raise AssertionError(
            "candidate preparation performed filesystem or ledger access"
        )

    monkeypatch.setattr(Path, "mkdir", forbidden)
    monkeypatch.setattr(Path, "exists", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)

    candidate = _candidate(tmp_path, db_path=db_path)

    assert candidate is not None
    assert candidate.db_path == db_path
    assert not tmp_path.joinpath("missing").is_dir()


def test_candidate_allocates_stable_independent_full_width_identity(
    tmp_path, monkeypatch
):
    import agent.durable_run_delegation_observer as observer_module

    controlled = tuple(UUID(int=index, version=4) for index in range(1, 21))
    generated = iter(controlled)
    monkeypatch.setattr(observer_module, "uuid4", lambda: next(generated))

    first = _require_candidate(
        tmp_path, subagent_id="abc", aggregate_delegation_id="abc"
    )
    second = _require_candidate(
        tmp_path,
        subagent_id="correlation-containing-abc-and-00000000",
        aggregate_delegation_id="another-correlation-containing-abc",
    )

    first_ids = first._ids
    values = [getattr(first_ids, field.name) for field in fields(first_ids)]
    second_values = [getattr(second._ids, field.name) for field in fields(second._ids)]
    durable_ids = [value for value in values if ":" in value]
    second_durable_ids = [value for value in second_values if ":" in value]
    assert len(values + second_values) == len(set(values + second_values))
    assert all(_UUID_ID.fullmatch(value) for value in durable_ids + second_durable_ids)
    assert re.fullmatch(r"[0-9a-f]{32}", first_ids.owner_generation)
    assert re.fullmatch(r"[0-9a-f]{32}", second._ids.owner_generation)
    assert first.run_id == first_ids.run_id
    assert first.step_id == first_ids.step_id
    assert first.owner.generation == first_ids.owner_generation
    assert first.run_id != second.run_id
    assert first.step_id != second.step_id
    assert asdict(first_ids) == {
        "run_id": f"delegation-child:{controlled[0].hex}",
        "step_id": f"delegation-step:{controlled[1].hex}",
        "owner_generation": controlled[2].hex,
        "run_started_event_id": f"delegation-run-started:{controlled[3].hex}",
        "step_started_event_id": f"delegation-step-started:{controlled[4].hex}",
        "dispatch_event_id": f"effect-dispatched:{controlled[5].hex}",
        "result_event_id": f"effect-result:{controlled[6].hex}",
        "evidence_id": f"delegation-evidence:{controlled[7].hex}",
        "terminal_run_event_id": f"delegation-run-terminal:{controlled[8].hex}",
        "terminal_step_event_id": f"delegation-step-terminal:{controlled[9].hex}",
    }
    assert asdict(second._ids) == {
        "run_id": f"delegation-child:{controlled[10].hex}",
        "step_id": f"delegation-step:{controlled[11].hex}",
        "owner_generation": controlled[12].hex,
        "run_started_event_id": f"delegation-run-started:{controlled[13].hex}",
        "step_started_event_id": f"delegation-step-started:{controlled[14].hex}",
        "dispatch_event_id": f"effect-dispatched:{controlled[15].hex}",
        "result_event_id": f"effect-result:{controlled[16].hex}",
        "evidence_id": f"delegation-evidence:{controlled[17].hex}",
        "terminal_run_event_id": f"delegation-run-terminal:{controlled[18].hex}",
        "terminal_step_event_id": f"delegation-step-terminal:{controlled[19].hex}",
    }

    stable = (first._ids, first.run_record, first.step_record, first.owner)
    first.create_intent()
    assert stable == (first._ids, first.run_record, first.step_record, first.owner)


@pytest.mark.parametrize(
    ("pid", "start_time"),
    [
        (0, 1),
        (-1, 1),
        (True, 1),
        (1, None),
        (1, -1),
        (1, 0),
        (1, True),
        ("1", 1),
    ],
)
def test_missing_or_invalid_owner_fingerprint_fails_open_without_write(
    tmp_path, pid, start_time
):
    candidate = _candidate(tmp_path, process_pid=pid, process_start_time=start_time)

    assert candidate is None
    assert not (tmp_path / "profile" / "durable_runs.db").exists()


def test_owner_fingerprint_is_retained_exactly(tmp_path):
    candidate = _require_candidate(
        tmp_path, process_pid=55123, process_start_time=1122334455
    )

    assert candidate.owner.pid == 55123
    assert candidate.owner.process_start_time == 1122334455
    assert re.fullmatch(r"[0-9a-f]{32}", candidate.owner.generation)


def test_metadata_is_exactly_allowlisted_and_effect_is_non_idempotent(tmp_path):
    candidate = _require_candidate(
        tmp_path,
        goal="prompt and output must not become metadata",
        background_requested=True,
    )

    assert set(candidate.run_record.metadata) == {
        "aggregate_delegation_id",
        "background_requested",
        "child_session_id",
        "effect_contract",
        "parent_session_id",
        "parent_subagent_id",
        "producer",
        "role",
        "schema",
        "subagent_id",
        "task_index",
    }
    assert set(candidate.step_record.metadata) == {
        "aggregate_delegation_id",
        "effect_contract",
        "producer",
        "subagent_id",
    }
    assert candidate.run_record.metadata["background_requested"] is True
    assert "background" not in candidate.run_record.metadata
    assert candidate.step_record.idempotency_key is None
    assert candidate.step_record.metadata["effect_contract"] == "non_idempotent"
    serialized = json.dumps([
        candidate.run_record.metadata,
        candidate.step_record.metadata,
    ])
    assert "prompt and output" not in serialized


def test_exposed_record_metadata_mutation_cannot_change_state_or_intent(tmp_path):
    candidate = _require_candidate(tmp_path)
    original_run = candidate.run_record
    original_step = candidate.step_record
    raw_secret = "raw-secret-after-sanitization"

    run_metadata = cast(dict[str, Any], original_run.metadata)
    step_metadata = cast(dict[str, Any], original_step.metadata)
    run_metadata["subagent_id"] = raw_secret
    run_metadata["injected"] = raw_secret
    step_metadata["subagent_id"] = raw_secret
    step_metadata["injected"] = raw_secret

    assert candidate.run_record.metadata == {
        "aggregate_delegation_id": "short-aggregate",
        "background_requested": True,
        "child_session_id": "child-session",
        "effect_contract": "non_idempotent",
        "parent_session_id": "parent-session",
        "parent_subagent_id": "parent-child",
        "producer": "delegate_task",
        "role": "leaf",
        "schema": 1,
        "subagent_id": "short-child",
        "task_index": 3,
    }
    assert candidate.step_record.metadata == {
        "aggregate_delegation_id": "short-aggregate",
        "effect_contract": "non_idempotent",
        "producer": "delegate_task",
        "subagent_id": "short-child",
    }

    candidate.create_intent()

    with DurableRunLedger(candidate.db_path) as ledger:
        snapshot = ledger.get_snapshot(candidate.run_id)
    assert snapshot is not None
    assert snapshot.run == candidate.run_record
    assert snapshot.steps == (candidate.step_record,)
    assert raw_secret not in json.dumps(asdict(snapshot))


@pytest.mark.parametrize(
    ("attribute", "replacement"),
    [
        ("run_id", "replacement-run"),
        ("step_id", "replacement-step"),
        ("db_path", Path("replacement.db")),
        ("owner", None),
        ("run_record", None),
        ("step_record", None),
        ("_ids", None),
    ],
)
def test_candidate_public_prepared_state_is_read_only(tmp_path, attribute, replacement):
    candidate = _require_candidate(tmp_path)

    with pytest.raises(AttributeError):
        setattr(candidate, attribute, replacement)


def test_intent_persistence_identity_matches_immutable_candidate_ids(tmp_path):
    candidate = _require_candidate(tmp_path)
    ids = candidate._ids

    candidate.create_intent()

    with DurableRunLedger(candidate.db_path) as ledger:
        snapshot = ledger.get_snapshot(ids.run_id)
    assert snapshot is not None
    assert snapshot.run.id == ids.run_id == candidate.run_id
    assert snapshot.steps[0].id == ids.step_id == candidate.step_id
    assert snapshot.steps[0].run_id == ids.run_id


def test_redaction_precedes_bounded_truncation_for_multimegabyte_inputs(
    tmp_path, monkeypatch
):
    import agent.durable_run_delegation_observer as observer_module

    prefix_secret = "sk-prefix-" + "z" * 40
    discarded_tail_secret = "sk-discarded-tail-" + "y" * 40
    huge_goal = (
        "g" * 700
        + prefix_secret
        + "g" * (2_000_000 - 700 - len(prefix_secret))
        + discarded_tail_secret
    )
    huge_subagent_id = "s" * 2_000_000 + discarded_tail_secret
    huge_aggregate_id = "a" * 2_000_000 + discarded_tail_secret
    observed_values: list[str] = []

    def recording_redactor(
        value: str,
        *,
        force: bool = False,
        redact_url_credentials: bool = False,
    ) -> str:
        assert force is True
        assert redact_url_credentials is True
        observed_values.append(value)
        if prefix_secret in value:
            return "«redacted-prefix-secret»"
        return value

    monkeypatch.setattr(observer_module, "redact_sensitive_text", recording_redactor)
    candidate = _require_candidate(
        tmp_path,
        goal=huge_goal,
        subagent_id=huge_subagent_id,
        aggregate_delegation_id=huge_aggregate_id,
    )

    assert huge_goal[:1024] + _REDACTION_COMPLETION_SUFFIX in observed_values
    assert huge_subagent_id[:256] + _REDACTION_COMPLETION_SUFFIX in observed_values
    assert huge_aggregate_id[:256] + _REDACTION_COMPLETION_SUFFIX in observed_values
    assert max(map(len, observed_values)) == 1024 + len(_REDACTION_COMPLETION_SUFFIX)
    assert any(prefix_secret in value for value in observed_values)
    assert all(discarded_tail_secret not in value for value in observed_values)
    assert candidate.run_record.objective == _REDACTED_SECRET_SENTINEL
    assert len(candidate.run_record.objective) <= 512
    persisted = json.dumps({
        "objective": candidate.run_record.objective,
        "run": candidate.run_record.metadata,
        "step": candidate.step_record.metadata,
    })
    assert prefix_secret not in persisted
    assert discarded_tail_secret not in persisted
    assert len(candidate.run_record.metadata["subagent_id"]) <= 128
    assert len(candidate.run_record.metadata["aggregate_delegation_id"]) <= 128


@pytest.mark.parametrize(
    ("overrides", "persisted_value"),
    [
        (
            {"goal": "A" * 500 + ' password="' + "S" * 2_000 + '"'},
            lambda candidate: candidate.run_record.objective,
        ),
        (
            {"aggregate_delegation_id": "A" * 116 + ' password="' + "S" * 2_000 + '"'},
            lambda candidate: candidate.run_record.metadata["aggregate_delegation_id"],
        ),
        (
            {"goal": "A" * 490 + " Authorization: Bearer " + "S" * 2_000},
            lambda candidate: candidate.run_record.objective,
        ),
        (
            {"goal": "A" * 1_018 + " sk-" + "S" * 2_000},
            lambda candidate: candidate.run_record.objective,
        ),
        (
            {"goal": "A" * 500 + "-----BEGIN PRIVATE KEY-----\n" + "S" * 2_000},
            lambda candidate: candidate.run_record.objective,
        ),
    ],
)
def test_real_redactor_fails_closed_for_incomplete_secret_at_scan_boundary(
    tmp_path, overrides, persisted_value
):
    candidate = _require_candidate(tmp_path, **overrides)

    assert persisted_value(candidate) == _REDACTED_SECRET_SENTINEL


@pytest.mark.parametrize(
    ("goal", "secret_fragment"),
    [
        (
            "A" * 450
            + " https://example.test/cb?access_token="
            + "ABSOLUTE_QUERY_SECRET" * 100,
            "ABSOLUTE_QUERY_SECRET",
        ),
        (
            "A" * 470 + "/cb?access_token=" + "RELATIVE_QUERY_SECRET" * 100,
            "RELATIVE_QUERY_SECRET",
        ),
        (
            "A" * 470
            + " https://"
            + "BARE_USERINFO_SECRET" * 100
            + "@example.test/path",
            "BARE_USERINFO_SECRET",
        ),
        (
            "A" * 470
            + " https://user:"
            + "PASSWORD_USERINFO_SECRET" * 100
            + "@example.test/path",
            "PASSWORD_USERINFO_SECRET",
        ),
    ],
)
def test_real_redactor_fails_closed_for_url_credentials_at_retention_boundary(
    tmp_path, goal, secret_fragment
):
    assert secret_fragment in goal[:512]
    candidate = _require_candidate(tmp_path, goal=goal)

    assert candidate.run_record.objective == _REDACTED_SECRET_SENTINEL
    assert secret_fragment not in candidate.run_record.objective


@pytest.mark.parametrize(
    ("field", "retain_chars", "marker_start", "closing_quote_at"),
    [
        ("aggregate_delegation_id", 128, 126, 254),
        ("goal", 512, 510, 1022),
    ],
)
def test_sensitive_assignment_starting_inside_retained_region_masks_even_when_closed_at_scan_boundary(
    tmp_path, field, retain_chars, marker_start, closing_quote_at
):
    marker = "password='"
    secret = "S" * (closing_quote_at - marker_start - len(marker))
    raw_value = "A" * marker_start + marker + secret + "'"
    assert raw_value.index("password") == marker_start
    assert raw_value.rindex("'") == closing_quote_at
    assert len(raw_value) == closing_quote_at + 1
    assert closing_quote_at < retain_chars * 2

    candidate = _require_candidate(tmp_path, **{field: raw_value})
    persisted = (
        candidate.run_record.objective
        if field == "goal"
        else candidate.run_record.metadata[field]
    )

    assert persisted == _REDACTED_SECRET_SENTINEL
    assert secret not in json.dumps(asdict(candidate.run_record))


@pytest.mark.parametrize("offset_delta", [-1, 0, 1])
@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("separator", [" = ", "\t:\u200b"])
@pytest.mark.parametrize("closed", [False, True])
def test_sensitive_assignment_detection_is_retained_cutoff_aware(
    tmp_path, offset_delta, quote, separator, closed
):
    retain_chars = 128
    marker_start = retain_chars + offset_delta
    secret = "BOUNDARY_SECRET_BYTES"
    marker_and_value = f"password{separator}{quote}{secret}"
    if closed:
        marker_and_value += quote
    raw_value = "A" * marker_start + marker_and_value

    candidate = _require_candidate(tmp_path, aggregate_delegation_id=raw_value)
    persisted = candidate.run_record.metadata["aggregate_delegation_id"]

    assert secret not in persisted
    if marker_start < retain_chars:
        assert persisted == _REDACTED_SECRET_SENTINEL
    else:
        assert persisted == "A" * retain_chars


@pytest.mark.parametrize(
    "value",
    [
        'She wrote "the properly closed benign value" in ordinary prose.',
        "The note says 'spaces, tabs\tand\ncontrols are ordinary prose.'",
    ],
)
def test_benign_non_sensitive_quoted_prose_remains_useful(tmp_path, value):
    candidate = _require_candidate(tmp_path, goal=value)

    assert candidate.run_record.objective != _REDACTED_SECRET_SENTINEL
    assert candidate.run_record.objective.startswith(
        " ".join(value.split()).split("'")[0]
    )


@pytest.mark.parametrize(
    "value",
    [
        ' password="properly closed benign value with spaces\tand\ncontrols"',
        " password='properly closed benign value with spaces\tand\ncontrols'",
    ],
)
def test_closed_sensitive_assignment_is_conservatively_masked(tmp_path, value):
    candidate = _require_candidate(tmp_path, goal=value)

    assert candidate.run_record.objective == _REDACTED_SECRET_SENTINEL


@pytest.mark.parametrize("size", [2_000_000, 20_000_000])
def test_bounded_probe_keeps_large_benign_boundary_useful(tmp_path, monkeypatch, size):
    import agent.durable_run_delegation_observer as observer_module

    observed_lengths: list[int] = []
    real_redactor = observer_module.redact_sensitive_text

    def recording_redactor(
        value: str,
        *,
        force: bool = False,
        redact_url_credentials: bool = False,
    ) -> str:
        assert force is True
        assert redact_url_credentials is True
        observed_lengths.append(len(value))
        return real_redactor(
            value,
            force=force,
            redact_url_credentials=redact_url_credentials,
        )

    monkeypatch.setattr(observer_module, "redact_sensitive_text", recording_redactor)
    candidate = _require_candidate(tmp_path, goal="useful boundary " + "A" * size)

    assert candidate.run_record.objective.startswith("useful boundary ")
    assert candidate.run_record.objective != _REDACTED_SECRET_SENTINEL
    assert max(observed_lengths) <= 1_024 + len(_REDACTION_COMPLETION_SUFFIX)


def test_every_canonical_persisted_object_is_below_two_kibibytes(tmp_path):
    huge = "secret=" + "q" * 30_000
    candidate = _require_candidate(
        tmp_path,
        goal=huge,
        subagent_id=huge,
        aggregate_delegation_id=huge,
        parent_subagent_id=huge,
        parent_session_id=huge,
        child_session_id=huge,
    )

    assert _canonical_size(asdict(candidate.run_record)) < _CANONICAL_OBJECT_MAX_BYTES
    assert _canonical_size(asdict(candidate.step_record)) < _CANONICAL_OBJECT_MAX_BYTES


def test_create_intent_uses_one_connection_and_persists_run_then_step(
    tmp_path, monkeypatch
):
    import agent.durable_run_delegation_observer as observer_module

    candidate = _require_candidate(tmp_path)
    real_ledger = DurableRunLedger
    opened: list[object] = []
    calls: list[tuple[str, str]] = []

    class InstrumentedLedger:
        def __init__(self, db_path, *, timeout):
            calls.append(("open", str(db_path)))
            assert timeout == _OBSERVER_SQLITE_LOCK_TIMEOUT_SECONDS
            self.inner = real_ledger(db_path, timeout=timeout)
            opened.append(self)

        def create_run(self, record):
            calls.append(("run", record.id))
            self.inner.create_run(record)

        def create_step(self, record):
            calls.append(("step", record.id))
            self.inner.create_step(record)

        def close(self):
            calls.append(("close", ""))
            self.inner.close()

    monkeypatch.setattr(observer_module, "DurableRunLedger", InstrumentedLedger)
    candidate.create_intent()

    assert len(opened) == 1
    assert [call[0] for call in calls] == ["open", "run", "step", "close"]
    with real_ledger(candidate.db_path) as ledger:
        snapshot = ledger.get_snapshot(candidate.run_id)
    assert snapshot is not None
    assert snapshot.run == candidate.run_record
    assert snapshot.run.state is RunState.CREATED
    assert snapshot.steps == (candidate.step_record,)
    assert snapshot.steps[0].state is StepState.PENDING


def test_step_failure_leaves_truthful_run_only_prefix_and_no_retry(
    tmp_path, monkeypatch
):
    import agent.durable_run_delegation_observer as observer_module

    candidate = _require_candidate(tmp_path)
    real_ledger = DurableRunLedger
    counts = {"open": 0, "run": 0, "step": 0, "close": 0}

    class StepFailingLedger:
        def __init__(self, db_path, *, timeout):
            counts["open"] += 1
            self.inner = real_ledger(db_path, timeout=timeout)

        def create_run(self, record):
            counts["run"] += 1
            self.inner.create_run(record)

        def create_step(self, record):
            counts["step"] += 1
            raise RuntimeError("secret output must not be logged")

        def close(self):
            counts["close"] += 1
            self.inner.close()

    monkeypatch.setattr(observer_module, "DurableRunLedger", StepFailingLedger)
    candidate.create_intent()
    candidate.create_intent()

    assert counts == {"open": 1, "run": 1, "step": 1, "close": 1}
    assert not candidate.active
    with real_ledger(candidate.db_path) as ledger:
        snapshot = ledger.get_snapshot(candidate.run_id)
    assert snapshot is not None
    assert snapshot.run.state is RunState.CREATED
    assert snapshot.steps == ()


def test_first_failure_disables_observer_and_performs_no_later_work(
    tmp_path, monkeypatch, caplog
):
    import agent.durable_run_delegation_observer as observer_module

    candidate = _require_candidate(tmp_path)
    calls = 0

    class OpenFailingLedger:
        def __init__(self, db_path, *, timeout):
            nonlocal calls
            calls += 1
            raise RuntimeError("goal=raw-secret-output")

    monkeypatch.setattr(observer_module, "DurableRunLedger", OpenFailingLedger)
    candidate.create_intent()
    candidate.create_intent()
    candidate.start_and_claim()
    candidate.record_dispatch()

    assert calls == 1
    assert not candidate.active
    assert "raw-secret-output" not in caplog.text
    assert not candidate.db_path.exists()


def test_profile_database_paths_are_isolated(tmp_path):
    first = _require_candidate(
        tmp_path, db_path=tmp_path / "profile-a" / "durable_runs.db"
    )
    second = _require_candidate(
        tmp_path, db_path=tmp_path / "profile-b" / "durable_runs.db"
    )

    first.create_intent()
    second.create_intent()

    with DurableRunLedger(first.db_path) as ledger_a:
        assert ledger_a.get_snapshot(first.run_id) is not None
        assert ledger_a.get_snapshot(second.run_id) is None
    with DurableRunLedger(second.db_path) as ledger_b:
        assert ledger_b.get_snapshot(second.run_id) is not None
        assert ledger_b.get_snapshot(first.run_id) is None
