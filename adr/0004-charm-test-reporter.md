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

Each TO execution also needs a durable record of the unresolved identity it was created to test so
reruns and maintainers can reconstruct the exact inputs without coupling `charm-test-reporter` to
`RunSpec` or coupling `test-scheduler` to pinned Python imports from this repository.

## Decision Drivers

- **Suite-agnostic reporter.** `charm-test-reporter` owns `CharmTestIdentity`, TO projection, and
  reporting, with zero knowledge of `RunSpec` or `charm_integration_testing`, so arbitrary unit and
  functional tests are not forced into Charm QA's spec schema.
- **Single-ref CLI boundary for `test-scheduler`.** `test-scheduler` imports nothing from this
  repository; both its update monitor and dispatcher invoke `mise` tasks inside the single cloned
  `canonical/charm-integration-testing` `main` checkout, eliminating pinned-ref vs cloned-`main`
  drift.
- **Input/output symmetry in `pytest`.** `pytest` accepts `--spec FILE [--locked]` or
  `--identity FILE` directly and writes `charm_qa:identity:*` `<testsuite>` properties into JUnit
  XML, making maintainer Charm QA runs self-describing and eliminating separate conversion tools.
- **Separation of spec, environment, and plan.** Slot capabilities are passed via
  `--environment environment.yaml`, keeping `run-spec.yaml` pure intent and `run-plan.yaml` a
  resolved plan that embeds `origin: <RunSpec>`.
- **Token-derived provenance.** Role and isolation come from the authenticated TO `Application`
  (`GET /v1/applications/me`), not a caller-supplied `source` string.
- **Any CI and log host, deterministic targets, idempotent retries, and byte-identical SQA
  compatibility** with existing environment names, test plans, history, reruns, environment reviews,
  and attachment rules.
- **Lightweight install.** `charm_test_reporter` and `test_observer_client` carry no Juju,
  Kubernetes, or suite dependencies.

## Considered Options

1. **Publish the composite actions.** GitHub-only, untestable, and callers repeat identity fields.
1. **Have `charm-test-reporter` own `RunSpec`.** Forces maintainers' unit and functional tests into
   Charm QA's `RunSpec` schema and couples the generic reporter to `charm_integration_testing`.
1. **Have `test-scheduler` import `charm_test_reporter` as a pinned Python package while cloning
   this repository at `main` in the dispatcher.** Splits one boundary across two git refs and
   forces lockstep dependency bumps between repositories.
1. **Suite-agnostic `CharmTestIdentity` in `charm-test-reporter`, self-describing CIT JUnit with
   `pytest --identity FILE`, and `mise`-managed CLI invocation from `test-scheduler`** (chosen).
   Dependencies stay strictly acyclic, `pytest` handles both `--spec` and `--identity`, and
   `test-scheduler` invokes everything through `mise` in its single cloned CIT `main` checkout.

## Decision Outcome

### Three Orthogonal Parts of a Test Execution

1. **Spec + Plan.** Unresolved `CharmTestIdentity` records what is being tested; resolved
   `LockedRunSpec` (`run-plan.yaml`) records what actually ran. Neither `suite_ref` nor
   `charm_qa:plan:*` metadata is emitted to JUnit in v1.
1. **Attester (Provenance).** `ci_link`, links, and the authenticated TO `Application` behind the
   API token (`GET /v1/applications/me`). There is no `source` field in `CharmTestIdentity`,
   `RunSpec`, JUnit, or CLI flags.
1. **Verdict.** Test results, `charm_qa:failure:*` / `charm_qa:planning:failure:*` diagnostics, and
   any non-`charm_qa:*` `<testsuite>` properties, which `charm-test-reporter` rewrites to
   `charm_qa:external:<name>` before upload.

### Packages and Dependency Direction

```text
test_observer_client  <-  charm_test_reporter  <-  charm_integration_testing
```

- `test_observer_client/` moves out of `charm_integration_testing` into its own uv workspace
  package. It adds the write endpoints (`PUT /v1/test-executions/start-test`,
  `PATCH /v1/test-executions/{id}`, `POST /v1/test-executions/{id}/junit`, events, links, reruns,
  and `GET /v1/applications/me`) and retries only idempotent requests.
- `charm_test_reporter/` is a new uv workspace package providing the `charm-test-reporter` CLI and
  Python library: suite-agnostic `CharmTestIdentity`, temporary TO projection shim and legacy
  extraction, JUnit upload with `charm_qa:external:*` rewriting, and ADR 0002's compatibility
  `test_build_bundle` helper. It depends only on `test_observer_client`, Pydantic, and PyYAML.
- `charm_integration_testing/` depends on `charm_test_reporter` and `test_observer_client`. It owns
  `BaseRunSpec`, `RunSpec`, `LockedRunSpec`, `RunSpec.to_identity()` / `RunSpec.from_identity()`,
  `pytest` `--spec` / `--identity` / `--environment` handling, self-describing JUnit emission, and
  an invokable module entry point (wrapped by a `mise` task) that converts a multi-document
  `RunSpec` YAML stream on stdin into `CharmTestIdentity` YAML documents on stdout with zero
  network calls. There is no fourth workspace package and no separate `to-spec` CLI.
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

### Suite-Agnostic `CharmTestIdentity` and Temporary TO Projection Shim

`charm_test_reporter` defines `CharmTestIdentity` as a suite-agnostic Pydantic model:

| Field | Type / Rule |
| --- | --- |
| `charm` | `str` (required) |
| `channel` | `str` (`<track>/<risk>[/<branch>]`, required) |
| `revision` | `int` (required while TO requires integer charm revisions) |
| `arch` | `str` (default `"amd64"`) |
| `version` | `str \| None` (default `None`; projects as `str(revision)` when omitted) |
| `test_suite` | `str` (required; `"charm-integration-testing"` is reserved for CIT) |
| `extra` | `dict[str, list[str]]` (default `{}`; values sorted, deduplicated non-empty strings) |

**Storage in TO `execution_metadata`.** Core fields are written as
`charm_qa:identity:<field>: [<value>]` (omitting `version` when `None`), and each `extra` entry is
written as `charm_qa:identity:extra:<key>: [<values>]`, validating keys and values against TO's
200-character limit. `POST /v1/test-executions/{id}/junit` accumulates repeated `<testsuite>`
`<property name="K" value="V"/>` tags with the same `name` into a multi-value
`dict[str, list[str]]` list so `extra` keys with multiple values (such as `target.features`) round-
trip losslessly through JUnit as well as `PATCH /v1/test-executions/{id}`.

**Temporary TO projection shim (`CharmTestIdentity -> TO`).** Until TO supports first-class
execution identity and native external siloing, `charm_test_reporter` projects `CharmTestIdentity`
onto TO's existing fields in a single isolated compatibility layer:

- **Artefact and build.** `family="charm"`, `name=charm`, `revision=revision`,
  `version=version or str(revision)`, `track`/`stage`/`branch` parsed from `channel`, and
  `arch=arch`.
- **Test plan.**
  - When `test_suite == "charm-integration-testing"`: renders
    `integration/<provider_charm>:<endpoint>/<interface>/<requirer_charm>:<endpoint>` directly from
    `extra` (`target.endpoint`, `target.role`, `target.interface`, `neighbor.charm`,
    `neighbor.endpoint`) with no Charmhub lookup.
  - Otherwise: `test_plan = test_suite` (must not start with `integration/`).
- **Environment name.**
  - When `test_suite == "charm-integration-testing"`: substrate capability maps `k8s-api` ->
    `kubernetes`, `lxd-api` -> `lxd`, and `o7k-api` -> `openstack` (non-substrate service
    capabilities such as `s3-api` are ignored). Tokens render in order: `juju:<target.juju>`,
    `<os>:<series>` from `target.base` (`<os>@<series>`), and the topology token (`<target_sub>`
    for `single-model`, `cmr/<target_sub>/<neighbor_sub>` for `cross-model`,
    `ccr/<target_sub>/<neighbor_sub>` for `cross-controller`). This reproduces all existing SQA
    charm environment names byte-for-byte.
  - When `test_suite != "charm-integration-testing"`: renders any standard tokens present in
    `extra`, or falls back to `default` (for `sqa`) or bare `source:external` (for `external`).
  - For the `external` role, `source:external` is prefixed onto `Environment.name` (space-separated
    when tokens follow), failing validation if the result exceeds TO's 200-character limit.

**Extraction (`TO -> CharmTestIdentity`).** `charm_test_reporter` reads `charm_qa:identity:*` from
`execution_metadata` when present (requiring single-value lists for core keys). For pre-cutover SQA
executions without `charm_qa:identity:*`, it reconstructs `CharmTestIdentity` losslessly from
`(artefact, artefact_build, environment, test_plan)` (`environment.architecture` supplies `arch`;
on self-integrations where `provider.charm == requirer.charm`, `target` takes the `provider` side
deterministically).

### Unified `run-spec.yaml`, `--environment`, `--identity`, and `run-plan.yaml`

```text
run-spec.yaml  --(--spec run-spec.yaml --environment env.yaml --plan-only -o run-plan.yaml)-->  run-plan.yaml
identity.yaml  --(--identity identity.yaml --environment env.yaml --plan-only -o run-plan.yaml)-> run-plan.yaml
run-plan.yaml  --(--spec run-plan.yaml --locked --junitxml junit.xml)------------------------->  junit.xml
```

`run-spec.yaml` (`RunSpec`) and `run-plan.yaml` (`LockedRunSpec`) share one YAML schema: a plan is
a spec with every resolvable field populated plus `origin: <RunSpec>` preserving the unresolved
input spec. Passing `--spec run-spec.yaml` without `--locked` (or passing `--identity FILE`)
resolves missing fields at session start; passing `--spec run-plan.yaml --locked` forbids
resolution and fails validation if any resolvable field is missing or if `plan.fulfills(plan.origin)`
fails.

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
# run-spec.yaml (unresolved) / run-plan.yaml (locked, with origin + resolved fields)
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
- **`--identity FILE` vs `--spec FILE [--locked]`.** `--identity` and `--spec` are mutually
  exclusive (`--identity` cannot be combined with `--locked`). Passing `--identity FILE` parses
  `CharmTestIdentity` and runs `RunSpec.from_identity()` internally; when combined with
  `--plan-only`, `run-plan.yaml` embeds that reconstructed `RunSpec` as `origin`.
- **Capability `features` and `s3-api`.** Because `arch`, `juju`, `juju_version`, and `base` are
  typed fields, `features` lists contain only capability and service names (`k8s-api`, `lxd-api`,
  `o7k-api`, `s3-api`), with at most one substrate per role. An unresolved spec may request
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
- **Self-describing CIT JUnit.** In `pytest_configure`, CIT computes
  `(spec.origin or spec).to_identity()` and writes `charm_qa:identity:*` `<testsuite>` properties
  into `junit.xml`, ensuring resolved plan fields (such as `s3-api` or resolved neighbor revisions)
  never leak into identity. `--plan-only` failure JUnits contain zero test cases,
  `charm_qa:identity:*`, and `charm_qa:planning:failure:*` `<testsuite>` properties (exit 6 when
  rejected, exit 7 on planner/infrastructure error, per ADR 0002 in
  [canonical/test-scheduler#169](https://github.com/canonical/test-scheduler/pull/169)).

### The Token Decides the Role

`charm-test-reporter` calls `GET /v1/applications/me` and checks the application name against the
hardcoded SQA application name (`solutions-qa`):

| Role | TO `Environment.name` Prefix | Allowed Execution Target |
| --- | --- | --- |
| `sqa` | None (unprefixed SQA environment) | Pre-created `--execution-id ID`, or a newly started execution |
| `external` | `source:external` | Newly started execution (plus follow-up commands using its `--execution-id`) |

`--expect-role {sqa,external}` fails with exit code 2 if the token resolves to the wrong role, so
`charm-testing.yaml` and `test-scheduler` cannot accidentally create external executions. `rerun`
is restricted to `sqa` tokens because `test-scheduler` deletes `source:` reruns.

**This is not a security control.** Any token with `change_test` can write to any execution by
calling TO directly. True isolation requires TO to scope application tokens (for example to an
environment prefix or artefact); until then, SQA results are protected only by token distribution.
Because `/v1/applications/me` returns the API key, the tool never logs that response.

### Command-Line Interface

```text
usage: charm-test-reporter [-h] [--version] [--api-url URL] [--token TOKEN]
                           [--dry-run] [--output {text,json,yaml}] COMMAND ...

Report charm test results to Test Observer.

commands:
  start      claim an SQA execution (--execution-id) or create/reuse one from
             an explicit identity, mark IN_PROGRESS, and print execution id
  report     upload JUnit file(s), attach links, and mark COMPLETED; starts an
             execution first when --execution-id is not given (reading identity
             from explicit flags/--identity or from JUnit charm_qa:identity:*)
  event      append a status event to an execution (--execution-id)
  upload     upload JUnit file(s) to an execution (--execution-id)
  link       add deduplicated links to an execution (--execution-id)
  finish     mark an execution COMPLETED (--execution-id)
  rerun      request a rerun of an execution (--execution-id; sqa only)
  identity   fetch an execution's CharmTestIdentity from TO (--execution-id)
  whoami     print the token's application name and role
  validate   print resolved CharmTestIdentity and TO payloads without writing

global options:
  --api-url URL               Test Observer API URL [env: TEST_OBSERVER_API]
  --token TOKEN               Test Observer API token [env: TEST_OBSERVER_TOKEN]
  --dry-run                   print requests instead of sending writes
  --output {text,json,yaml}   output format [default: text]

exit status:
  0  succeeded
  1  reported, with failed tests (only with --fail-on-test-failure)
  2  invalid input, identity mismatch, or role mismatch; nothing written
  3  Test Observer request failed
```

Identity input and producer workflows:

- **Identity inputs (no `--spec`, `--state-file`, or `--source`).** Commands that accept an
  identity (`start`, `report`, `validate`) take either `--identity FILE` (`-` for stdin) or core
  flags (`--charm`, `--channel`, `--revision`, `--arch`, `--version`, `--test-suite`) plus
  repeatable `-i/--extra KEY=VALUE`. For `report`, when neither `--execution-id` nor explicit
  identity options are given, the reporter reads `charm_qa:identity:*` directly from `junit.xml`.
  If both an explicit identity (or `--execution-id`) and `charm_qa:identity:*` in `junit.xml` are
  present, the reporter verifies they match and exits 2 on mismatch. `start` and `report` also
  accept `--ci-link URL`, repeatable `--link LABEL=URL`, and `--expect-role {sqa,external}`;
  `report` adds `--fail-on-test-failure`.
- **Update monitor (`CharmTestProducerWorkflow` in `test-scheduler`).** Generates `RunSpec`s, runs
  the `mise` task wrapping `charm_integration_testing`'s module entry point once in batch (multi-doc
  YAML stdin -> `CharmTestIdentity` YAML documents on stdout; zero network calls), invokes
  `mise run charm-test-reporter -- start --identity - --expect-role sqa --output json` per identity
  (preserving per-test Temporal retry granularity since `ci_link=None` is non-idempotent), and
  calls `mark_reruns_silently`.
- **Dispatcher (`CharmTestDispatcherWorkflow` in `test-scheduler`).** Polls pending reruns with its
  internal TO client, extracts `CharmTestIdentity` via
  `mise run charm-test-reporter -- identity --execution-id ID --output yaml`, deletes pending
  reruns where `environment.name` starts with `source:` or
  `test_suite != "charm-integration-testing"` (or non-`integration/` test plan on legacy
  executions), creates a fresh execution via
  `mise run charm-test-reporter -- start --identity identity.yaml --expect-role sqa --output json`
  when `rerun.test_execution.ci_link is not None`, runs planning via `mise` with
  `pytest --identity identity.yaml --environment environment.yaml --plan-only -o run-plan.yaml --junitxml plan.xml`,
  and reports planning JUnit, status events, and ADR 0002's compatibility `test_build_bundle` via
  `mise run charm-test-reporter`.
- **SQA Charm QA (`charm-testing.yaml`).** Receives `execution_id` and `run-plan.yaml` from the
  dispatcher, runs `pytest --spec run-plan.yaml --locked --junitxml junit.xml`, and passes
  `--execution-id "$EXECUTION_ID" --expect-role sqa` to `mise run charm-test-reporter` in every
  reporting step.
- **Maintainer Charm QA.** One-shot after running the suite:
  `pytest --spec run-spec.yaml --junitxml junit.xml` followed by
  `charm-test-reporter report junit.xml --link "Logs=$LOG_URL"` (reads `charm_qa:identity:*`
  straight from `junit.xml`).
- **Maintainer unit and functional tests (arbitrary JUnit).** Standard JUnit XML from `pytest`,
  `tox`, or other runners needs no `charm_qa:*` properties:
  `charm-test-reporter report junit.xml --charm postgresql-k8s --channel 16/edge --revision 495 --arch amd64 --test-suite unit -i runner=github`.

### Behaviour

- **Execution reuse per CI attempt.** TO's `start-test` reuses an execution by `ci_link`. For
  reporter-created executions, the default `ci_link` is the CI job attempt URL (for example GitHub's
  `.../runs/<id>/attempts/<n>`) plus `#to-<hash12>` over `(role, CharmTestIdentity)` (enforcing
  TO's 200-character limit). Matrix legs in one workflow run therefore get distinct executions,
  retrying the reporter within the same attempt reuses its execution, and a new CI attempt creates
  a new execution. After `start-test`, the reporter verifies the returned execution's artefact,
  environment, test plan, and `charm_qa:identity:*` match the request and exits 2 on any mismatch.
- **Results and external properties.** `upload` rewrites any `<testsuite>` `<property>` whose name
  does not start with `charm_qa:` to `charm_qa:external:<name>` and posts the JUnit XML to
  `POST /v1/test-executions/{id}/junit` (merge mode, which accepts zero-testcase planning JUnits
  and upserts test cases). Test case names are never rewritten, preserving ADR 0002's
  `test_build_bundle` contract.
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
| Identity and suite args passed as separate workflow inputs | `execution_id` + `run-plan.yaml` (`pytest --spec run-plan.yaml --locked`) |
| `patch-test-execution` (`IN_PROGRESS`, `ci_link`) | `start --execution-id ID --ci-link URL` |
| `post-events` (seven events) | `event --execution-id ID NAME` |
| `post-execution-metadata` + `post-results` (`yq`/`jq`) | `report --execution-id ID junit.xml --link "Logs=<URL>"` |
| `post-links` (hardcoded Swift URL) | Passed via `--link` from the log-upload step |
| `patch-test-execution` (`COMPLETED`) | Included in `report` |
| `trigger-rerun` | `rerun --execution-id ID` |

The workflow no longer parses JUnit XML, and `.github/actions/test-observer/*` are deleted.

## Deferred from v1 (Out of Scope)

1. **`suite_ref` and `charm_qa:plan:*` metadata.** Recording resolved plan metadata or suite git
   refs in JUnit / TO execution metadata is deferred.
1. **Partial / half-locked specs.** Allowing unlocked `--spec` to preserve caller-supplied plan
   fields while resolving only omitted ones; v1 accepts either a fresh `RunSpec` (or `--identity`)
   or a complete `--locked` `LockedRunSpec`.
1. **Test-goal filters in `CharmTestIdentity`.** Preserving `tests` across TO reruns is deferred;
   v1 `CharmTestIdentity` omits `tests`.
1. **First-class execution identity and execution-level attachment rules in TO.** v1 bridges via
   `charm_qa:identity:*` in `execution_metadata`, the temporary `source:external` TO projection
   shim, and ADR 0002's scheduler-emitted compatibility `test_build_bundle` result.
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

Follow-ups coordinated with this ADR:

- **ADRs 0000-0002**
  ([canonical/test-scheduler#169](https://github.com/canonical/test-scheduler/pull/169)): adopt
  `mise`-managed CLI invocation in the cloned CIT `main` checkout (zero Python imports from this
  repo), `CharmTestIdentity`, `pytest --identity FILE --environment environment.yaml --plan-only`,
  `LockedRunSpec.origin`, pre-matching deletion of `source:` / non-`charm-integration-testing`
  reruns, and `major.minor` Juju checks across `host`, `target`, and `neighbor`.
- **ADR 0003**
  ([canonical/test-scheduler#183](https://github.com/canonical/test-scheduler/pull/183)) and
  [canonical/test-scheduler#185](https://github.com/canonical/test-scheduler/pull/185): align with
  the three execution parts, `source:external` TO shim, `charm_qa:external:*` rewriting,
  multi-value `<testsuite>` property accumulation, `charm_qa:identity:*`, and pre-matching rerun
  deletion.
- [#1328](https://github.com/canonical/charm-integration-testing/pull/1328): replace `--run-spec`
  with `--spec FILE [--locked]`, `--identity FILE`, and `--environment FILE`, backed by
  `BaseRunSpec` / `RunSpec` / `LockedRunSpec` (`origin` + `plan.fulfills(plan.origin)`),
  self-describing JUnit emission, and the `mise`-wrapped `RunSpec -> CharmTestIdentity` module
  entry point.
- [#1459](https://github.com/canonical/charm-integration-testing/pull/1459): rebase `--plan-only`
  onto unified `RunSpec` -> `LockedRunSpec` + `--environment environment.yaml` (Snap Store Juju
  resolution, `BundleBuilder` capability `features` including `s3-api`, `downgrade_revision` via
  `TestObserverClient`, and raw-string `charm_qa:planning:failure:*` JUnit properties).
- [#1414](https://github.com/canonical/charm-integration-testing/issues/1414): install the pinned
  `host.juju_revision` snap during setup (mise cannot pin snap revisions, per
  [#1438](https://github.com/canonical/charm-integration-testing/pull/1438)).
- [#1457](https://github.com/canonical/charm-integration-testing/pull/1457) and
  [#1443](https://github.com/canonical/charm-integration-testing/issues/1443): pass runner labels
  from `test-scheduler` into `charm-testing.yaml`.

## Consequences

- `charm_test_reporter` stays suite-agnostic and lightweight, serving SQA, maintainer Charm QA, and
  arbitrary unit/functional JUnit tests without knowing about `RunSpec`.
- `test-scheduler` imports nothing from this repository and executes every conversion, planning,
  and reporting step via `mise` inside its single cloned CIT `main` checkout, eliminating two-ref
  drift.
- `pytest` accepts both `--spec` and `--identity` and emits `charm_qa:identity:*` into JUnit XML,
  so maintainer Charm QA runs report with `charm-test-reporter report junit.xml` and no repeated
  identity flags, while `test-scheduler` passes `CharmTestIdentity` straight into `--plan-only`.
- All temporary TO compatibility logic (legacy SQA environment/test-plan rendering and the
  `source:external` prefix) is isolated in one projection layer inside `charm_test_reporter`.
- Until TO scopes application tokens and makes charm `revision` optional, SQA write isolation
  depends on token distribution and v1 reporting requires a published Charmhub revision.
