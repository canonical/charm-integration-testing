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

A neutral CIT integration composer takes `suite-spec.yaml` and `provisioning-spec.yaml`, calls the
pure domain planners and the provisioner's pure same-model capability projection, and returns
`plan/suite.yaml` and `plan/provisioning.yaml`. It validates the provisioning plan with the
provisioner-owned model; there is no third combined execution-plan object. Suite planning and
composition live outside `charm_integration_testing/test_suite/fixtures`. The independently usable
provisioner imports the suite-owned connection model, but not suite planning or pytest. Native
workflows wire reusable Python and mise operations, not a workflow DSL.

Planning has distinct owners and outputs:

| Input or output           | Owner         | Boundary                                                        |
| ------------------------- | ------------- | --------------------------------------------------------------- |
| `suite-spec.yaml`         | Suite         | Unresolved requested run; not a provisioning recipe.            |
| `plan/suite.yaml`         | Suite planner | Resolved deployment and suite requirements.                     |
| `provisioning-spec.yaml`  | Provisioner   | Unresolved provisioning request.                                |
| `plan/provisioning.yaml`  | Provisioner   | Resolved resources for the suite.                               |
| Environment recipe        | Provisioner   | Catalogue definition; not a plan or runtime connection file.    |
| Runtime connection model  | Suite         | Versioned schema consumed with the suite plan.                  |
| `environment.yaml`        | Suite model   | Runtime connections emitted by the provisioner, or by a caller. |

`plan/` is an artifact directory, not an executable workflow or umbrella schema. The bundle is
authoritative for deployment facts; charm revisions and configuration are not duplicated in an
envelope. Scheduler and executor selection, catalogue provenance, and attempt and batch bookkeeping
are orchestration records, not a third planning schema.

The following commands are proposed, not implemented. They compose the two domain plans and runtime
connections without changing existing `test:suite` compatibility:

```shell
mise run plan -- --suite-spec suite-spec.yaml --provisioning-spec provisioning-spec.yaml --output plan/
mise run provisioning:run -- --plan plan/provisioning.yaml --output environment.yaml
mise run suite:run -- --plan plan/suite.yaml --environment environment.yaml
```

The suite planner derives deployment requirements. The provisioner projection is pure and scoped to
the same model; planning does not call provisioning side effects, introduce a `describe/offers`
step, or evaluate applicability or run tests. Composition removes only roles or services proven
`UNUSED`. It retains the union of charm-derived requirements and explicit service requests, plus
backend/executor, provisioner, and cleanup prerequisites. In a single-model run, the union includes the
neighbor charm because it is deployed in the target model. Requirements absent from metadata or
explicit requests cannot be inferred; see the limitation tracked in
[canonical/charm-integration-testing#1474](https://github.com/canonical/charm-integration-testing/issues/1474).

The provisioner consumes `plan/provisioning.yaml` and emits `environment.yaml` using the suite-owned
versioned connection schema; the suite consumes `plan/suite.yaml` and that file. Callers with existing
infrastructure may provide connections and skip provisioning. Neither plan nor runtime files contain
secret contents. Workers obtain secrets from their environment or private references; secrets do not
enter Temporal history or public artifacts.

Pin each domain's implementation and inputs in its own plan: resolve mutable source references to
immutable commits or digests and verify the exact code and artifacts. Orchestration records the exact
topology tuple rather than its list index, the catalogue-snapshot digest, and the versions of
catalogue and shared contract inputs. Persist the accepted suite and provisioning plans without
silent replanning. Record digests for local artifacts and map each relative file input to its staged
DUT path. For a user-supplied full bundle, preserve and digest the exact input and verify the pins it
explicitly provides; do not claim transitive immutability for mutable or unverifiable charm, image, or
external references. Cloud registration names are runtime outputs; an input name is needed only for
an explicit existing-registration lookup. Reuse requires the registration to match the actual
resource and access; otherwise isolate it or fail, never reuse by name alone.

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
bundle remains gated on exact suite-commit enforcement and recorded-bundle deployment in
[canonical/charm-integration-testing#1418](https://github.com/canonical/charm-integration-testing/issues/1418)
and verification of the exact implementation path. This ADR does not claim that path exists and does
not redesign applicability, tests, or suite state machines.
