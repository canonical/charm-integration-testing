# Report External Results to Test Observer

**Status**: Proposed; the reporter ownership boundary changed after the 2026-12-07 standup.

## Context and Problem Statement

Charm maintainers want to report Charm QA, functional, and unit test results from their own CI to
the shared Test Observer (TO), so attachment rules attach issues and regressions are visible.
External results need their own history and latest execution, must not be rerun by the scheduler,
and must not affect artefact approval.

JUnit conversion lives in `charm-integration-testing` GitHub Actions, and TO environment formatting
and run identity are coupled to private scheduler configuration, so neither can be reused
externally.

## Considered Options

1. **One `external` environment.** Matrix runs share one latest execution.
1. **Caller-supplied `source:<owner>/<repo>` in metadata.** Couples provenance to test inputs and
   trusts caller-supplied labels rather than the authenticated TO `Application`.
1. **Intermediate `CharmTestIdentity` wrapper model.** Adds a lossy third schema alongside `RunSpec`
   and TO `execution_metadata`, requiring extra conversion entry points and flags.
1. **CIT-owned spec codec and generic reporter extras**, with `Application`-derived provenance
   (`source:external` TO v1 shim) (chosen).

## Decision Outcome

### Three orthogonal execution parts

Every reported execution separates three orthogonal concerns
([ADR 0002](https://github.com/canonical/charm-integration-testing/pull/1489),
[CIT ADR 0004](https://github.com/canonical/charm-integration-testing/pull/1458)):

1. **Spec + Plan:** CIT executions record their unresolved `RunSpec` directly in TO
   `execution_metadata` as `charm_qa:test_suite: ["charm-integration-testing"]` and
   `charm_qa:spec:<field_path>`; the resolved suite `plan.yaml` is separate and may be retained as
   nonsecret CI evidence. The caller records and verifies pinned implementation artifacts outside
   the plan. Neither `suite_ref` nor `charm_qa:plan:*` is emitted in v1. Runtime connections are
   separate from the spec and plan; secret values and private connection configuration must not
   enter TO extras or public artifacts. Fields already stored in TO v1 columns
   (`charm`, `channel`, `revision`, `arch`, `version`, provenance, and non-CIT `--test-suite` /
   `--env` tokens) are not duplicated as `charm:*` metadata props today (`charm_qa:charm` is already
   used for deployed bundle charms); cross-family column-to-prop migration belongs to TO v2.
1. **Attester (Provenance):** `ci_link`, links, and the authenticated TO `Application` resolved from
   the API key. Provenance is not part of `RunSpec`, JUnit properties, or CLI flags (`--source` does
   not exist). Long-term, TO stamps and filters executions by the submitting `Application` natively.
   As a temporary TO v1 compatibility shim, `charm-test-reporter` calls `GET /v1/applications/me`:
   when the application matches the hardcoded SQA application (`solutions-qa`), the role is `sqa`
   and `Environment.name` has no `source:` prefix to preserve legacy SQA names; for any other
   application, the role is `external` and `charm-test-reporter` prefixes TO `Environment.name`
   with `source:external`.
   `--expect-role {sqa,external}` guards callers (`charm-testing.yaml` passes `--expect-role sqa`),
   and any mutating command given `--execution-id` fetches the target execution first and exits `2`
   if `role == "external"` and `environment.name` is not `"source:external"` or
   `"source:external ..."`, or if `role == "sqa"` and `environment.name` starts with `"source:"`.
1. **Verdict (Results + Diagnostics):** test case outcomes plus CIT's `charm_qa:failure:*` and
   `charm_qa:planning:failure:*` diagnostics, alongside any non-`charm_qa:*` `<testsuite>`
   properties. CIT owns the spec schema and codec; `charm-test-reporter` transports generic extras
   and reporting context. Future attachment rules match on `execution_metadata` and test result
   fields rather than TO v1 columns, so SQA attachment rules apply to external runs (such as
   pre-`edge` maintainer CIT runs), and issue views do not filter by source by default; explaining
   failures to maintainers is a separate test result classifier tool.

### TO ingests JUnit with multi-value testsuite properties

TO gains `POST /v1/test-executions/{id}/junit` with a generic mapping:

| JUnit                                   | TO                                                    |
| --------------------------------------- | ----------------------------------------------------- |
| `testcase@name`                         | test case name                                        |
| `testcase@classname`                    | `template_id`                                         |
| `testsuite@name`                        | `category`                                            |
| `failure`/`error`, `skipped`, otherwise | `FAILED`, `SKIPPED`, `PASSED`                         |
| messages, `system-out`                  | `comment`, `io_log` (size-limited)                    |
| repeated `testsuite` `property`         | `execution_metadata` (`dict[str, list[str]]`, merged) |

It accepts JUnit XML, the de facto CI report format (pytest `--junitxml`, GitHub, GitLab, Jenkins),
including pytest's `xunit1`/`xunit2` variants and a bare `<testsuite>` root. "xUnit" names the
framework family, not a format. Repeated
`<testsuite><properties><property name="K" value="V"/></properties></testsuite>` elements with the
same `name` are accumulated into deduplicated `list[str]` values in `dict[str, list[str]]` and
merged into `execution_metadata`, rather than last-write-wins scalar strings. Uploads default to
`merge` mode per test case; a JUnit file with zero test cases creates no test results while still
merging `testsuite` properties into `execution_metadata` (used by
[ADR 0002](https://github.com/canonical/charm-integration-testing/pull/1489) for `--plan-only` rejections). `<system-err>` and
`<testcase>` `<properties>` are ignored. TO's additive merge and deduplication do not preserve
duplicates or guarantee ordering. Generic extras use `dict[str, list[str]]`; CIT owns the encoding
of its own fields.

Creation without `ci_link` is non-idempotent. If create succeeds but extras writing fails, the
execution must be reconciled and its full unresolved spec verified before dispatch. Uncertain
creates must not be blindly retried. Safe matrix-leg reuse requires an agreed identity and
canonical serialization; the atomicity and recovery protocol remain to be designed before use.

### Charm QA realm schema (`charm_qa:spec:*`) and self-describing CIT JUnit

Package dependencies form an acyclic graph:
`test_observer_client <- charm_test_reporter <- charm_integration_testing`
([CIT ADR 0004](https://github.com/canonical/charm-integration-testing/pull/1458)).
`charm_test_reporter` does not import, invoke, parse, or validate `RunSpec`. CIT validates the
schema and owns the shared bidirectional `RunSpec`/extras codec used by its adapter and JUnit:

- **Required integrated CIT keys (`charm_qa:test_suite == ["charm-integration-testing"]`):**
  `charm_qa:spec:topology` (`single-model` | `cross-model` | `cross-controller`),
  `charm_qa:spec:target.{charm, channel, revision, arch, juju, base, endpoint, role, interface}` and
  `charm_qa:spec:neighbor.{charm, endpoint}`. Each role has top-level `k8s-api`, `lxd-api`,
  `o7k-api`, and `s3-api` flags, with one requested substrate per active model.
- **Optional CIT keys (emitted when set or non-default):** `charm_qa:spec:target.application`,
  `charm_qa:spec:neighbor.{application, channel, revision}`, and `charm_qa:spec:tests`. Multi-value
  fields such as `tests` use repeated `<property>` elements in JUnit and `list[str]` in TO
  `execution_metadata`. CIT rejects duplicate test selections, emits sorted test values, and
  compares canonical extras independently of received order. CIT encodes a requested flag as, for
  example, `charm_qa:spec:target.k8s-api: ["true"]`; omitted or `null` don't-care flags produce no
  key and `false` is rejected. The TO v1 projection for endpoint-free or absent neighbors supported
  by CIT remains to be designed.

CLI and suite integration rules:

- CIT emits unresolved `spec.origin` (or `spec`) in JUnit and its adapter supplies the same extras
  and generic context to the reporter before dispatch. CIT validates spec/execution consistency.
- The reporter gets and sets generic extras. The dispatcher passes fetched extras to CIT's inverse
  codec; CIT owns the legacy-column fallback. Self-integration orientation may be unrecoverable for
  old records. Exact adapter and reporter APIs are to be designed.

### TO v1 column projection and rerun filtering

The reporter accepts generic context for TO v1 columns, enforcing their limits. CIT supplies
suite-specific context. During migration, scheduler formatting can remain temporarily duplicated;
the existing SQA projection must remain byte-identical:

| Run               | Role       | Environment                                             | Test plan         |
| ----------------- | ---------- | ------------------------------------------------------- | ----------------- |
| SQA Charm QA      | `sqa`      | `juju:3/stable ubuntu:24.04 kubernetes` (unchanged)     | `integration/...` |
| External Charm QA | `external` | `source:external juju:3/stable ubuntu:24.04 kubernetes` | `integration/...` |
| External custom   | `external` | `" ".join(["source:external", *tokens])`                | `<test_suite>`    |
| SQA non-CIT       | `sqa`      | `" ".join(tokens) if tokens else "default"`             | `<test_suite>`    |

- **CIT (`charm_qa:test_suite == ["charm-integration-testing"]`):** `test_plan` is
  `integration/<prov>:<ep>/<iface>/<req>:<ep>` ordered by `target.role`, and `environment.name` uses
  hardcoded substrate and topology tokens (`k8s-api` -> `kubernetes`, `lxd-api` -> `lxd`, `o7k-api`
  -> `openstack`, ignoring service capabilities such as `s3-api`; `single-model` -> `<target_sub>`,
  `cross-model` -> `cmr/<target_sub>/<neighbor_sub>`, `cross-controller` ->
  `ccr/<target_sub>/<neighbor_sub>`) to form
  `[source:external ]juju:<target.juju> <os>:<series> <topology_token>`, byte-identical to existing
  SQA names when `role == "sqa"`.
- **Non-CIT (`--test-suite <name>`):** `test_plan` is `<test_suite>` verbatim (rejecting
  `charm-integration-testing` and the `integration/` prefix). `--env KEY=VALUE` keys must be unique
  and contain no whitespace or `:`, `source` is forbidden as a key, and values must contain no
  whitespace; the reporter rejects violations before rendering so distinct suite histories cannot
  collide. Sorted pairs form `tokens = [f"{k}:{v}" ...]`, rendering
  `" ".join(["source:external", *tokens])` for `external` (`"source:external"` when `--env` is
  omitted) and `" ".join(tokens) if tokens else "default"` for `sqa`.
- `charm_qa:*` is reserved for CIT, but enforcement against non-CIT submissions has not been
  designed. Until enforced, arbitrary JUnit can spoof those properties; consumers cannot treat
  them as authenticated CIT provenance.
- Before admission ([ADR 0002](https://github.com/canonical/charm-integration-testing/pull/1489)), `test-scheduler`
  deletes pending reruns where `environment.name` starts with `source:` or `test_plan` does not
  start with `integration/`, across all rerun queries including catch-up, so external and non-CIT
  executions are never scheduled or marked unschedulable with a synthetic `test_build_bundle`
  failure.

## Migration

1. Add the TO JUnit endpoint (`POST /v1/test-executions/{id}/junit`) with multi-value `<testsuite>`
   property accumulation. Before switching, migrate every metadata-bearing producer, including
   setup-failure metadata, to testsuite properties or an equivalent path and verify parity.
1. Extract `test_observer_client` and `charm_test_reporter` in `charm-integration-testing`, emit
   `charm_qa:test_suite` and `charm_qa:spec:*` from `pytest --spec`
   ([CIT ADR 0004](https://github.com/canonical/charm-integration-testing/pull/1458)), and report
   `charm-testing.yaml` through `charm-test-reporter --expect-role sqa`.
1. Update `test-scheduler` to invoke CIT-owned codec entrypoints through `mise` in the verified,
   pinned CIT checkout, with zero Python imports from CIT. Delete `source:` and non-`integration/`
   reruns before candidate matching ([ADR 0002](https://github.com/canonical/charm-integration-testing/pull/1489)).
1. Before external rollout, change TO so that environments whose name starts with `source:` are
   excluded from artefact-approval review requirements and the approval predicate. TO must also
   protect official executions and approval decisions from unauthorized writes; the prefix alone
   is not an authorization boundary. Document `charm-test-reporter` usage for maintainers.

## Out of Scope

- Unpublished or local charms ([SQT-1398](https://warthogs.atlassian.net/browse/SQT-1398)).
- Shared test case names
  ([canonical/test_observer#1014](https://github.com/canonical/test_observer/issues/1014)).
- Non-GitHub CI auto-detection and OIDC authentication (callers outside GitHub Actions pass explicit
  `--ci-link` / `--link` and per-artefact TO tokens).
- Maintainer failure explanation ("why did it fail"), which belongs to a separate test result
  classifier tool rather than `charm-test-reporter`.
- Native TO `Application` provenance stamping/filtering and TO v2 column-to-prop migration (v1 uses
  the `GET /v1/applications/me` -> `source:external` shim and keeps column fields only in TO v1
  columns).

## Consequences

- Everyone shares generic JUnit ingest and extras transport (`charm_test_reporter`); CIT owns its
  codec and reports self-describing JUnit, and external results match shared `execution_metadata`
  attachment rules without entering the SQA rerun queue.
- Deriving `source:external` from `GET /v1/applications/me` avoids caller-supplied provenance flags
  and keeps provenance out of `RunSpec` and JUnit, while pooling external runs with identical
  projected `(artefact, environment.name, test_plan)` across external TO applications until TO
  natively stamps and filters executions by `Application`. While `charm-test-reporter` guards
  `--execution-id` against cross-role writes client-side, server-enforced write isolation against
  direct TO API calls still awaits native TO application token scoping.
- Omitting an `--env` key that a custom suite depends on mixes histories undetectably.
