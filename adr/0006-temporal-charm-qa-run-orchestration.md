# Orchestrate Charm QA runs with Temporal

**Status**: Proposed.

This proposal builds on the proposed
[charm-test-reporter ADR](https://github.com/canonical/charm-integration-testing/pull/1458) and
[Testflinger environment ADR](https://github.com/canonical/charm-integration-testing/pull/1462), as
well as the scheduler's
[environment and slot ADR](https://github.com/canonical/test-scheduler/pull/169). Those proposals
are not yet accepted. This ADR proposes replacing the scheduler ADR's run-name based slot tracking
and the Testflinger ADR's scheduler-owned capacity check and reconciler with Temporal-owned
orchestration. The proposals need to be reconciled before implementation.

## Context and problem

Charm QA uses `test-scheduler` to select environments and dispatch
[`charm-testing.yaml`](../.github/workflows/charm-testing.yaml). The workflow marks a supplied Test
Observer execution in progress, runs the test, publishes results and logs, and marks it completed.
These steps depend on the GitHub job reaching them. For example, cancellation skips several
collection and reporting steps, and a lost runner cannot run its final steps at all. An execution
can be left unfinished even though its backend job has ended.

The scheduler already has a Temporal dispatcher workflow, but currently determines busy environments
from active GitHub workflow run names. The proposed scheduler slot model retains this approach. The
Testflinger proposal would add another dispatch path and a periodic scheduler reconciler. We want
one lifecycle and capacity owner across backends, without requiring a GitHub workflow to stay alive
just to manage a Testflinger job.

## Decision drivers

- Every admitted execution should eventually have a terminal Test Observer outcome, including
  infrastructure failure, interruption and cancellation.
- Limit concurrent runs against the actual shared environments and resources, including
  multi-environment topologies, independently of GitHub runner names.
- Allow GitHub Actions and Testflinger to execute runs without making either the lifecycle owner.
- Preserve test results and useful diagnostics without putting log streams or secrets in Temporal
  workflow history.
- Recover safely from worker restarts, duplicate messages and uncertain external operations.

## Considered options

1. **Temporal owns each run and coordinates admission** (proposed). A durable workflow tracks each
   execution, delegates execution to a backend and reconciles results. Temporal-based coordination
   grants capacity across compatible resources.
1. **Keep the scheduler and each backend responsible for reconciliation.** This avoids additional
   orchestration but duplicates lifecycle, recovery and admission behavior as backends are added.
1. **Use GitHub Actions as the manager for every backend.** This retains existing tooling but ties
   Testflinger and future backends to a long-lived GitHub run and its failure modes.

## Proposed decision

### Ownership and run lifecycle

The scheduler remains responsible for discovering work and producing a compatible run plan. It
starts or finds one Temporal workflow per attempt using a stable workflow ID and execution identity;
duplicate submissions must not create duplicate runs, including after workflow completion or history
retention expires. A retry or resume must not accidentally create a fresh attempt. The Temporal
workflow owns admission, dispatch, monitoring and finalization. Test Observer remains the record of
test results and the user-facing execution; Temporal is the orchestration source of truth, not a
replacement results database. The ID derivation, reuse policy and durable deduplication beyond
Temporal retention are still to be designed.

For each execution, the workflow:

1. Receives the execution identity, pinned code and resolved or resolvable plan, backend choice,
   resource requirements and correlation metadata. Secret values are not workflow inputs. Pending
   requests remain recoverable until ownership transfers durably to the run workflow.
1. Waits for admission, then dispatches one backend job and records its external identity. The
   workflow waits durably for events or polls via short activities and timers; it does not hold a
   worker or an activity open for the duration of a test.
1. Reconciles backend state and reporting evidence after notifications, timeouts, worker recovery or
   cancellation. A missed callback is not evidence that the job has stopped.
1. Arranges diagnostics and cleanup, then releases capacity only after resources are safe. Publishes
   or verifies the terminal Test Observer state, retrying reporting independently if its service is
   unavailable. An interrupted or failed setup must be distinguishable from a completed test
   failure; missing JUnit must never become a pass.

The GitHub and Testflinger adapters submit, inspect and cancel their own jobs and expose their state
and diagnostic links. A job may report JUnit and artifacts directly using the proposed
CI-independent reporter, but only the workflow finalizes the Test Observer execution. The proposed
reporter's combined report-and-finish operation therefore needs a split or another coordinated
single-writer protocol before migration. A backend terminal state alone does not establish a test
verdict.

The lifecycle must represent at least **queued**, **reserved**, **provisioning**, **running**,
**collecting/finalizing**, and **terminal** (including cancellation), plus an explicit
**reconciling/unknown** state for uncertain external operations. These are conceptual states, not
new Test Observer statuses. A queued cancellation removes the request without dispatch; a running
cancellation requests backend cancellation and proceeds through reconciliation and cleanup.
Terminating a Temporal workflow can bypass its cleanup: operational policy must use a controlled
cancellation and provide an independent recovery path for forced termination.

The run spec expresses test intent; selected plans, controller/model identities, operation progress
and artifact locations are execution state, not interchangeable with that intent. Preserve the
unresolved spec and pinned plan through handoff, alongside existing Test Observer environment and
test-plan conventions. A future `state.yaml` may describe observed state, but is neither a decision
nor an implemented contract. Setup, substrate provisioning and `mise run test:suite` remain usable
independently of GitHub and Temporal, as illustrated by the proposed
[CI example](https://github.com/canonical/charm-integration-testing/pull/1346).

Resume requires an explicit policy distinguishing recovery of an interrupted attempt from a fresh
attempt, and an accessible immutable identity for every required artifact and resource. For example,
persist artifacts in durable storage and verify content digests before reuse; a runner-local path
alone is insufficient. The proposed
[local charm resume support](https://github.com/canonical/charm-integration-testing/pull/1452)
currently requires unchanged artifacts but does not detect replacement at the same path.

### Queues and concurrency

Admission is keyed by declared environment/resource identities and their configured capacities, not
runner labels. The coordination mechanism must make concurrent grants atomic across all resources
required by a plan, including both sides of a cross-model run, and must not oversubscribe when
workflows restart or duplicate requests arrive. A Temporal task queue alone does not provide this
resource reservation: the design needs a durable coordinator or equivalent atomic reservation
mechanism. The exact coordinator, fairness policy and capacity configuration are implementation
decisions. Scheduler planning and admission must coordinate candidate selection so a plan does not
wait indefinitely on a busy choice while another compatible resource is free. Direct or manual runs
using managed shared environments must participate in the same admission policy. Respect compatible
CMR groups and allowed, required or forbidden slot sharing. Preserve priority and age across waits
and retries, and define a fairness policy that prevents starvation. The same authoritative capacity
domain must cover any schedulers, Temporal deployments and Test Observer environments that share a
resource; isolated capacity accounting is unsafe.

Backend queues remain useful for dispatch to suitable workers or devices; Temporal admission
controls Charm QA's shared-resource limits. Resource reservations cover execution and cleanup, not
just submission. If cancellation or a timeout leaves a job's state uncertain, reconcile or cancel it
and confirm that it has stopped and shared resources are safe before releasing its reservation.
Quarantine and alert on capacity that cannot be confirmed safe, rather than silently reusing it.
Claims must survive restarts, have stable owners and be released idempotently; if leases or fencing
are used, expiry alone must not permit reuse while the old job can still mutate resources. Define
explicit policies for queued jobs, stale reservations, fencing and operator recovery.

### Failures, retries and finalization

External calls can succeed even if their response is lost. Workflow retries must use stable
idempotency keys or look up the existing external job before resubmitting. Where a backend cannot
guarantee deduplication or search reliably, its adapter needs an explicit reconciliation strategy;
blind retries are unsafe. Late notifications and duplicate completion attempts must not overwrite a
terminal result or create duplicate reruns. Rerun policy and the mapping of infrastructure failures
and cancellations to Test Observer's supported states need agreement with its owners.

Activities need explicit retry, timeout and heartbeat policies appropriate to each operation. A
timeout, failed activity or lost heartbeat does not prove that a Juju operation failed to mutate
state or has stopped settling. Before retrying a mutation or performing destructive cleanup,
reconcile the actual controller, model and backend state using stable run/resource identities.
Temporal replay cannot make an external side effect atomic.

Temporal durability does not guarantee that Test Observer or a backend is available. Retry transient
failures, retain enough state for recovery, and alert on exhausted retries or runs that cannot be
reconciled. A workflow must not report successful completion while required result publication has
failed. Operations that create an execution or mutate its results need verified idempotency or a
recovery protocol; the reporter proposal notes that execution creation is not inherently idempotent.
Test Observer creation and metadata writes can succeed separately, and events may append on retry;
deduplication and recovery must be established per operation rather than assumed. Do not delete or
acknowledge a pending rerun until its ownership handoff is recoverable.

### Resource and cleanup ownership

The run workflow coordinates cleanup, including recovery after worker or Temporal outages; backend
adapters query and cancel their jobs, and a Juju-aware executor or cleanup worker reconciles
controllers and models. The executor collects diagnostics before destroying resources where
possible. If the executor disappears, a separately runnable cleanup path must find the allocated
Testflinger job, Juju resources and any partial artifacts by durable identity. Backend job
completion, model destruction and artifact upload are separate operations and may each fail.

Define timeouts and escalation for cleanup and orphan discovery, including who can intervene and how
an operator safely resolves an unknown state. Capacity may be released after confirmed safe cleanup
even if Test Observer reporting is temporarily unavailable; durable finalization work must continue
independently. Conversely, an upload failure must not justify destroying evidence before the agreed
collection or escalation policy is satisfied.

### Logs and artifacts

The runner or Testflinger job is closest to the data and is the preferred place to collect and
upload JUnit, Juju logs and other artifacts directly to durable storage, then report references.
Today remote GitHub jobs upload logs to Swift, while local runner jobs use GitHub artifacts. The
Testflinger proposal suggests Swift plus a Testflinger artifact backup; neither is a requirement
settled here. The workflow tracks artifact availability and links rather than transferring logs
through Temporal. Backend-native logs may be the only evidence if provisioning fails or a runner
dies before upload.

The artifact contract, storage and retention, incremental upload, credentials, access controls and
redaction need design and validation. Preserve JUnit, stdout, generated bundles and Juju diagnostics
where available; collection needs an explicit log directory and in-process finalizers cannot survive
a hard kill. Report missing or partial logs honestly; failure to upload must not erase the test
outcome or fabricate a log link. Decide which artifacts are required for finalization and how to
represent an upload failure separately from the test verdict. Testflinger queue, cancellation,
artifact and credential semantics require verification; none are assumed to provide exactly-once
submission or complete logs.

## Migration and validation

1. Agree on the ownership boundary with the scheduler, reporter and Testflinger ADRs, including who
   may update Test Observer and how their changes are coordinated.
1. Introduce Temporal monitoring and finalization for a limited set of GitHub executions. Keep
   existing reporting compatible, but establish one finalization owner and avoid competing reruns.
1. Move admission for selected resource pools to the coordinator. During transition, ensure old and
   new dispatch paths cannot independently allocate the same capacity.
1. Add a Testflinger adapter and direct job execution without a GitHub manager workflow. Retire
   redundant scheduler-side reconciliation only after equivalent recovery is demonstrated.

Before rollout, exercise a real run and inject runner loss, GitHub cancellation, Testflinger
provisioning failure, lost callbacks, Temporal and worker outages, Test Observer outage and
uncertain dispatch responses. Inject failures around each external mutation and run a real
interrupted/resumed Juju test, including operations that continue after a timeout. Verify eventual
terminal state, no false pass, retained diagnostics, no duplicate jobs or reruns, and no capacity
reuse until cleanup is confirmed. Also test simultaneous dispatchers, one- and two-slot admission,
duplicate requests, replay, cancellation, stale leases and migration with old and new dispatchers
active.

There is no live validation of this Temporal/Testflinger design yet. The CI example's
[smoke run](https://github.com/canonical/charm-integration-testing/actions/runs/46958746166) reached
deployment and active/idle, and validated the neighbor endpoint, but skipped target validation. It
does not demonstrate full endpoint health or Temporal recovery.

## Consequences and open questions

- The new workflows and their workers extend the existing Temporal dependency and require
  monitoring, retention, upgrades, access control and recovery procedures.
- The scheduler, adapters, reporter and Test Observer need a shared execution identity and explicit
  idempotency and terminal-state semantics.
- Which service hosts the workflows and capacity coordinator, and how are capacity limits and
  ownership transferred from the current scheduler?
- How should cancellation, timed-out jobs, missing results and exhausted reporting retries appear in
  Test Observer? Can its current API safely enforce single-writer finalization?
- Which log store and upload mechanism work across both backends, and what survives abrupt host or
  network loss?
- How are queued and running backend jobs identified and reconciled after an ambiguous submit,
  especially where the backend offers no idempotency key?
- What durable identity and lookup protocol prevents duplicate attempts when Temporal history or
  backend job records expire, and how is ownership of a pending rerun transferred safely?
