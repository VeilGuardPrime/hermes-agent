# Stage 4 Per-Child Delegation Durable Observer Implementation Plan

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Add one bounded, profile-local, default-off producer that passively records children created and executed by the model-visible `tools/delegate_tool.py::delegate_task` path as one durable run and one execution step per child, without changing execution, results, delivery, prompts, schemas, replay, or plugin lifecycle behavior.

**Architecture:** Build all `delegate_task` children first, validate one private bounded aggregate mapping before any durable intent, then use a delegation-specific observer over the Stage 3 ledger. The observer uses at most four short-lived SQLite connection phases per observed child and a narrow atomic paired-projection ledger API for terminal convergence whose only `NO_OP` is a fully validated exact post-commit retry; all near-duplicates conflict. Finalization additionally requires an observer-private registration of the exact returned result object identity with one source-boundary proof state: `CALLABLE_EXITED`, `INNER_SUBMIT_REJECTED`, or `HOST_WAIT_TIMEOUT`; the proof is never placed in a public/model result dictionary. Only a normalized successful child may create the `COMMITTED result -> VERIFIED exact-linked evidence` success chain; every other outcome remains conservatively non-successful, and an accepted intent without an eligible private proof retains its last truthful prefix rather than receiving fabricated finalization.

**Tech Stack:** Python 3.11, stdlib `sqlite3`, existing `agent.durable_run_ledger` and `agent.durable_run_recovery` contracts, existing profile ContextVars, pytest.

---

## 1. Preconditions, producer boundary, and non-goals

### Baseline

- Work from signed Stage 3 commit `da9990ff94315ba54ac814182b8d0fad9f238ab1` on `feat/durable-run-engine`.
- Stage 3 APIs are in `agent/durable_run_ledger.py` and `agent/durable_run_recovery.py`.
- Preserve the Stage 3 success correlation contract exactly:
  1. `effect.dispatched.id`;
  2. `effect.result.payload.dispatch_event_id` equals that dispatch ID;
  3. `EvidenceRecord.event_id` equals the result event ID;
  4. dispatch, result, and evidence use identical durable `run_id` and `step_id`.
- Preserve the generic Stage 3 recovery classifier. **Do not change it to trust normalized payload status.** Producer event/evidence states, not untyped payload text, distinguish success from failure.

### Exact producer in scope

Stage 4 observes only children that are:

1. created by the model-visible `tools/delegate_tool.py::delegate_task` implementation; and
2. executed through that call's existing `_run_single_child()` / `_finalize_child_results()` convergence path.

This includes synchronous, parallel, background-requested, synchronous fallback, and nested `delegate_task` children **only where the existing `delegate_task` profile context already propagates**. Each child is one durable run with one ordinal-0 execution step. A batch is N independent child runs sharing bounded correlation metadata; the aggregate is not a durable run.

### Explicitly excluded existing caller

`agent/subagent_lifecycle.py` also reaches `_build_child_agent()` indirectly through `_build_child_preserving_parent_tools()` and later `_run_child_lifecycle()`. That agent/plugin lifecycle path is explicitly outside Stage 4:

- add no observer construction, aggregate ID, context propagation, executor change, or lifecycle behavior there;
- add new `_build_child_agent()` arguments as optional keyword-only parameters defaulting to `None`;
- absence of the internal `delegate_task` observation context means `_build_child_agent()` builds an ordinary unobserved child;
- `_run_child_lifecycle()` safely sees no observer and remains unchanged;
- add a regression test through the real `SubagentLifecycleService` caller proving it remains unobserved and its existing daemon executor/context behavior is unchanged.

Do not broaden the producer to `agent/subagent_lifecycle.py`, plugin lifecycle, or a generic child lifecycle hook in this stage.

### Other non-goals

- goal manager, generic batch runner, Kanban, cron, or generic tool-executor integration;
- plugin executor or plugin ContextVar changes;
- replay, resume, retry, compensation, dead-owner takeover, startup mutation, or a completion callback;
- model-visible tools, schemas, prompt blocks, status strings, result fields, or delivery events;
- changes to ordering, summary budgeting, progress events, hooks, cost rollup, interrupt behavior, or scheduling;
- transcript, summary, error, context, credentials, tool payloads, artifact bodies, or environment persistence;
- exactly-once execution or an inference that arbitrary child tool effects are idempotent.

The profile-aware gate is:

```yaml
delegation:
  durable_run_observation: false
```

It defaults to `false`. Add no environment bridge or setup prompt.

---

## 2. Exact files and change boundaries

### Create

- `agent/durable_run_delegation_observer.py`
  - private producer state, ID allocation, bounds, sanitization, status mapping, owner construction, four connection phases, and fail-open behavior;
  - no imports from `tools.delegate_tool`, `tools.async_delegation`, plugin lifecycle, or executors.
- `tests/agent/test_durable_run_delegation_observer.py`
  - real temporary SQLite tests, failure-prefix tests, status/classifier probes, atomic convergence, rollback, lock bounds, and privacy tests.
- `tests/tools/test_delegate_durable_observation.py`
  - real `delegate_task` convergence tests with fake child callables and temporary profiles.

### Modify

- `hermes_cli/config_defaults.py`
  - add only `DEFAULT_CONFIG["delegation"]["durable_run_observation"] = False`.
- `agent/durable_run_ledger.py`
  - add an optional connection/lock timeout parameter whose default remains exactly `5.0` seconds;
  - add one narrow one-step-producer API that atomically appends both causative transition events and compare-transitions step plus run in one `BEGIN IMMEDIATE` transaction;
  - do not change generic transition semantics or recovery classification.
- `tests/agent/test_durable_run_ledger.py`
  - default/short timeout tests plus paired-transition guards, exact duplicate `NO_OP`, rollback, owner clearing, and concurrency tests.
- `tools/delegate_tool.py`
  - `delegate_task()`: generate aggregate correlation once, pass optional observation context only on this producer path, build children, enforce whole-batch caps before any intent, then initialize intents before execution;
  - `_build_child_agent()`: add keyword-only `aggregate_delegation_id: Optional[str] = None` and `background_requested: Optional[bool] = None` (plus no required observer parameter); retain generated candidate state privately only when both are supplied by `delegate_task`, but perform no durable write until the batch is accepted;
  - `_run_single_child()`: start/claim in one connection phase and write dispatch in another immediately before the existing callable submission; retain a private exact-result-identity proof registry and register the exact result object at the source boundary as `CALLABLE_EXITED`, `INNER_SUBMIT_REJECTED`, or `HOST_WAIT_TIMEOUT` only when that fact is locally proved;
  - `_finalize_child_results()`: pair each finalizer to exactly one validated child `task_index`, then also require the exact registered result object identity and its eligible proof before the appropriate finalization phase preceding `subagent_stop`;
  - do not alter tool definitions, prompt construction, result dictionaries, callbacks, or child callable/executor structure.
- `tools/async_delegation.py`
  - accept/store the accepted mapping only as private `_child_subagent_ids`, or pass it directly to `_persist_dispatch()` without placing it in the public record;
  - persist the bounded mapping internally without exposing it through `list_async_delegations()`, dispatch responses, or completion events.
- `tests/tools/test_async_delegation.py`
  - private visibility, persistence, cap boundaries, fallback, and unchanged delivery tests.
- `tests/agent/test_subagent_lifecycle.py`
  - regression proving the excluded caller still uses defaulted arguments and creates no durable observer/DB.
- `docs/design/durable-run-engine.md`
  - only after tests pass, document shipped Stage 4 producer scope, IDs, prefixes, bounds, and passive semantics; leave Stage 5 deferred.

No production or test file outside this list is in scope unless a failing existing regression proves a direct dependency and architecture review approves the scope change first.

---

## 3. Identity, cardinality, and whole-batch bounds

### Correlation IDs are not durable identity

Generate the existing aggregate-style `delegation_id` once before live transcript creation and retain it through background rejection/synchronous fallback. Existing short `subagent_id` and aggregate `delegation_id` remain bounded display/correlation metadata only. They must never be a ledger primary key or the entropy source for one.

For every accepted observed child, generate once and retain:

```text
run_id  = delegation-child:<full 32 lowercase hex uuid4>
step_id = delegation-step:<full 32 lowercase hex uuid4>
owner_generation = <full 32 lowercase hex uuid4>
```

Event and evidence IDs also use independently generated full-width UUID4 hex values with semantic prefixes. Never truncate durable IDs. Never regenerate IDs after a failed observer call, fallback, duplicate finalizer, or retry; Stage 4 does not retry observer operations.

### Cardinality

For every child whose accepted batch and intent phase succeed:

- exactly one run and one ordinal-0 step exist;
- sibling run/step IDs are unique;
- the run and step carry bounded `subagent_id` and aggregate ID only as metadata;
- nested accepted `delegate_task` children get independent IDs and optional `parent_subagent_id`, never a parent-run foreign key;
- observer failure does not create replacement rows.

`RunRecord.session_id` is the parent session ID. Child session ID is bounded metadata.

### Fixed internal batch limits

Define conservative, non-configurable producer constants:

```python
_OBSERVER_MAX_CHILDREN = 64
_OBSERVER_MAX_MAPPING_BYTES = 8 * 1024
_OBSERVER_SQLITE_LOCK_TIMEOUT_SECONDS = 0.150
_OBSERVER_MAX_CUMULATIVE_LOCK_WAIT_SECONDS = 0.600  # four phases
```

The count limit is independent of configurable `max_concurrent_children`, which has no hard ceiling. Canonically encode the ordered child-to-aggregate mapping with UTF-8 JSON and require both:

- child count `<= 64`; and
- encoded mapping length `<= 8192` bytes.

Build/finalize all public child IDs first, but perform **no child durable intent write** until the complete mapping passes both limits. If either limit is exceeded, or mapping validation/encoding fails:

- disable observation and async mapping for the whole batch before any intent;
- attach no active observer to any child;
- execute and deliver the delegation unchanged;
- do not partially observe the first 64 children.

Use private `_child_subagent_ids` if the mapping is retained in an async in-memory record. `list_async_delegations()` excludes private keys; tests must prove the mapping cannot leak through generic serialization. Prefer passing the mapping directly to `_persist_dispatch()` if retention is unnecessary.

---

## 4. Observer API, connection strategy, and fail-open rules

A private API may follow repository naming conventions but must expose these responsibilities:

```python
class DelegationDurableObserver:
    @classmethod
    def prepare_candidate(...) -> "DelegationDurableObserver | None": ...  # no DB access
    def create_intent(self) -> None: ...
    def start_and_claim(self) -> None: ...
    def record_dispatch(self) -> None: ...
    def finalize(self, normalized_result: Mapping[str, Any], private_proof: FinalizationProof) -> None: ...
    def record_wait_timeout(self) -> None: ...
```

`FinalizationProof` and its registry are private implementation state, not serialized metadata. The registry retains the exact returned result object (or an equally strong unforgeable private per-result token bound to that object) so equality, matching contents, `task_index`, or a copied dictionary can never substitute for identity. It exposes no public key, result field, tool schema field, prompt content, completion payload, or model-visible value. An absent registry entry is the explicit no-proof state and is ineligible.

### Exactly four possible short-lived connection phases per observed child

1. **Intent phase:** open/migrate once; create run and step on that same connection; close.
2. **Start phase:** open/migrate once; transition run and step to running and claim ownership on that same connection; close.
3. **Dispatch phase:** open/migrate once; append `effect.dispatched`; close before/at the existing handoff.
4. **Finalize phase:** open/migrate once; append the applicable result/evidence or timeout observation and, when legal, invoke paired atomic terminal convergence; close.

Do not open one connection per row or operation. Every fresh open still includes the current migration lock; that cost is part of each phase and must be measured. Existing ledger callers retain the 5-second default. Observer phases explicitly use 150 ms for both SQLite connect timeout and `PRAGMA busy_timeout`.

A lock timeout or any observer exception disables later observation for that child but never changes child execution/delivery. The documented maximum lock waiting attempted by one fully observed child is four phases × 150 ms = 600 ms; ordinary SQLite/open CPU time and scheduler overhead are additional measured costs, not claimed to be zero.

### Fail-open rules

- Gate absent/false: do not resolve DB path, create directories, probe process identity, allocate observer durable IDs, or construct a ledger.
- Candidate or intent failure: log once and leave execution unchanged.
- Later boundary failure: mark that observer inactive, close local resources, log once, and skip later observer calls.
- Catch `Exception`, not process-control `BaseException`.
- Never retry a ledger operation, repeat/cancel a child due to observation, wait for recovery, or mutate normalized results.
- Capture the profile-local DB path during accepted intent setup; later worker/finalizer threads cannot redirect it.
- Sibling failures remain independent after whole-batch admission.

Logs contain only a semantic boundary, bounded/redacted correlation IDs, exception class, and bounded/redacted message. If redaction/log sanitization itself fails, emit a static class/boundary message without the original exception text. Never log goal, result/error body, tool data, credentials, payload JSON, or a warning-level traceback.

---

## 5. Narrow atomic paired-projection ledger API

Add one ledger method specifically shaped for this one-step producer, for example:

```python
def transition_one_step_run(
    self,
    *,
    run_id: str,
    step_id: str,
    expected_run_state: RunState,
    expected_step_state: StepState,
    target_run_state: RunState,
    target_step_state: StepState,
    run_event: EventRecord,
    step_event: EventRecord,
) -> TransitionResult: ...
```

### Required transaction contract

In one `BEGIN IMMEDIATE` transaction:

1. validate all method inputs, enum values, the exact run/step event shapes required for their projections, and both requested edges under the existing Stage 3 transition sets;
2. read the current run row, step row, and stored rows for both supplied event IDs, and verify the step belongs to the run;
3. first validate the only permitted exact committed duplicate: both projections are already at their supplied target states; both stored events exist; each stored event and its canonical transition envelope exactly matches the supplied event, run ID, step ID, expected state, and target state; the run/step relation is exact; and, whenever the pair exits step `RUNNING`, all owner fields are already clear;
4. return `NO_OP` only for that complete exact post-commit match;
5. otherwise require both projections to equal the supplied expected run/step states, and return `CONFLICT` if either event ID already exists or any event/projection/relation check is a near-match rather than the exact duplicate above;
6. append both causative transition events;
7. update both projections with compare-and-set guards;
8. clear all step owner fields whenever `expected_step_state == RUNNING` and `target_step_state != RUNNING`;
9. commit only after both event inserts and both projection updates succeed.

Return:

- `APPLIED` only after the complete transaction commits;
- `NO_OP` only for the exact duplicate of an already committed pair with both projections at their exact targets and, for a RUNNING exit, owner fields already clear;
- `CONFLICT` for missing rows, mismatched run/step relation, wrong current state, illegal edge, one matching event without the other, reused event IDs, stored-event or canonical-envelope mismatch, expected/target mismatch, wrong target projection, or an owned duplicate that should be unowned.

Any exception, second-event failure, or second-update failure rolls back **both events and both projections**. Tests must use triggers/fault injection to prove no split state survives. Two concurrent callers from the same expected states must yield exactly one `APPLIED`; only an exact retry of the winner may return `NO_OP`; a different competing pair returns `CONFLICT`.

Use this API for:

- `RUNNING/RUNNING -> COMPLETED/SUCCEEDED`;
- `RUNNING/RUNNING -> FAILED/FAILED`;
- `RUNNING/RUNNING -> CANCELLED/CANCELLED`, only for the exact registered `CALLABLE_EXITED` result identity;
- `RUNNING/RUNNING -> UNKNOWN/UNKNOWN`, only for a post-exit unknown/malformed normalized outcome with exact registered `CALLABLE_EXITED` identity.

The method does not append result/evidence and is not a general multi-step run projection engine.

---

## 6. Metadata, privacy, and effect contract

Every observed execution step declares:

```text
effect_contract = non_idempotent
idempotency_key = None
```

Do not infer safety from transcripts or tool names. A dispatched unresolved child is `UNKNOWN/RECONCILE`, never replayable.

Before intent, construct an exact `ExecutionOwner` using current PID, verified process start time, and retained full-width UUID generation. Missing/invalid process fingerprint disables observation; PID alone is insufficient.

For every user/model/provider string: accept expected scalar strings only, force-redact, fail the boundary if redaction fails, collapse controls where required, then truncate. `RunRecord.objective` is a one-line redacted goal capped at 512 characters, with static fallback `delegated child`.

Allowed run metadata:

- static producer/schema;
- bounded `subagent_id`, aggregate ID, optional `parent_subagent_id`, child/parent session IDs;
- bounded non-negative `task_index`;
- role in `leaf|orchestrator`;
- `background_requested` boolean;
- static `effect_contract=non_idempotent`.

Use **`background_requested`**, never `background`. It records only caller intent. If background pool submission is rejected and execution falls back inline, do not claim actual detached/background execution mode.

Step/dispatch metadata is limited to producer, bounded correlation IDs, and effect contract. Result/evidence metadata is limited to normalized status/recognized exit reason and bounded non-negative API-call/duration values. Do not persist summary, error, context, messages, tool trace, output, paths, model bodies, provider URL, keys, leases, environment, prompt, hooks, or arbitrary result fields. Assert each canonical metadata/payload object remains below 2 KiB independently of child output size.

---

## 7. Ordered lifecycle and exact outcome semantics

### A. Candidate build and whole-batch admission

`delegate_task()` generates aggregate correlation before live transcript creation. `_build_child_agent()` accepts optional internal observation context defaulting to `None`, finalizes the existing public child identity, and prepares only private candidate data. After every child is built, `delegate_task()` validates unique indices and the complete count/byte-bounded mapping. Only an accepted batch invokes each candidate's intent phase before any child execution.

The excluded lifecycle caller passes no observation context and remains unobserved.

### B. Intent phase

On one connection, create one `CREATED` run and one `PENDING` step. Run and step inserts may remain separate existing calls on that connection; a step-create failure can leave an inert orphan `CREATED` run and disables that observer. No execution is delayed beyond the bounded phase.

### C. Start phase

On one connection, perform in order:

1. run `CREATED -> RUNNING` with `delegation.run.started`;
2. step `PENDING -> RUNNING` with `delegation.step.started`;
3. exact ownership claim.

These separate transactions may leave conservative prefixes. Conflict/failure disables observation; no child is cancelled.

### D. Dispatch phase

On one connection, append one `effect.dispatched` (`OBSERVED`) immediately before submitting the existing `_run_with_thread_capture()` callable to the existing daemon future. Retain its ID. Close the phase and submit the child exactly once. If dispatch write fails, disable observation and submit unchanged. Instrument the existing callable boundary so `CALLABLE_EXITED` is registered only after the callable has actually returned or raised and the exact normalized result object to be returned by `_run_single_child()` exists. Catch failure of the **inner** `_timeout_executor.submit(...)` at that exact local call site: only if it rejects before callable entry may `_run_single_child()` register its exact locally created normalized failure object as `INNER_SUBMIT_REJECTED`.

Do not move the callable into a new executor or write dispatch inside the worker. A broad outer exception handler is not proof of inner rejection. In particular, if any exception occurs after inner submission but callable exit is not proved, register no terminal proof and preserve the last committed prefix.

### E. Finalizer pairing

Before observer finalization, validate results against built children:

- `task_index` must be an actual `int` (not bool), within the built-child set, and identify exactly one child;
- exactly one normalized result entry may claim that index;
- duplicate entries for an index make that index ambiguous: skip observer finalization for all duplicates;
- missing, malformed, out-of-range, or non-integer indices skip observation conservatively;
- never fall back to list position and never finalize a different child.

Index pairing is necessary but never sufficient. After strict unique-`task_index` pairing, `_finalize_child_results()` must look up the **same object instance** in the private source-boundary registry and require its registered proof. A copied, replaced, reconstructed, same-content, forged, or unregistered result dictionary is ineligible. Duplicate entries for an index remain ambiguous and all skip finalization even if one or both entries have registered identity. Never accept value equality, dictionary contents, status text, list position, or index alone as proof.

A valid index with a malformed/unrecognized **status** from an exact `CALLABLE_EXITED` result is still paired to its child and follows the unknown mapping below. Pairing/proof failure does not alter existing memory/hook/result behavior. A parent-interrupt entry fabricated by the host is not registered source proof and must skip observer finalization even if it carries a valid `task_index` or copies a real result's contents.

There is no Stage 4 pre-dispatch cancellation path. If accepted intent is never submitted, or outer future submission fails before `_run_single_child()` begins, `_run_single_child()` cannot register an exact result identity/proof; perform no observer finalization and preserve truthful `CREATED/PENDING` (or whatever later start prefix actually committed). Fabricated parent-interrupt text never proves non-submission, must not invent cancellation/result/evidence/terminal events, and must not change host execution or executor cancellation behavior.

### F. Status table

Only an exact `CALLABLE_EXITED` result with a successful normalized status gets the Stage 3 success chain. No proof state by itself upgrades normalized status.

| Exact private proof and existing normalized outcome | `effect.result` | Evidence | Clean terminal projection | Crash before paired terminal commit |
|---|---|---|---|---|
| `CALLABLE_EXITED` + `completed`, `success` | `COMMITTED` | `VERIFIED`, exact-linked normalized success report | step `SUCCEEDED`, run `COMPLETED` | Stage 3 may classify the exact committed/verified chain as successful; projection remains uncommitted until paired transition |
| `CALLABLE_EXITED` + `failed`, `error` | `REJECTED` | `VERIFIED`, exact-linked verified failure/rejection report | step `FAILED`, run `FAILED` | `UNKNOWN/RECONCILE`; rejected result cannot satisfy success classification |
| `CALLABLE_EXITED` + `interrupted`, `cancelled`, `canceled` | `INTERRUPTED` | `CAPTURED`, exact-linked interruption report | step/run `CANCELLED` | non-successful unresolved prefix; never success |
| `CALLABLE_EXITED` + `unknown`, `stalled`, missing/malformed/unrecognized status | `UNKNOWN` | `UNKNOWN`, exact-linked unknown report | step/run `UNKNOWN` | `UNKNOWN/RECONCILE` |
| `INNER_SUBMIT_REJECTED` (exact local inner submit failure before callable entry) | `REJECTED` | `VERIFIED`, exact-linked submission-failure report | atomically step/run `FAILED/FAILED` | `UNKNOWN/RECONCILE`; rejected result cannot satisfy success classification |
| `HOST_WAIT_TIMEOUT` while daemon future may still run | **no result** | **no evidence** | **no transition**: run/step stay `RUNNING`, owner remains | append only bounded `delegation.wait.timeout` `UNKNOWN` observation |
| no proof, unregistered identity, accepted intent never submitted, outer submission failure before `_run_single_child()` begins, fabricated parent interrupt, or copied/replaced result | **no result** | **no evidence** | **no observer finalization**: preserve the last actually committed prefix | public text/content is not lifecycle proof and invents no events |

Additional invariants:

- A recognized exit reason is metadata only and cannot upgrade status.
- Summary/error text never overrides explicit status.
- Failed/error evidence is `VERIFIED` only in the sense that the normalized failure report was observed and exactly linked; it does not verify success or rollback of external effects.
- `INNER_SUBMIT_REJECTED` verifies only that the exact inner callable submission was locally rejected before callable entry. It supports conservative `REJECTED` submission-failure evidence and atomic `FAILED/FAILED`; it must not claim callable exit, callable execution, or rollback/absence of arbitrary effects outside that handoff.
- Cancellation/interruption is terminal only for the exact registered `CALLABLE_EXITED` result identity. A cancellation request while execution may continue is nonterminal and must leave run/step `RUNNING` and owned; it may append a bounded non-COMMITTED control observation only.
- Accepted intent without an eligible exact identity/proof is not cancellation. Preserve its truthful projection prefix and append no fabricated observer event; Stage 4 adds no executor cancellation and changes no host behavior.
- Unknown/malformed status for an exact registered `CALLABLE_EXITED` result remains `UNKNOWN`, never cancellation or failure by guess.
- Do not modify the Stage 3 classifier to inspect payload status.

### G. Host wait timeout is not child completion

The current daemon future can continue after `_run_single_child()` stops waiting and calls `shutdown(wait=False)`. At that exact source boundary, `_run_single_child()` registers the exact returned timeout result object as `HOST_WAIT_TIMEOUT`. Only that registered identity causes the finalize phase to append one bounded `delegation.wait.timeout` event with `EventState.UNKNOWN` and dispatch correlation if available. It must:

- append no `effect.result`;
- append no evidence;
- perform no step/run transition;
- leave the step owner intact;
- leave run and step `RUNNING`;
- register no observer-only future callback in Stage 4.

The durable record remains an unresolved, owned execution observation until later reconciliation. Stage 4 adds no startup mutation.

### H. Finalize phase for eligible result proofs

For `CALLABLE_EXITED`, and separately for the narrowly mapped `INNER_SUBMIT_REJECTED` submission failure, use one connection:

1. append one mapped `effect.result` with exact dispatch correlation;
2. append one exact-linked evidence row in the mapped state;
3. call `transition_one_step_run(...)` for the mapped paired terminal states.

These are sequential transactions on the same connection, so a crash may leave result without evidence or result+evidence without terminal projections. The paired projection itself cannot split. Result/evidence are truthful historical prefix rows and may remain after terminal transaction rollback. On first observer failure, stop later observer work.

`HOST_WAIT_TIMEOUT` uses the observation-only rule in G. Any absent proof or identity mismatch performs no finalize-phase write.

---

## 8. Failure-prefix table

| Last committed boundary | Durable prefix and required interpretation |
|---|---|
| Gate/candidate preparation only | No DB footprint and no durable ID claim; execution unchanged. |
| Open/migration | DB/schema may exist, no child intent; fail open. |
| Run intent | Orphan `CREATED` run; inert and conservative. |
| Step intent | `CREATED/PENDING`; no dispatch. |
| Run start | `RUNNING/PENDING`; incomplete start, no false success. |
| Step start | `RUNNING/RUNNING`, unowned; incomplete ownership. |
| Ownership claim | `RUNNING/RUNNING`, owned, no dispatch. |
| Dispatch | Running/owned unresolved non-idempotent work; dead owner classifies `UNKNOWN/RECONCILE`. |
| Successful `COMMITTED` result only | No verified evidence; `UNKNOWN/RECONCILE`. |
| Successful exact `VERIFIED` evidence | Success candidate exists; run/step remain running until atomic pair. |
| Failed/error `REJECTED` result only | Non-successful failure prefix; `UNKNOWN/RECONCILE`. |
| Failed/error exact `VERIFIED` failure evidence | Still non-successful because result is rejected; `UNKNOWN/RECONCILE`. |
| Interrupted/unknown result/evidence | Non-COMMITTED prefix; never a success candidate. |
| Host wait timeout result with exact `HOST_WAIT_TIMEOUT` identity/proof | `delegation.wait.timeout` only; run/step remain `RUNNING` and owned; no completion claim. |
| Exact inner submit-rejection result with `INNER_SUBMIT_REJECTED` identity/proof | Conservative `REJECTED` submission-failure result and exact `VERIFIED` report may precede atomic `FAILED/FAILED`; claims neither callable exit nor effects rollback. |
| Accepted intent never submitted or outer submission fails before `_run_single_child()` begins | No registered result identity/proof; preserve `CREATED/PENDING` or the last actually committed start prefix; append no observer result, evidence, cancellation, or terminal event. |
| Fabricated parent-interrupt, copied/replaced/same-content result, or any unregistered identity | Skip observer finalization even with a syntactically valid `task_index`; public contents prove neither non-submission nor callable exit and invent no event. |
| Exception after inner submission without exact callable-exit proof | Preserve the last committed prefix; append no result, evidence, or terminal event. |
| Paired terminal transaction | Both causative events and both projections commit together; any RUNNING exit clears owner. |
| Failure inside paired terminal transaction | Both transition events and both projection changes roll back; prior truthful result/evidence may remain. |
| Close/log failure | Last committed prefix survives; no retry; static sanitized log fallback. |

A dispatch-write failure followed by execution can leave execution unobserved but never false durable success. A committed dispatch followed by exact local rejection of the inner `_timeout_executor.submit(...)` before callable entry is conservatively resolved only for the exact normalized failure object registered by `_run_single_child()` as `INNER_SUBMIT_REJECTED`: append `REJECTED` result plus exact `VERIFIED` submission-failure report and atomically project `FAILED/FAILED`, without claiming callable exit or effects rollback. Outer submission failure before `_run_single_child()` begins, fabricated parent-interrupt entries, copied/replaced/duplicate result dictionaries, unregistered identities, and exceptions after inner submission without `CALLABLE_EXITED` proof do not use that rule; they preserve the last truthful prefix without observer finalization. SIGKILL before atomic terminal commit leaves the corresponding conservative prefix.

---

## 9. Test-first implementation tasks

Every production task begins with a failing test, runs the narrow test to prove the failure, implements the minimum change, reruns the narrow test, and then runs affected prior tests. Do not commit as part of this planning revision.

### Task 1: Gate, producer boundary, and excluded-caller regression

**Files:** `hermes_cli/config_defaults.py`, `tests/tools/test_delegate_durable_observation.py`, `tests/agent/test_subagent_lifecycle.py`

Write failing tests proving:

1. default is exactly false;
2. absent/false gate creates no DB/WAL/SHM, resolves no DB path, and constructs no ledger;
3. fake child execution/result/progress/hooks/cost/delivery are unchanged and execute once;
4. schema and child prompt are identical with gate false/true;
5. `_build_child_agent()` optional observation arguments default to `None` for all existing direct callers;
6. real `SubagentLifecycleService` build/run remains unobserved, creates no durable DB, and does not change its executor or ContextVar handling.

Run:

```bash
scripts/run_tests.sh tests/tools/test_delegate_durable_observation.py tests/agent/test_subagent_lifecycle.py -q
```

### Task 2: Add the narrow paired ledger transaction first

**Files:** `agent/durable_run_ledger.py`, `tests/agent/test_durable_run_ledger.py`

Write failing tests for every legal producer pair, exact event shape, current/expected/target guards, ownership clearing on every RUNNING exit, wrong step/run relation, and illegal edges. Prove an exact retry returns `NO_OP` only after the original pair committed, both projections are at their exact targets, both stored events and canonical transition envelopes exactly match run/step/expected/target states, the relation is exact, and RUNNING-exit ownership is clear. Parameterize near-duplicates—only one stored event, reused ID, changed stored event field, changed canonical envelope, changed run/step ID or relation, changed expected state, changed target state, one projection not at target, and uncleared owner—and require `CONFLICT` without writes. Also prove a nonduplicate call requires both projections at expected and any pre-existing event ID conflicts. Force failures on second event insert and second projection update and prove total rollback. Race two connections: one pair applies, the competing different pair conflicts, and only the winner's fully exact post-commit retry is a no-op.

Also prove the constructor default stays 5 seconds while 150 ms applies to connect timeout and busy timeout for observer callers.

Run:

```bash
scripts/run_tests.sh tests/agent/test_durable_run_ledger.py -k 'one_step or paired or timeout or concurrent' -q
```

### Task 3: Candidate IDs, bounds, privacy, and intent phase

**Files:** `agent/durable_run_delegation_observer.py`, `tests/agent/test_durable_run_delegation_observer.py`

Write failing tests proving full-width UUID4-based run/step/event IDs are generated once and do not derive identity from short IDs; owner fingerprint is exact; missing fingerprint fails open; metadata is allowlisted; `background_requested` is used and `background` is absent; redaction precedes truncation; objects remain below 2 KiB; and intent uses one connection for run plus step.

Run:

```bash
scripts/run_tests.sh tests/agent/test_durable_run_delegation_observer.py -k 'candidate or identity or intent or privacy' -q
```

### Task 4: Whole-batch admission before any intent

**Files:** `tools/delegate_tool.py`, `tests/tools/test_delegate_durable_observation.py`

Write failing tests at 63/64/65 children and mapping sizes 8191/8192/8193 bytes. At and below both limits, create one intent per child after all identities are known and before execution. If either bound is exceeded or encoding fails, assert zero child intents and unchanged execution/delivery for the entire batch. Assert siblings have unique durable IDs and common bounded aggregate metadata.

Run:

```bash
scripts/run_tests.sh tests/tools/test_delegate_durable_observation.py -k 'batch_cap or mapping_bytes or intent_order' -q
```

### Task 5: Start/claim and dispatch with four-phase discipline

**Files:** `tools/delegate_tool.py`, `agent/durable_run_delegation_observer.py`, both new observer test files

Write failing tests proving exact order intent -> run start -> step start -> claim -> dispatch -> callable; start+claim share one connection; dispatch uses one connection; dispatch commits before the callable's first instruction; child executes once after every observer conflict/error; no ledger operation wraps the callable; and retained dispatch correlation is exact. At `_run_single_child()` source boundaries, prove the exact returned object is privately registered as `CALLABLE_EXITED` only after callable exit, as `INNER_SUBMIT_REJECTED` only for exact local failure of the inner `_timeout_executor.submit(...)` before entry, and as `HOST_WAIT_TIMEOUT` only for the host wait timeout branch. Prove an exception after successful inner submission but before callable exit registers no terminal proof.

Run:

```bash
scripts/run_tests.sh tests/agent/test_durable_run_delegation_observer.py tests/tools/test_delegate_durable_observation.py -k 'start or claim or dispatch or phase' -q
```

### Task 6: Finalizer pairing and complete status semantics

**Files:** `tools/delegate_tool.py`, `agent/durable_run_delegation_observer.py`, both new observer test files

Write failing parameterized tests for the entire status table. Prove:

- success with exact `CALLABLE_EXITED` identity emits `COMMITTED` + exact `VERIFIED` evidence and paired `SUCCEEDED/COMPLETED`;
- failed/error with exact `CALLABLE_EXITED` identity emit `REJECTED` + exact `VERIFIED` failure evidence and paired `FAILED/FAILED`;
- cancellation/interruption emit non-COMMITTED result/evidence and become `CANCELLED` only for exact `CALLABLE_EXITED` identity;
- unknown/malformed status emits `UNKNOWN` result/evidence and paired `UNKNOWN/UNKNOWN` only for exact `CALLABLE_EXITED` identity;
- exact `INNER_SUBMIT_REJECTED` identity emits only conservative `REJECTED` + exact `VERIFIED` submission-failure evidence and atomic `FAILED/FAILED`, with no callable-exit or effects-rollback claim;
- exact `HOST_WAIT_TIMEOUT` identity takes only the timeout observation path;
- duplicate/malformed/out-of-range/non-int/bool `task_index` skips observer finalization and never cross-links children;
- strict `task_index` pairing is insufficient without exact registered object identity/proof: a separately allocated forged same-content dictionary, shallow/deep copy, replacement, and every unregistered identity skip all observer finalization;
- duplicate result entries for one index make all entries ineligible, including duplicate references to an otherwise registered exact object and a registered object paired with a forged copy;
- a valid unique index with malformed status from an exact `CALLABLE_EXITED` result maps to unknown;
- accepted intent never submitted and outer submission failure before `_run_single_child()` begins preserve `CREATED/PENDING` (or the last committed start prefix) with no invented result, evidence, cancellation, or terminal event;
- exact inner submit rejection is distinguished from outer executor submission failure and from a post-inner-submission exception lacking callable-exit proof;
- fabricated parent-interrupt entries skip observer finalization and invent no events even when `task_index` is syntactically valid or contents match a registered result;
- proof state/token and identity registration never appear in public result dictionaries, tool/model schema, prompt, serialization, dispatch response, completion event, or delivery;
- duplicate observer finalization appends no second chain;
- finalization remains before existing `subagent_stop` without changing host lifecycle behavior.

Use the real Stage 3 classifier to prove a crash after failed `REJECTED` result + `VERIFIED` failure evidence is `UNKNOWN/RECONCILE`, while successful committed/verified correlation alone is the only success candidate. Do not mock or change classifier semantics.

Run:

```bash
scripts/run_tests.sh tests/agent/test_durable_run_delegation_observer.py tests/tools/test_delegate_durable_observation.py -k 'status or finaliz or correlation or classifier or task_index' -q
```

### Task 7: Host wait timeout and cancellation races

**Files:** `tools/delegate_tool.py`, both new observer test files

Use barriers, not sleeps, to keep the daemon callable running after host timeout. Assert `_run_single_child()` privately registers the exact returned timeout object as `HOST_WAIT_TIMEOUT`, and only that same identity produces exactly one bounded `delegation.wait.timeout` UNKNOWN observation, no result/evidence/terminal event, run/step still RUNNING, and owner unchanged. A copied same-content timeout dictionary must produce no observation. Assert Stage 4 registers no completion callback. Race cancellation request with callable exit and prove CANCELLED commits only on the exact `CALLABLE_EXITED` result identity; while callable is live, ownership and RUNNING projections remain.

Run:

```bash
scripts/run_tests.sh tests/agent/test_durable_run_delegation_observer.py tests/tools/test_delegate_durable_observation.py -k 'wait_timeout or cancellation_race or owner' -q
```

### Task 8: Private async mapping and fallback semantics

**Files:** `tools/async_delegation.py`, `tests/tools/test_async_delegation.py`, `tools/delegate_tool.py`, `tests/tools/test_delegate_durable_observation.py`

Write failing tests proving accepted mapping persists exactly, is stored only under `_child_subagent_ids` or passed directly, never appears in `list_async_delegations()`, dispatch response, or completion event, and obeys both fixed caps. Force live-log failure and background pool rejection: aggregate metadata remains stable, `background_requested` remains truthful, no actual mode is claimed, every child executes once, and no observer is recreated.

Run:

```bash
scripts/run_tests.sh tests/tools/test_async_delegation.py tests/tools/test_delegate_durable_observation.py -k 'mapping or private or background or fallback' -q
```

### Task 9: Failure-prefix, rollback, crash, profile, and latency integration

**Files:** all Stage 4 test files listed in Section 2

Table-drive failures at open/migration, run intent, step intent, outer submission before `_run_single_child()`, run start, step start, claim, dispatch, exact inner callable submission, post-inner-submission/pre-exit exception, result, evidence, each operation inside paired terminal transaction, close, and log sanitization. Include fabricated parent-interrupt entries with valid and invalid indices, copied/replaced/same-content dictionaries, duplicate exact-object references, and registered-plus-forged duplicate pairs. Assert every private proof state plus no-proof, exact identity eligibility, inner-versus-outer submission distinction, the exact prefix table, no invented observer events for non-proven cancellation, one child execution/delivery where host behavior actually executes it, no observer retry, no later observer call after failure, sibling independence, and no proof/token/public-result schema field. Do not add executor cancellation or alter host scheduling to make a test branch reachable.

Add:

1. SIGKILL after committed dispatch while child is barrier-blocked; reopen real DB and prove RUNNING/owned + dead-owner `UNKNOWN/RECONCILE`.
2. Profile A/B isolation through existing `delegate_task` context propagation only.
3. Nested `delegate_task` coverage only where existing profile propagation succeeds; do not change plugin executor context.
4. Secret/output leakage and multi-megabyte input bounds.
5. Concurrent enabled-mode latency measurement with real SQLite migration/open behavior. Under deterministic lock contention, assert one child's cumulative lock waiting cannot exceed 600 ms by configured timeouts, allowing a documented 400 ms scheduling/measurement margin (test bound: 1.0 s). For a barrier-started 16-child batch on the supported CI runner, assert observer pre-handoff wall overhead is below 2.5 s and report measured value on failure. Do not claim zero delay or unchanged latency.
6. Count opened connections and prove no observed child uses more than four phases.

Run:

```bash
scripts/run_tests.sh \
  tests/agent/test_durable_run_ledger.py \
  tests/agent/test_durable_run_delegation_observer.py \
  tests/tools/test_delegate_durable_observation.py \
  tests/tools/test_async_delegation.py \
  tests/agent/test_subagent_lifecycle.py \
  -q
```

### Task 10: Regression, RFC update, and scope audit

Run Stage 1-4 and existing delegation suites:

```bash
scripts/run_tests.sh \
  tests/agent/test_durable_run_ledger.py \
  tests/agent/test_durable_run_transitions.py \
  tests/agent/test_durable_run_recovery.py \
  tests/agent/test_durable_run_delegation_observer.py \
  tests/agent/test_subagent_lifecycle.py \
  tests/tools/test_delegate*.py \
  tests/tools/test_async_delegation*.py \
  tests/tools/test_delegation_live_log.py \
  tests/tools/test_restored_delegation_ownership.py \
  tests/test_delegate_cascade_49148.py \
  tests/gateway/test_delegation_session_id_leak.py \
  tests/gateway/test_async_delegation_session_binding.py \
  tests/gateway/test_agents_command_delegations.py \
  tests/cli/test_cli_delegate_background_notice.py \
  tests/cli/test_cli_async_delegation_delivery.py \
  tests/tui_gateway/test_delegation_session_lifecycle.py \
  -q
```

Then run `scripts/run_tests.sh -q` if time permits. Update `docs/design/durable-run-engine.md` only with tested behavior. Verify `git diff --name-only da9990ff...` contains only Section 2 files and no schema/prompt/result/delivery/replay changes. Do not weaken timing, alternation, cache, ownership, delivery, or lifecycle assertions.

---

## 10. Acceptance criteria

Stage 4 is acceptable only when all are true:

1. Gate defaults exactly false and disabled mode has zero DB/ledger/delegation footprint.
2. Producer is explicitly limited to model-visible `delegate_task` children; `agent/subagent_lifecycle.py` remains unchanged and unobserved through optional `None` defaults and a real regression test.
3. Nested children are observed only through already-propagated `delegate_task` profile context; no plugin executor/context change exists.
4. Each accepted child has one run/step with full-width UUID4 durable IDs generated once; short child/aggregate IDs are metadata only.
5. Count <=64 and canonical mapping <=8 KiB are validated for the whole batch before any intent; over-bound disables all observation/mapping while execution remains unchanged.
6. Async mapping is private `_child_subagent_ids` or direct-only and is absent from list/status/model/user output.
7. Metadata uses `background_requested` and never claims actual detached mode on synchronous fallback.
8. Every observed step is non-idempotent with no idempotency key and exact process ownership before dispatch.
9. There are at most four short-lived connection phases per observed child; each includes existing migration/open behavior and uses explicit 150 ms lock timeout while ledger default stays 5 seconds.
10. Measured concurrent enabled latency meets the documented 1.0 s per-child lock-contention and 2.5 s 16-child pre-handoff test bounds; no zero-delay claim is made.
11. Dispatch is durable immediately before the existing callable handoff without a new executor or duplicate execution.
12. Finalization first pairs exactly one valid unique `task_index`, then independently requires the exact result object identity registered by `_run_single_child()` with one private proof; index/content equality alone is never sufficient.
13. The only proof states are `CALLABLE_EXITED`, `INNER_SUBMIT_REJECTED`, and `HOST_WAIT_TIMEOUT`; no proof/token/registry key is added to public result dictionaries, schemas, prompts, serialization, responses, events, or delivery.
14. Copied, replaced, forged same-content, duplicate, parent-fabricated, and unregistered result dictionaries are ineligible and preserve the last committed prefix.
15. `CALLABLE_EXITED` permits normal mapped success/failure/cancel/unknown finalization; only successful normalized outcomes produce `COMMITTED effect.result` plus exact-linked `VERIFIED` evidence and successful projections.
16. Failed/error callable-exited outcomes produce `REJECTED effect.result`, exact-linked `VERIFIED` failure evidence, and clean `FAILED` projections; any crash before atomic terminal projection is `UNKNOWN/RECONCILE`.
17. `INNER_SUBMIT_REJECTED` is registered only for exact local failure of inner `_timeout_executor.submit(...)` before callable entry and permits only conservative `REJECTED` result, exact `VERIFIED` submission-failure evidence, and atomic `FAILED/FAILED`, without claiming callable exit or effects rollback.
18. Outer submission failure before `_run_single_child()` starts and any exception after inner submission without exact callable-exit proof remain ineligible and preserve the last committed prefix.
19. Cancellation/interruption uses non-COMMITTED result/evidence and reaches `CANCELLED` only with exact `CALLABLE_EXITED` identity/proof.
20. Unknown/malformed status remains non-COMMITTED/unknown and projects `UNKNOWN` only with exact `CALLABLE_EXITED` identity/proof.
21. `HOST_WAIT_TIMEOUT` for the exact registered timeout result appends only `delegation.wait.timeout` UNKNOWN observation; run/step remain RUNNING, owner remains, and no result/evidence/terminal transition/callback exists.
22. Generic Stage 3 classifier is unchanged and never trusts payload status.
23. Narrow paired ledger API validates inputs/enums/event shapes/legal edges before reading both projections and event IDs, recognizes a duplicate before requiring expected projections, commits both causative events and both projections in one `BEGIN IMMEDIATE`, and clears owner on every RUNNING exit.
24. `NO_OP` requires both target projections plus exact stored events, canonical transition envelopes, run/step relation, expected/target states, and clear RUNNING-exit ownership; every near-duplicate, existing event outside that exact match, rollback fault, and concurrent competitor is `CONFLICT` and cannot leave split state.
25. Accepted intent never submitted and parent-interrupt entries without exact registered source proof preserve `CREATED/PENDING` or the last committed start prefix and invent no observer result, evidence, cancellation, or terminal event.
26. Post-callable-exit normalized cancellation alone maps atomically from `RUNNING/RUNNING` to `CANCELLED/CANCELLED`; Stage 4 adds no executor cancellation or host behavior change.
27. Result/evidence may remain as a prior truthful prefix if paired terminal convergence rolls back; the prefix table and real classifier tests remain conservative.
28. SIGKILL after dispatch leaves RUNNING/owned unresolved non-idempotent work classified `UNKNOWN/RECONCILE`.
29. Persisted strings are force-redacted/bounded and no raw credential, context, output, summary, error, or tool payload is retained.
30. Faults are fail-open, one-shot, and never alter/repeat child execution or delivery; sibling observers remain independent after batch admission.
31. Profile isolation, parallelism, result ordering, hooks, cost, completion delivery, prompt caching, and role alternation remain unchanged.
32. No model schema/prompt/result/delivery field, startup mutation, replay/resume, generic lifecycle hook, goal/batch/Kanban integration, or plugin lifecycle integration is added.
33. Stage 1-3 and existing delegation/lifecycle regressions pass unchanged.

---

## 11. Rollout, rollback, and stop conditions

### Rollout

1. Merge with the gate default off.
2. Exercise only in a test/profile-local environment.
3. Measure and record enabled SQLite latency rather than assuming it is negligible.
4. Inspect samples for cardinality, full-width identities, private aggregate mapping, exact private result-identity/proof gating, inner-versus-outer submission handling, exact success/failure correlation, timeout ownership, atomic terminal convergence, and redaction.
5. Enable per profile only after operator review; Stage 5 remains absent.

### Immediate operational rollback

Set the gate false. New `delegate_task` children skip observation before candidate/DB work. Existing ledger rows remain inert evidence and are not deleted, repaired, replayed, or migrated by rollback. A currently running observed child may retain its already committed truthful prefix; disabling the producer must not fabricate a terminal state or clear ownership.

### Code rollback

Revert together, in dependency order:

1. `delegate_tool.py` producer calls/private candidate attributes and async private mapping use;
2. `async_delegation.py` internal persistence mapping;
3. observer module and observer tests;
4. paired ledger API and its tests only after producer callers are removed;
5. optional ledger timeout support only if no remaining caller uses it;
6. config default and Stage 4 RFC text.

Rollback must not delete or rewrite ledger rows. In particular, do not “clean up” `CREATED/PENDING` accepted-but-unsubmitted prefixes, RUNNING timeout prefixes, rejected callable-failure or inner-submission-failure prefixes, prior result/evidence rows, or atomic terminal records. Fabricated parent-interrupt entries and copied/replaced/unregistered result identities remain non-evidence and must not trigger rollback-time finalization.

### Review stop conditions

Stop and return for architecture redesign if implementation requires:

- changing model tool schema, prompt, normalized result, completion delivery, or generic Stage 3 classifier;
- treating failed/error result as COMMITTED or host wait timeout as child completion;
- clearing ownership before `CALLABLE_EXITED` proof, except atomic `FAILED/FAILED` for exact private `INNER_SUBMIT_REJECTED` proof;
- separate step/run terminal transactions, finalizing by `task_index` or contents without exact registered result identity/proof, any fabricated finalization for accepted-but-unsubmitted, outer-submit-failed, copied/replaced/duplicate/unregistered, parent-interrupt, or post-inner-submission/pre-exit entries, or any new executor-cancellation behavior;
- storing finalization proof/token/registry data in a public/model result dictionary, schema, prompt, response, event, serialization, or delivery;
- more than four observer connection phases per child or changing the ledger's 5-second default;
- observing `agent/subagent_lifecycle.py`, changing plugin executor context, or making optional `_build_child_agent()` arguments required;
- exposing child mapping publicly, accepting over-bound partial batches, or using short correlation IDs as primary keys;
- moving/wrapping the child callable in a new executor, adding a timeout completion callback, or waiting for recovery before delivery;
- retrying execution because observation failed, persisting raw content, or adding replay/resume/general lifecycle integration.

These require a later RFC, not Stage 4.
