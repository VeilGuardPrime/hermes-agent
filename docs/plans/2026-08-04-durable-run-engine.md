# Durable Run Engine Implementation Plan

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Add conservative, durable run tracking and resumable execution without changing behavior for users who do not enable an integration.

**Architecture:** Keep a profile-local SQLite ledger as the source of run history, with append-only events/evidence and transactional run/step projections. Integrate one execution boundary at a time, treating ambiguous external effects as `unknown` and requiring reconciliation before replay.

**Tech Stack:** Python 3.11, stdlib `sqlite3`, existing WAL/process/checkpoint/approval primitives, pytest.

---

## Preconditions and Scope

- RFC: `docs/design/durable-run-engine.md`.
- Stage 1 storage exists in `agent/durable_run_ledger.py` with tests in `tests/agent/test_durable_run_ledger.py`.
- Do not add a core model tool or mutate the system prompt/toolset.
- Do not wire all runtimes at once. Select one complete producer path after lifecycle reconnaissance.
- Every later stage begins with a failing deterministic test and ends with targeted plus affected-subsystem tests.

## Stage 1: Passive Storage Foundation (implemented)

### Task 1.1: Versioned schema and typed records

**Files:**
- `agent/durable_run_ledger.py`
- `tests/agent/test_durable_run_ledger.py`

**Checks:**
1. Fresh database migrates to schema v1 and enables foreign keys.
2. Reopen is idempotent; a newer schema is refused.
3. Run, step, event, and evidence records round-trip independently.
4. Cross-run/orphan references fail.
5. `interrupted` and `unknown` survive round-trip as distinct states.
6. Ordering and canonical JSON are deterministic.

**Verification:**
`uv run --extra dev pytest -q tests/agent/test_durable_run_ledger.py`

## Stage 2: Specify and Implement State Transitions

### Task 2.1: Write the transition matrix

**Files:**
- Modify: `docs/design/durable-run-engine.md`
- Create: `tests/agent/test_durable_run_transitions.py`

**Steps:**
1. Define allowed source/target states for runs, steps, events, and evidence.
2. Define terminal-state immutability and the exceptional evidence-based resolution of `unknown`.
3. Define a transaction result contract that reports applied/no-op/conflict without last-write-wins behavior.
4. Add parameterized failing tests for every allowed and forbidden edge.

### Task 2.2: Add atomic event-plus-projection writes

**Files:**
- Modify: `agent/durable_run_ledger.py`
- Test: `tests/agent/test_durable_run_transitions.py`

**Steps:**
1. Add compare-and-transition methods guarded by expected prior state.
2. Append the causative event and update run/step projection in one `BEGIN IMMEDIATE` transaction.
3. Require caller-supplied event ID/timestamp and optional owner generation.
4. Prove duplicate event IDs are idempotent only when stored content is identical; reject conflicts.
5. Prove rollback leaves neither event nor projection change after injected failure.

**Verification:**
`uv run --extra dev pytest -q tests/agent/test_durable_run_ledger.py tests/agent/test_durable_run_transitions.py`

## Stage 3: Ownership and Crash Reconciliation (implemented)

### Task 3.1: Persist execution ownership

**Files:**
- Modify: `agent/durable_run_ledger.py`
- Create: `tests/agent/test_durable_run_recovery.py`

**Steps:**
1. Add a migration for owner process ID, process start time, and generation token on in-flight steps.
2. Reuse repository process-liveness helpers; never use PID alone.
3. Test live owner, dead owner, PID reuse, missing start time, and concurrent claimant cases without sleeps.

### Task 3.2: Build a read-only recovery classifier

**Files:**
- Create: `agent/durable_run_recovery.py`
- Test: `tests/agent/test_durable_run_recovery.py`

**Steps:**
1. Return a proposed classification/action without mutating the ledger.
2. Inputs: last events, owner liveness, idempotency key/contract, process registry evidence, checkpoint reference, and verification evidence.
3. Classify dead local read-only work as `interrupted`.
4. Classify unresolved dispatched effects as `unknown`.
5. Never recommend replay for unknown non-idempotent effects.
6. Add a standalone SQLite harness that simulates an unclean stop and asserts exact surviving states.

**Implemented scope:** Schema v3 persists exact step ownership as process ID,
process start-time fingerprint, and caller-supplied generation. Guarded
claim/release APIs reject incomplete, concurrent, stale, and unprovable
already-unowned release identities. Every transition out of `running`,
including `interrupted` and `unknown`, atomically clears ownership. The
standalone classifier returns typed proposals only; unresolved dispatch always
requires reconciliation, and it does not open or mutate the ledger, replay
work, or integrate an executor.

**Verification:**
`scripts/run_tests.sh tests/agent/test_durable_run_ledger.py tests/agent/test_durable_run_transitions.py tests/agent/test_durable_run_recovery.py -q`

## Stage 4: Integrate One Bounded Producer

### Task 4.1: Select and document the first producer

**Files:**
- Modify: `docs/design/durable-run-engine.md`
- Create: `docs/plans/YYYY-MM-DD-durable-run-first-integration.md`

**Steps:**
1. Trace goal loop, batch runner, subagent, and Kanban worker lifecycles.
2. Choose the path with one owner and observable intent/dispatch/result boundaries.
3. Record exact call sites, feature gate, rollback, and tests.
4. Reject integration if it requires speculative hooks or partial lifecycle coverage.

### Task 4.2: Add opt-in observation only

**Files:**
- Exact producer and test paths from Task 4.1
- `agent/durable_run_ledger.py` only if a proven generic API gap exists

**Steps:**
1. Add configuration through existing `config.yaml` conventions, default off.
2. Persist run/step intent before dispatch. After return, persist each committed
   `effect.result` with an exact string `payload.dispatch_event_id` naming its
   `effect.dispatched` event, then persist verified evidence whose `event_id`
   names that exact result and whose run/step IDs match. Do not infer linkage
   from timestamps or step-level association.
3. Wrap passive observation failures so they do not alter executor behavior.
4. Test enabled, disabled, storage-failure, and restart-interruption paths using real temp storage.
5. Verify prompt bytes and model tool schema are unchanged.

## Stage 5: Approval-Gated Resume

### Task 5.1: Produce a resume plan, not execution

**Files:**
- Create: `agent/durable_run_resume.py`
- Create: `tests/agent/test_durable_run_resume.py`

**Steps:**
1. Convert recovery classification into ordered proposed actions.
2. Require current precondition validation for every step.
3. Mark unknown non-idempotent work as blocked with reconciliation detail.
4. Test that no method in this module dispatches tools or processes.

### Task 5.2: Execute approved safe actions

**Files:**
- Existing approval and selected producer integration paths
- Test paths selected during Task 4.1

**Steps:**
1. Route blocked/ambiguous actions through existing approval infrastructure.
2. Claim one step with compare-and-transition and generation token.
3. Revalidate ownership/preconditions immediately before dispatch.
4. Record dispatch and result atomically around the existing executor boundary.
5. Prove stale completions and duplicate resumes are no-ops.

## Stage 6: Read-only Product Surfaces and Operations

### Task 6.1: Add inspection/export

**Files:**
- Exact CLI module selected after command-layout reconnaissance
- Corresponding `tests/hermes_cli/` tests
- Website docs only after behavior ships

**Steps:**
1. Add read-only list/show/export commands without a model-visible tool.
2. Display unknown/interrupted states explicitly and include evidence provenance.
3. Add bounded pagination and redaction tests.

### Task 6.2: Retention and migration operations

**Files:**
- `agent/durable_run_ledger.py`
- `tests/agent/test_durable_run_retention.py`

**Steps:**
1. Measure realistic row/payload growth from the first producer.
2. Define retention that never deletes active/unknown runs or referenced evidence prematurely.
3. Add schema migration fixtures from every supported version.
4. Test interrupted migration rollback and reopen.

## Final Release Gates

- Targeted ledger, transition, recovery, producer, and approval tests pass.
- A deterministic crash harness proves no ambiguous effect is auto-replayed.
- Existing selected-producer subsystem tests pass with feature disabled and enabled.
- Prompt caching and model tool-schema checks remain unchanged.
- Storage failure leaves existing execution behavior unchanged while logging bounded diagnostics.
- Documentation states at-most-once/at-least-once limitations honestly; no exactly-once claim.
