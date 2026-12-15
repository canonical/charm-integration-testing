# Run Charm QA tests as fire-and-forget Testflinger jobs

**Status**: Proposed.

Numbered after the test-scheduler ADRs 0000-0003 and this repo's
[`adr/0004-charm-test-reporter.md`](https://github.com/canonical/charm-integration-testing/pull/1458).

Unqualified repository paths are in `canonical/charm-integration-testing`; `test_scheduler/` paths
are in `canonical/test-scheduler`, and Testflinger paths are in `canonical/testflinger`.

## Context and Problem Statement

Charm QA test runs target environment slots declared in a static catalogue. The scheduler picks a
slot and dispatches `.github/workflows/charm-testing.yaml` with `target_environment`; every slot is
backed by a *pre-existing* substrate (Kubernetes, OpenStack or LXD credentials) or by disposable
local k8s/LXD on a GitHub runner (`static/environments.yaml`, `setup-mode: remote|local`). There is
no way to run a test on a machine *provisioned on demand* by an external fleet manager.

Testflinger is such a fleet manager. A job submitted to a queue is picked up by an agent, which
provisions a bare machine (the DUT), runs the job's `test_data.test_cmds`, uploads its `artifacts/`
directory, and releases the machine when the job ends (`docs/reference/test-phases.rst`). The job
can therefore cover the full run, including substrate setup, tests, logs and reporting.

## Decision Drivers

- The scheduler submits a run and moves on; no runner or long-lived Temporal activity is held.
- The job definition is self-contained: everything the run needs (code ref, resolved plan, execution
  ID, secret references) is in the submitted job, and the job reports its own outcome.
- Reuse local-mode setup (`mise run setup-k8s|setup-lxd|setup-s3`) and ADR 0004's
  CI-agnostic `charm-test-reporter`.
- Credentials never appear in the job definition or job logs.
- No change to the Python test suite.

## Considered Options

1. **Fire-and-forget, self-contained Testflinger job submitted by the scheduler** (chosen). The
   scheduler renders and submits one job per run and records the job ID; the job runs the whole
   test on the DUT and reports to Test Observer (TO).
1. **Reservation with an external driver.** Keep the Testflinger reservation open and have a
   separate runner drive the run over SSH. Rejected: it occupies a runner for the test duration and
   splits execution, logs and reporting across two systems.

## Decision Outcome

### Overview

```mermaid
sequenceDiagram
    autonumber
    participant SCHED as test-scheduler
    participant TF as Testflinger
    participant AGENT as agent host
    participant DUT as DUT (fresh box)
    participant TO as Test Observer
    participant SWIFT as Swift

    SCHED->>SCHED: plan run (run-plan.yaml)
    SCHED->>TF: submit job (test_cmds payload)
    TF-->>SCHED: job_id (scheduler is done)
    TF->>AGENT: dispatch job
    AGENT->>DUT: provision (distro)
    AGENT->>DUT: copy payload + secrets, run entrypoint
    DUT->>TO: start (ci_link = job URL), events
    DUT->>DUT: set up substrate, run pytest
    DUT->>SWIFT: upload logs
    DUT->>TO: report JUnit + links, finish, rerun on failure
    AGENT->>TF: upload artifacts/, release box
```

The scheduler plans, submits and tracks capacity; the job runs and reports the test. A periodic
reconciler handles jobs that end before reporting.

### Testflinger slots and capacity

Testflinger capacity is still modelled as **environment slots**, so topology selection, features and
`--environment` planning (ADR 0004) keep working. A slot gains `setup-mode: testflinger` and a
`testflinger:` block, and the scheduler dispatches it to Testflinger instead of GitHub Actions.

```yaml
testflinger-k8s: &testflinger-k8s
  platform: kubernetes          # until deprecated field removal (#1414)
  setup-mode: testflinger
  cloud: local-k8s              # same cloud names as the local slots
  arch: amd64
  features: [k8s-api, lxd-api, s3-api, arch=amd64]
  cmr-slot-sharing: required
  testflinger:
    job-queue: <queue>          # queue served by the Charm QA agents
    server-url: <testflinger-url>
    distro: noble               # provision_data.distro
    max-in-flight: 4            # non-terminal jobs allowed for this slot
    global-timeout: 14400
    output-timeout: 1800
testflinger-lxd:
  <<: *testflinger-k8s
  platform: machine
  cloud: localhost
```

The DUT hosts both substrates and CMR roles (`cmr-slot-sharing: required`), like the local runner
slots (`static/environments.yaml`). Separate k8s and LXD slots are needed because each run carries
one `platform` and `cloud`.

**Capacity:** Testflinger queues jobs until an agent is free. The scheduler uses the search API
(`docs/how-to/search-job.rst`) to count non-terminal jobs tagged for a slot and submits up to
`max-in-flight`. Static slots retain their current busy tracking.

### Job definition

A new `mise` task in this repository, `testflinger:render-job`, renders the job from the run's
inputs. Per ADR 0004, `test-scheduler` imports nothing from this repository and invokes the task in
its cloned checkout; it then submits the result with `testflinger-cli submit` (or the API) using the
Charm QA Testflinger client ID/secret, and stores the returned `job_id`.

```yaml
job_queue: <slot.testflinger.job-queue>
tags:
  - charmqa
  - charmqa:env:testflinger-k8s
  - charmqa:execution:<execution_id>
  - charmqa:to:<production|staging>
global_timeout: 14400
output_timeout: 1800
job_status_webhook: <test-observer-api>/v1/test-executions/<execution_id>/status_update
provision_data:
  distro: noble
test_data:
  secrets:                              # Testflinger secret paths, never values
    TEST_OBSERVER_TOKEN: charmqa/test-observer/<production|staging>
    UBUNTU_PRO_TOKEN: charmqa/ubuntu-pro
    SWIFT_OS_PASSWORD: charmqa/swift/password
    # ... remaining SWIFT_OS_* values
  test_cmds: |
    #!/bin/bash
    # scripts/testflinger/agent-bootstrap.sh at CIT_REF, inlined by
    # `mise run testflinger:render-job` with its rendered values filled in.
    # See "How test_cmds reach the DUT" below for the full script.
```

The scheduler submits the complete job definition. Testflinger dispatches it to an agent and writes
the definition to `testflinger.json` in the job directory. `test_cmds` bootstraps the DUT run using
the embedded `run-plan.yaml`, execution ID, API URL and pinned `CIT_REF`; it does not fetch another
job from the scheduler. The DUT clones the repo at that ref, so planning and execution stay aligned.

The agent also reads `job_id` from `testflinger.json` and combines it with the slot's Testflinger
`server-url` to form the TO `ci_link`. Secrets are referenced by path under `test_data.secrets` (the
only supported location) and injected into the test command's environment; they are bound to the
submitting client ID, so Charm QA needs a team-shared client ID
(`docs/reference/secrets.rst`).

### Test Observer webhook

Testflinger sends lifecycle events to `job_status_webhook`; Test Observer records them and sets
`resource_url` from `job_start`. Its `PUT` replaces the execution's event list, so the entrypoint
does not post custom lifecycle events. The webhook does not upload JUnit, set the final test result
or request reruns; `charm-test-reporter` does those.

The Testflinger server forwards only URLs matching its configured `WEBHOOK_URL` origin and uses
one server-wide `WEBHOOK_AUTH` token. Supporting staging and production therefore needs separate
webhook configurations or a same-origin relay. The scheduler reconciler handles missing callbacks
and unfinished executions.

### How `test_cmds` reach the DUT

Testflinger runs string-form `test_cmds` as a Bash script on the agent host; the device connector
adds `test_data.secrets` to its environment. The MAAS agent config supplies `DEVICE_IP`, and its
SSH key is trusted by deployed DUTs as the `ubuntu` user. The job ships no SSH key
(`device-connectors/src/testflinger_device_connectors/`,
`docs/how-to/administer-agent-hosts/deploy-testflinger-agent-host.rst`).

Every DUT command must use SSH explicitly. `testflinger:render-job` inlines a single shell script
from `scripts/testflinger/agent-bootstrap.sh` because Testflinger runs list entries in separate
shells. The script:

1. Reads `job_id` from the agent-generated `testflinger.json` and constructs the Testflinger job URL.
2. Decodes the embedded run plan on the agent and transfers it, along with non-secret run metadata,
   to `ubuntu@$DEVICE_IP`.
3. Sends named secret values over SSH stdin into a `umask 077` file; secrets are never placed in
   command arguments or printed.
4. Fetches the pinned repo commit on the DUT, then starts
   `scripts/testflinger/entrypoint.sh` with `systemd-run`. A transient unit survives an SSH drop.
5. Streams the DUT's `run.log` to Testflinger to keep `output_timeout` alive. On completion, it
   returns the entrypoint's `exit-status` and copies logs into `artifacts/`; Testflinger archives
   that directory and releases the DUT.

The script has an `EXIT` trap to collect logs, a `TERM` handler for Testflinger's global timeout,
and rejects rendered commands containing `{{` because the device connector treats those as
deprecated template expressions. It must not print secrets: Testflinger masks secrets in command
output, but not in uploaded artifacts.

### The entrypoint

`scripts/testflinger/entrypoint.sh` runs local-mode substrate setup, claims the TO execution, runs
`pytest --spec run-plan.yaml --locked`, uploads logs to Swift, and reports JUnit and links through
`charm-test-reporter`. It sources and deletes `secrets.env`; its `EXIT` trap writes the final
`exit-status` after best-effort log collection and reporting. The test timeout is below
`global_timeout` to leave time for reporting.

Swift remains the primary log store; Testflinger's `artifacts/` archive is a backup. Testflinger's
`job_end` event does not reliably represent pytest's result, so the entrypoint must finish the TO
execution from JUnit before the job ends (see "Test Observer webhook").

### Failures the job cannot report

Provisioning failures, agent loss or a global timeout can prevent the entrypoint from reporting.
The scheduler periodically checks terminal jobs by execution tag and marks any unfinished TO
execution failed, then requests a rerun. This also covers missed webhooks. Duplicate submissions
are prevented by checking for a non-terminal job with the same execution tag.

## Required changes

In this repository:

- `static/environments.yaml`: add `testflinger-k8s`/`testflinger-lxd` slots with the `testflinger:`
  block.
- `mise-tasks/get-environment-info`: accept `setup-mode: testflinger` and validate the block.
- `mise-tasks/testflinger/render-job` (new): render the job YAML from `run-plan.yaml`, execution ID,
  TO environment, slot and `CIT_REF`, inlining `scripts/testflinger/agent-bootstrap.sh` as
  `test_cmds`; reject output containing `{{` or any secret value; no network calls, unit-tested.
- `scripts/testflinger/agent-bootstrap.sh` (new): the agent-side `test_cmds` script above;
  shellcheck-linted, using only `ssh`, `tar`, `base64`, `python3` and bash builtins on the agent.
- `scripts/testflinger/entrypoint.sh` (new): the DUT entrypoint above, built on existing `mise`
  tasks and `charm-test-reporter`, with no GitHub-specific logic; writes `exit-status` last.
- Swift upload as a `mise` task usable outside GitHub Actions (today `.github/actions/swift/upload`),
  shared by the workflow and the entrypoint.

In `canonical/test-scheduler`:

- A Testflinger dispatch path selected by `setup-mode: testflinger`: plan, render via `mise`, submit,
  record `job_id`.
- The `max-in-flight` capacity check through the Testflinger search API.
- Reconciliation of terminal jobs whose TO execution is not `COMPLETED`.
- `CHARM_QA_ENVIRONMENTS` entries for the Testflinger slots and their topologies
  (`test_scheduler/charm_qa/dispatcher.py:23-46`).

Operational requirements:

- Testflinger `maas2` agents with `DEVICE_IP` configured and the agent SSH key trusted by MAAS.
- A team-shared Testflinger client ID with TO, Ubuntu Pro and Swift secrets.
- DUT egress to GitHub, Snap Store, Charmhub, Test Observer and Swift.
- A webhook configuration compatible with the selected TO environment, and an appropriate
  device-level `global_timeout`.

Dependencies: ADR 0004's `charm-test-reporter` and `pytest --spec … --locked` must land first; the
entrypoint does not re-implement the `.github/actions/test-observer/*` actions.

Follow-ups, not part of this ADR:

- Cross-cloud topologies (one controller across several boxes) via Testflinger multi-device jobs.
- Architecture- or GPU-specific queues as slot `features`.

## Consequences

- The scheduler needs a new dispatch path, capacity check and reconciler.
- Runs that die before reporting are recorded only when reconciliation runs and may have no logs
  beyond Testflinger's job output.
- Debugging is through the linked Testflinger job; there is no interactive debug session.
