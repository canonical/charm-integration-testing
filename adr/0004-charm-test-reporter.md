# Report Charm Tests with `charm-test-reporter`

**Status**: Proposed.

Numbered after test-scheduler ADRs 0000-0003, which move to this directory in a follow-up.

## Context and Problem Statement

[ADR 0003](https://github.com/canonical/test-scheduler/pull/183) lets charm maintainers report
results to the shared Test Observer (TO) under `source:<owner>/<repo>` environments, and adds a TO
JUnit endpoint (`POST /v1/test-executions/{id}/junit`). Three producers need to report:

1. SQA Charm QA runs (`charm-testing.yaml`, executions created by `test-scheduler`).
1. Maintainers running the Charm QA suite in their own CI.
1. Maintainers' own unit and functional tests, as arbitrary JUnit XML.

`charm-testing.yaml` currently reports through nine composite actions in
`.github/actions/test-observer/`: ten TO calls on success, JUnit parsed twice with `yq`/`jq`, and a
hardcoded Swift log URL. None of it is unit-testable or usable outside GitHub Actions. Meanwhile,
`test_observer_client` lives inside `charm_integration_testing`, pulling in Juju, Kubernetes, and S3
dependencies, while TO environment and test-plan naming live in `test-scheduler`.

Each TO execution also needs a durable record of the unresolved specification it was created to
test so reruns and maintainers reconstruct the exact inputs without coupling `pytest` to TO.

## Decision Drivers

- One reporting CLI and library shared across SQA, maintainer Charm QA, and maintainer JUnit runs.
- One progressive-resolution YAML format (`run-spec.yaml` -> `run-plan.yaml`) for the Charm QA
  suite (`--spec FILE [--locked]`), with zero TO or `CharmTestIdentity` logic inside `pytest`.
- Any CI and log host: no assumptions about GitHub Actions or Swift.
- Deterministic TO target and idempotent retries: a given spec and token map to the same TO
  artefact, environment, test plan, and `CharmTestIdentity`; retrying the reporter within one CI
  attempt reuses that attempt's execution, while new CI attempts or TO reruns create new executions.
- Byte-identical compatibility with existing SQA environment names, test plans, history, reruns,
  environment reviews, and attachment rules.
- Lightweight install: `charm_test_reporter` and `test_observer_client` carry no Juju, Kubernetes,
  or suite dependencies.

## Considered Options

1. **Publish the composite actions.** GitHub-only, untestable, and callers repeat identity fields.
1. **A generic TO reporting CLI.** Reusable beyond charms, but cannot apply charm conventions
   (artefact channel parsing, `source:` environments, `integration/` test plans, spec collapsing).
1. **Inferring identity from JUnit output.** JUnit has no standard place for structured input specs,
   TO limits property values to 200 characters, and resolved runtime details in JUnit must not
   mutate the requested execution identity.
1. **Separate `run-spec.yaml`, `run-profile.yaml`, `run-plan.yaml`, and `test-identity.yaml`
   schemas.** Splits one run's inputs across four formats and forces a second feature string
   grammar (`arch=`, `juju=`, `ubuntu=`) alongside YAML fields.
1. **One progressive-resolution spec/plan YAML for the suite plus dot-collapsed
   `CharmTestIdentity` in `charm-test-reporter`** (chosen). A resolved plan is a fulfilled spec
   (`--spec FILE --locked`), JUnit stays pure test output, and `charm-test-reporter` owns all
   `run-spec.yaml <-> CharmTestIdentity <-> Test Observer` translation.

## Decision Outcome

### Packages

- `test_observer_client/` moves out of `charm_integration_testing` into its own uv workspace
  package. It gains the write endpoints (`PUT /v1/test-executions/start-test`,
  `PATCH /v1/test-executions/{id}`, `POST /v1/test-executions/{id}/junit`, events, links, reruns,
  and `GET /v1/applications/me`) and retries only idempotent requests.
- `charm_test_reporter/` is a new uv workspace package providing the `charm-test-reporter` CLI and
  Python library (`CharmTestIdentity`, spec collapsing/uncollapsing, TO projection and legacy
  extraction, and ADR 0002's compatibility `test_build_bundle` helper). It depends on
  `test_observer_client`, Pydantic, and PyYAML, not on `charm_integration_testing`.
- `test-scheduler` imports `charm_test_reporter` and `test_observer_client` directly, replacing
  `charm_qa/environment.py` and `charm_qa/integration.py`.
- This repository invokes `charm-test-reporter` via a mise task called by GitHub Actions. External
  maintainers invoke it through a thin composite action in this repository or via `uvx` (passing
  `--with "git+https://github.com/canonical/charm-integration-testing@<ref>#subdirectory=test_observer_client"`
  alongside `--from "...#subdirectory=charm_test_reporter"` until published to PyPI, since `uvx`
  does not read root `[tool.uv.sources]`).

### Unified `run-spec.yaml` and `run-plan.yaml` (`--spec FILE [--locked]`)

```text
run-spec.yaml  --(--spec run-spec.yaml --plan-only -o run-plan.yaml)-->  run-plan.yaml
run-plan.yaml  --(--spec run-plan.yaml --locked)---------------------->  junit.xml
```

`run-spec.yaml` and `run-plan.yaml` share one YAML schema: a plan (`LockedRunSpec`) is a spec
(`RunSpec`) with every resolvable field populated. Passing `--spec run-spec.yaml` without `--locked`
resolves missing fields at session start; passing `--spec run-plan.yaml --locked` forbids resolution
and fails validation if any resolvable field is missing (following Cargo and uv `--locked`
semantics).

```yaml
version: 1                          # optional (default: 1)
topology: cross-model               # optional (default: single-model) | cross-model | cross-controller
suite_commit: 1a2b3c4d5e6f...       # resolvable (filled by --plan-only; required by --locked)

offered:                            # optional slot constraints for --plan-only; preserved in plan
  host:
    arch: amd64
  target:
    arch: amd64
    features:
      - k8s-api
      - s3-api
  neighbor:                         # omitted/null when topology == single-model
    arch: amd64
    features:
      - lxd-api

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

Validation and planning rules:

- **Model split (`BaseRunSpec`).** In v1, `RunSpec(BaseRunSpec)` rejects pre-filled plan-only fields
  (`suite_commit`, `host`, `*.juju_version`, `*.deployment`, `target.downgrade_revision`, and
  `neighbor.{arch, juju, base}`), while `LockedRunSpec(BaseRunSpec)` requires them. On
  `LockedRunSpec`, `"downgrade_revision" in target.model_fields_set` distinguishes an explicit
  `downgrade_revision: null` (no downgrade candidate exists) from an omitted field; in
  `single-model`, `offered.neighbor`, `neighbor.features`, and `neighbor.deployment` must be `None`.
- **Capability `features` and `s3-api`.** Because `arch`, `juju`, `juju_version`, and `base` are
  typed fields, `features` lists contain only capability and service names (`k8s-api`, `lxd-api`,
  `o7k-api`, `s3-api`), with at most one substrate per role. `s3-api` is valid in both specs and
  plans: an unresolved spec may request `[k8s-api]`, `offered.target.features` advertises
  `[k8s-api, s3-api]`, and `--plan-only` updates `target.features` (and `neighbor.features` when
  `topology != "single-model"`) in `run-plan.yaml` to the solved bundle's required capability
  features (e.g. `[k8s-api, s3-api]`), which `.github/actions/setup-environment/setup-local` reads
  directly.
- **Juju resolution and `major.minor` check.** `--plan-only` queries Snap Store
  `/v2/snaps/info/juju` once to resolve `(role.juju, role.arch)` for `host` (`host.arch` from
  `offered.host.arch` or `dpkg --print-architecture`; `host.juju` from `target.juju`), `target`,
  and `neighbor`, populating `host.{juju_version, juju_revision}` and `{target, neighbor}.juju_version`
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
- **Pure JUnit output.** `--plan-only` failure JUnits contain zero test cases and only
  `charm_qa:planning:failure:*` `<testsuite>` properties (raw strings; exit 6 when rejected, exit 7
  on planner/infrastructure error, per ADR 0002 in
  [canonical/test-scheduler#169](https://github.com/canonical/test-scheduler/pull/169)). Suite runs
  emit test cases and runtime/failure diagnostics (`charm_qa:failure:*`, etc.). `pytest` never
  reads or writes `CharmTestIdentity`.

### `CharmTestIdentity` and Test Observer Mapping

`charm_test_reporter` represents an execution's unresolved identity as `CharmTestIdentity`
(`dict[str, str]`), formed by **dot-collapsing** the spec's identity fields (scalars stringified;
`*.features` sorted and comma-joined, omitted when empty; `topology` defaulted to `single-model`
when `neighbor` is present). Execution mechanics (`version`, `offered`, `tests`, `suite_commit`,
`host.*`, `*.application`, `*.juju_version`, `*.deployment`, and `target.downgrade_revision`) are
excluded.

| Key | Source / Rule |
| --- | --- |
| `topology` | `single-model` \| `cross-model` \| `cross-controller` (omitted when absent on unit-test specs) |
| `target.charm`, `target.channel`, `target.revision` | Required across all producers |
| `target.version` | Optional; defaults to `target.revision` when omitted |
| `target.arch` | Required in Charm QA; defaults to `amd64` on non-Charm-QA specs |
| `target.juju`, `target.base`, `target.features` | Required in Charm QA; optional on non-Charm-QA specs |
| `target.endpoint`, `target.role`, `target.interface` | Required in Charm QA (`role`: `provider` \| `requirer`) |
| `neighbor.charm`, `neighbor.endpoint` | Required in Charm QA |
| `neighbor.features` | Comma-sorted; present in `cross-model` / `cross-controller` when non-empty |
| `neighbor.channel`, `neighbor.revision` | Included only when explicitly pinned in the input spec |
| `source` | `<owner>/<repo>` for maintainer runs; omitted for SQA |
| `test_plan` | Explicit for non-Charm-QA runs (`integration/` prefix reserved for Charm QA); omitted for Charm QA (derived below) |

**Producer-only immutability.** `CharmTestIdentity` is written **once** when creating the execution:
`PUT /v1/test-executions/start-test` followed by `PATCH /v1/test-executions/{id}` over one
keep-alive client, writing `charm_qa:identity:<key>: [<value>]` to `execution_metadata` (validating
`<key>` <= 182 characters and non-empty `<value>` <= 200 characters). In Charm QA workflows, only
the execution creator (`CharmTestProducerWorkflow` in SQA, or `charm-test-reporter start` /
`report --spec run-spec.yaml` in maintainer CI) writes `CharmTestIdentity`. Planning
(`--plan-only`), execution (`--locked`), and result uploads never recompute or modify it, so
plan-resolved fields (such as `s3-api` added to `run-plan.yaml`'s `target.features` or resolved
neighbor revisions) never append second values to TO's add-only `execution_metadata`.

**Projection to Test Observer (`CharmTestIdentity -> TO`).**

- **Artefact and build.** `family="charm"`, `name=target.charm`, `revision=int(target.revision)`,
  `version=target.version` (or `target.revision`), `track`/`stage`/`branch` parsed from
  `target.channel`, and `arch=target.arch`.
- **Test plan.** Explicit `test_plan` when set; otherwise
  `integration/<provider_charm>:<endpoint>/<interface>/<requirer_charm>:<endpoint>` ordered directly
  from `target.role` (`provider` vs `requirer`) with no Charmhub lookup.
- **Environment name.** Substrate capability maps `k8s-api` -> `kubernetes`, `lxd-api` -> `lxd`,
  and `o7k-api` -> `openstack` (non-substrate service capabilities such as `s3-api` are ignored in
  the environment name). Tokens render in order: `juju:<target.juju>` (when set), `<os>:<series>`
  from `target.base` `<os>@<series>` (when set), and the topology token (`<target_sub>` for
  `single-model`, `cmr/<target_sub>/<neighbor_sub>` for `cross-model`,
  `ccr/<target_sub>/<neighbor_sub>` for `cross-controller`, when substrate is set). This reproduces
  all existing SQA charm environment names byte-for-byte. When `source` is set, the name is
  prefixed with `source:<owner>/<repo>` (space-separated when environment tokens follow, or
  `source:<owner>/<repo>` alone when a unit-test spec sets none), failing validation if the result
  exceeds TO's 200-character `Environment.name` limit.

**Extraction and reruns (`TO -> CharmTestIdentity -> run-spec.yaml`).**

- `charm_test_reporter` reads `charm_qa:identity:<key>` from `execution_metadata` when present,
  rejecting any key whose value list has `len != 1`.
- For pre-cutover SQA executions without `charm_qa:identity:*`, it reconstructs `CharmTestIdentity`
  losslessly from `(artefact, artefact_build, environment, test_plan)` (`environment.architecture`
  supplies `target.arch`; on self-integrations where `provider.charm == requirer.charm`, `target`
  takes the `provider` side deterministically).
- Uncollapsing `CharmTestIdentity` on `.` (`*.revision` -> `int`, `*.features` -> `list[str]`)
  yields `run-spec.yaml` directly. `test-scheduler` attaches `offered` for a candidate slot and
  invokes `pytest --spec run-spec.yaml --plan-only --plan-output run-plan.yaml`.
- Before slot matching, `test-scheduler` deletes pending rerun requests where `CharmTestIdentity`
  has `source` set (or `environment.name` starts with `source:`) or `test_plan` does not start with
  `integration/`, ensuring external and unit-test executions are never scheduled or marked
  unschedulable by SQA.

### The Token Decides the Role

`charm-test-reporter` calls `GET /v1/applications/me` and checks the application name against a
list of SQA applications in the tool:

| Role | `source` in `CharmTestIdentity` | Allowed Execution Target |
| --- | --- | --- |
| SQA | Omitted (unprefixed SQA environment) | Pre-created `--execution-id ID`, or a newly started execution |
| Maintainer | `<owner>/<repo>` (`source:<owner>/<repo>` environment) | Newly started execution (plus follow-up commands using its `--execution-id` or `--state-file`) |

Maintainers get `source` from CI detection (`GITHUB_REPOSITORY`) or `--source OWNER/REPO`.
`--expect-role {sqa,maintainer}` fails with exit code 2 if the token resolves to the wrong role, so
`charm-testing.yaml` cannot accidentally create maintainer executions. `rerun` is restricted to SQA
tokens because `test-scheduler` deletes `source:` reruns.

**This is not a security control.** Any token with `change_test` can write to any execution by
calling TO directly. True isolation requires TO to scope application tokens (for example to an
environment prefix or artefact); until then, SQA results are protected only by token distribution.
Because `/v1/applications/me` returns the API key, the tool never logs that response.

### Command-Line Interface

```text
usage: charm-test-reporter [-h] [--version] [--api-url URL] [--token TOKEN]
                           [--dry-run] [--output {text,json}] COMMAND ...

Report charm test results to Test Observer.

commands:
  start      claim an SQA execution (--execution-id) or create/reuse one from
             --spec / -i, mark IN_PROGRESS, optionally write --state-file
  report     upload JUnit file(s), attach links, and mark COMPLETED; runs start
             first when neither --execution-id nor an existing --state-file is given
  event      append a status event to an execution (--execution-id or --state-file)
  upload     upload JUnit file(s) to an execution (--execution-id or --state-file)
  link       add deduplicated links to an execution (--execution-id or --state-file)
  finish     mark an execution COMPLETED (--execution-id or --state-file)
  rerun      request a rerun of an execution (--execution-id or --state-file; SQA only)
  whoami     print the token's application name and role
  validate   print resolved CharmTestIdentity and TO payloads without writing

global options:
  --api-url URL          Test Observer API URL [env: TEST_OBSERVER_API]
  --token TOKEN          Test Observer API token [env: TEST_OBSERVER_TOKEN]
  --dry-run              print requests instead of sending writes
  --output {text,json}   output format [default: text]

exit status:
  0  succeeded
  1  reported, with failed tests (only with --fail-on-test-failure)
  2  invalid input, identity mismatch, or role mismatch; nothing written
  3  Test Observer request failed
```

Target selection and producer workflows:

- **Execution targeting precedence.** Follow-up commands (`event`, `upload`, `link`, `finish`,
  `rerun`, and `report` on an already-started run) accept both `--execution-id ID` and
  `--state-file FILE`, with `--execution-id` taking precedence when both are supplied. `start` and
  `report` also accept `--ci-link URL`, repeatable `--link LABEL=URL`, `--source OWNER/REPO`
  (maintainers), and `--expect-role {sqa,maintainer}`; `report` adds `--fail-on-test-failure`.
- **SQA Charm QA (`charm-testing.yaml`).** `test-scheduler` creates the execution and writes
  `charm_qa:identity:*` beforehand, then passes `execution_id` and `run-plan.yaml` to the workflow.
  Every workflow step passes `--execution-id "$EXECUTION_ID" --expect-role sqa` directly; neither
  `run-spec.yaml` nor a state file is needed on the runner.
- **Maintainer Charm QA.** One-shot after running the suite:
  `charm-test-reporter report --spec run-spec.yaml junit.xml --link "Logs=$LOG_URL"` (or two-step
  `start --spec run-spec.yaml --state-file to.json` before `--plan-only`, then
  `report --state-file to.json junit.xml`).
- **Maintainer unit and functional tests (arbitrary JUnit).** Standard JUnit XML from `pytest`,
  `tox`, or other runners needs no `charm_qa:*` JUnit properties. Callers pass either a minimal
  spec YAML (`test_plan: unit` plus `target: {charm, channel, revision, ...}`) via `--spec` or
  repeatable `-i/--identity KEY=VALUE` flags:
  `charm-test-reporter report -i target.charm=postgresql-k8s -i target.channel=16/edge -i target.revision=495 -i test_plan=unit junit.xml`.

### Behaviour

- **Execution reuse per CI attempt.** TO's `start-test` reuses an execution by `ci_link`. For
  reporter-created executions, the default `ci_link` is the CI job attempt URL (for example GitHub's
  `.../runs/<id>/attempts/<n>`) plus `#to-<hash12>` over `(source, CharmTestIdentity)` (enforcing
  TO's 200-character limit). Matrix legs in one workflow run therefore get distinct executions,
  retrying the reporter within the same attempt reuses its execution, and a new CI attempt creates
  a new execution. After `start-test`, the reporter verifies the returned execution's artefact,
  environment, test plan, and `charm_qa:identity:*` match the request and exits 2 on any mismatch.
- **Results.** `upload` posts JUnit XML verbatim to `POST /v1/test-executions/{id}/junit` (merge
  mode, which accepts zero-testcase planning JUnits and upserts test cases). Test case names are
  never rewritten, preserving ADR 0002's `test_build_bundle` contract.
- **Links.** Because TO does not deduplicate links
  ([canonical/test_observer#1013](https://github.com/canonical/test_observer/issues/1013)), `link`
  fetches existing `(label, url)` pairs first and posts only missing ones. Callers pass log URLs
  explicitly; the reporter never constructs Swift or GitHub artifact URLs.
- **Events, finish, and CI detection.** Events append on each call; `finish` (`COMPLETED`, letting
  TO derive `PASSED` or `FAILED`) and `rerun` are idempotent. GitHub Actions auto-populates
  `--source` and `--ci-link`; other CI systems pass them explicitly.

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

1. **Partial / half-locked specs.** Allowing unlocked `--spec` to preserve caller-supplied plan
   fields while resolving only omitted ones; v1 accepts either a fresh `RunSpec` or a complete
   `--locked` `LockedRunSpec`.
1. **Test-goal filters in `CharmTestIdentity`.** Preserving `tests` across TO reruns is deferred;
   v1 `CharmTestIdentity` omits `tests`.
1. **First-class execution identity and execution-level attachment rules in TO.** v1 bridges via
   `charm_qa:identity:*` in `execution_metadata` and ADR 0002's scheduler-emitted compatibility
   `test_build_bundle` result.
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
  `CharmTestIdentity` via `charm_test_reporter` + `test_observer_client`, unified
  `run-spec.yaml` -> `run-plan.yaml` (`--spec FILE [--locked]`), `offered:` inside `run-spec.yaml`
  for `--plan-only`, pre-matching deletion of `source` / non-`integration/` reruns, and `major.minor`
  Juju checks across `host`, `target`, and `neighbor`.
- **ADR 0003**
  ([canonical/test-scheduler#183](https://github.com/canonical/test-scheduler/pull/183)) and
  [canonical/test-scheduler#185](https://github.com/canonical/test-scheduler/pull/185): align with
  `charm_qa:identity:*`, `source:<owner>/<repo>` environment rendering, and pre-matching rerun
  deletion.
- [#1328](https://github.com/canonical/charm-integration-testing/pull/1328): replace `--run-spec`
  with `--spec FILE` + `--locked` backed by `BaseRunSpec` / `RunSpec` / `LockedRunSpec`.
- [#1459](https://github.com/canonical/charm-integration-testing/pull/1459): rebase `--plan-only`
  onto unified `RunSpec` -> `LockedRunSpec` (Snap Store Juju resolution, `BundleBuilder` capability
  `features` including `s3-api`, `downgrade_revision` via `TestObserverClient`, and raw-string
  `charm_qa:planning:failure:*` JUnit properties).
- [#1414](https://github.com/canonical/charm-integration-testing/issues/1414): install the pinned
  `host.juju_revision` snap during setup (mise cannot pin snap revisions, per
  [#1438](https://github.com/canonical/charm-integration-testing/pull/1438)).
- [#1457](https://github.com/canonical/charm-integration-testing/pull/1457) and
  [#1443](https://github.com/canonical/charm-integration-testing/issues/1443): pass runner labels
  from `test-scheduler` into `charm-testing.yaml`.

## Consequences

- One YAML schema serves both human-authored specs and machine-locked plans (`--spec FILE [--locked]`).
- `pytest` remains completely decoupled from Test Observer execution identity; JUnit stays pure
  test and failure output.
- `CharmTestIdentity` is dot-collapsed directly from the spec, written once by the producer, and
  round-trips losslessly for reruns while keeping all existing SQA TO environment and test-plan
  names unchanged.
- Both `test-scheduler` and external maintainers share `charm_test_reporter` and
  `test_observer_client` without pulling in Juju or suite dependencies.
- Until TO scopes application tokens and makes charm `revision` optional, SQA write isolation
  depends on token distribution and v1 reporting requires a published Charmhub revision.
