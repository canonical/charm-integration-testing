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

### Responsibilities

| Component                       | Responsibility                                                                                                                                        |
| ------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------- |
| Scheduler                       | Discover eligible work and hand each attempt durably to Temporal.                                                                                     |
| Temporal                        | Sole lifecycle owner: coordinate planning, admission, dispatch, monitoring and cleanup; fenced single writer for per-attempt finalization and reruns. |
| GitHub and Testflinger adapters | Submit, inspect and cancel jobs. Workers execute attempts, produce evidence and may upload artifacts.                                                 |
| Suite and provisioner           | Own their respective schemas and operations; the suite owns its planner and runtime connection model, which the provisioner emits.                    |
| Test Observer                   | Record results; it is not the capacity authority.                                                                                                     |

A neutral integration layer composes the suite and provisioner without the suite provisioning
infrastructure or the provisioner depending on the suite planner or pytest. Native workflows compose
these operations; there is no new workflow engine or step DSL. The
[reporter](https://github.com/canonical/charm-integration-testing/pull/1458) and
[external reporting](https://github.com/canonical/charm-integration-testing/pull/1490) ADRs define
reporting interfaces.

### Attempt lifecycle

A job can execute multiple attempts; each retains a separate lifecycle. The diagram shows the
conceptual flow, not new Test Observer statuses:

```mermaid
flowchart LR
    Q["Queued / planning"] --> R["Reserved"]
    R --> P["Provisioning"] --> E["Running"]
    E --> C["Collect / reconcile"]
    P -->|Interrupted| C
    C -->|Safe to clean| K["Cleanup"] -->|Confirmed safe| A["Release eligible claims"]
    C -->|Known outcome| F["Finalize reporting"] -->|Reported| T["Terminal result"]
    C -->|Uncertain| U["Unknown / escalate"] -->|Recoverable| C
```

Temporal persists plans and membership, atomically admits the batch, dispatches one job and
reconciles each member. It waits durably for events or uses short polling activities and timers,
without holding an activity for the test. A backend terminal state is neither a test verdict nor
proof of cleanup; reporting and safe capacity release proceed independently.

- A retry or resume keeps the stable workflow and execution identity; an intentional rerun gets a
  new attempt identity. Duplicate submissions must not create duplicate runs. Before rollout,
  durable deduplication must cover the supported retry and rerun horizon beyond Temporal history
  retention. Record, lookup and retention remain open.
- Queued cancellation removes the request without dispatch; running cancellation requests backend
  cancellation and proceeds through reconciliation and cleanup. Use controlled cancellation: forced
  workflow termination can bypass cleanup and requires an independent recovery path.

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

One durable authority atomically reserves **all claims before dispatch**: one executor permit per
job and one permit per attempt for each distinct capacity-limited environment. Two CMR roles using
the same environment cost one permit per attempt; a batch of N such attempts costs N environment
permits and one executor permit. A Temporal task queue or worker limit is not a reservation.

The authority and fencing cover every supported managed-resource path, including manual dispatch,
across scheduler instances and Test Observer environments sharing resources. Restrict managed
credentials to admitted executors and use a documented fair, non-starving policy. Caller-owned
unmanaged infrastructure can still use the standalone suite without Temporal; unrelated
administrative access cannot be assumed to obey these limits.

### Batch execution

`max-suites-per-job` is an immutable membership ceiling, not a concurrency promise. Do not wait
solely to fill a batch. Persist compatible members, attempt identities and plan digests before
submitting the single job. The executor recipe chooses order: serial attempts with verified cleanup
are the safe baseline. Parallel attempts require demonstrated backend isolation of Juju homes,
clouds, controllers, files, logging, tools and workloads; current GitHub and Testflinger templates
are not assumed to provide it.

- Members retain their own suite and provisioning plans, results, diagnostics, finalization and
  rerun identities. Track started, unstarted, completed and uncertain members separately; one
  member's failure does not automatically fail its siblings.
- Stop or skip a member only with executor acknowledgement. If only whole-job cancellation is
  available, reconcile all affected members. Release an unstarted member's claim only when it cannot
  start.
- Release member environment claims only after their resources are confirmed clean. Release the
  executor permit only after the job safely ends and is cleaned up.

### Recovery and cleanup

External calls can succeed even when responses are lost; Temporal replay cannot make them atomic.

- **Before mutation:** persist stable attempt, job and operation identities, intended resource
  identities and ownership before submission or provisioning. Record observed IDs as soon as known.
  Non-secret durable receipts identify concrete instances, role/API bindings, job/attempt
  association and cleanup ownership, distinguishing job-shared and per-attempt resources.
- **Uncertain outcomes:** reconcile missing receipts and actual backend, controller and model state
  before retry, resubmission, reprovisioning or destructive cleanup. A timeout, failed activity or
  lost heartbeat does not prove an operation stopped or failed to mutate. Use operation-specific
  retry, timeout and heartbeat policies. Quarantine capacity and escalate if ownership,
  deduplication or safe cleanup cannot be established.
- **Safe release:** claims survive restarts and release idempotently. Fencing prevents reuse while
  an old job can mutate resources; lease expiry alone is not proof of safety. A separately runnable
  recovery path must locate orphaned jobs and resources, reacquire private connection material
  through protected references and reconcile actual state. Missing local files do not justify
  reprovisioning.
- **Ownership:** clean up only explicitly owned resources and collect diagnostics first where
  possible. Using a shared remote substrate does not confer ownership. A matching Juju cloud
  registration name proves neither instance nor ownership: verify infrastructure and access, isolate
  the registration, or fail. Do not discard evidence after an upload failure before collection or
  escalation.
- **Finalization:** late notifications or duplicate completion must not overwrite a terminal result
  or create duplicate reruns. Retry transient reporting failures, alert on exhausted recovery and
  never report success with required results missing. Reporting retries continue after clean
  capacity is released. Unreconciled outcomes stay unknown for operator intervention; Temporal
  retains finalization responsibility after recovery.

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
