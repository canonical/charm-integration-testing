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

A neutral CIT integration composer takes unresolved `spec.yaml` and an offered `provisioning.yaml`,
calls the pure domain planners and the provisioner's pure same-model capability projection, and
returns resolved `plan.yaml` and selected `provisioning.yaml`. It validates the selected provisioning
with the provisioner-owned model; there is no combined execution-plan object. Suite planning and
composition live outside `charm_integration_testing/test_suite/fixtures`. The independently usable
provisioner imports the suite-owned connection model, but not suite planning or pytest. Native
workflows wire reusable Python and mise operations, not a workflow DSL.

The five document types have distinct owners and purposes:

| Document            | Owner                           | Boundary                                                  |
| ------------------- | ------------------------------- | --------------------------------------------------------- |
| `catalogue.yaml`    | Scheduler, adapters, provisioner | Executor, environment, and topology snapshot.             |
| `spec.yaml`         | Suite domain                    | Unresolved suite intent.                                  |
| `plan.yaml`         | Suite domain                    | Resolved suite work, including the authoritative bundle.  |
| `provisioning.yaml` | Provisioner                     | Recipe, with offered and selected forms saved separately. |
| `environment.yaml`  | Suite schema; provisioner emits | Concrete runtime access; a caller may also supply it.     |

```text
catalogue.yaml -> offered provisioning.yaml
spec.yaml + offered provisioning.yaml -> planner -> plan.yaml + selected provisioning.yaml
selected provisioning.yaml -> provisioner -> environment.yaml
plan.yaml + environment.yaml -> suite
```

Suite-domain Pydantic `Spec` and `Plan` are separate top-level contracts. The pure planner explicitly
transforms Spec into Plan; neither inherits the other or relies on a shared base to juggle optional
and required fields. Small identical semantic value types and validators may be shared.

The bundle is authoritative for deployment facts; charm revisions and configuration are not
duplicated in an envelope. Scheduler and executor selection, catalogue provenance, and attempt and
batch bookkeeping are orchestration records, not a third planning schema.

The following commands are proposed, not implemented. `resolved/` is only an illustrative output
directory, not a schema or executable workflow. The first command emits `resolved/plan.yaml` and
`resolved/provisioning.yaml`. Existing `test:suite` compatibility is unchanged:

```shell
mise run plan -- --suite-spec spec.yaml --provisioning-spec provisioning.yaml --output resolved/
mise run provisioning:run -- --plan resolved/provisioning.yaml --output environment.yaml
mise run suite:run -- --plan resolved/plan.yaml --environment environment.yaml
```

The suite planner derives deployment requirements. The provisioner projection is pure and scoped to
the same model; planning does not call provisioning side effects, introduce a `describe/offers`
step, or evaluate applicability or run tests. Composition removes only roles or services proven
`UNUSED`. It retains the union of charm-derived requirements and explicit service requests, plus
backend/executor, provisioner, and cleanup prerequisites. In a single-model run, the union includes the
neighbor charm because it is deployed in the target model. Requirements absent from metadata or
explicit requests cannot be inferred; see the limitation tracked in
[canonical/charm-integration-testing#1474](https://github.com/canonical/charm-integration-testing/issues/1474).

The provisioner consumes selected `provisioning.yaml` and emits `environment.yaml` using the
suite-owned versioned connection schema; the suite consumes `plan.yaml` and that file. Callers with
existing infrastructure may provide connections and skip provisioning. Neither plan nor runtime
files contain secret contents. Workers obtain secrets from their environment or private references;
secrets do not enter Temporal history or public artifacts.

Execution must use pinned implementations and inputs: the caller or integration records suite,
provisioner, and dependency identities in CI or execution provenance, resolves mutable source
references to immutable commits or digests, and verifies the exact code and artifacts. These pins are
outside `plan.yaml`. Reproduction uses the same pinned implementations; the original planner is
needed to regenerate a plan, not to execute a saved plan. The pure planner may be a pinned Python
package without a checkout; it does not run git, inspect a checkout, or infer `GITHUB_SHA`.

Orchestration records the exact topology tuple rather than its list index, the catalogue-snapshot
digest, and the versions of catalogue and shared contract inputs. A `version: 1` denotes schema
compatibility, not reproducibility or package semver. Persist accepted suite and selected provisioning
without silent replanning. Record digests for local artifacts and map each relative file input to its
staged DUT path. For a user-supplied full bundle, preserve and digest the exact input and verify the
pins it explicitly provides; do not claim transitive immutability for mutable or unverifiable charm,
image, or external references. Cloud registration names are runtime outputs; an input name is needed
only for an explicit existing-registration lookup. Reuse requires the registration to match the
actual resource and access; otherwise isolate it or fail, never reuse by name alone.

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
bundle remains gated on caller/executor verification of pinned implementation and dependency artifact
identities (including exact commit verification for checkout-based executions), recorded-bundle
deployment in
[canonical/charm-integration-testing#1418](https://github.com/canonical/charm-integration-testing/issues/1418)
and verification of the exact implementation path. This ADR does not claim that path exists and does
not redesign applicability, tests, or suite state machines.
