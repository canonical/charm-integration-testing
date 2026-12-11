# Report Charm Tests with `charm-test-reporter`

**Status**: Proposed.

Numbered after test-scheduler ADRs 0000-0003, which move to this directory in a follow-up.

## Context and Problem Statement

[ADR 0003](https://github.com/canonical/test-scheduler/pull/183) separates each test execution into
three orthogonal parts (Spec + Plan, Attester, Verdict), isolates external reports under a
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

- **Charm QA realm enforcement without suite dependencies.** Like a ResultDB realm wrapper,
  `charm-test-reporter` enforces SQA's Charm QA realm schema across producers (today and in TO v2
  unless TO adds server-side per-realm property schemas) and owns TO v1 column projection while
  depending only on `test_observer_client`, Pydantic, and PyYAML.
- **One spec schema (`RunSpec` -> `charm_qa:spec:*`).** CIT emits
  `charm_qa:test_suite=charm-integration-testing` and `charm_qa:spec:<field_path>` directly into
  `<testsuite><properties>` with no intermediate `CharmTestIdentity` model, `pytest --identity`
  flag, or conversion CLI.
- **Single-ref CLI boundary.** `test-scheduler` imports nothing from this repository and invokes
  all commands via `mise` in its cloned `main` checkout, eliminating pinned-ref vs cloned-`main`
  drift.
- **Separation of spec, environment, and plan.** Slot capabilities arrive via
  `--environment environment.yaml`; `run-spec.yaml` is pure intent and `run-plan.yaml` is a
  resolved plan embedding `origin: <RunSpec>`.
- **Token-derived provenance and shared triage.** Role and isolation come from
  `GET /v1/applications/me`, not a caller-supplied `source` string; future attachment rules match
  on `execution_metadata` and test result fields so external runs match SQA rules automatically,
  while issue views do not filter by source by default.
- **CI/host agnostic, deterministic, idempotent, and SQA-compatible.** Works on any CI or log
  host, keeps SQA environment names, test plans, history, reruns, reviews, and attachment rules
  byte-identical, and keeps `charm_test_reporter` and `test_observer_client` free of Juju,
  Kubernetes, and suite dependencies.

## Considered Options

1. **Publish the composite actions.** GitHub-only, untestable, and callers repeat target fields.
1. **Import `charm_integration_testing` inside `charm_test_reporter` or `test-scheduler`.** Pulls
   Juju, Kubernetes, and S3 dependencies into unit-test reporting or splits the scheduler boundary
   across a pinned package ref and a cloned `main` checkout.
1. **Introduce an intermediate `CharmTestIdentity` wrapper model.** Adds a third schema
   (`charm_qa:identity:*`), `pytest --identity`, and stream-conversion glue alongside `RunSpec`
   and TO `execution_metadata`.
1. **Enforce the Charm QA realm schema (`charm_qa:spec:*`) and TO v1 projection in
   `charm-test-reporter`, emit self-describing CIT JUnit from `pytest --spec`, and invoke via
   `mise` from `test-scheduler`** (chosen). Keeps dependencies acyclic and eliminates redundant
   schemas and two-ref drift.

## Decision Outcome

### Three Orthogonal Parts of a Test Execution

1. **Spec + Plan.** Unresolved `RunSpec` fields are recorded in TO `execution_metadata` as
   `charm_qa:test_suite: ["charm-integration-testing"]` and `charm_qa:spec:<field_path>`; resolved
   `LockedRunSpec` (`run-plan.yaml`) records what actually ran. Fields already stored in TO v1
   columns (`charm`, `channel`, `revision`, `arch`, `version`, provenance, and non-CIT
   `--test-suite` / `--env` tokens) are not duplicated as `charm:*` metadata props today
   (`charm_qa:charm` is already used by CIT for deployed bundle charms); cross-family column-to-prop
   migration belongs to TO v2. Neither `suite_ref` nor `charm_qa:plan:*` metadata is emitted to
   JUnit in v1.
1. **Attester (Provenance).** `ci_link`, links, and the authenticated TO `Application` behind the
   API token (`GET /v1/applications/me`). There is no `source` field in `RunSpec`, JUnit, or CLI
   flags.
1. **Verdict.** Test results, CIT's `charm_qa:failure:*` / `charm_qa:planning:failure:*`
   diagnostics, and any non-`charm_qa:*` `<testsuite>` properties passed through verbatim (while
   `charm_qa:*` is reserved exclusively for `charm-integration-testing` and rejected on non-CIT
   uploads). Explaining failures to maintainers ("why did it fail") is a separate test result
   classifier tool.

### Packages and Dependency Direction

```text
test_observer_client  <-  charm_test_reporter  <-  charm_integration_testing
```

- `test_observer_client/` moves out of `charm_integration_testing` into its own uv workspace
  package. It adds the write endpoints (`PUT /v1/test-executions/start-test`,
  `PATCH /v1/test-executions/{id}`, `POST /v1/test-executions/{id}/junit`, events, links, reruns,
  and `GET /v1/applications/me`) and retries only idempotent requests.
- `charm_test_reporter/` is a new uv workspace package providing the `charm-test-reporter` CLI and
  Python library: Charm QA realm schema validation (`charm_qa:test_suite`, `charm_qa:spec:*`), TO
  v1 column projection and `RunSpec` extraction (`spec`), JUnit upload validation, and ADR 0002's
  compatibility `test_build_bundle` helper. It depends only on `test_observer_client`, Pydantic,
  and PyYAML, and never imports `charm_integration_testing`.
- `charm_integration_testing/` depends on `charm_test_reporter` and `test_observer_client`. It owns
  `BaseRunSpec`, `RunSpec`, `LockedRunSpec`, `pytest` `--spec` / `--environment` / `--plan-only`
  handling, and self-describing `charm_qa:spec:*` JUnit emission.
- **`test-scheduler` imports nothing from this repository.** Both `CharmTestProducerWorkflow`
  (update monitor) and `CharmTestDispatcherWorkflow` (dispatcher) run on the same Temporal worker
  (`sqa_worker.py`) and invoke `mise` tasks inside the single cloned
  `canonical/charm-integration-testing` `main` checkout (`mise run setup -- --group runtime`
  installs Python, `uv`, and the workspace virtualenv). `test-scheduler` keeps its existing
  internal TO client only for scheduler-specific APIs (polling pending reruns,
  `mark_reruns_silently`, and deleting pending reruns).
- External maintainers invoke `charm-test-reporter` via a thin composite action in this repository
  or via `uvx` (passing
  `--with "git+https://github.com/canonical/charm-integration-testing@<ref>#subdirectory=test_observer_client"`
  alongside `--from "...#subdirectory=charm_test_reporter"` until published to PyPI, since `uvx`
  does not read root `[tool.uv.sources]`).

### Charm QA Realm Schema (`charm_qa:spec:*`) and TO v1 Column Projection

For Charm QA runs (`charm_qa:test_suite: ["charm-integration-testing"]`), `charm_test_reporter`
validates `charm_qa:spec:*` keys corresponding 1:1 to `RunSpec` field paths (enforcing TO's
200-character category and value limits):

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
| `charm_qa:spec:target.features` | Required list of registered capabilities (`k8s-api`, `lxd-api`, `o7k-api`, `s3-api`) with **exactly one** substrate (`k8s-api`, `lxd-api`, or `o7k-api`) |
| `charm_qa:spec:target.endpoint` | Required non-empty `str` |
| `charm_qa:spec:target.role` | Required: `provider` \| `requirer` |
| `charm_qa:spec:target.interface` | Required non-empty `str` |
| `charm_qa:spec:neighbor.charm` | Required non-empty `str` |
| `charm_qa:spec:neighbor.application` | Optional (emitted when explicitly set to a non-default name) |
| `charm_qa:spec:neighbor.channel` | Optional (`<track>/<risk>[/<branch>]` when pinned in `RunSpec`) |
| `charm_qa:spec:neighbor.revision` | Optional (positive `int` when pinned in `RunSpec`) |
| `charm_qa:spec:neighbor.features` | Required when `topology != "single-model"` (same capability/substrate rule as `target.features`); omitted in `single-model` |
| `charm_qa:spec:neighbor.endpoint` | Required non-empty `str` |
| `charm_qa:spec:tests` | Optional sorted list of test goal names when pinned in `RunSpec` |

`POST /v1/test-executions/{id}/junit` accumulates repeated `<testsuite>` `<property name="K"
value="V"/>` tags with the same `name` into deduplicated `dict[str, list[str]]` lists so
multi-value fields (`*.features`, `tests`) round-trip losslessly through JUnit and
`PATCH /v1/test-executions/{id}`.

**TO v1 column projection (owned by `charm_test_reporter`).** `charm_test_reporter` projects
validated CIT specs and non-CIT CLI inputs onto TO v1's columns, rejecting any `environment.name`
or `test_plan` over 200 characters with exit `2`:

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

**`RunSpec` extraction (`TO -> RunSpec`).** `charm-test-reporter spec --execution-id ID`
reconstructs `RunSpec` from `charm_qa:spec:*` in `execution_metadata` when present. As a temporary
fallback for pre-cutover SQA `integration/...` executions without `charm_qa:spec:*` (which were all
created by the legacy scheduler with default application names, full-suite `tests=None`, unpinned
neighbor release, and substrate-only features), it reconstructs that default-valued `RunSpec` from
`(artefact, artefact_build, environment, test_plan)` (`environment.architecture` supplies
`target.arch`, substrate tokens map back to `k8s-api` / `lxd-api` / `o7k-api`, and on
self-integrations where `provider.charm == requirer.charm`, `target` takes the `provider` side
deterministically). External (`source:`), non-`integration/`, or unparseable executions without
`charm_qa:spec:*` exit `2`.

### Unified `run-spec.yaml`, `--environment`, and `run-plan.yaml`

```text
run-spec.yaml  --(--spec run-spec.yaml --environment env.yaml --plan-only --plan-output run-plan.yaml)-->  run-plan.yaml
run-plan.yaml  --(--spec run-plan.yaml --locked --junitxml junit.xml)------------------------------------->  junit.xml
```

`run-spec.yaml` (`RunSpec`) and `run-plan.yaml` (`LockedRunSpec`) share one YAML schema: a plan is
a spec with every resolvable field populated plus `origin: <RunSpec>` preserving the unresolved
input spec. Passing `--spec run-spec.yaml` without `--locked` resolves missing fields at session
start; passing `--spec run-plan.yaml --locked` forbids resolution and fails validation if any
resolvable field is missing or if `plan.fulfills(plan.origin)` fails.

Slot capabilities are passed separately via `--environment environment.yaml` rather than embedded
in `run-spec.yaml` or `run-plan.yaml`:

```yaml
# environment.yaml (passed via --environment during --plan-only / collection)
host:
  arch: amd64
target:
  arch: amd64
  features:
    - k8s-api
    - s3-api
neighbor:                           # omitted/null when topology == single-model
  arch: amd64
  features:
    - lxd-api
```

```yaml
# Resolved run-plan.yaml example (an unlocked run-spec.yaml omits "# resolvable" fields)
version: 1                          # optional (default: 1)
topology: cross-model               # optional (default: single-model) | cross-model | cross-controller
suite_commit: 1a2b3c4d5e6f...       # resolvable (filled by --plan-only; required by --locked)
origin:                             # resolvable (unresolved RunSpec embedded in run-plan.yaml; required by --locked)
  ...

host:                               # resolvable (filled by --plan-only; required by --locked)
  arch: amd64
  juju: 3/stable
  juju_version: 3.6.30
  juju_revision: 37192

target:                             # required
  charm: postgresql-k8s             # required
  application: postgresql-k8s       # optional (default: target.charm)
  channel: 16/stable                # required in Charm QA v1 (track/risk[/branch])
  revision: 495                     # required in Charm QA v1
  downgrade_revision: 480           # resolvable: int or explicit null (required key in --locked)
  arch: amd64                       # required in Charm QA v1
  juju: 3/stable                    # required in Charm QA v1
  juju_version: 3.6.30              # resolvable (Snap Store version for (target.juju, target.arch))
  base: ubuntu@24.04                # required in Charm QA v1 (<os>@<series>)
  features:                         # required in Charm QA v1; updated in plan to bundle requirements
    - k8s-api
    - s3-api
  endpoint: s3-parameters           # required in Charm QA v1
  role: requirer                    # required in Charm QA v1 (provider | requirer)
  interface: s3                     # required in Charm QA v1
  deployment: {...}                 # resolvable (BundleBuilder bundle mapping; required by --locked)

neighbor:                           # required in Charm QA v1
  charm: s3-integrator              # required
  application: s3-integrator        # optional (default: neighbor.charm, or <charm>-neighbor on self-relation)
  channel: latest/stable            # optional in spec; resolvable in plan
  revision: 145                     # optional in spec; resolvable in plan
  arch: amd64                       # resolvable (rejected in Charm QA v1 input)
  juju: 3/stable                    # resolvable (rejected in Charm QA v1 input)
  juju_version: 3.6.30              # resolvable
  base: ubuntu@22.04                # resolvable (rejected in Charm QA v1 input; chosen by BundleBuilder)
  features:                         # optional when topology != single-model (null in single-model)
    - lxd-api
  endpoint: s3-credentials          # required in Charm QA v1
  deployment: {...}                 # resolvable when topology != single-model (null in single-model)

tests:                              # optional unordered goal filter (null/omitted = full suite; kept unexpanded)
  - test_deploy
```

Validation, planning, and JUnit rules:

- **Model split (`BaseRunSpec`) and `origin` fulfillment.** In v1, `RunSpec(BaseRunSpec)` rejects
  pre-filled plan-only fields (`suite_commit`, `origin`, `host`, `*.juju_version`, `*.deployment`,
  `target.downgrade_revision`, and `neighbor.{arch, juju, base}`), while
  `LockedRunSpec(BaseRunSpec)` requires them and validates `plan.fulfills(plan.origin)`. On
  `LockedRunSpec`, `"downgrade_revision" in target.model_fields_set` distinguishes an explicit
  `downgrade_revision: null` (no downgrade candidate exists) from an omitted field; in
  `single-model`, `neighbor.features` and `neighbor.deployment` must be `None`.
- **Capability `features` and `s3-api`.** Because `arch`, `juju`, `juju_version`, and `base` are
  typed fields, `features` lists contain only capability and service names (`k8s-api`, `lxd-api`,
  `o7k-api`, `s3-api`), with **exactly one** substrate per active model (`target.features`, plus
  `neighbor.features` when `topology != "single-model"`). An unresolved spec may request
  `[k8s-api]`, `--environment` advertises `[k8s-api, s3-api]`, and `--plan-only` updates
  `target.features` (and `neighbor.features` when `topology != "single-model"`) in `run-plan.yaml`
  to the solved bundle's required capability features (e.g. `[k8s-api, s3-api]`), which
  `.github/actions/setup-environment/setup-local` reads directly.
- **Juju resolution and `major.minor` check.** `--plan-only` queries Snap Store
  `/v2/snaps/info/juju` once to resolve `(role.juju, role.arch)` for `host` (`host.arch` from
  `--environment` or `dpkg --print-architecture`; `host.juju` from `target.juju`), `target`, and
  `neighbor`, populating `host.{juju_version, juju_revision}` and `{target, neighbor}.juju_version`
  and enforcing equal `major.minor` across all three (allowing patch differences across
  architectures). `--locked` installs `host.juju_revision` (`snap download juju --revision=<rev>`,
  `snap ack`, `snap install`, hold refreshes) when managing snaps, or verifies `juju version`
  equals `host.juju_version`.
- **`downgrade_revision` resolution.** After `BundleBuilder.build()` succeeds, `--plan-only`
  queries `TestObserverClient` and `CharmhubClient` for the previous revision supporting
  `target.base`. If `--test-observer-api` is unconfigured or `target.channel` has a `/branch`, it
  resolves `downgrade_revision: null` with a log warning; if `--test-observer-api` is configured
  (`test-scheduler`), TO 5xx or network errors exit 7 (`PLAN_ERROR_EXIT_CODE`) so transient TO
  outages remain queued rather than locking `null`.
- **Self-describing CIT JUnit.** When `--spec` is passed, CIT emits
  `charm_qa:test_suite=charm-integration-testing` and `charm_qa:spec:<field_path>` from
  `spec.origin` (or `spec`) as `<testsuite>` properties in `junit.xml`, ensuring resolved plan
  fields (such as `s3-api` or resolved `neighbor.{channel, revision}`) never leak into
  `charm_qa:spec:*`. `--plan-only` failure JUnits contain zero test cases,
  `charm_qa:test_suite=charm-integration-testing`, `charm_qa:spec:*`, and
  `charm_qa:planning:failure:*` `<testsuite>` properties (exit 6 when rejected, exit 7 on
  planner/infrastructure error, per ADR 0002 in
  [canonical/test-scheduler#169](https://github.com/canonical/test-scheduler/pull/169)).

### The Token Decides the Role

`charm-test-reporter` calls `GET /v1/applications/me` and checks the application name against the
hardcoded SQA application name (`solutions-qa`):

| Role | TO `Environment.name` Prefix | Allowed Execution Target |
| --- | --- | --- |
| `sqa` | None (unprefixed SQA environment) | Execution whose `Environment.name` has no `source:` prefix |
| `external` | `source:external` | Execution whose `Environment.name` is `source:external` or `source:external ...` |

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

```text
usage: charm-test-reporter [-h] [--version] [--api-url URL] [--token TOKEN]
                           [--dry-run] [--output {text,json,yaml}] COMMAND ...

Report charm test results to Test Observer.

commands:
  start      claim an SQA execution (--execution-id --ci-link) or create/reuse
             one from --spec FILE (CIT) or non-CIT target flags; marks
             IN_PROGRESS when a ci_link is present, leaves NOT_STARTED when
             unclaimed; prints execution id
  report     upload --junit FILE(s), attach links, and mark COMPLETED; starts
             an execution first when --execution-id is not given (reading CIT
             charm_qa:spec:* from JUnit or using non-CIT target flags)
  event      append a status event to an execution (--execution-id)
  upload     upload --junit FILE(s) to an execution (--execution-id)
  link       add deduplicated links to an execution (--execution-id)
  finish     mark an execution COMPLETED (--execution-id)
  rerun      request a rerun of an execution (--execution-id; sqa only)
  spec       reconstruct a CIT execution's RunSpec from TO (--execution-id)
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
  2  invalid input, schema/projection mismatch, or role mismatch; nothing written
  3  Test Observer request failed
```

Inputs and producer workflows:

- **Realm inputs (no `--state-file` or `--source`).** `start` accepts `--spec FILE` (`-` for
  stdin) for CIT or explicit non-CIT flags (`--charm`, `--channel`, `--revision`, `--arch`,
  `--version`, `--test-suite`, and repeatable `--env KEY=VALUE` with `KEY != "source"`). `report`
  and `upload` accept repeatable `--junit FILE`; when `report` is given `--junit` with
  `charm_qa:test_suite=charm-integration-testing`, it reads `charm_qa:spec:*` directly from the
  JUnit XML (optional `--version` or matching target flags may accompany it, exiting 2 on any
  conflict). `validate` accepts `--junit FILE`, `--spec FILE`, or non-CIT flags (defaulting to
  `--role external` offline). `start` and `report` accept `--ci-link URL`, repeatable
  `--link LABEL=URL`, and `--expect-role {sqa,external}`; `report` adds `--fail-on-test-failure`.
- **Update monitor (`CharmTestProducerWorkflow`).** Generates `RunSpec` YAML documents and runs
  `mise run charm-test-reporter -- start --spec - --expect-role sqa --output json` per spec
  (validating the Charm QA realm schema, writing `charm_qa:test_suite` and `charm_qa:spec:*`,
  leaving each unclaimed execution `NOT_STARTED`, and preserving per-test Temporal retry
  granularity), then calls `mark_reruns_silently`.
- **Dispatcher (`CharmTestDispatcherWorkflow`).** Polls pending reruns with its internal TO client,
  immediately deletes pending reruns where `environment.name` starts with `source:` or `test_plan`
  does not start with `integration/`, reconstructs `RunSpec` via
  `mise run charm-test-reporter -- spec --execution-id ID --output yaml > /tmp/run-spec.yaml`
  (deleting any non-CIT rerun), creates a fresh `NOT_STARTED` execution via
  `start --spec /tmp/run-spec.yaml --expect-role sqa --output json` when
  `rerun.test_execution.ci_link is not None`, plans via `mise` with
  `pytest --spec /tmp/run-spec.yaml --environment /tmp/environment.yaml --plan-only --plan-output /tmp/run-plan.yaml --junitxml /tmp/plan.xml`,
  and reports planning JUnit, status events, and ADR 0002's compatibility `test_build_bundle` via
  `mise run charm-test-reporter`.
- **SQA Charm QA (`charm-testing.yaml`).** Receives `execution_id` and `run-plan.yaml`, runs
  `pytest --spec run-plan.yaml --locked --junitxml junit.xml`, and reports via:
  `mise run charm-test-reporter -- report --execution-id "$EXECUTION_ID" --expect-role sqa --ci-link "$CI_RUN_URL" --junit junit.xml --link "Logs=$LOGS_URL"`.
- **Maintainer Charm QA.**
  `pytest --spec run-spec.yaml --junitxml junit.xml` followed by:
  `charm-test-reporter report --junit junit.xml --ci-link "$CI_JOB_URL" --link "Logs=$LOGS_URL"`.
- **Maintainer unit and functional tests (arbitrary JUnit).** Standard JUnit XML carries no
  `charm_qa:*` properties:
  `charm-test-reporter report --junit unit-junit.xml --charm postgresql-k8s --channel 16/edge --revision 495 --arch amd64 --test-suite unit --env python=3.12 --ci-link "$CI_JOB_URL"`.

### Behaviour

- **Execution reuse per CI attempt.** TO's `start-test` reuses an execution by `ci_link`. For
  reporter-created executions, whenever `--ci-link` (explicit or auto-detected, such as GitHub's
  `.../runs/<id>/attempts/<n>`) has no `#` fragment, `charm-test-reporter` appends `#to-<hash12>`
  computed over `(role, artefact_build, environment.name, test_plan, canonical_charm_qa_spec)`
  (where `canonical_charm_qa_spec` is the sorted `(key, values)` tuple of `charm_qa:spec:*` for CIT
  runs and empty for non-CIT runs), enforcing TO's 200-character limit. Matrix legs in one workflow
  run or CI job (including CIT specs that share projected TO v1 columns while differing in `tests`,
  `s3-api`, `neighbor.{channel, revision}`, or `application`) therefore get distinct executions,
  retrying the reporter within the same attempt reuses its execution, and a new CI attempt creates a
  new execution. After `start-test`, the reporter verifies the returned execution's artefact,
  environment, test plan, and any stored `charm_qa:spec:*` match the request and exits 2 on any
  mismatch.
- **Realm validation on upload.** On `upload` and `report`, if the target execution or JUnit is a
  CIT run (`charm_qa:test_suite=charm-integration-testing` or `integration/...` test plan),
  `charm-test-reporter` validates `charm_qa:spec:*` when present in JUnit and verifies it matches
  the target execution's projected TO v1 fields and any existing `charm_qa:spec:*` (exiting 2 on
  mismatch; ADR 0002's synthetic `test_build_bundle` compatibility JUnit carries only
  `charm_qa:failure:*` and is allowed on an existing CIT execution). On non-CIT executions, any
  `<testsuite>` `<property>` starting with `charm_qa:` exits 2, reserving `charm_qa:*` for CIT,
  while non-`charm_qa:*` `<testsuite>` properties pass through verbatim to
  `POST /v1/test-executions/{id}/junit` (merge mode, which accepts zero-testcase planning JUnits
  and upserts test cases). `<system-err>` and `<testcase>` `<properties>` are ignored by TO, and
  test case names are never rewritten.
- **Links.** Because TO does not deduplicate links
  ([canonical/test_observer#1013](https://github.com/canonical/test_observer/issues/1013)), `link`
  fetches existing `(label, url)` pairs first and posts only missing ones. Callers pass log URLs
  explicitly; the reporter never constructs Swift or GitHub artifact URLs.
- **Events, finish, and CI detection.** Events append on each call; `finish` (`COMPLETED`, letting
  TO derive `PASSED` or `FAILED`) and `rerun` are idempotent. GitHub Actions auto-populates
  `--ci-link`; other CI systems pass it explicitly.

### `charm-testing.yaml` After the Change

| Today | With `charm-test-reporter` (`--expect-role sqa`) |
| --- | --- |
| Target and suite args passed as separate workflow inputs | `execution_id` + `run-plan.yaml` (`pytest --spec run-plan.yaml --locked`) |
| `patch-test-execution` (`IN_PROGRESS`, `ci_link`) | `start --execution-id ID --ci-link URL` |
| `post-events` (seven events) | `event --execution-id ID NAME` |
| `post-execution-metadata` + `post-results` (`yq`/`jq`) | `report --execution-id ID --junit junit.xml --link "Logs=<URL>"` |
| `post-links` (hardcoded Swift URL) | Passed via `--link` from the log-upload step |
| `patch-test-execution` (`COMPLETED`) | Included in `report` |
| `trigger-rerun` | `rerun --execution-id ID` |

The workflow no longer parses JUnit XML, and `.github/actions/test-observer/*` are deleted.

## Deferred from v1 (Out of Scope)

1. **`suite_ref` and `charm_qa:plan:*` metadata.** Recording resolved plan metadata or suite git
   refs in JUnit / TO execution metadata is deferred.
1. **Partial / half-locked specs.** Allowing unlocked `--spec` to preserve caller-supplied plan
   fields while resolving only omitted ones; v1 accepts either a fresh `RunSpec` or a complete
   `--locked` `LockedRunSpec`.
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
   `source:` environments, excluding `source:` environments from artefact approval reviews, and
   defining the authoritative SQA application list in TO rather than in `charm-test-reporter`.

## Required Changes Elsewhere

- [canonical/test-scheduler#169](https://github.com/canonical/test-scheduler/pull/169) (ADRs
  0000-0002): `mise` CLI boundary (zero CIT Python imports), `charm_qa:spec:*` realm metadata,
  `pytest --spec --environment --plan-only`, `LockedRunSpec.origin`, `source:` and non-`integration/`
  rerun deletion, and `major.minor` Juju checks across `host`/`target`/`neighbor`.
- [canonical/test-scheduler#183](https://github.com/canonical/test-scheduler/pull/183) (ADR 0003)
  and [canonical/test-scheduler#185](https://github.com/canonical/test-scheduler/pull/185): three
  execution parts, Charm QA realm schema (`charm_qa:spec:*`), `source:external` TO v1 projection
  shim, multi-value JUnit property accumulation, and `charm_qa:*` namespace reservation.
- [#1328](https://github.com/canonical/charm-integration-testing/pull/1328): rework `--run-spec` to
  `--spec [--locked]`, `--environment`, `BaseRunSpec`/`RunSpec`/`LockedRunSpec` (`origin` +
  `fulfills`), and self-describing `charm_qa:spec:*` JUnit emission.
- [#1459](https://github.com/canonical/charm-integration-testing/pull/1459): `--plan-only` over
  `RunSpec` -> `LockedRunSpec` + `--environment` (Snap Store Juju resolution, capability `features`
  including `s3-api`, `downgrade_revision`, and `charm_qa:planning:failure:*` JUnit properties).
- [#1414](https://github.com/canonical/charm-integration-testing/issues/1414): install pinned
  `host.juju_revision` snap during setup (mise cannot pin snap revisions, per
  [#1438](https://github.com/canonical/charm-integration-testing/pull/1438)).
- [#1457](https://github.com/canonical/charm-integration-testing/pull/1457) and
  [#1443](https://github.com/canonical/charm-integration-testing/issues/1443): pass runner labels
  from `test-scheduler` into `charm-testing.yaml`.

## Consequences

- **Realm-enforced, lightweight reporter.** `charm_test_reporter` enforces SQA's Charm QA realm
  schema and owns TO v1 column projection across SQA Charm QA, maintainer Charm QA, and arbitrary
  unit/functional JUnit tests without importing `charm_integration_testing` or introducing an
  intermediate identity model.
- **Single-ref scheduler boundary.** `test-scheduler` imports nothing from this repository,
  removing cross-repo lockstep dependency bumps at the cost of subprocess invocation via `mise` in
  its cloned CIT `main` checkout.
- **Self-describing Charm QA runs and shared attachment rules.** `pytest --spec` emits
  `charm_qa:test_suite` and `charm_qa:spec:*` into JUnit XML, so maintainer CIT runs report with no
  target flags, match SQA's `execution_metadata` attachment rules automatically, and reconstruct
  cleanly via `charm-test-reporter spec`.
- **Remaining TO gaps.** Until TO scopes application tokens and makes charm `revision` optional,
  server-side write isolation depends on token distribution and v1 reporting requires a published
  Charmhub revision.
