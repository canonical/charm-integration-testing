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

Use three catalogues:

- **Environments** identify a provisioner-owned recipe and optionally cap concurrent
  `SUITE-ATTEMPT`s. A catalogue key describes a resource type, not a concrete instance.
- **Executors** identify a backend and its configuration, optionally cap concurrent `JOB`s, and set
  `max-suites-per-job` (default `1`).
- **Topologies** are an anonymous allowlist of exact, directed `{executor, target, neighbor?}`
  tuples. Omitting `neighbor` means a single-model run. There are no pools, profiles, named slots,
  numbered slots, or wildcard matches.

Ownership follows those boundaries: the provisioner owns each environment recipe and its capability
projection; the suite planner owns deployment requirements; the executor owns backend configuration
and job capacity; the scheduler owns the exact topology allowlist and admission. Capabilities are
not duplicated as topology flags.

The following versioned files are representative, not an implemented schema. Recipes are inline in
the environment catalogue; there is no separate recipe catalogue.

`environments.yaml`:

```yaml
version: 1
environments:
  local:
    provisioning:
      kubernetes: {type: local}
      lxd: {type: local}
      s3: {type: local}
  private-lxd:
    capacity: 10
    provisioning:
      lxd: {type: existing}
  private-k8s:
    capacity: 10
    provisioning:
      kubernetes: {type: existing}
```

`executors.yaml`:

```yaml
version: 1
executors:
  local:
    capacity: 5
    backend:
      type: github
      workflow: <workflow>
      ref: <ref>
      runner-profile: <runner-profile>
  private:
    backend:
      type: github
      workflow: <workflow>
      ref: <ref>
      runner-profile: <private-runner-profile>
  large-local:
    capacity: 2
    max-suites-per-job: 6
    backend:
      type: testflinger
      server-url: <testflinger-url>
      queue: <queue>
      template: jobs/local.yaml
```

`topologies.yaml`:

```yaml
version: 1
topologies:
  - {executor: local, target: local}
  - {executor: local, target: local, neighbor: local}
  - {executor: private, target: private-lxd, neighbor: private-k8s}
  - {executor: large-local, target: local}
```

The local recipe offers Kubernetes, LXD, and S3 and has no global environment cap because it creates
per-job instances. The local GitHub executor budget of five is policy, not a physical inventory of
five runners. A GitHub executor's workflow, ref, and runner profile are part of its configured
recipe. These are proposed configurations, not existing executor implementations.

Tuple direction matters: target and neighbor are not interchangeable. For example, allowing
`(executor, k8s, lxd)` does not allow `(executor, lxd, k8s)`. Every runnable combination must appear
exactly in the allowlist. If several tuples use the same constrained resource, they reference one
canonical environment identity and its one capacity counter. Aliases for that resource are rejected
or explicitly coordinated as one counter; they must not multiply capacity.

## Admission and capacity

Admission derives claims from the selected topology and workload. Before external dispatch, it
atomically reserves all batch claims: one executor `JOB` permit and one `SUITE-ATTEMPT` claim for
each distinct constrained environment used by each attempt. If both roles use the same environment,
that attempt counts it once; a batch of N attempts counts N claims for that environment, not one.
Executor `max-suites-per-job` limits how many attempts one job may carry.

Batch members have distinct stable attempt, result, and rerun identities. The recipe owns safe
execution: run serially with verified cleanup, or use parallel execution only when isolation has
been demonstrated. In an environment catalogue, `capacity` bounds concurrent suite attempts; in an
executor catalogue, it bounds concurrent jobs. Omitted capacity adds no bound. Configured capacities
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
