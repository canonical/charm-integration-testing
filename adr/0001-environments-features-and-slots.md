# Environments, Executors, and Topologies

**Status**: Proposed. This records intended architecture, not current implementation.
[canonical/test-scheduler ADR 0000](https://github.com/canonical/test-scheduler/blob/0d78f00cf0b3c39a56bd6f107354732667b5f7c4/adr/0000-charm-qa-topologies.md)
remains the historical decision; this ADR supersedes its named-environment capacity and
topology-matching assumptions.

## Context

The historical canonical/test-scheduler ADR 0000 uses named environments as both infrastructure and
one-at-a-time capacity. That does not fit per-job local infrastructure, shared remote capacity, or
cross-model runs whose roles may use the same provisioned environment. Numbered environment names
encode capacity as inventory and duplicate topology configuration.

## Decision

Use one versioned `catalogue.yaml` with three sections:

- **Environments** identify a provisioner-owned recipe and optionally cap concurrent
  `SUITE-ATTEMPT`s. A catalogue key describes a resource type, not a concrete instance.
- **Executors** identify a backend and its configuration, optionally cap concurrent `JOB`s, and set
  `max-suites-per-job` (default `1`).
- **Topologies** are an anonymous allowlist of exact, directed `{executor, target, neighbor?}`
  tuples. Omitting `neighbor` means a single-model run. There are no pools, profiles, named slots,
  numbered slots, or wildcard matches.

Ownership follows those boundaries: the environment provisioner owns validated nested provisioning
recipes; the planner translates recipe fields to explicit builder inputs and owns deployment
requirements; backend adapters own executor fields; the scheduler owns composite references, the
exact topology allowlist, and admission. Capabilities are not duplicated as topology flags.

The following `catalogue.yaml` is representative, not an implemented schema. Its version denotes
schema compatibility, not a package version or reproducibility. Recipes are inline; there is no
separate recipe catalogue. The example abbreviates existing proxy, bootstrap, logging, and remote
S3 configuration; it is not a migration recipe that removes it.

```yaml
version: 1
executors:
  github-local:
    capacity: 5
    backend: &github
      type: github
      repository: canonical/charm-integration-testing
      workflow: execute.yaml
      ref: '<commit>'
      inputs: {runner-profile: github-hosted-local}
  private-github:
    backend:
      <<: *github
      inputs: {runner-profile: ps7-private-endpoint-runners}
  large-local:
    capacity: 2
    max-suites-per-job: 6
    backend: {type: testflinger, queue: large-amd64, template: jobs/local.yaml}

environments:
  local-k8s:
    provisioning:
      arch: amd64
      k8s: {mode: local}
      s3: {mode: local}
  local-lxd:
    provisioning:
      arch: amd64
      lxd: {mode: local}
      s3: {mode: local}
  ps7-lxd:
    capacity: 10
    provisioning:
      arch: amd64
      lxd: {mode: remote, config: 'env:PROD_PS7_LXD'}
  ps7-k8s:
    capacity: 10
    provisioning:
      arch: amd64
      k8s: {mode: remote, kubeconfig: 'env:PROD_PS7_KUBECONFIG'}

topologies:
  - {executor: github-local, target: local-k8s}
  - {executor: github-local, target: local-lxd}
  - {executor: github-local, target: local-k8s, neighbor: local-k8s}
  - {executor: github-local, target: local-k8s, neighbor: local-lxd}
  - {executor: github-local, target: local-lxd, neighbor: local-k8s}
  - {executor: github-local, target: local-lxd, neighbor: local-lxd}
  - {executor: private-github, target: ps7-lxd, neighbor: ps7-k8s}
  - {executor: large-local, target: local-k8s}
```

The local recipes offer either Kubernetes or LXD, and both offer S3. They have no global environment
cap because they create per-job instances. This separation is catalogue configuration, not a
general rule that API capabilities are mutually exclusive. Provisioning a service's own
prerequisites is the provisioner's responsibility. The local GitHub executor budget of five is policy, not a physical inventory of
five runners. A GitHub executor's workflow, ref, and runner profile are part of its configured
recipe. These are proposed configurations, not existing executor implementations.

Tuple direction matters: target and neighbor are not interchangeable. For example, allowing
`(executor, k8s, lxd)` does not allow `(executor, lxd, k8s)`. Every runnable combination must appear
exactly in the allowlist. If several tuples use the same constrained resource, they reference one
canonical environment identity and its one capacity counter. Aliases for that resource are rejected
or explicitly coordinated as one counter; they must not multiply capacity.

After selection, the scheduler supplies explicit role-to-context bindings to the suite. Runtime
contexts describe access, not Juju models: even when both model roles use the same named context,
a cross-model run has two distinct models. An unmanaged caller supplies its own contexts and
bindings without using the catalogue or scheduler.

## Admission and capacity

Admission derives claims from the selected topology and workload. Before external dispatch, it
atomically reserves all batch claims: one executor `JOB` permit and one `SUITE-ATTEMPT` claim for
each distinct constrained environment used by each attempt. If both roles use the same environment,
that attempt counts it once; a batch of N attempts counts N claims for that environment, not one.
Executor `max-suites-per-job` limits how many attempts one job may carry.

Batch members have distinct stable attempt, result, and rerun identities. The recipe owns safe
execution: run serially with verified cleanup, or use parallel execution only when isolation has
been demonstrated. In the environment section, `capacity` bounds concurrent suite attempts; in the
executor section, it bounds concurrent jobs. Omitted capacity adds no bound. Configured capacities
are concurrency ceilings, not batch targets; admission waits when available configured capacity is
insufficient, not to fill a batch. Durable intent, fencing, and reconciliation details are owned by
[CIT ADR 0006](https://github.com/canonical/charm-integration-testing/pull/1469).

Managed manual runs use the same admission and reconciliation path as scheduled runs. The standalone
core suite remains Temporal-free when a caller supplies and owns an unmanaged environment.

## Consequences

- Capacity is policy on shared resource identities, not an inventory of named instances.
- A topology is a precise compatibility allowlist rather than a collection of inferred labels.
- Admission has to account for every attempt in a batch before dispatch.
- canonical/test-scheduler ADR 0000's topology vocabulary and matching flow remain useful history,
  but are not the proposed capacity or admission model.
