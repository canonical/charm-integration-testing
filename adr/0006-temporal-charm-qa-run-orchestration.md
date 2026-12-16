# Orchestrate Charm QA runs with Temporal

**Status**: Proposed.

This proposal complements the
[charm-test-reporter ADR](https://github.com/canonical/charm-integration-testing/pull/1458) and
[Testflinger environment ADR](https://github.com/canonical/charm-integration-testing/pull/1488), as
well as the scheduler's
[environment and planning ADRs](https://github.com/canonical/charm-integration-testing/pull/1489).
These proposals are not yet accepted.

## Context and problem

Charm QA uses `test-scheduler` to select environments and dispatch
[`charm-testing.yaml`](../.github/workflows/charm-testing.yaml). The workflow marks a supplied Test
Observer execution in progress, runs the test, publishes results and logs, and marks it completed.
These steps depend on the GitHub job reaching them. For example, cancellation skips several
collection and reporting steps, and a lost runner cannot run its final steps at all. An execution
can be left unfinished even though its backend job has ended.

The scheduler already has a Temporal dispatcher workflow, but currently determines busy environments
from active GitHub workflow run names. We want one lifecycle and capacity owner across backends,
without requiring a GitHub workflow to stay alive to manage a Testflinger job.

## Decision drivers

- Give each admitted execution a terminal Test Observer outcome, including infrastructure failure,
  interruption and cancellation, once its outcome is reconciled and reporting is available.
- Limit concurrent runs against the actual shared environments and resources, including
  multi-environment topologies, independently of GitHub runner names.
- Allow GitHub Actions and Testflinger to execute runs without making either the lifecycle owner.
- Preserve test results and diagnostics without putting logs or secrets in Temporal workflow
  history.
- Recover safely from worker restarts, duplicate messages and uncertain external operations.

## Considered options

1. **Temporal owns each attempt and coordinates admission** (proposed). Durable workflows track
   attempts and backend jobs, coordinate capacity and reconcile results.
1. **Keep the scheduler and each backend responsible for reconciliation.** This avoids additional
   orchestration but duplicates lifecycle, recovery and admission behavior as backends are added.
1. **Use GitHub Actions as the manager for every backend.** This retains existing tooling but ties
   Testflinger and future backends to a long-lived GitHub run and its failure modes.

## Proposed decision

### Ownership and run lifecycle

The scheduler discovers eligible work and durably hands each attempt to Temporal. Temporal owns
planning coordination, admission, backend dispatch, monitoring, cleanup coordination and per-attempt
finalization. A backend job may execute multiple attempts; job and attempt lifecycles remain
distinct. Test Observer records results; it is not the capacity authority.

Each attempt has a stable workflow and execution identity. Duplicate submissions must not create
duplicate runs, including after workflow history expires. A retry or resume must not accidentally
create a fresh attempt; an intentional rerun gets a new attempt identity. Before rollout, durable
deduplication must cover the supported retry and rerun horizon beyond Temporal history retention;
its record, lookup and retention mechanisms remain to be designed.

Temporal persists accepted plans and batch membership, atomically admits the batch, dispatches one
backend job, and reconciles each member through cleanup and finalization. It waits durably for
events or uses short polling activities and timers, without holding an activity for the test.

GitHub and Testflinger adapters submit, inspect and cancel backend jobs. Workers produce per-attempt
evidence and may publish artifacts; Temporal is the fenced single lifecycle and Test Observer
finalization writer, including rerun reconciliation. The
[reporter ADR](https://github.com/canonical/charm-integration-testing/pull/1458) and
[external reporting ADR](https://github.com/canonical/charm-integration-testing/pull/1490) cover
reporting interfaces. A backend terminal state alone does not establish a test verdict.

The lifecycle must represent at least **queued/planning**, **reserved**, **provisioning**,
**running**, **collecting/finalizing**, and **terminal** (including cancellation), plus an explicit
**reconciling/unknown** state for uncertain external operations. These are conceptual states, not
new Test Observer statuses. A queued cancellation removes the request without dispatch; a running
cancellation requests backend cancellation and proceeds through reconciliation and cleanup.
Terminating a Temporal workflow can bypass its cleanup: operational policy must use a controlled
cancellation and provide an independent recovery path for forced termination.

The suite owns its schemas, planner and runtime connection model; the provisioner owns provisioning
schemas and operations and emits the suite-owned connection model. A neutral integration layer
composes them without making the suite provision infrastructure or the provisioner depend on the
suite planner or pytest. Native workflows compose these operations; there is no new workflow engine
or step DSL. Standalone suite use remains available without Temporal.

### Planning and intake boundary

Temporal invokes the executor-independent planner with `spec.yaml` and offered `provisioning.yaml`;
it produces suite `plan.yaml` and selected `provisioning.yaml` together. The provisioner consumes
the selected provisioning and emits `environment.yaml` connections for the suite to use with its
plan. The [scheduler planning ADR](https://github.com/canonical/charm-integration-testing/pull/1489)
defines these outputs. Bundles remain the authority for deployment facts.

Persist the input spec, offered provisioning and both accepted outputs per attempt before dispatch.
Separately persist orchestration bookkeeping: the topology/catalogue snapshot, execution provenance,
artifact digests, batch membership and admission, operation and resource state. The caller selects,
records and verifies pinned suite, provisioner and dependency identities outside the plan. Reusing
saved outputs requires the same execution implementations and dependencies; regenerating them also
requires the original planner identity. A schema version denotes compatibility, not an
implementation pin. Provenance encoding remains open.

Store sensitive snapshots outside Temporal history, retaining protected references and digests.
Recover the same two outputs after a retry rather than silently resolving them again. Planning need
not hold a reservation, but admission and execution must verify the allocation still satisfies its
assumptions; stale configurations fail closed for an explicit replan or new attempt.

Busy compatible capacity means wait, not unschedulable; preserve priority and age. Candidate
rejection is not a failed test. Distinguish invalid inputs, retryable failures and exhausted
candidates, and preserve pending reruns until their ownership handoff is recoverable. Test Observer
creation and metadata writes can succeed separately, so activity retries alone do not ensure
idempotency.

### Catalogue and admission

The [scheduler ADR](https://github.com/canonical/charm-integration-testing/pull/1489) defines the
environment, executor and directed-topology sections of `catalogue.yaml`. Admission uses their
canonical resource identities and pinned revisions, not GitHub runner names. A topology tuple
identifies an allowed combination, not a lock. Each constrained remote resource has one
authoritative environment entry. Reject duplicate tuples, missing references and known aliases;
physical aliasing may not always be discoverable. A catalogue key is not a runtime instance ID.

A single durable reservation authority must atomically acquire all claims before external dispatch:
one executor permit per job, plus one permit per suite attempt for each distinct capacity-limited
environment it uses. Both CMR roles using the same environment cost one environment permit for that
attempt, not one per model. A batch of N attempts sharing that environment consumes N environment
permits and one executor permit. A Temporal task queue or worker limit is not a resource
reservation.

The authority and fencing cover all supported managed-resource paths, including manual dispatch,
across scheduler instances and Test Observer environments sharing resources. Restrict managed
credentials to admitted executors. The standalone suite remains usable on caller-owned unmanaged
infrastructure; unrelated administrative access cannot be assumed to obey these limits. Use a
documented fair, non-starving policy.

### Batch execution

`max-suites-per-job` limits immutable membership, not concurrency. Admit ready compatible attempts
up to that limit without waiting solely to fill a batch. Persist the batch membership, attempt
identities and plan digests before submitting its single backend job. The executor recipe chooses
execution order. The safe baseline is serial attempts with verified cleanup; parallel attempts
require demonstrated isolation of Juju homes, clouds, controllers, files, logging, tools and
workloads on that backend. No existing GitHub or Testflinger template is assumed to provide it.

Each member retains its own suite and provisioning plans, results, diagnostics, finalization and
rerun identity. A failed member does not automatically fail its siblings. Track started, unstarted,
completed and uncertain members separately. Stop or skip a member only with executor
acknowledgement; if the backend can cancel only a whole job, reconcile every affected member.
Release an unstarted member's claim only when it cannot start. Release a member's environment claims
only after its resources are confirmed clean, and the executor permit only after the job safely ends
and is cleaned up.

### Failures, retries and finalization

External calls can succeed even if their response is lost. Persist stable attempt, job and operation
identities and intended resource identities and ownership before submission or provisioning; record
observed IDs as soon as known. Reconcile a missing receipt or ambiguous outcome before retrying,
resubmitting or reprovisioning. If ownership, deduplication or safe cleanup cannot be established,
quarantine capacity and escalate. Late notifications and duplicate completion attempts must not
overwrite a terminal result or create duplicate reruns.

Activities need explicit retry, timeout and heartbeat policies appropriate to each operation. A
timeout, failed activity or lost heartbeat does not prove that a Juju operation failed to mutate
state or has stopped settling. Before retrying a mutation or performing destructive cleanup,
reconcile the actual controller, model and backend state using stable run/resource identities.
Temporal replay cannot make an external side effect atomic.

Claims must survive restarts and release idempotently; fencing prevents competing owners from
reusing them while an old job can still mutate resources. Lease expiry alone is not proof of safety.
Retry transient reporting failures and alert when recovery is exhausted; never report success while
required results are missing. Reporting retries continue independently after clean capacity is
released. Unreconciled outcomes remain unknown for operator intervention rather than being reported
as terminal test results; Temporal retains finalization responsibility after recovery.

### Resource and cleanup ownership

Temporal coordinates cleanup, including recovery after outages. Non-secret durable receipts identify
concrete instances, role/API bindings, job/attempt association and cleanup ownership. Job-shared
services and per-attempt resources are distinct. A matching Juju cloud registration name does not
prove ownership: verify the intended infrastructure and access, isolate the registration, or fail.

Collect diagnostics before destroying explicitly owned resources where possible; use of a shared
remote substrate does not confer ownership. A separately runnable recovery path must locate orphaned
jobs and resources, reacquire private connection material through protected references and reconcile
actual state. A missing local file is not grounds to reprovision. Define operator escalation for
unknown outcomes; an upload failure must not discard evidence before collection or escalation.

### Execution and staging

Testflinger runs the provisioner, suite and Juju on its DUT; the
[Testflinger ADR](https://github.com/canonical/charm-integration-testing/pull/1488) describes the
agent/DUT handoff. GitHub may execute directly on its runner. Neither backend is the lifecycle
owner.

Stage the accepted outputs and declared immutable file artifacts to the execution host, verify their
digests and the pinned execution implementation and dependencies, and map relative input references
to staged paths. Coordinator paths, environment variables, kubeconfigs and checkout files are not
automatically available on a runner or DUT. Resolve `env:` references at the executor trust
boundary; securely transfer only necessary secrets from a Testflinger agent to its DUT. Restrict
reference provenance and permitted file paths. Never put secret values or full sensitive
configuration into Temporal history, logs or public artifacts. Storage and transport mechanisms
remain open.

### Logs and artifacts

Workers collect JUnit, logs and other available artifacts directly to durable storage and report
references, not log streams through Temporal. Report missing or partial logs honestly; a failed
upload must not erase the test outcome or fabricate a link. Storage, retention and which artifacts
are required for finalization remain open.

## Migration and validation

Start by moving planning into a Temporal activity in shadow mode, retaining the existing execution
path. Before a lock governs execution, implement recorded-bundle deployment
([#1418](https://github.com/canonical/charm-integration-testing/issues/1418)) and verify the pinned
execution implementations, dependencies and artifacts. No state-machine overhaul is needed for
shadow planning.

Before migrating admission, map old slots to environment capacities and ensure old and new paths
share the authority or fence the old path before enabling the new one. Likewise, fence the former
finalizer per execution before Temporal takes ownership, so late worker results cannot finalize it.
Batching and Testflinger execution are not yet implemented; enable them only after their recovery
and isolation requirements are met.

Before rollout, validate real interrupted and resumed Juju runs and inject failures around external
mutations, reporting, cancellation and host loss. Exercise concurrent dispatch, atomic multi-member
admission, partial batch startup, missing receipts and rerun handoff. Verify terminal outcomes,
preserved diagnostics, no duplicate jobs or reruns, and no capacity reuse before safe cleanup.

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
- How are reservation authority, fencing, durable intent and receipts implemented, and how does an
  operator safely recover a backend that cannot identify an ambiguous operation?
- How should cancellation, timed-out jobs, missing results and exhausted reporting retries appear in
  Test Observer? Can its current API safely enforce single-writer finalization?
- Which log and artifact stores, transport and protected connection references work across both
  backends, and what survives abrupt host or network loss?
- How are queued and running backend jobs identified and reconciled after an ambiguous submit,
  especially where the backend offers no idempotency key?
- What durable identity and lookup protocol prevents duplicate attempts when Temporal history or
  backend job records expire, and how is ownership of a pending rerun transferred safely?
