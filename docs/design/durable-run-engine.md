# Durable Run Engine RFC

**Status:** Draft; Stage 3 ownership and read-only recovery implemented but not integrated

**Date:** 2026-08-04

**Audience:** Hermes agent, gateway, CLI/TUI, plugin, and persistence maintainers

## Summary

Hermes should gain a durable execution ledger that records what a long-running agent run intended, attempted, observed, and proved. The ledger is an evidence source, not an executor: it must never infer that an ambiguous side effect did or did not happen. Recovery policy and execution integration are separate stages.

Stages 1 through 3 add an isolated, profile-local SQLite store at
`<HERMES_HOME>/durable_runs.db` with versioned migrations, typed records,
guarded event-plus-projection transactions, exact in-flight ownership, and a
read-only crash classifier. Nothing imports or instantiates these modules on an
existing execution path, so current agent behavior is unchanged.

## Problem

Existing primitives cover adjacent concerns but not one coherent resumable execution history:

- `SessionDB` persists conversations and uses SQLite/WAL.
- `GoalManager` persists objectives and completion contracts.
- `CheckpointManager` snapshots filesystem state.
- `tool_executor.py` and `model_tools.py` observe tool-call lifecycle.
- plugin hooks, approvals, and the process registry expose execution boundaries.
- cron and gateway ledgers already model ambiguous restart outcomes conservatively.

After an unclean stop, these sources cannot answer as one durable record: which run was active, which step was in flight, whether an effect committed, what evidence supports completion, and where safe resumption may begin.

## Goals

1. Persist a profile-local run graph independently of conversation transcript lifetime.
2. Distinguish run, step, event, and evidence records rather than collapsing all state into logs.
3. Represent `interrupted` separately from `unknown`; interruption is observed control-flow loss, while unknown means the effect outcome cannot be established.
4. Make writes deterministic and auditable with caller-supplied IDs and timestamps.
5. Support conservative restart reconciliation and later resume orchestration.
6. Preserve prompt caching and add no model tool schema.

## Non-goals

- Automatic resume, retry, replay, or compensation in Stage 1.
- Hook integration, enforcement, approvals changes, or UI in Stage 1.
- Replacing sessions, goals, filesystem checkpoints, process registry, or verification evidence.
- Exactly-once execution. External effects generally cannot provide it.
- Treating a transcript, model claim, or successful API dispatch as completion evidence.

## Core Model

### Run

A durable objective instance, optionally linked to a session and parent run. Current states are `created`, `running`, `paused`, `completed`, `failed`, `cancelled`, `interrupted`, and `unknown`.

### Step

An ordered execution unit within one run. It carries a stable ID, ordinal, optional idempotency key, and state: `pending`, `running`, `succeeded`, `failed`, `skipped`, `cancelled`, `interrupted`, or `unknown`.

### Event

An append-only observation attached to a run and optionally a step. Event state is intentionally separate from step state: `observed`, `committed`, `rejected`, `interrupted`, or `unknown`. `kind` and canonical JSON payload carry domain-specific detail without widening the base schema for each tool.

### Evidence

A durable claim-supporting artifact attached to a run and optionally a step/event. Evidence state is `captured`, `verified`, `rejected`, or `unknown`. URI and digest identify external artifacts; summary and canonical metadata provide a bounded projection. Evidence never promotes a run to complete by itself in Stage 1.

## Invariants

1. IDs are stable and supplied by the caller; storage does not hide nondeterminism behind UUID or wall-clock generation.
2. A step, event, or evidence row cannot reference another run's child record. Composite foreign keys enforce run ownership.
3. Step ordinals are unique within a run and define deterministic plan order.
4. Events and evidence are insert-only. The Stage 1 append APIs reject duplicate IDs. A Stage 2 transition retry returns `NO_OP` only under the exact-match rules below; history is never overwritten.
5. Reads order steps by `(ordinal, id)` and append-only records by `(timestamp, id)`.
6. JSON fields are objects serialized canonically with sorted keys.
7. Unknown is sticky for recovery decisions until new authoritative evidence resolves it; recovery must not silently reinterpret it as failed or safe-to-retry.
8. A terminal response, transcript entry, or process exit is not proof that an external side effect did not occur.

## Stage 2 Transition Contract

Run and step state are current projections. Their causative events are
historical truth, so a projection transition and event append must commit in
the same transaction. There is no last-write-wins update API.

### Run transitions

| Source | Allowed targets |
|---|---|
| `created` | `running`, `cancelled` |
| `running` | `paused`, `completed`, `failed`, `cancelled`, `interrupted`, `unknown` |
| `paused` | `running`, `cancelled`, `interrupted` |
| `interrupted` | `running`, `cancelled`, `unknown` |
| `unknown` | None normally; authoritative resolution may select `completed`, `failed`, `cancelled`, or `interrupted` |
| `completed`, `failed`, `cancelled` | None |

### Step transitions

| Source | Allowed targets |
|---|---|
| `pending` | `running`, `skipped`, `cancelled` |
| `running` | `succeeded`, `failed`, `cancelled`, `interrupted`, `unknown` |
| `interrupted` | `running`, `cancelled`, `unknown` |
| `unknown` | None normally; authoritative resolution may select `succeeded`, `failed`, `cancelled`, or `interrupted` |
| `succeeded`, `failed`, `skipped`, `cancelled` | None |

Self-transitions are forbidden. `completed`, `failed`, and `cancelled` runs,
and `succeeded`, `failed`, `skipped`, and `cancelled` steps, are terminal and
immutable. `interrupted` is deliberately non-terminal because proved-stopped
work may later be resumed. `unknown` is sticky: it can be resolved only when
the caller opts into the exceptional `authoritative_evidence=True` path and
selects one of the listed resolution states. That flag records an assertion
that the caller reconciled authoritative external evidence; the ledger does
not infer authority from a transcript, event kind, process exit, or payload.

### Append-only event and evidence semantics

Event and evidence rows have no source/target transition matrix: their state
is fixed when inserted and rows are never updated by the ledger API. Event
states mean: `observed` records an observation without claiming commit,
`committed` records an accepted durable outcome, `rejected` records a rejected
attempt or claim, `interrupted` records proved control-flow loss, and `unknown`
records an unresolved effect outcome. Evidence states mean: `captured` is not
yet validated, `verified` passed its authority-specific verification,
`rejected` failed or became stale, and `unknown` cannot currently be assessed.
Later facts append new rows rather than rewriting old ones.

### Atomic API and result contract

`transition_run(expected_state, target_state, event, *,
authoritative_evidence=False)` and `transition_step(step_id, expected_state,
target_state, event, *, authoritative_evidence=False)` execute under `BEGIN
IMMEDIATE`. Each requires a caller-supplied `EventRecord.id` and
`EventRecord.occurred_at`; the event insertion and projection state plus
`updated_at` update either both commit or both roll back.

The typed `TransitionResult` has three outcomes:

- `APPLIED`: the expected projection state matched, the edge was allowed, and
  both the causative event and target projection committed.
- `NO_OP`: the event ID already exists, every stored event field is identical,
  the requested projection identity and expected/target edge are identical,
  the authoritative-evidence assertion is identical, and the projection is
  still at that target state.
- `CONFLICT`: any state guard, edge, projection identity, duplicate event
  field, transition semantics, or current-target check differs. A conflict
  leaves no writes behind.

Transition events reserve the canonical JSON payload key
`_durable_transition` for the projection identity, expected/target states,
and authoritative-evidence flag. Callers may not supply that key. Schema v2
also records `transition_generated=1` outside the user-controlled payload,
and `NO_OP` requires that durable provenance marker as well as an exact
payload and projection match. Ordinary events, including every row migrated
from schema v1, have `transition_generated=0` and cannot qualify as guarded
transition retries. Schema v3 ownership generation is stored separately from
this transition envelope and is guarded by the ownership APIs below.

## Storage Architecture

`agent/durable_run_ledger.py` owns `<HERMES_HOME>/durable_runs.db`, following existing passive-ledger conventions:

- stdlib SQLite only;
- WAL through `apply_wal_with_fallback`;
- foreign keys enabled on every connection;
- bounded busy timeout;
- `PRAGMA user_version` migration chain;
- explicit close/context-manager ownership;
- no connection or schema creation until a caller instantiates the ledger.

A separate database is preferred for Stage 1 over adding tables to `state.db`: it avoids increasing `SessionDB` open/migration risk, keeps the feature inert before integration, and gives future retention/export policy an independent boundary. A future RFC may consolidate stores only with measured benefit and a migration plan.

### Schema v1

- `durable_runs`
- `durable_run_steps`
- `durable_run_events`
- `durable_run_evidence`

Foreign keys cascade run deletion but do not define retention policy. Indexed access covers session-to-run lookup and deterministic per-run snapshots.

### Schema v2

Schema v2 adds the non-null boolean-like `transition_generated` column to
`durable_run_events`. Its default is `0`, so migration conservatively marks
all schema-v1 history as ordinary regardless of payload contents. Only the
guarded run/step transition APIs write `1`; public `append_event()` writes
`0` and continues to reject the reserved `_durable_transition` payload key.

### Schema v3 and execution ownership

Schema v3 adds nullable `owner_pid`, `owner_process_start_time`, and
`owner_generation` columns to steps. Migrated rows remain unowned. A complete
owner is the tuple `(pid, process_start_time, generation)`; a PID alone is
never accepted as identity. New claims require a positive PID, an available
process start-time fingerprint, a non-empty caller-supplied generation, and a
currently `running`, unowned step.

`claim_step_ownership(run_id, step_id, owner)` and
`release_step_ownership(run_id, step_id, owner)` execute under `BEGIN
IMMEDIATE` and return typed `APPLIED`, `NO_OP`, or `CONFLICT` outcomes. An
exact duplicate claim is a no-op. A release applies only while the exact owner
tuple is still stored. Once a step is unowned, every release conflicts: schema
v3 retains no release provenance with which to distinguish a retry from an
unrelated owner. A different process identity or generation also conflicts, so
concurrent claimants have one winner and a stale claimant cannot release a
newer claim. Ownership is not a lease and dead-owner takeover is deliberately
not automatic in Stage 3.

Every applied step transition out of `running` clears all three owner columns
in the same guarded `BEGIN IMMEDIATE` event-plus-projection transaction. This
rule covers every allowed exit, including `interrupted` and `unknown`, because
ownership describes an active execution rather than certainty about its
outcome. A duplicate transition remains `NO_OP` only when its transition event,
target projection, and cleared ownership projection all match exactly.

Owner liveness reuses the repository's cross-platform PID and process
start-time helpers. A missing start-time fingerprint or failed probe is
`unknown`, not live-by-PID. A nonexistent PID or mismatched start-time
fingerprint proves that the recorded owner identity is dead, including PID
reuse.

### Stage 3 read-only recovery classifier

`agent/durable_run_recovery.py` accepts the in-flight step, its durable events,
owner-liveness result, effect contract and idempotency key, process-registry
evidence, optional checkpoint reference, and verification evidence. It returns
a typed classification/action proposal without opening or mutating the ledger.
The classifier's generic boundary observations are `effect.dispatched` and
`effect.result`, joined through existing event payload and evidence foreign-key
fields. A result resolves one dispatch only when the result is `committed` and
its payload contains an exact string `dispatch_event_id` equal to that dispatch
event's ID. That result is validated only by `verified` evidence whose
`event_id` equals the exact result ID and whose `run_id` and `step_id` equal the
recovery step. Missing, malformed, non-string, or merely step-level links do not
count. Correlation is by durable IDs, never timestamp ordering.

- If any dispatched effect lacks a complete dispatch → committed result →
  verified evidence chain, the step is always `unknown` and must be reconciled,
  regardless of other older results/evidence, owner liveness, or read-only,
  idempotent, or non-idempotent effect contract. When dispatches exist, only a
  complete chain for every dispatch permits a `succeeded` / `continue`
  proposal.
- With no dispatch, live ownership or live process-registry evidence remains
  `running` with a `wait` proposal.
- With no dispatch, a proved-dead local read-only owner is `interrupted` and
  may be proposed for validation before rerun.
- No-dispatch dead-owner work under any other effect contract remains
  `unknown`; the classifier does not infer replay safety from owner death.
- No unknown effect is proposed for replay; in particular, unknown
  non-idempotent effects are blocked on reconciliation.
- With no dispatch events, a committed result may produce a `succeeded` /
  `continue` proposal only when verified evidence links by `event_id` to that
  exact result. Unrelated step-level evidence is insufficient; completion
  policy remains outside the classifier.

Stage 4 producers must persist the dispatch event ID into each corresponding
committed result's `payload.dispatch_event_id`, then attach verification
evidence to that exact result via `EvidenceRecord.event_id` while preserving the
same run and step IDs. Producing only step-level evidence, relying on insertion
or timestamp order, or omitting any link deliberately leaves recovery
unresolved.

The deterministic crash harness closes and reopens SQLite without releasing
owners or transitioning projections, then proves the exact running states,
owner tuples, and dispatch observations survive. Classification leaves that
snapshot byte-for-byte equivalent at the record level.

## Future Execution Contract

The engine should eventually use a single-writer coordinator per active run:

1. Persist run/step intent before dispatch.
2. Append a `started` observation before crossing an effect boundary.
3. Record provider/tool acknowledgement and durable evidence after return.
4. Transition current run/step projections in the same transaction as their causative event.
5. On startup, reconcile in-flight ownership against process identity, process start time, tool-specific idempotency support, checkpoints, and evidence.
6. Mark provably stopped local work `interrupted`; mark side-effect outcome `unknown` whenever commit cannot be disproved.
7. Resume only pending/idempotent work automatically. Unknown non-idempotent work requires explicit reconciliation or approval.

The event log is historical truth; run and step states are query-efficient
projections. Stage 3 exposes guarded ownership and read-only recovery APIs;
runtime execution integration, automatic state mutation, and resume remain
deferred.

## Integration Boundaries

- **Goals/contracts:** link objective and contract metadata; do not duplicate judge behavior.
- **Tool lifecycle:** record intent/dispatch/result around the existing executor; do not add a model-visible tool.
- **Processes:** preserve process registry IDs plus PID/start-time owner evidence.
- **Filesystem checkpoints:** reference checkpoint IDs as evidence; do not copy checkpoint data.
- **Approvals:** persist approval request/decision events without bypassing existing policy.
- **Plugins:** consume generic lifecycle events only after a real core consumer exists; no speculative hook in Stage 1.
- **Sessions:** retain optional session linkage, but a run may outlive or span a session reset.

## Failure and Recovery Semantics

| Last durable observation | Conservative classification | Automatic action |
|---|---|---|
| Read-only step intent only; owner proved dead; dispatch never recorded | `interrupted` | May resume after input validation |
| Non-read-only step intent only; owner proved dead; dispatch never recorded | `unknown` | Reconcile before replay |
| Dispatch started; no result; operation idempotent with stable key | `unknown` until provider reconciliation | Query provider, then resume only if safe |
| Dispatch started; no result; non-idempotent side effect | `unknown` | Stop for reconciliation/approval |
| Local read-only process owner proved dead | `interrupted` | Safe to rerun after input validation |
| Result and verification evidence committed | `succeeded` candidate | Continue plan; completion policy still decides run |
| Evidence rejected or stale after workspace mutation | Preserve event; evidence `rejected` | Re-verify, never erase history |

## Security and Privacy

Payloads and metadata must be bounded and redacted before persistence. Secrets, raw credentials, full environment snapshots, and unbounded tool output do not belong in the ledger. Artifact bodies remain in their owning stores; the ledger keeps references, digests, and summaries. Profile-local placement inherits existing profile isolation.

## Rollout

1. **Stage 1:** passive schema, model types, deterministic CRUD/snapshot tests.
2. **Stage 2:** transition contract and atomic projection/event APIs.
3. **Stage 3 (this change):** exact execution ownership and conservative,
   read-only crash classification with no runtime integration.
4. **Stage 4:** one bounded opt-in producer integration path.
5. **Stage 5:** approval-gated resume planning and execution.
6. **Stage 6:** read-only CLI/TUI inspection, retention/export, and operational metrics.

Each stage must remain independently releasable and preserve existing behavior when unused.

## Open Questions

- Which first integration path has the narrowest complete lifecycle: goal loop, batch runner, subagent delegation, or Kanban worker?
- Should evidence reference the existing verification-evidence database by stable ID, or should that store expose an export projection first?
- What bounded payload and retention limits are appropriate before any producer is enabled?
- Which tools can supply authoritative idempotency/reconciliation contracts rather than heuristics?
