# Planning Suite and Provisioning Bundles

**Status**: Proposed. This records intended architecture, not current implementation. It builds on
[ADR 0001](0001-environments-features-and-slots.md);
[canonical/test-scheduler ADR 0000](https://github.com/canonical/test-scheduler/blob/0d78f00cf0b3c39a56bd6f107354732667b5f7c4/adr/0000-charm-qa-topologies.md)
remains historical implementation background.

## Context

The scheduler must match a run to an allowed topology using both what the suite will deploy and what
its provisioner can supply. Charm metadata and existing overrides do not describe every resource
requirement. Planning must combine suite-domain knowledge with provisioner capabilities without
making either subsystem depend on the other.

## Decision

A neutral integration composer takes a suite specification and the topology and provisioning
definitions. It calls the suite-domain planner and the provisioner's pure same-model capability
projection, then validates the provisioning plan with the provisioner-owned model. Suite models and
planning logic live outside `charm_integration_testing/test_suite/fixtures`; the provisioner imports
neither suite code nor pytest.

Planning has distinct owners and outputs:

| Input or output     | Owner          | Boundary                                                            |
| ------------------- | -------------- | ------------------------------------------------------------------- |
| Suite specification | Caller / suite | Declares the requested run; it is not a provisioning recipe.        |
| Suite plan          | Suite planner  | Authoritative resolved deployment and suite requirements.           |
| Provisioning plan   | Provisioner    | Authoritative resources to provision for the suite plan and recipe. |
| Environment recipe  | Provisioner    | Recipe definition; it is not a plan or runtime connection file.     |
| `environment.yaml`  | Provisioner    | Versioned runtime connections consumed with the suite plan.         |

The suite planner derives deployment requirements. The provisioner projection is pure and scoped to
the same model; planning does not call provisioning side effects, introduce a `describe/offers`
step, or evaluate applicability or run tests. Composition removes only roles or services proven
`UNUSED`. It retains the union of charm-derived requirements and explicit service requests, plus
executor, provisioner, and cleanup prerequisites. In a single-model run, the union includes the
neighbor charm because it is deployed in the target model. Requirements absent from metadata or
explicit requests cannot be inferred; see the limitation tracked in
[canonical/charm-integration-testing#1474](https://github.com/canonical/charm-integration-testing/issues/1474).

The provisioning plan is validated against the provisioner-owned model. The provisioner emits
versioned `environment.yaml` runtime connections; the suite consumes that file with the
authoritative suite plan. Callers with existing infrastructure may provide connections and skip
provisioning. Neither plan nor runtime files contain secret contents. Workers obtain secrets from
their environment or private references; secrets do not enter Temporal history or public artifacts.

Plans pin the implementation and input identity: resolve mutable source references to immutable
commits or digests, record the exact topology tuple and catalogue-snapshot digest, and persist the
accepted suite and provisioning plans without silent replanning. Record digests for local artifacts
and map each relative file input to its staged DUT path. For a user-supplied full bundle, preserve
and digest the exact input and verify the pins it explicitly provides; do not claim transitive
immutability for mutable or unverifiable charm, image, or external references. Cloud aliases are
output only when an existing lookup requires them. Reusing Juju registration requires verifying the
registered resource identity and access.

## Ownership beyond planning

Cross-repository lifecycle and execution details stay with their owning ADRs:
[CIT ADR 0006](https://github.com/canonical/charm-integration-testing/pull/1469) owns Temporal
intents, fencing, and durable reconciliation;
[CIT ADR 0005](https://github.com/canonical/charm-integration-testing/pull/1488) owns the
Testflinger backend and agent-to-DUT boundary; and
[CIT ADR 0004](https://github.com/canonical/charm-integration-testing/pull/1458) owns evidence and
reporting. This ADR defines planning boundaries, not those transport or lifecycle protocols.

## Immediate scope

Temporal planning is the immediate implementation priority. Execution from an authoritative recorded
bundle remains gated on
[canonical/charm-integration-testing#1418](https://github.com/canonical/charm-integration-testing/issues/1418)
and verification of the exact implementation path. This ADR does not claim that path exists and does
not redesign applicability, tests, or suite state machines.
