# Run Charm QA batches on Testflinger DUTs

**Status**: Proposed.

This ADR defines the proposed Testflinger backend and agent-to-DUT execution contract.
[ADRs 0001/0002](https://github.com/canonical/charm-integration-testing/pull/1489) define catalogues
and planning; [ADR 0006](https://github.com/canonical/charm-integration-testing/pull/1469) owns
durable admission and lifecycle; [ADR 0004](https://github.com/canonical/charm-integration-testing/pull/1458)
defines reporting. These interfaces are not yet implemented.

Unqualified repository paths are in `canonical/charm-integration-testing`; `test_scheduler/` paths
are in `canonical/test-scheduler`, and Testflinger paths are in `canonical/testflinger`.

## Context and Problem Statement

Charm QA currently runs on GitHub runners, against pre-existing clouds or disposable local
Kubernetes/LXD. Testflinger adds machines acquired on demand, without holding a GitHub manager
runner for the duration.

A Testflinger agent picks up a queued job, provisions a machine (the DUT), runs
`test_data.test_cmds` on the **agent host**, uploads its `artifacts/` directory, and releases the
machine (`docs/reference/test-phases.rst`). Running the suite on the DUT therefore requires
explicit payload transfer and remote invocation.

## Decision Drivers

- A Testflinger job acquires a DUT once and executes a bounded batch of independent suite attempts.
- Execution uses accepted plans, pinned code and digest-verified declared inputs, not coordinator
  paths or mutable checkout state.
- Reuse local-mode setup (`mise run setup-k8s|setup-lxd|setup-s3`) and ADR 0004's
  CI-agnostic `charm-test-reporter`.
- Keep secrets out of plans, durable orchestration history, logs and public artifacts.
- Provisioning and backend lifecycle remain outside the test suite.

## Considered Options

1. **A Testflinger executor managed by Temporal** (chosen). One job runs its admitted batch on
   the DUT. Workers publish per-attempt evidence; Temporal owns reconciliation and Test Observer
   finalization.
1. **Reservation with an external driver.** Keep the Testflinger reservation open and have a
   separate runner drive the run over SSH. Rejected: it occupies a runner for the test duration and
   splits execution, logs and reporting across two systems.

## Decision Outcome

### Overview

```mermaid
sequenceDiagram
    autonumber
    participant SCHED as Temporal orchestration
    participant TF as Testflinger
    participant AGENT as agent host
    participant DUT as DUT
    participant STORE as Durable records and evidence
    participant TO as Test Observer
    SCHED->>SCHED: Persist plans, membership, claims and submission intent
    SCHED->>TF: Submit one correlated batch job
    TF-->>SCHED: job_id
    TF->>AGENT: dispatch job
    AGENT->>DUT: Provision distro and stage pinned payload securely
    DUT->>DUT: Verify inputs
    loop Each suite attempt, serial baseline
        DUT->>STORE: Persist provisioning intent before mutation
        STORE-->>DUT: Durable acknowledgement
        DUT->>DUT: Provision required services; run suite through mise
        DUT->>STORE: Results and artifact references
        DUT->>DUT: Confirm attempt cleanup before next attempt
        DUT->>STORE: Non-secret cleanup evidence
    end
    AGENT->>TF: Upload safe artifacts; complete job
    SCHED->>TF: Reconcile job and DUT lifecycle
    SCHED->>STORE: Reconcile individual attempt evidence
    SCHED->>SCHED: Release only proven-safe claims
    SCHED->>TO: Finalize each attempt; reconcile reruns
```

The diagram shows the successful path. Ambiguous submissions, missing evidence and interrupted
provisioning follow ADR 0006's reconciliation rules, not blind retries.

### Executor configuration

Testflinger is an executor, not an environment setup mode. This is an excerpt from
`catalogue.yaml`'s `executors` section:

```yaml
version: 1

executors:
  large-local:
    capacity: 2
    max-suites-per-job: 6
    backend:
      type: testflinger
      server-url: <testflinger-url>
      queue: <queue>
      template: jobs/local.yaml
```

Topologies can bind this executor to the separate `local-k8s` and `local-lxd` environment
configurations used on GitHub. A mixed CMR topology can require both on the same DUT.

The example permits two jobs, each accepting up to six ready compatible attempts. Six is neither
a minimum fill nor a concurrency guarantee; `max-suites-per-job` defaults to one. Baseline execution
is serial with verified cleanup. Parallel attempts require demonstrated isolation of Juju homes,
registrations, controllers, files, logging, shared tools and workloads. A failed cleanup blocks
unsafe reuse; job-shared services have separate ownership from per-attempt resources.

Temporal admits the entire batch before submission under ADR 0006. Testflinger queue availability
and search results do not replace that admission authority.

### Job definition

A Python renderer, exposed through a thin `mise` wrapper, creates native Testflinger YAML from the
executor recipe, admitted batch, saved `plan.yaml` and selected `provisioning.yaml`, pinned
implementation and declared input manifest. These are ADR 0002's two planning outputs, not a
combined execution-plan schema. The following is a job skeleton, not an executable implementation:

```yaml
job_queue: <executor.backend.queue>
tags:
  - charmqa
  - charmqa:batch:<batch-id>
global_timeout: 14400
output_timeout: 1800
provision_data:
  distro: noble
test_data:
  secrets:                              # Testflinger secret paths, never values
    UBUNTU_PRO_TOKEN: charmqa/ubuntu-pro
    SWIFT_OS_PASSWORD: charmqa/swift/password
    # ... remaining SWIFT_OS_* values
  test_cmds: |
    #!/bin/bash
    # Pinned agent-bootstrap script inlined by the proposed renderer.
```

Native template fields such as distro and timeouts belong to the executor recipe, not a new
provisioning or workflow language.

The caller records implementation and dependency pins as execution provenance, not fields in
`plan.yaml`. The executor stages and verifies that pinned implementation; the planner does not infer
its own implementation ref from a checkout. Reusing saved plans does not require rerunning their
original planner.

The adapter records stable batch submission intent before calling Testflinger and the observed
`job_id` as soon as known. A lost response requires correlated external discovery, not blind
resubmission. An empty non-terminal-job search is not proof that submission cannot still take
effect; uncertain outcomes follow ADR 0006's quarantine and recovery rules.

The agent obtains `job_id` from `testflinger.json` and constructs the backend URL using the configured
server. Every member retains its own TO identity and evidence, even when sharing that URL.

### Lifecycle callbacks and reporting

DUT workers submit per-attempt JUnit and caller-provided links through ADR 0004's reporter.
Logs and artifacts go to durable storage; non-secret resource receipts and cleanup evidence go to
ADR 0006's durable lifecycle records, not the reporter or TO metadata. Temporal reconciles that
evidence and is the single lifecycle/finalization owner; workers do not independently finish
Test Observer (TO) executions or request competing reruns.

An optional Testflinger webhook supplies backend lifecycle evidence, not a suite result or cleanup
proof. A batch cannot use one member's TO endpoint as the finalization destination for all members.
The Testflinger server restricts callback origins using `WEBHOOK_URL` and a server-wide
`WEBHOOK_AUTH`; any authenticated relay must respect that constraint. Missing or duplicate
callbacks are reconciled by the backend adapter.

### How `test_cmds` reach the DUT

Testflinger runs string-form `test_cmds` as a Bash script on the agent host; the device connector
adds `test_data.secrets` to its environment. The MAAS agent config supplies `DEVICE_IP`, and its
SSH key is trusted by deployed DUTs as the `ubuntu` user. The job ships no SSH key
(`device-connectors/src/testflinger_device_connectors/`,
`docs/how-to/administer-agent-hosts/deploy-testflinger-agent-host.rst`).

For this MAAS/SSH backend, every DUT command uses SSH explicitly. A proposed agent-bootstrap script
is inlined as one `test_cmds` script because Testflinger runs list entries in separate shells. It:

1. Reads `job_id` from the agent-generated `testflinger.json` and constructs the Testflinger job URL.
2. Authenticates the DUT against a trusted identity bound to its provisioning record before any
   transfer; an IP address is not proof of identity. Recovery must reacquire that binding through
   authenticated provisioning records and fail closed if it cannot be verified.
3. Transfers accepted plans, declared local charm/file-resource inputs and pinned implementation
   to `ubuntu@$DEVICE_IP`, with a manifest mapping input-relative paths to staged paths. Destinations
   must resolve beneath the attempt's staging root; reject absolute destinations, parent traversal
   and symlink escapes before transfer or archive extraction.
4. Verifies accepted plans, declared inputs, pinned implementation and dependency artifact
   identities on the DUT before use and again on resume, including exact commits for checkouts.
   Expected identities must come from an authenticated, immutable manifest bound to the batch's
   durable admission record. Verify against that record, not a replaceable manifest accompanying
   the payload; missing or mismatched identities fail closed. A matching path alone does not
   establish immutable artifact identity.
5. Resolves `env:` secret bindings inside the executor trust boundary. Testflinger secret paths
   under `test_data.secrets` are injected on the agent and bound to the submitting client ID
   (`docs/reference/secrets.rst`). Each attempt has an admitted secret-reference allowlist; only
   those values are forwarded securely to its isolated DUT execution context, never in command
   arguments. The trusted agent bootstrap alone accesses the job-wide secret environment; member
   code must not run there or access another member's credentials through processes or files.
   Runtime `environment.yaml` refers to private material without containing secret contents.
   Connection material must be recoverable through protected references if the worker is lost,
   not assumed to survive on its filesystem.
6. Starts the DUT entrypoint under a supervisor with job/attempt correlation, then streams safe
   output and collects per-attempt evidence and explicitly selected logs.

Coordinator-local paths, checkout state and environment variables are not DUT inputs. Secret
files use restrictive permissions and never enter `artifacts/`; Testflinger output masking does
not cover uploaded artifacts. The renderer must reject deprecated `{{` interpolation and
unexpected file/secret references. SSH loss or a bootstrap trap does not prove the supervised DUT
process stopped; cancellation must reach that process and be reconciled externally.

Normal and interrupted cleanup must stop credential-bearing member processes and verify removal of
attempt-private credential files and transient environment/process state on both the agent and DUT
before the next member starts. Any necessary job-private credentials stay isolated from members and
are removed before DUT reuse or release. The agent/device lifecycle must enforce sanitization or
quarantine and reimaging when verification fails; an entrypoint trap alone cannot enforce this backend
requirement. Executors that cannot enforce member isolation and verified cleanup must not batch.

### DUT execution, identity and recovery

The DUT invokes provisioning and suite operations through their `mise` entrypoints. Provisioning
consumes the selected `provisioning.yaml` and returns `environment.yaml` using the suite-owned
named-environment connection schema. The caller supplies `--target-environment` and, when needed,
`--neighbor-environment` to bind logical model roles to runtime contexts. The executor forwards
those bindings unchanged alongside `plan.yaml` and `environment.yaml`. Both cross-model and
cross-controller roles may share a context; execution still realizes the distinct models and
controllers required by the plan.
Runtime cloud names are outputs, not evidence that a reused DUT is clean.

Provisioning intents must be durable before side effects, with observed identifiers recorded as
soon as known, under ADR 0006. A post-provisioning receipt alone cannot recover a resource created
just before worker loss. Receipts identify actual job-shared and per-attempt resources and ownership,
not merely catalogue keys. Referenced shared remote infrastructure is not teardown-owned.

Check existing Juju registrations against intended resource/access, or isolate the registration or
fail explicitly. Missing local connection files do not authorize reprovisioning without safe
reconciliation. The adapter supplies separate per-member cleanup and backend-job termination
evidence: backend completion/cancellation does not prove all member resources are gone.

## Required changes

In this repository:

- A native Testflinger renderer and agent/DUT entrypoints implementing the contracts above.
- CI-independent artifact upload and per-attempt reporter evidence, retaining existing
  `mise run test:suite` compatibility. New planning/provisioning interfaces remain proposed.

In `canonical/test-scheduler`:

- A Testflinger adapter for submit, inspect and cancel, consuming ADR 0006's persisted plans,
  membership and admission grants rather than implementing a second scheduler or slot tracker.

Operational requirements:

- Testflinger `maas2` agents with `DEVICE_IP` configured and the agent SSH key trusted by MAAS.
- A scoped Testflinger client identity and executor-side access to required secrets and protected
  runtime material.
- DUT egress to GitHub, Snap Store, Charmhub, Test Observer and Swift.
- Safe evidence retention, optional authenticated callback routing, and execution/cleanup time
  budgets within the device-level `global_timeout`.

Authoritative recorded-plan execution requires caller/executor verification of the recorded
implementation and artifact identities, plus recorded-bundle deployment
([#1418](https://github.com/canonical/charm-integration-testing/issues/1418)); planning-only drafts
do not establish either. This backend does not require a pytest state-machine redesign or make
existing workflows batch-capable.

Before production rollout, exercise submission-response loss, worker loss during provisioning,
partial batches, cancellation/SSH loss, stale registrations, credential recovery and TO outages.
Also check DUT authentication, staging-path confinement, rejection of payload/manifest replacement
and secret isolation/sanitization on both agent and DUT. Verify both cleanup ownership and actual DUT
isolation; queue labels and machine size alone are not evidence that parallel execution is safe.

Concrete receipt storage/fencing, transport and protected-material retention mechanisms remain
implementation decisions subject to those checks. Multi-device execution and additional
architecture/GPU-specific executor recipes are follow-ups, not new slot types.

## Consequences

- Testflinger can host a complete execution batch without holding a GitHub manager runner.
- The backend adapter and DUT entrypoints need recoverable identities and evidence; jobs are not
  fire-and-forget from the lifecycle owner's perspective.
- Interrupted jobs may have only Testflinger output and require quarantine/manual recovery when
  safe external identification is unavailable.
- Backend debugging and timeouts differ from GitHub; existing maintainer CI remains independently
  usable on caller-owned infrastructure.
