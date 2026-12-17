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

A neutral CIT composer combines suite intent with a provisioner's offered capabilities. It returns
a suite plan and selected provisioning, not a combined execution-plan object.

### Documents and flow

| Document | Owner | Purpose |
| -------- | ----- | ------- |
| `catalogue.yaml` | Scheduler, adapters, provisioner | `version: 1`, executor and environment mappings, and topology list. |
| `spec.yaml` | Suite domain | Unresolved suite intent. |
| `plan.yaml` | Suite domain | Resolved suite work and logical model roles, including the authoritative bundle. |
| `provisioning.yaml` | Provisioner | Recipe; offered and selected forms are saved separately. |
| `environment.yaml` | Suite schema; provisioner emits | Named runtime access contexts; a caller may also supply them. |

```mermaid
flowchart LR
    catalogue["catalogue.yaml"] --> scheduler["Scheduler"]
    scheduler --> offered["provisioning.yaml<br/>(offered)"]
    spec["spec.yaml<br/>(suite intent)"] --> planner["Neutral CIT composer<br/>(pure planners)"]
    offered --> planner
    planner --> plan["plan.yaml<br/>(suite plan)"]
    planner --> selected["provisioning.yaml<br/>(selected)"]
    selected --> provisioner["Provisioner"]
    provisioner --> environment["environment.yaml<br/>(runtime access)"]
    scheduler --> bindings["Explicit role bindings"]
    plan --> suite["Suite"]
    environment --> suite
    bindings --> suite
```

### Planning boundaries

- Suite-domain Pydantic `Spec` and `Plan` are separate top-level contracts. The pure planner
  transforms Spec into Plan; neither inherits the other or uses a shared base to juggle optional
  and required fields. Small identical semantic value types and validators may be shared.
- The composer combines provisioner recipes and suite, executor, provisioner, and cleanup
  requirements into per-model builder inputs. The builder accepts typed `arch` and `juju` and
  named presence-only capabilities with `required` or `optional` values; omission means
  unavailable. `required` means offered and retained, while `optional` means offered but removable.
  The composer verifies required capabilities are offered before combining the inputs.
  The builder owns translation to Juju assumptions, evaluates charm assumptions and overrides,
  and returns the selected configuration with each bundle. It chooses the bundle and its
  capabilities consistently; it does not report separate required and optional lists. The composer
  validates selected provisioning with the provisioner-owned model. The provisioner does not own
  the builder feature vocabulary.
  Suite planning and composition live outside `charm_integration_testing/test_suite/fixtures`. The
  independently usable provisioner imports the suite-owned connection model, but not suite planning
  or pytest.
- Planning has no provisioning side effects, `describe/offers` step, applicability evaluation, or
  test execution. It removes only roles or services proven `UNUSED` and retains the union of
  charm-derived requirements, explicit service requests, and backend/executor, provisioner, and
  cleanup prerequisites. In a single-model run this includes the neighbor charm deployed in the
  target model. Undeclared requirements cannot be inferred
  ([#1474](https://github.com/canonical/charm-integration-testing/issues/1474)).
- The bundle is authoritative for deployment facts; charm revisions and configuration are not
  duplicated in an envelope. Scheduler and executor selection, catalogue provenance, and attempt
  and batch bookkeeping are orchestration records, not a third planning schema.

For example, the following planner-produced builder spec pins the selected Kubernetes model and
offers S3 for optional selection:

```yaml
version: 2
models:
  - name: target
    arch: amd64
    juju: "3.6.4"
    k8s: required
    s3: optional
    applications:
      app:
        charm: example
```

The resulting bundle records `k8s: true`. It records `s3: true` only if S3 is needed by the
selected solution; otherwise it records `s3: false`. If a test or infrastructure prerequisite needs S3,
the composer marks it `required` rather than `optional`. The builder treats capabilities
independently. A selected `k8s` produces a Kubernetes bundle; otherwise it produces a machine
bundle. The composer pins the selected model configuration so optional selection cannot silently
change its rendering. Catalogue recipes select the offered model environment, so no new public
platform field is needed.

Version 2 distinguishes the new input from existing unversioned builder specs: an all-omitted
capability input in version 2 means no offered APIs, while legacy inputs can rely on an implicit
Kubernetes platform.

In the future, a recipe could offer installable Kubernetes or Juju versions, and a builder could
select a concrete version satisfying both suite and charm constraints. An environment's actual
version and a requirement's version constraint are different facts; their syntax and comparison
semantics need a separate decision. A list of installable versions is a set of alternatives, not a
claim that all are installed. API capabilities are presence-only for the initial implementation,
and the provisioner realizes a concrete recipe rather than choosing a version independently.

Planning resolves a concrete Juju version per model. The bundle builder can resolve a channel
or accept an already resolved version and returns its selection with the bundle. The current
provisioner recipe does not specify a version, and suite intent can specify a channel.
Representation and runtime enforcement of the selected version remain open; provisioning and
execution must honor it. Validating a selected recipe against its schema alone does not establish
that explicit requests or prerequisites were retained.

### Proposed toolchain

Native workflows wire reusable Python and mise operations, not a workflow DSL. These commands are
proposed, not implemented. `resolved/` is an illustrative output directory, not a schema or
executable workflow. The first command emits `resolved/plan.yaml` and
`resolved/provisioning.yaml`. Existing `test:suite` compatibility is unchanged:

```shell
mise run plan -- --suite-spec spec.yaml --provisioning-spec provisioning.yaml --output resolved/
mise run provisioning:run -- --plan resolved/provisioning.yaml --output environment.yaml
mise run test-suite -- --plan resolved/plan.yaml --environment environment.yaml \
  --target-environment ps7-lxd --neighbor-environment ps7-k8s
```

The example is a multi-model run. A single-model run omits `--neighbor-environment` even when it
includes a neighbor application. The scheduler passes bindings for scheduled runs; an unmanaged
caller passes them directly. The suite validates all required bindings and rejects unknown names
before infrastructure mutation; it does not select an environment or consult the catalogue.
Cross-model and cross-controller roles may bind the same context. Context names and reference
strings do not determine execution-controller or model identities; the runner must allocate or
verify the distinct controllers and models required by the plan. Pure binding validation alone
cannot prove this.

### Reproducibility and runtime access

- The caller or integration records suite, provisioner, and dependency identities in CI or execution
  provenance, outside `plan.yaml`. Resolve mutable references to immutable commits or digests and
  verify the exact code and artifacts. Reproduction uses the same pinned implementations. The
  original planner is needed to regenerate a plan, not to execute a saved plan; it may be a pinned
  Python package without a checkout and does not run git, inspect a checkout, or infer `GITHUB_SHA`.
- Record the exact topology tuple, not its index, the catalogue-snapshot digest, and catalogue and
  shared-contract versions. Persist the accepted suite plan and selected provisioning without silent
  replanning. `version: 1` denotes schema compatibility, not reproducibility or package semver.
- Record local artifact digests and map each relative file input to its staged DUT path. Preserve
  and digest a user-supplied full bundle and verify its explicit pins; do not claim transitive
  immutability for mutable or unverifiable charm, image, or external references.
- The provisioner emits `environment.yaml` using the suite-owned versioned connection schema.
  Its named contexts contain cloud access and optional private configuration references, not
  execution-controller or model names or fixed target/neighbor slots. The provisioner and its caller
  coordinate the names to be used in the explicit bindings; a caller with existing infrastructure
  may provide contexts and skip provisioning. Both roles may bind the same context in a
  cross-model or cross-controller plan, but must use distinct Juju models and, for cross-controller,
  distinct controllers. Cloud registration names are runtime
  outputs; an input name is needed only for an explicit existing-registration lookup.
  Reuse requires matching the actual resource and access; otherwise isolate it or fail, never reuse
  by name alone.
- Plans and runtime files contain no secret contents. Workers obtain secrets from their environment
  or private references; secrets do not enter Temporal history or public artifacts.

## Ownership beyond planning

Cross-repository lifecycle and execution details stay with their owning ADRs:
[CIT ADR 0006](https://github.com/canonical/charm-integration-testing/pull/1469) owns Temporal
intents, fencing, and durable reconciliation;
[CIT ADR 0005](https://github.com/canonical/charm-integration-testing/pull/1488) owns the
Testflinger backend and agent-to-DUT boundary; and
[CIT ADR 0004](https://github.com/canonical/charm-integration-testing/pull/1458) owns evidence and
reporting. This ADR defines planning boundaries, not those transport or lifecycle protocols.

## Immediate scope

Temporal shadow planning is the immediate implementation priority. Execution from an authoritative
recorded bundle remains gated on caller/executor verification of pinned implementation and dependency
artifact identities (including exact commit verification for checkout-based executions), recorded-bundle
deployment in
[canonical/charm-integration-testing#1418](https://github.com/canonical/charm-integration-testing/issues/1418)
and verification of the exact implementation path. This ADR does not claim that path exists and does
not redesign applicability, tests, or suite state machines.
