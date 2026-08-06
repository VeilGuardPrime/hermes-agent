"""Contract tests for default-off delegate_task durable intent observation."""

from __future__ import annotations

import builtins
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import Mock

import pytest

from hermes_cli.config_defaults import DEFAULT_CONFIG
from tools import delegate_tool as delegate


class _Child(SimpleNamespace):
    def __init__(self, subagent_id: str):
        super().__init__(
            _subagent_id=subagent_id,
            _delegate_role="leaf",
            session_id=f"session-{subagent_id}",
            tool_progress_callback=None,
        )


def _parent():
    return SimpleNamespace(
        _delegate_depth=0,
        _active_children=[],
        _active_children_lock=None,
        _current_turn_id="turn",
        _memory_manager=None,
        _session_db=None,
        _fallback_chain=None,
        _credential_pool=None,
        session_id="parent",
        session_estimated_cost_usd=0.0,
        session_cost_source="none",
        session_cost_status="unknown",
        model="parent-model",
        provider="test",
        base_url="https://example.invalid",
        api_mode="chat_completions",
        api_key="test-key",
        enabled_toolsets=[],
        disabled_toolsets=[],
        reasoning_config=None,
        request_overrides={},
    )


def _credentials():
    return {
        "model": None,
        "provider": None,
        "base_url": None,
        "api_key": None,
        "api_mode": None,
        "request_overrides": {},
        "max_output_tokens": None,
        "command": None,
        "args": [],
    }


def _install_real_builder_harness(monkeypatch, events):
    import run_agent

    children = []

    class FakeAIAgent:
        def __init__(self, **kwargs):
            index = len(children)
            events.append(f"built:{index}")
            self.session_id = f"child-session-{index}"
            self.tool_progress_callback = kwargs.get("tool_progress_callback")
            self._session_init_model_config = {}
            children.append(self)

        def get_activity_summary(self):
            return {}

    monkeypatch.setattr(run_agent, "AIAgent", FakeAIAgent)
    monkeypatch.setattr(delegate, "_resolve_child_credential_pool", lambda *_: None)
    monkeypatch.setattr(
        delegate, "_build_child_progress_callback", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        delegate, "_capture_gateway_steer_authority", lambda *_: (None, None)
    )
    monkeypatch.setattr(
        delegate, "_resolve_delegation_credentials", lambda *_: _credentials()
    )
    return children


def _install_config(monkeypatch, enabled):
    monkeypatch.setattr(
        delegate,
        "_load_config",
        lambda: {
            "durable_run_observation": enabled,
            "max_concurrent_children": 3,
            "max_async_children": 3,
            "max_spawn_depth": 2,
            "max_iterations": 50,
            "orchestrator_enabled": False,
        },
    )


def test_durable_observation_defaults_exactly_false():
    delegation = cast(dict[str, Any], DEFAULT_CONFIG["delegation"])
    assert delegation["durable_run_observation"] is False


def test_gate_does_not_change_schema_or_child_prompt(monkeypatch):
    base = {
        "max_concurrent_children": 3,
        "max_spawn_depth": 1,
        "inherit_mcp_toolsets": True,
    }
    monkeypatch.setattr(
        delegate,
        "_load_config",
        lambda: {
            **base,
            "durable_run_observation": False,
        },
    )
    schema_disabled = json.dumps(
        delegate._build_dynamic_schema_overrides(), sort_keys=True
    )
    prompt_disabled = delegate._build_child_system_prompt(
        "goal", "context", workspace_path="/tmp"
    )

    monkeypatch.setattr(
        delegate,
        "_load_config",
        lambda: {
            **base,
            "durable_run_observation": True,
        },
    )
    schema_enabled = json.dumps(
        delegate._build_dynamic_schema_overrides(), sort_keys=True
    )
    prompt_enabled = delegate._build_child_system_prompt(
        "goal", "context", workspace_path="/tmp"
    )

    assert schema_enabled == schema_disabled
    assert prompt_enabled == prompt_disabled


def test_canonical_mapping_byte_boundaries_and_count_boundaries():
    assert delegate._observer_batch_is_admissible(63, b"x" * 8191)
    assert delegate._observer_batch_is_admissible(64, b"x" * 8192)
    assert not delegate._observer_batch_is_admissible(65, b"x" * 8192)
    assert not delegate._observer_batch_is_admissible(64, b"x" * 8193)


def test_canonical_mapping_contains_only_ordered_index_and_short_id():
    encoded = delegate._encode_observer_child_mapping([
        (1, {}, _Child("sa-b")),
        (0, {}, _Child("sa-a")),
    ])
    assert encoded == (
        b'[{"subagent_id":"sa-a","task_index":0},{"subagent_id":"sa-b","task_index":1}]'
    )


@pytest.mark.parametrize("candidate_failure", [False, True])
def test_whole_batch_intents_follow_admission_and_candidate_success(candidate_failure):
    events: list[str] = []

    def candidate(name: str):
        observer = Mock()
        observer.create_intent.side_effect = lambda: events.append(f"intent:{name}")
        observer.active = True
        return observer

    children = []
    for index in range(3):
        child = _Child(f"sa-{index}")
        child._durable_delegation_observer_candidate = (
            None if candidate_failure and index == 1 else candidate(str(index))
        )
        children.append((index, {}, child))
        events.append(f"built:{index}")

    mapping = delegate._admit_durable_observer_batch(children)

    if candidate_failure:
        assert mapping is None
        assert events == ["built:0", "built:1", "built:2"]
        assert all(
            getattr(child, "_durable_delegation_observer", None) is None
            for _, _, child in children
        )
    else:
        assert mapping is not None
        assert events == [
            "built:0",
            "built:1",
            "built:2",
            "intent:0",
            "intent:1",
            "intent:2",
        ]
        observers = [child._durable_delegation_observer for _, _, child in children]
        assert len({observer.run_id for observer in observers}) == 3


@pytest.mark.parametrize(
    ("child_count", "admitted"), [(63, True), (64, True), (65, False)]
)
def test_whole_batch_child_count_boundaries(child_count, admitted):
    intents = []
    children = []
    for index in range(child_count):
        child = _Child(f"sa-count-{index}")
        observer = Mock(active=True)
        observer.create_intent.side_effect = lambda index=index: intents.append(index)
        child._durable_delegation_observer_candidate = observer
        children.append((index, {}, child))

    mapping = delegate._admit_durable_observer_batch(children)

    assert (mapping is not None) is admitted
    assert intents == (list(range(child_count)) if admitted else [])


def test_over_bound_or_encoding_failure_creates_zero_intents(monkeypatch):
    children = []
    intents = []
    for index in range(65):
        child = _Child(f"sa-{index}")
        observer = Mock(active=True)
        observer.create_intent.side_effect = lambda index=index: intents.append(index)
        child._durable_delegation_observer_candidate = observer
        children.append((index, {}, child))

    assert delegate._admit_durable_observer_batch(children) is None
    assert intents == []

    monkeypatch.setattr(
        delegate,
        "_encode_observer_child_mapping",
        Mock(side_effect=UnicodeError("encode failed")),
    )
    assert delegate._admit_durable_observer_batch(children[:2]) is None
    assert intents == []


@pytest.mark.parametrize(
    ("encoded_size", "expected_intents"), [(8191, 3), (8192, 3), (8193, 0)]
)
def test_admission_exact_mapping_byte_boundaries(
    monkeypatch, encoded_size, expected_intents
):
    intents = []
    children = []
    for index in range(3):
        child = _Child(f"sa-byte-{index}")
        observer = Mock(active=True)
        observer.create_intent.side_effect = lambda index=index: intents.append(index)
        child._durable_delegation_observer_candidate = observer
        children.append((index, {}, child))
    monkeypatch.setattr(
        delegate, "_encode_observer_child_mapping", lambda _: b"x" * encoded_size
    )

    mapping = delegate._admit_durable_observer_batch(children)

    assert (mapping is not None) is (encoded_size <= 8192)
    assert intents == list(range(expected_intents))
    if encoded_size == 8193:
        assert all(
            child._durable_delegation_observer_candidate is None
            and child._durable_delegation_observer is None
            for _, _, child in children
        )


def test_admitted_real_siblings_have_unique_ids_and_common_aggregate(tmp_path):
    from agent.durable_run_delegation_observer import DelegationDurableObserver
    from agent.durable_run_ledger import DurableRunLedger

    db_path = tmp_path / "profile" / "durable_runs.db"
    children = []
    for index in range(3):
        child = _Child(f"sa-real-{index}")
        child._durable_delegation_observer_candidate = (
            DelegationDurableObserver.prepare_candidate(
                db_path=db_path,
                subagent_id=child._subagent_id,
                aggregate_delegation_id="deleg_common",
                task_index=index,
                goal=f"goal {index}",
                background_requested=False,
                process_pid=123,
                process_start_time=456,
                parent_session_id="parent",
                child_session_id=child.session_id,
            )
        )
        children.append((index, {}, child))

    assert delegate._admit_durable_observer_batch(children) is not None
    observers = [child._durable_delegation_observer for _, _, child in children]
    assert len({observer.run_id for observer in observers}) == 3
    assert len({observer.step_id for observer in observers}) == 3

    with DurableRunLedger(db_path) as ledger:
        snapshots = [ledger.get_snapshot(observer.run_id) for observer in observers]
    assert all(snapshot is not None for snapshot in snapshots)
    assert {
        snapshot.run.metadata["aggregate_delegation_id"]
        for snapshot in snapshots
        if snapshot is not None
    } == {"deleg_common"}


@pytest.mark.parametrize("live_creation_succeeds", [True, False])
def test_enabled_delegate_task_real_builder_persists_all_intents_before_execution(
    monkeypatch, tmp_path, live_creation_succeeds
):
    from concurrent.futures import Future

    from agent import durable_run_delegation_observer as observer_module
    from agent import durable_run_recovery
    from agent.durable_run_ledger import DurableRunLedger
    from hermes_cli import lifecycle, plugins
    from tools import daemon_pool, delegation_live_log

    profile = tmp_path / "profile"
    monkeypatch.setenv("HERMES_HOME", str(profile))
    _install_config(monkeypatch, True)
    events = []
    children = _install_real_builder_harness(monkeypatch, events)
    aggregate_id = "deleg_exact_aggregate"
    transcript_calls = []
    wrap_calls = []
    finalize_calls = []
    live_paths = [f"/tmp/live/task-{index}.log" for index in range(3)]

    class Writer:
        def __init__(self, index):
            self.index = index
            self.path = Path(live_paths[index])

        def finalize(self, result):
            finalize_calls.append((self.index, result["status"]))

    monkeypatch.setattr(
        delegation_live_log,
        "new_live_delegation_id",
        lambda: events.append("aggregate") or aggregate_id,
    )

    def create_transcripts(tasks, context, **kwargs):
        transcript_calls.append((tasks, context, kwargs))
        events.append("live")
        return (
            (aggregate_id, [Writer(index) for index in range(len(tasks))], live_paths)
            if live_creation_succeeds
            else (None, [], [])
        )

    monkeypatch.setattr(
        delegation_live_log, "create_live_transcripts", create_transcripts
    )
    monkeypatch.setattr(
        delegation_live_log,
        "wrap_progress_callback",
        lambda callback, writer: (
            wrap_calls.append((callback, writer.index)) or callback
        ),
    )
    monkeypatch.setattr(
        delegation_live_log,
        "update_manifest_statuses",
        lambda delegation_id, results: events.append(f"manifest:{delegation_id}"),
    )
    monkeypatch.setattr(durable_run_recovery, "_process_start_time", lambda pid: 424242)

    real_create_intent = observer_module.DelegationDurableObserver.create_intent

    def create_intent(observer):
        assert events[:5] == ["aggregate", "live", "built:0", "built:1", "built:2"]
        events.append(f"intent:{observer.run_record.metadata['task_index']}")
        real_create_intent(observer)

    monkeypatch.setattr(
        observer_module.DelegationDurableObserver, "create_intent", create_intent
    )
    for method_name in (
        "start_and_claim",
        "record_dispatch",
        "finalize",
        "record_wait_timeout",
    ):
        monkeypatch.setattr(
            observer_module.DelegationDurableObserver,
            method_name,
            Mock(side_effect=AssertionError(f"deferred lifecycle call: {method_name}")),
        )

    class InlineExecutor:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def submit(self, function, *args, **kwargs):
            future = Future()
            try:
                future.set_result(function(*args, **kwargs))
            except BaseException as error:
                future.set_exception(error)
            return future

    monkeypatch.setattr(daemon_pool, "DaemonThreadPoolExecutor", InlineExecutor)
    monkeypatch.setattr(
        delegate,
        "_run_single_child",
        lambda task_index, *_args, **_kwargs: (
            events.append(f"execute:{task_index}")
            or {
                "task_index": task_index,
                "status": "completed",
                "summary": f"result-{task_index}",
                "api_calls": 1,
                "duration_seconds": 0.25,
                "_child_role": "leaf",
            }
        ),
    )
    hook_events = []
    monkeypatch.setattr(
        lifecycle,
        "invoke_hook",
        lambda hook, **kwargs: hook_events.append((hook, kwargs["child_session_id"])),
    )
    monkeypatch.setattr(
        plugins,
        "invoke_hook",
        lambda hook, **kwargs: hook_events.append((hook, kwargs["child_session_id"])),
    )
    monkeypatch.setattr(delegate.time, "monotonic", lambda: 10.0)

    result = delegate.delegate_task(
        tasks=[{"goal": "one"}, {"goal": "two"}, {"goal": "three"}],
        parent_agent=_parent(),
    )

    expected_results = [
        {
            "task_index": index,
            "status": "completed",
            "summary": f"result-{index}",
            "api_calls": 1,
            "duration_seconds": 0.25,
        }
        for index in range(3)
    ]
    expected: dict[str, Any] = {
        "results": expected_results,
        "total_duration_seconds": 0.0,
    }
    if live_creation_succeeds:
        for index, entry in enumerate(expected_results):
            entry["live_transcript"] = live_paths[index]
        expected["live_transcripts"] = live_paths
    assert result == json.dumps(expected, ensure_ascii=False)
    assert transcript_calls[0][2] == {"delegation_id": aggregate_id}
    assert events[:8] == [
        "aggregate",
        "live",
        "built:0",
        "built:1",
        "built:2",
        "intent:0",
        "intent:1",
        "intent:2",
    ]
    assert events[8:11] == ["execute:0", "execute:1", "execute:2"]
    expected_live_id = aggregate_id if live_creation_succeeds else None
    assert events[-1] == f"manifest:{expected_live_id}"
    assert wrap_calls == (
        [(None, 0), (None, 1), (None, 2)] if live_creation_succeeds else []
    )
    assert finalize_calls == (
        [(0, "completed"), (1, "completed"), (2, "completed")]
        if live_creation_succeeds
        else []
    )
    assert hook_events == [
        ("subagent_start", "child-session-0"),
        ("subagent_start", "child-session-1"),
        ("subagent_start", "child-session-2"),
        ("subagent_stop", "child-session-0"),
        ("subagent_stop", "child-session-1"),
        ("subagent_stop", "child-session-2"),
    ]

    observers = [child._durable_delegation_observer for child in children]
    assert len({observer.run_id for observer in observers}) == 3
    assert len({observer.step_id for observer in observers}) == 3
    assert all(
        observer.db_path == profile / "durable_runs.db" for observer in observers
    )
    assert all(observer.owner.pid == os.getpid() for observer in observers)
    assert all(observer.owner.process_start_time == 424242 for observer in observers)
    with DurableRunLedger(profile / "durable_runs.db") as ledger:
        snapshots = [
            snapshot
            for observer in observers
            if (snapshot := ledger.get_snapshot(observer.run_id)) is not None
        ]
    assert len(snapshots) == 3
    assert [snapshot.run.metadata["task_index"] for snapshot in snapshots] == [0, 1, 2]
    assert {
        snapshot.run.metadata["aggregate_delegation_id"] for snapshot in snapshots
    } == {aggregate_id}


def test_enabled_background_uses_observer_aggregate_as_public_delegation_id(
    monkeypatch, tmp_path
):
    from agent import durable_run_recovery
    from tools import async_delegation, delegation_live_log
    import gateway.session_context as session_context

    profile = tmp_path / "profile"
    monkeypatch.setenv("HERMES_HOME", str(profile))
    _install_config(monkeypatch, True)
    events = []
    children = _install_real_builder_harness(monkeypatch, events)
    aggregate_id = "deleg_background_exact"
    monkeypatch.setattr(
        delegation_live_log, "new_live_delegation_id", lambda: aggregate_id
    )
    monkeypatch.setattr(
        delegation_live_log,
        "create_live_transcripts",
        lambda *_args, **kwargs: (None, [], []),
    )
    monkeypatch.setattr(
        durable_run_recovery, "_process_start_time", lambda _pid: 515151
    )
    monkeypatch.setattr(session_context, "async_delivery_supported", lambda: True)
    dispatch_calls = []

    def dispatch(**kwargs):
        dispatch_calls.append(kwargs)
        return {"status": "dispatched", "delegation_id": kwargs["delegation_id"]}

    monkeypatch.setattr(async_delegation, "dispatch_async_delegation_batch", dispatch)
    monkeypatch.setattr(
        delegate,
        "_run_single_child",
        Mock(side_effect=AssertionError("background child executed")),
    )

    result = json.loads(
        delegate.delegate_task(
            goal="background goal", background=True, parent_agent=_parent()
        )
    )

    assert dispatch_calls[0]["delegation_id"] == aggregate_id
    assert result == {
        "status": "dispatched",
        "mode": "background",
        "count": 1,
        "delegation_id": aggregate_id,
        "goals": ["background goal"],
        "note": (
            "Subagent is running in the background. You and the user can keep "
            "working; its full result re-enters the conversation as a new message "
            "when it finishes. Do not wait or poll — just continue."
        ),
    }
    assert set(result) == {"status", "mode", "count", "delegation_id", "goals", "note"}
    assert len(children) == 1
    observer = children[0]._durable_delegation_observer
    assert observer.run_record.metadata["aggregate_delegation_id"] == aggregate_id
    assert observer.run_record.metadata["background_requested"] is True
    assert (profile / "durable_runs.db").exists()


@pytest.mark.parametrize("config_value", [None, False], ids=["absent", "false"])
def test_disabled_delegate_task_has_zero_observer_footprint_and_exact_result(
    monkeypatch, tmp_path, config_value
):
    from agent import durable_run_delegation_observer as observer_module
    from agent import durable_run_ledger, durable_run_recovery
    import hermes_constants
    from tools import delegation_live_log

    profile = tmp_path / "profile"
    monkeypatch.setenv("HERMES_HOME", str(profile))
    events = []
    children = _install_real_builder_harness(monkeypatch, events)
    config = {
        "max_concurrent_children": 3,
        "max_async_children": 3,
        "max_spawn_depth": 2,
        "max_iterations": 50,
        "orchestrator_enabled": False,
    }
    if config_value is not None:
        config["durable_run_observation"] = config_value
    monkeypatch.setattr(delegate, "_load_config", lambda: config)

    observer_imports = []
    real_import = builtins.__import__

    def guarded_import(name, *args, **kwargs):
        if name == "agent.durable_run_delegation_observer":
            observer_imports.append(name)
            raise AssertionError("disabled path imported observer")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", guarded_import)
    # create_live_transcripts normally allocates its own live id. Replacing it
    # isolates this fail spy to delegate_task's observer-only preallocation.
    monkeypatch.setattr(
        delegation_live_log,
        "new_live_delegation_id",
        Mock(side_effect=AssertionError("observer aggregate allocation")),
    )
    monkeypatch.setattr(
        delegation_live_log,
        "create_live_transcripts",
        lambda *_args, **_kwargs: events.append("live") or (None, [None], []),
    )
    monkeypatch.setattr(
        delegation_live_log, "update_manifest_statuses", lambda *_: None
    )
    monkeypatch.setattr(
        hermes_constants,
        "get_hermes_home",
        Mock(side_effect=AssertionError("profile path resolution")),
    )
    monkeypatch.setattr(
        durable_run_recovery,
        "_process_start_time",
        Mock(side_effect=AssertionError("process fingerprint")),
    )
    monkeypatch.setattr(
        observer_module,
        "_new_id",
        Mock(side_effect=AssertionError("observer UUID allocation")),
    )
    monkeypatch.setattr(
        durable_run_ledger,
        "DurableRunLedger",
        Mock(side_effect=AssertionError("observer ledger construction")),
    )
    monkeypatch.setattr(
        delegate,
        "_run_single_child",
        lambda *_args, **_kwargs: (
            events.append("execute")
            or {
                "task_index": 0,
                "status": "completed",
                "summary": "byte-stable",
                "api_calls": 1,
                "duration_seconds": 0.25,
            }
        ),
    )
    monkeypatch.setattr(delegate, "_finalize_child_results", lambda *_args: None)
    monkeypatch.setattr(delegate.time, "monotonic", lambda: 10.0)

    result = delegate.delegate_task(goal="unchanged", parent_agent=_parent())

    assert result == (
        '{"results": [{"task_index": 0, "status": "completed", '
        '"summary": "byte-stable", "api_calls": 1, '
        '"duration_seconds": 0.25}], "total_duration_seconds": 0.0}'
    )
    assert observer_imports == []
    assert events == ["live", "built:0", "execute"]
    assert not hasattr(children[0], "_durable_delegation_observer_candidate")
    for suffix in ("", "-wal", "-shm"):
        assert not Path(f"{profile / 'durable_runs.db'}{suffix}").exists()
