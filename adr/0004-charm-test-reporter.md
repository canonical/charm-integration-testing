# Report Charm Tests with `charm-test-reporter`

**Status**: Proposed.

## Context and Problem Statement

[ADR 0003](https://github.com/canonical/charm-integration-testing/pull/1490) separates each test execution into
three orthogonal parts (Spec + Plan, Attester, Verdict), groups external reports under a
temporary `source:external` Test Observer (TO) environment prefix, and adds a generic TO JUnit
endpoint (`POST /v1/test-executions/{id}/junit` with multi-value `<testsuite>` property
accumulation). Three producers need to report:

1. SQA Charm QA runs (`charm-testing.yaml`, executions created by `test-scheduler`).
1. Maintainers running the Charm QA suite in their own CI.
1. Maintainers' own unit and functional tests, as arbitrary JUnit XML.

`charm-testing.yaml` currently reports through nine composite actions in
`.github/actions/test-observer/`: ten TO calls on success, JUnit parsed twice with `yq`/`jq`, and a
hardcoded Swift log URL. None of it is unit-testable or usable outside GitHub Actions. Meanwhile,
`test_observer_client` lives inside `charm_integration_testing`, pulling in Juju, Kubernetes, and S3
dependencies, while TO environment and test-plan naming live in `test-scheduler`.

Each Charm QA execution also needs a durable record of the unresolved `RunSpec` it was created to
test so reruns, attachment rules, and maintainers share one canonical schema without coupling
`charm-test-reporter` to `charm_integration_testing` or coupling `test-scheduler` to pinned Python
imports from this repository.

## Decision Drivers

- **Generic reporting without suite dependencies.** `charm-test-reporter` transports generic
  execution metadata and reporting context; CIT owns the `RunSpec` schema and its codec.
- **One spec schema (`RunSpec` -> `charm_qa:spec:*`).** CIT emits
  `charm_qa:test_suite=charm-integration-testing` and `charm_qa:spec:<field_path>` directly into
  `<testsuite><properties>` with no intermediate `CharmTestIdentity` model. A CIT-owned adapter
  uses the same codec before dispatch.
- **Single-ref CLI boundary.** `test-scheduler` imports nothing from this repository and invokes
  commands via `mise` in its selected checkout, verifying its exact suite commit. Other callers
  can use pinned distributions.
- **Separation of spec, environment, and plan.** A spec records unresolved intent, a plan records
  resolved work, and runtime connections are separate from both.
- **Token-derived provenance and shared triage.** Role comes from `GET /v1/applications/me`, not a
  caller-supplied `source` string; the environment prefix groups reports but is not an
  authorization boundary. Future attachment rules match on `execution_metadata` and test result
  fields so external runs match SQA rules automatically, while issue views do not filter by source
  by default.
- **CI/host agnostic and SQA-compatible.** Works on any CI or log host, preserves existing SQA
  naming and keeps `charm_test_reporter` and `test_observer_client` free of Juju, Kubernetes, and
  suite dependencies. Delivery and recovery semantics must be explicit.

## Considered Options

1. **Publish the composite actions.** GitHub-only, untestable, and callers repeat target fields.
1. **Import `charm_integration_testing` inside `charm_test_reporter` or `test-scheduler`.** Pulls
   Juju, Kubernetes, and S3 dependencies into unit-test reporting or splits the scheduler boundary
   across a pinned package ref and a selected checkout.
1. **Introduce an intermediate `CharmTestIdentity` wrapper model.** Adds a third schema
   (`charm_qa:identity:*`), `pytest --identity`, and stream-conversion glue alongside `RunSpec`
   and TO `execution_metadata`.
1. **Keep the spec codec in CIT and transport generic extras through `charm-test-reporter`**
   (chosen). Invoke CIT's adapter and reporter via `mise` from `test-scheduler`, keeping one codec
   and avoiding suite dependencies in the reporter.

## Decision Outcome

### Three Orthogonal Parts of a Test Execution

1. **Spec + Plan.** Unresolved `RunSpec` fields are recorded in TO `execution_metadata` as
   `charm_qa:test_suite: ["charm-integration-testing"]` and `charm_qa:spec:<field_path>`. A
   resolved suite plan records intended work, not evidence that it ran. Fields already stored in TO v1
   columns (`charm`, `channel`, `revision`, `arch`, `version`, provenance, and non-CIT
   `--test-suite` / `--env` tokens) are not duplicated as `charm:*` metadata props today
   (`charm_qa:charm` is already used by CIT for deployed bundle charms); cross-family column-to-prop
   migration belongs to TO v2. Neither `suite_ref` nor `charm_qa:plan:*` metadata is emitted to
   JUnit in v1.
1. **Attester (Provenance).** `ci_link`, links, and the authenticated TO `Application` behind the
   API token (`GET /v1/applications/me`). There is no `source` field in `RunSpec`, JUnit, or CLI
   flags.
1. **Verdict.** Test results, CIT's `charm_qa:failure:*` / `charm_qa:planning:failure:*`
   diagnostics and other `<testsuite>` properties. CIT owns `charm_qa:*` conventions; the reporter
   transports extras generically. Explaining failures to maintainers ("why did it fail") is a
   separate test result classifier tool.

### Packages and Dependency Direction

```text
test_observer_client  <-  charm_test_reporter  <-  charm_integration_testing
```

- `test_observer_client/` moves out of `charm_integration_testing` into its own uv workspace
  package. It adds the write endpoints (`PUT /v1/test-executions/start-test`,
  `PATCH /v1/test-executions/{id}`, `POST /v1/test-executions/{id}/junit`, events, links, reruns,
  and `GET /v1/applications/me`). Only idempotent operations are retried; eligibility is
  operation-aware, so an uncertain `start-test` without `ci_link` must not be retried.
- `charm_test_reporter/` provides generic reporting context, extras, JUnit upload, links, events,
  and lifecycle operations. It does not import, invoke, parse, or validate CIT's `RunSpec`.
- `charm_integration_testing/` depends on `charm_test_reporter` and `test_observer_client`. It owns
  `BaseRunSpec`, `RunSpec`, `LockedRunSpec`, `pytest` `--spec` / `--environment` / `--plan-only`
  handling, the bidirectional `RunSpec`/extras codec, a CLI adapter, and self-describing
  `charm_qa:spec:*` JUnit emission.
- **`test-scheduler` imports nothing from this repository.** Both `CharmTestProducerWorkflow`
  (update monitor) and `CharmTestDispatcherWorkflow` (dispatcher) run on the same Temporal worker
  (`sqa_worker.py`) and invoke `mise` tasks inside the selected
  `canonical/charm-integration-testing` checkout (`mise run setup -- --group runtime`
  installs Python, `uv`, and the workspace virtualenv). `test-scheduler` keeps its existing
  internal TO client and existing TO environment and test-plan formatting during migration.
  Moving all TO communication and duplicated formatting behind the reporter is a later goal.
- External maintainers invoke `charm-test-reporter` via a thin composite action in this repository
  or via `uvx` (passing
  `--with "git+https://github.com/canonical/charm-integration-testing@<ref>#subdirectory=test_observer_client"`
  alongside `--from "...#subdirectory=charm_test_reporter"` until published to PyPI, since `uvx`
  does not read root `[tool.uv.sources]`).

### Charm QA Realm Schema (`charm_qa:spec:*`) and TO v1 Column Projection

For integrated Charm QA runs (`charm_qa:test_suite: ["charm-integration-testing"]`), CIT validates
and converts `RunSpec` fields to `charm_qa:spec:*` extras. The reporter transports these without
interpreting the spec. The TO v1 projection for endpoint-free or absent neighbors remains to be
designed; those specs are supported by CIT but are not covered by the integration projection below.

| Key | Requirement / Rule |
| --- | --- |
| `charm_qa:test_suite` | Required: `["charm-integration-testing"]` |
| `charm_qa:spec:topology` | Required: `single-model` \| `cross-model` \| `cross-controller` |
| `charm_qa:spec:target.charm` | Required non-empty `str` |
| `charm_qa:spec:target.application` | Optional (emitted when set and not equal to `target.charm`) |
| `charm_qa:spec:target.channel` | Required: `<track>/<risk>[/<branch>]` |
| `charm_qa:spec:target.revision` | Required positive `int` (while TO v1 requires integer charm revisions) |
| `charm_qa:spec:target.arch` | Required non-empty `str` |
| `charm_qa:spec:target.juju` | Required: `<track>/<risk>[/<branch>]` |
| `charm_qa:spec:target.base` | Required: `<os>@<series>` |
| `charm_qa:spec:target.{k8s-api,lxd-api,o7k-api,s3-api}` | Top-level role flags; exactly one substrate (`k8s-api`, `lxd-api`, or `o7k-api`) is requested; `s3-api` is an additional service |
| `charm_qa:spec:target.endpoint` | Required non-empty `str` |
| `charm_qa:spec:target.role` | Required: `provider` \| `requirer` |
| `charm_qa:spec:target.interface` | Required non-empty `str` |
| `charm_qa:spec:neighbor.charm` | Required non-empty `str` |
| `charm_qa:spec:neighbor.application` | Optional (emitted when explicitly set to a non-default name) |
| `charm_qa:spec:neighbor.channel` | Optional (`<track>/<risk>[/<branch>]` when pinned in `RunSpec`) |
| `charm_qa:spec:neighbor.revision` | Optional (positive `int` when pinned in `RunSpec`) |
| `charm_qa:spec:neighbor.{k8s-api,lxd-api,o7k-api,s3-api}` | Role flags for a separate neighbor model; omitted in `single-model` |
| `charm_qa:spec:neighbor.endpoint` | Required non-empty `str` |
| `charm_qa:spec:tests` | Optional sorted list of test goal names when pinned in `RunSpec` |

`POST /v1/test-executions/{id}/junit` accumulates repeated `<testsuite>` `<property name="K"
value="V"/>` tags with the same `name` into deduplicated `dict[str, list[str]]` lists so
multi-value fields such as `tests` travel through JUnit and `PATCH /v1/test-executions/{id}`.
Extras are `dict[str, list[str]]`; TO merges values additively and deduplicates them, so neither
duplicates nor ordering are guaranteed. CIT's codec emits a requested flag such as
`charm_qa:spec:target.k8s-api: ["true"]`; omitted or `null` don't-care flags produce no key.
For `tests`, CIT rejects duplicate selections, emits sorted values, and compares canonical extras
independently of their received order; repeated identical transport values are deduplicated.

**TO v1 column projection.** The reporter accepts generic reporting context and validates TO's
column limits. CIT supplies its context; the scheduler may temporarily retain its existing
environment and test-plan formatting during migration. Existing SQA names remain byte-identical:

- **Artefact and build.** `family="charm"`, `name=charm`, `revision=revision`,
  `version=version or str(revision)` (`version` comes from `--version` when supplied, defaulting to
  `str(revision)` for CIT `RunSpec`), `track`/`stage`/`branch` parsed from `channel`, and
  `architecture=arch`.
- **Test plan.**
  - CIT (`charm_qa:test_suite == ["charm-integration-testing"]`):
    `integration/<provider_charm>:<endpoint>/<interface>/<requirer_charm>:<endpoint>` ordered by
    `target.role`.
  - Non-CIT (`--test-suite <name>`): `<test_suite>` verbatim (must not equal
    `charm-integration-testing` or start with `integration/`).
- **Environment name (`architecture=arch`).**
  - CIT: hardcoded substrate capability mapping `k8s-api` -> `kubernetes`, `lxd-api` -> `lxd`, and
    `o7k-api` -> `openstack` (ignoring non-substrate service capabilities such as `s3-api`), and
    hardcoded topology token formatting (`<target_sub>` for `single-model`,
    `cmr/<target_sub>/<neighbor_sub>` for `cross-model`, `ccr/<target_sub>/<neighbor_sub>` for
    `cross-controller`). The base descriptor `juju:<target.juju> <os>:<series> <topology_token>`
    renders unchanged when `role == "sqa"` (byte-identical to existing SQA environment names) and
    as `source:external <base_descriptor>` when `role == "external"`.
  - Non-CIT: repeatable `--env KEY=VALUE` pairs (unique keys without whitespace or `:`,
    `KEY != "source"`, values without whitespace) are sorted by key into
    `tokens = [f"{k}:{v}" ...]`, rendering `" ".join(tokens) if tokens else "default"` when
    `role == "sqa"` and `" ".join(["source:external", *tokens])` when `role == "external"`
    (`"source:external"` when `--env` is omitted).

**`RunSpec` extraction (`TO -> RunSpec`).** The reporter gets generic extras by execution ID;
the CIT adapter reconstructs `RunSpec` using the same codec. As a temporary
fallback for pre-cutover SQA `integration/...` executions without `charm_qa:spec:*` (which were all
created by the legacy scheduler with default application names, full-suite `tests=None`, unpinned
neighbor release, and substrate-only features), it reconstructs that default-valued `RunSpec` from
`(artefact, artefact_build, environment, test_plan)` (`environment.architecture` supplies
`target.arch`, substrate tokens map back to role flags, and on
self-integrations where `provider.charm == requirer.charm`, `target` takes the `provider` side
deterministically; the original orientation cannot always be recovered). External (`source:`),
non-`integration/`, or unparseable executions without
`charm_qa:spec:*` exit `2`.

### Planning and orchestration boundary

A suite `spec.yaml` is unresolved input; a suite `plan.yaml` is resolved output. They are separate
suite-owned Pydantic contracts with an explicit transformation. CIT emits `charm_qa:spec:*` from
the original spec. The suite also owns the runtime `environment.yaml` connection schema;
provisioning emits connections separately from both documents. The caller records and verifies
pinned implementation artifacts outside the plan. The reporter transports metadata without
interpreting the spec or plan. Planning and provisioning are separate from reporting; existing
CLI compatibility remains. Authoritative recorded-bundle execution requires
[#1418](https://github.com/canonical/charm-integration-testing/issues/1418) and caller or executor
verification of pinned implementation and dependency artifact identities, including the exact suite
commit for checkout-based execution.

Each suite attempt has its own identity, results, artifacts, and rerun, even when jobs are batched.
Workers provide per-attempt evidence; [ADR 0006](https://github.com/canonical/charm-integration-testing/pull/1469)
owns managed single-writer TO finalization, reruns, and reconciliation. The evidence identifies
the batch, job, attempt, catalogue revision, directed tuple, and plan, code, and artifact digests.
Callers and workers must keep private connections and secret contents out of TO extras, workflow
history, and public artifacts. A reporting outage must not retain capacity after cleanup. Exact
reporting and status mechanics remain to be designed and verified. Direct maintainer CI can report
without Temporal when it is the sole writer. Scheduling and provisioning are covered by
[ADRs 0001 and 0002](https://github.com/canonical/charm-integration-testing/pull/1489) and
[ADR 0005](https://github.com/canonical/charm-integration-testing/pull/1488).

### The Token Decides the Role

`charm-test-reporter` calls `GET /v1/applications/me` and checks the application name against the
hardcoded SQA application name (`solutions-qa`):

| Role | TO `Environment.name` Prefix | Allowed Execution Target |
| --- | --- | --- |
| `sqa` | None (unprefixed SQA environment) | Execution whose `Environment.name` has no `source:` prefix |
| `external` | `source:external` | Execution whose `Environment.name` is `source:external` or `source:external ...` |

SQA omits `source:` solely to preserve legacy environment names, just as topology is rendered
without its key. The prefix is temporary until TO tracks the reporter explicitly.

`--expect-role {sqa,external}` fails with exit code 2 if the token resolves to the wrong role, so
`charm-testing.yaml` and `test-scheduler` cannot accidentally create external executions. Any
mutating command given `--execution-id` fetches the target execution first and exits 2 if the
execution's `Environment.name` does not match the token's role. `rerun` is restricted to `sqa`
tokens because `test-scheduler` deletes `source:` reruns.

**This is a client-side guard, not a server security boundary.** Any token with `change_test` can
write to any execution by calling the TO HTTP API directly. Server-enforced isolation requires TO
to scope application tokens (for example to an environment prefix or artefact); until then, SQA
results are protected against direct API misuse by token distribution. Because
`/v1/applications/me` returns the API key, the tool never logs that response.

### Command-Line Interface

The following is a proposed interface, not the current CLI.

```text
usage: charm-test-reporter [-h] [--version] [--api-url URL] [--token TOKEN]
                           [--dry-run] [--output {text,json,yaml}] COMMAND ...

Report charm test results to Test Observer.

commands:
  start      claim an SQA execution (--execution-id --ci-link) or create/reuse
             one from generic reporting context and extras; marks
             IN_PROGRESS when a ci_link is present, leaves NOT_STARTED when
             unclaimed; prints execution id
  report     upload --junit FILE(s), attach links, and mark COMPLETED; starts
             an execution first when --execution-id is not given
             --fail-on-test-failure returns 1 if TO derives FAILED
  event      append a status event to an execution (--execution-id)
  upload     upload --junit FILE(s) to an execution (--execution-id)
  link       add deduplicated links to an execution (--execution-id)
  finish     mark an execution COMPLETED (--execution-id)
  rerun      request a rerun of an execution (--execution-id; sqa only)
  extras     get or set generic execution metadata (--execution-id)
  whoami     print the token's application name and role
  validate   validate inputs and print projected TO v1 fields without writing

global options:
  --api-url URL               Test Observer API URL [env: TEST_OBSERVER_API]
  --token TOKEN               Test Observer API token [env: TEST_OBSERVER_TOKEN]
  --dry-run                   print requests instead of sending writes
  --output {text,json,yaml}   output format (accepted before or after COMMAND) [default: text]

exit status:
  0  succeeded
  1  reported, with failed tests (only with --fail-on-test-failure)
  2  invalid input, schema/projection mismatch, or role mismatch
  3  Test Observer request failed
```

Inputs and producer workflows:

- **Inputs.** The reporter accepts generic reporting context, extras, JUnit, links, and role
  expectations. The precise CLI and extras API remain to be designed; it does not accept a
  `RunSpec` or interpret CIT metadata.
- **Update monitor (`CharmTestProducerWorkflow`).** Generates `RunSpec` documents and invokes a
  CIT-owned adapter using the same codec as JUnit. The adapter supplies the reporter with generic
  context and complete unresolved spec extras before dispatch. Executions remain `NOT_STARTED`
  until claimed; per-execution retry granularity alone does not make creation idempotent.
- **Dispatcher (`CharmTestDispatcherWorkflow`).** Polls pending reruns with its internal TO client,
  immediately deletes pending reruns where `environment.name` starts with `source:` or `test_plan`
  does not start with `integration/`. It obtains extras through the reporter and invokes CIT's
  inverse codec to reconstruct `RunSpec`. Managed planning, per-attempt evidence, and TO
  finalization follow ADR 0006 rather than creating a second finalizer.
- **SQA Charm QA (`charm-testing.yaml`).** For managed runs, the worker supplies per-attempt
  results and links as evidence; ADR 0006 owns TO finalization. A direct, unmanaged invocation
  can use the reporter itself when it is the sole writer.
- **Maintainer Charm QA.** CIT emits self-describing JUnit and supplies generic reporting context
  via its adapter; the reporter uploads the JUnit and caller-supplied links.
- **Maintainer unit and functional tests (arbitrary JUnit).** Standard JUnit XML carries no
  `charm_qa:*` properties:
  `charm-test-reporter report --junit unit-junit.xml --charm postgresql-k8s --channel 16/edge --revision 495 --arch amd64 --test-suite unit --env python=3.12 --ci-link "$CI_JOB_URL"`.

### Behaviour

- **Execution reuse per CI attempt.** TO's `start-test` reuses an execution by `ci_link`. For
  reporter-created executions, whenever `--ci-link` (explicit or auto-detected, such as GitHub's
  `.../runs/<id>/attempts/<n>`) has no `#` fragment, `charm-test-reporter` appends `#to-<hash12>`
  computed over generic reporting context and caller-supplied identity extras, enforcing TO's
  200-character limit. The design must distinguish matrix legs, including CIT specs that share
  projected TO v1 columns but differ in their unresolved fields. After `start-test`, the reporter
  verifies the returned execution's artefact,
  environment, test plan, and identity extras match the request and exits 2 on mismatch. The exact
  identity-extra selection and canonicalization are not yet designed and must be settled before
  enabling matrix-leg reuse. Caller-supplied fragments must also distinguish CI attempts and matrix
  legs.
- **Upload validation.** CIT validates its own spec and compares its canonical extras with the
  execution before uploading. The reporter transports generic properties to
  `POST /v1/test-executions/{id}/junit` in merge mode; zero-testcase planning JUnits are valid.
  `<system-err>` and `<testcase>` `<properties>` are ignored by TO. Enforcement of the reserved
  `charm_qa:*` namespace for non-CIT submissions remains to be designed without making the generic
  reporter parse CIT specs.
- **Partial creation.** A create without `ci_link` is non-idempotent, and a later extras write can
  fail after creation. Persist/reconcile the execution ID and verify complete extras before
  dispatch; the atomicity and recovery protocol remain to be designed. Do not retry an uncertain
  create as if it were idempotent. A mismatch detected after creation can also leave an execution
  behind; an error exit does not guarantee that nothing was written.
- **Migration.** Existing `static/environments.yaml` and consumers use `features`, including
  `arch=...`. Coordinate reader and writer rollout across CIT, scheduler, and sqa-ops; do not
  assume deployed consumers understand flags. Determine whether old `charm_qa:spec:*.features`
  metadata exists before removing support for it. Never append conflicting old and new values to
  add-only execution metadata.
- **Links.** Because TO does not deduplicate links
  ([canonical/test_observer#1013](https://github.com/canonical/test_observer/issues/1013)), `link`
  fetches existing `(label, url)` pairs first and posts only missing ones. Callers pass log URLs
  explicitly; the reporter never constructs Swift or GitHub artifact URLs.
- **Events, finish, and CI detection.** Events append on each call; `finish` uses `COMPLETED`,
  letting TO derive the result. Managed finalization, reruns, and retry semantics belong to
  ADR 0006. GitHub Actions auto-populates `--ci-link`; other CI systems pass it explicitly.

### `charm-testing.yaml` After the Change

The following direct, single-writer sketch does not describe managed Temporal worker finalization.

| Today | With `charm-test-reporter` (`--expect-role sqa`) |
| --- | --- |
| Target and suite args passed as separate workflow inputs | `execution_id` + resolved suite plan |
| `patch-test-execution` (`IN_PROGRESS`, `ci_link`) | `start --execution-id ID --ci-link URL` |
| `post-events` (seven events) | `event --execution-id ID NAME` |
| `post-execution-metadata` + `post-results` (`yq`/`jq`) | `report --execution-id ID --junit junit.xml --link "Logs=<URL>"` |
| `post-links` (hardcoded Swift URL) | Passed via `--link` from the log-upload step |
| `patch-test-execution` (`COMPLETED`) | Included in `report` |
| `trigger-rerun` | `rerun --execution-id ID` |

In this sketch, the workflow no longer parses JUnit XML and the old TO actions can be retired.

## Deferred from v1 (Out of Scope)

1. **`suite_ref` and `charm_qa:plan:*` metadata.** Recording resolved plan metadata or suite git
   refs in JUnit / TO execution metadata is deferred.
1. **Partial / half-locked specs.** Allowing unlocked `--spec` to preserve caller-supplied plan
   fields while resolving only omitted ones; v1 accepts either a fresh `RunSpec` or a complete
   `--locked` `LockedRunSpec`. This suite CLI compatibility does not define the standalone plan
   schema.
1. **TO v2 column-to-prop migration and execution-level attachment rules.** Duplicating TO v1
   columns (`charm`, `channel`, `revision`, `arch`, `version`, provenance, non-CIT `--env` tokens)
   into `charm:*` props awaits TO v2's cross-family specification, and unschedulable CIT runs keep
   ADR 0002's compatibility `test_build_bundle` result until TO supports execution-level attachment
   rules.
1. **Maintainer failure explanation ("why did it fail").** Explaining failures on reported results
   is handled by a separate test result classifier tool, not `charm-test-reporter`.
1. **Unpublished / local charms** ([SQT-1398](https://warthogs.atlassian.net/browse/SQT-1398)).
   TO currently requires an integer Charmhub `revision` on charm builds; reporting against
   unpublished commits awaits optional `revision` support in TO.
1. **Expanded Charm QA topologies.** Single-application specs (`neighbor` omitted), auto-resolving
   omitted `endpoint`/`role`/`interface`, input overrides on `neighbor.{arch, juju, base}`, and
   mixed `major.minor` Juju controller versions.
1. **TO auth, UI, and review scoping.** Scoped application tokens / OIDC, default UI filtering of
   `source:` environments, and defining the authoritative SQA application list in TO rather than
   in `charm-test-reporter`. Excluding external environments from artefact approval and protecting
   official results from unauthorized writes are prerequisites for external rollout
   ([ADR 0003](https://github.com/canonical/charm-integration-testing/pull/1490)).

## Consequences

- **Generic, lightweight reporter.** `charm_test_reporter` transports generic extras without
  importing CIT; CIT owns its spec schema and codec without an intermediate identity model.
- **Single-ref scheduler boundary.** `test-scheduler` imports nothing from this repository,
  removing cross-repo lockstep dependency bumps at the cost of subprocess invocation via `mise` in
  its selected CIT checkout.
- **Self-describing Charm QA runs and shared attachment rules.** `pytest --spec` emits
  `charm_qa:test_suite` and `charm_qa:spec:*` into JUnit XML. CIT supplies reporting context,
  and shared attachment rules match the resulting execution metadata.
- **Remaining TO gaps.** Until TO scopes application tokens and makes charm `revision` optional,
  server-side write isolation depends on token distribution and v1 reporting requires a published
  Charmhub revision.
