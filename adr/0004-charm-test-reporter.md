# Report Charm Tests with `charm-test-reporter`

**Status**: Proposed.

Numbered after test-scheduler ADRs 0000-0003, which move to this directory in a follow-up.

## Context and Problem Statement

[ADR 0003](https://github.com/canonical/test-scheduler/pull/183) lets charm maintainers report
results to the shared Test Observer (TO) under `source:<owner>/<repo>` environments, and adds a TO
JUnit endpoint (`POST /v1/test-executions/{id}/junit`). Three producers need to report:

1. SQA Charm QA runs (`charm-testing.yaml`, executions created by test-scheduler).
1. Maintainers running the Charm QA suite in their own CI.
1. Maintainers' own unit and functional tests, as any JUnit.

`charm-testing.yaml` reports through nine composite actions in `.github/actions/test-observer/`:
ten TO calls on success, JUnit parsed twice with `yq`/`jq`, and a hardcoded Swift log URL. None of it
is testable or usable outside GitHub Actions. The suite has its own read-only `test_observer_client`
inside the `charm_integration_testing` package, which pulls in Juju, Kubernetes and S3 dependencies.

A TO execution needs an identity: artefact, environment and test plan. Today the environment name
encodes a topology (`kubernetes`, `cmr/kubernetes/lxd`) chosen from a curated list, and nothing
records which inputs produced a run.

## Decision Drivers

- Reporting a suite run takes only its results directory: `charm-test-reporter report results/`.
- One reporting path for SQA and maintainers, so `charm-testing.yaml` exercises what maintainers use.
- Any CI: no assumptions about GitHub Actions, Swift or log hosting.
- Deterministic: the same spec, profile and token give the same execution, environment, test plan
  and artefact.
- Existing TO history, reruns, environment reviews and attachment rules keep working unchanged.
- Small install for maintainers: no framework checkout or Juju dependencies.

## Considered Options

1. **Publish the composite actions.** GitHub only, untestable, and every caller passes identity.
1. **A generic TO reporting CLI.** Reusable beyond charms, but cannot apply charm conventions
   (artefact identity, `source:` environments, `integration/` test plans).
1. **A charm CLI with explicit modes or identity flags.** Callers repeat what their inputs already
   say.
1. **A charm CLI that infers identity from the JUnit.** TO execution metadata is a category mapped
   to a set of values (the suite writes one property per value, e.g. `charm_qa:charm` lists the
   target and neighbors), so a run's identity cannot live in metadata. JUnit has no standard place
   for a document: TO limits properties to 200 characters and its JUnit endpoint ignores testsuite
   `<system-out>`. Inferring identity from `charmcraft.yaml`, git or the runner is fragile.
1. **A charm CLI that reads identity from the run's input files, kept next to the JUnit** (chosen).
   The JUnit stays pure output. Prior art: Prow's results layout (`started.json`, `finished.json`,
   `artifacts/junit_*.xml`) and KernelCI's KCIDB `origin` field.

## Decision Outcome

### Packages

- `test_observer_client/` becomes its own uv workspace package, moved out of
  `charm_integration_testing`. It gains the write calls and is used by both the suite and the
  reporter. Only idempotent calls are retried.
- `charm_test_reporter/` is a new workspace package with the `charm-test-reporter` console script.
  It depends on the client, not on the suite.
- `charm_test_reporter` also exposes the identity and rendering functions as a library, so
  test-scheduler names environments and posts ADR 0002's compatibility `test_build_bundle` result
  through the same code. This replaces test-scheduler's `charm_qa/environment.py` and
  `charm_qa/integration.py`, continuing the move of Charm QA logic into this repository.
- This repository runs it through a mise task; GitHub Actions call that task. Maintainers run it with
  `uvx --from "git+https://github.com/canonical/charm-integration-testing@<ref>#subdirectory=charm_test_reporter" charm-test-reporter`.

### The results directory

```text
run-spec.yaml  ->  suite planner  ->  run-plan.yaml  ->  suite run  ->  junit.xml
run-profile.yaml --(--plan-only)-->                      (--run-plan)
```

The run spec says what is tested; the run profile says where and how (one matrix cell). The four
files and the reporter's `test-observer.json` live in one results directory. A planning failure
writes a JUnit with no test cases and only `charm_qa:planning:failure:*` testsuite properties, and
no `run-plan.yaml` (ADR 0002,
[canonical/test-scheduler#169](https://github.com/canonical/test-scheduler/pull/169)). Identity is
computed from the spec and profile, so it exists even when planning fails.

### Features

One parser in this repository, shared by the planner, slot matching and TO rendering. A feature is a
string, `name` or `name=value`, and a role has a list of them. A name appears at most once per role.

| Feature | Meaning |
| --- | --- |
| `k8s-api`, `lxd-api` | Substrate; at most one per role |
| `arch=<deb arch>` | Architecture, e.g. `amd64` |
| `juju=<channel>` | Juju channel in a profile; the resolved agent version in a plan |
| `ubuntu=<YY.MM>` | The role's base |

Services such as `s3-api` are only ever offered (derived from bundles) and are rejected in profiles.
Lists of strings were chosen over YAML maps: one textual form in files, TO names, attempt events and
the bundle builder, no YAML number traps (`ubuntu: 22.10` loads as 22.1), and the parser exists.

### `run-spec.yaml`

The schema of [#1328](https://github.com/canonical/charm-integration-testing/pull/1328), without
`model_topology` and `series`, which move to the profile.

```yaml
version: 1                      # optional, default 1
target:                         # required
  charm: str                    # required
  application: str              # default: charm
  endpoint: str                 # charm QA: required
  channel: str                  # required, track/risk[/branch]
  revision: int                 # charm QA: required
  downgrade_revision: int       # optional
neighbor:                       # optional
  charm: str                    # required
  application: str              # default: charm
  endpoint: str                 # charm QA: required
  channel: str                  # optional; planner picks if omitted
  revision: int                 # optional; planner picks if omitted
tests: ...                      # unchanged from #1328
```

### `run-profile.yaml`

```yaml
version: 1                      # optional
topology: single-model          # single-model (default) | cross-model | cross-controller
host:     [feature]             # optional; only juju=
target:   [feature]             # required
neighbor: [feature]             # optional
```

```yaml
topology: cross-model
target:   [arch=amd64, juju=3/stable, k8s-api, ubuntu=24.04]
neighbor: [lxd-api]
```

A role's list is the capabilities that role's charm must experience, from the charm itself
(`ubuntu=`, its base) or from its model or controller (substrate, `arch=`, `juju=`). It lists only
what is required, as a topology did. An unlisted feature is unconstrained and the planner picks the
most convenient value, as it does for neighbor revisions today. There is no inheritance.

- Model-scoped features on a neighbor that shares the target's model (single-model) or controller
  (`juju=` in cross-model) must be absent or equal to the target's. `ubuntu=` may differ.
- An unlisted `juju=` reuses an already resolved value in the order host, target, neighbor. If none is
  listed, a documented suite default channel is used; charm QA forbids that.
- A profile needing two client major.minor versions is a planning error for now. Mixed versions later
  only relax that check or add host clients; the format does not change.
- `arch=` and substrates are matched against the offered features of the runner and slot. `juju=` and
  `ubuntu=` are setup parameters and are not matched. `ubuntu=` is the role's base, never an
  `assumes` feature (ADR 0002: adding a feature never makes a build fail).
- Charm QA requires: the target lists a substrate, `arch=`, `juju=` and `ubuntu=`; the spec pins
  `revision` and both endpoints; the spec has a neighbor whenever the topology is not single-model.
- Unsupported combinations fail at planning (bundle builder), so the producer configuration (the
  matrix) decides what runs. There is no curated topology list.

The name is "profile" because it holds settings. "Environment" clashes with TO and ADR 0001;
"variant" suggests a modification.

### `run-plan.yaml`

The planner resolves the spec and profile against what the runner and slot offer.

```yaml
version: 1
source:                         # inputs, verbatim
  spec: {...}
  profile: {...}
  offered:                      # what the runner and slot offered
    host:     [arch=amd64]
    target:   [arch=amd64, k8s-api, s3-api]
    neighbor: [arch=amd64, lxd-api]
  suite_commit: 1a2b3c4         # also pins static/charm-overrides
topology: cross-model
host:
  features: [arch=amd64, juju=3.6.30]
  snaps:
    - {name: juju, channel: 3/stable, version: 3.6.30, revision: 37192}
roles:
  target:
    charm: postgresql-k8s
    application: postgresql
    endpoint: s3-parameters
    channel: 16/stable
    revision: 495
    features: [arch=amd64, juju=3.6.30, k8s-api, ubuntu=24.04]
    deployment: {...}           # bundle builder output
  neighbor:
    charm: s3-integrator
    application: s3-integrator
    endpoint: s3-credentials
    channel: latest/stable      # chosen by the planner
    revision: 145               # chosen by the planner
    features: [arch=amd64, juju=3.6.30, lxd-api, ubuntu=22.04]
    deployment: {...}
integration:
  interface: s3
  provider: neighbor            # role names
  requirer: target
tests: ...                      # resolved from the spec; the planner may resolve more later
```

- `juju=` in the plan is the concrete agent version (bootstrap `--agent-version`). The host's
  major.minor must equal each controller's.
- `host` sits outside `roles`: it has no charm, endpoint or deployment.
- Snap revisions are per architecture; the architecture comes from the host features. `--run-plan`
  installs the pinned revision (`snap download --revision`, `snap ack`, `snap install`, hold
  refreshes; `snap download juju --revision=29241` works unauthenticated although that revision is in
  no channel). Where it cannot manage snaps, it checks that `juju version` equals the host `juju=`
  and fails otherwise.
- The runner is chosen before planning. Host `arch=` comes from the runner's features in
  `static/github-runners.yaml` (dispatcher) or `dpkg --print-architecture` (local).
- The host stays out of ADR 0002 coverage and attempt events. Resolved role `juju=` values go into
  attempt events.
- Role endpoints are the ones the builder chose (from the bundle relation), not only those the spec
  gave.
- A single-model neighbor is deployed inside the target's bundle, so its role has no `deployment`.
- No TO names are stored in the plan; the reporter recomputes them, so they cannot disagree.
- The plan is explainable, not recomputable: replanning also depends on Charmhub, the Snap Store and
  overrides. Revisions and the client snap are pinned, so the plan itself is what reproduces a run.

### TO identity

The reporter computes identity from `run-spec.yaml` and `run-profile.yaml`.

**Environment.** Rendered from the profile only, never from resolved values. Every value is named;
roles appear in the order topology, host, target, neighbor; features are sorted and comma-joined. The
target's `arch=` goes to TO's separate architecture column and is not in the name.

```text
topology:cross-model target:juju=3/stable,k8s-api,ubuntu=24.04 neighbor:lxd-api
```

Maintainer runs prefix `source:<owner>/<repo>` and a space. Defaults are still rendered (e.g.
`topology:single-model`) so one profile has one name. `parse(render(p)) == p` and `render(parse(s)) == s`. TO's
`Environment.name` is `String(200)`, unique with architecture; the renderer fails if the name is
longer.

**Legacy names.** Existing SQA names, e.g. `juju:3/stable ubuntu:24.04 kubernetes`, `... lxd`,
`... cmr/kubernetes/lxd` and `... ccr/kubernetes/lxd`, are the canonical render of the profiles they
cover, in both directions. TO history, reruns, environment reviews and attachment rules keep working
with no TO migration. The table is append-only and built from a TO query of distinct charm
environment names. `cmr` is cross-model, `ccr` is cross-controller, `kubernetes` is `k8s-api` and
`lxd` is `lxd-api`; legacy `juju:` and `ubuntu:` are the target's. Parsing tries the table first and
rejects near misses. New-format names appear only for profiles without a legacy name and for all
`source:` runs. test-scheduler uses the table to turn legacy names (queued rerun requests, the
sqa-ops matrix) into profiles.

History keys on the profile, so a newer `3/stable` or neighbor revision stays in the same history;
the plan records what changed.

**Test plan.** `integration/<provider>:<endpoint>/<interface>/<requirer>:<endpoint>`, resolved at
`start` from the spec via Charmhub metadata (deterministic given a pinned revision and both
endpoints). `report` hard-fails if the plan's `integration` disagrees.

**Artefact.** Charm, revision and channel from `spec.target`.

An execution-identity hash of (source, spec, profile) may be recorded as metadata for convenience. It
is never the execution key: reruns and CI attempts each get a new execution.

### The token decides the role

`charm-test-reporter` calls `GET /v1/applications/me` and compares the application name with a list
of SQA applications kept in the tool:

| Role | Environment | Execution |
| --- | --- | --- |
| SQA | The profile's name, no `source:` prefix | `--execution-id`, or a new one |
| Maintainer | `source:<owner>/<repo>`, a space, then the profile's name | Always a new one |

Maintainers get `source:` from CI or `--source`. An environment without `source:` implicitly means
`source:canonical/charm-integration-testing`.

`--expect-role` fails the run if the token has a different role, so `charm-testing.yaml` cannot report
into maintainer environments by mistake. `rerun` is refused for maintainers, because test-scheduler
ignores `source:` environments.

**This is not a security control.** Any token with `change_test` can write to any execution, and a
maintainer can call TO directly or edit the JUnit. Isolation needs TO to scope application tokens,
e.g. to an environment prefix; until then, SQA results are protected only by who holds a token. The
`/applications/me` response includes the API key, so the tool never logs it.

### Command-line interface

```text
usage: charm-test-reporter [-h] [--version] [--api-url URL] [--token TOKEN]
                           [--dry-run] [--output {text,json}] COMMAND ...

Report charm test results to Test Observer.

RESULTS_DIR holds the run's run-spec.yaml and run-profile.yaml, which name its
artefact, environment and test plan, plus junit.xml. The token decides where
results go: SQA applications report to SQA environments, other applications to
source:OWNER/REPO environments.

commands:
  start      claim or create the execution, mark it IN_PROGRESS, write
             RESULTS_DIR/test-observer.json (api url, execution id)
  report     upload junit.xml, add links and finish; runs start first if
             test-observer.json is absent
  event      add a status event to the started execution
  upload     upload JUnit files to the started execution
  link       add labelled links to the started execution
  finish     mark the started execution COMPLETED; TO derives PASSED or FAILED
  rerun      request a rerun of the started execution (SQA only)
  whoami     print the token's application name and role
  validate   print the identity and the requests, without writing

options:
  --api-url URL          Test Observer API URL [env: TEST_OBSERVER_API]
  --token TOKEN          Test Observer API token [env: TEST_OBSERVER_TOKEN]
  --dry-run              print requests instead of sending writes
  --output {text,json}   output format [default: text]

exit status:
  0  reported
  1  reported, with failed tests (only with --fail-on-test-failure)
  2  invalid input, identity mismatch or role mismatch; nothing written
  3  Test Observer request failed
```

`start` and `report` take `--execution-id ID` (SQA only), `--source OWNER/REPO` (maintainers; default
from CI), `--ci-link URL` (default from CI), `--link LABEL=URL` (repeatable) and
`--expect-role {sqa,maintainer}`; `report` adds `--fail-on-test-failure`.

`start` needs only `run-spec.yaml` and `run-profile.yaml`. When `run-plan.yaml` exists, `report`
checks that `plan.source.spec` and `plan.source.profile` equal the sibling files and that `plan.integration` matches the test plan,
and exits 2 on a mismatch. Suite runs have no identity flags.

**Arbitrary JUnit.** Maintainers' unit and functional tests have no spec or profile. Their results
directory holds `junit.xml` and `test-identity.yaml`, with explicit identity and no inference:

```yaml
charm: str                      # required
revision: int                   # required
channel: str                    # required
test_plan: str                  # required; the integration/ prefix is reserved for suite runs
environment: [feature]          # optional; rendered like a profile role
arch: str                       # optional, default: amd64
```

### Behaviour

- **Execution reuse.** TO reuses an execution by `ci_link`. For maintainers, the default `ci_link`
  is the CI job URL plus a fragment hashing source, spec and profile, so matrix legs differ and
  rerunning the reporter in one job reuses its execution. Each CI attempt has a new URL and so a new
  execution. The tool fails if a reused or claimed execution's identity differs from the results
  directory's.
- **Results.** `upload` sends files unchanged to the JUnit endpoint, which merges per test case, so
  uploads can be repeated. The reporter never renames results, so ADR 0002's `test_build_bundle`
  contract is kept.
- **Links.** TO does not deduplicate links
  ([canonical/test_observer#1013](https://github.com/canonical/test_observer/issues/1013)), so `link`
  skips label and URL pairs the execution already has. The tool never builds log URLs; the step that
  uploaded the logs passes the link.
- **Events** are appended on every call. `finish` and `rerun` can be repeated.
- **CI detection** fills `--source` and `--ci-link` on GitHub Actions. Other CI systems pass them.

### `charm-testing.yaml` after the change

| Today | With `charm-test-reporter --expect-role sqa` |
| --- | --- |
| Identity passed as workflow inputs | `results/` holds the spec and profile |
| `patch-test-execution` (IN_PROGRESS, `ci_link`) | `start results/ --execution-id ID --ci-link URL` |
| `post-events` (seven events) | `event results/ NAME` |
| `post-execution-metadata`, `post-results` | `report results/` |
| `post-links` (hardcoded Swift URL) | `report results/ --link "Logs=<URL from the upload step>"` |
| `patch-test-execution` (COMPLETED) | done by `report` |
| `trigger-rerun` | `rerun results/` |

The JUnit is no longer parsed in the workflow. The composite actions are deleted.

## Open Questions

1. **Unpublished charms**
   ([SQT-1398](https://warthogs.atlassian.net/browse/SQT-1398)). The spec pins `revision`, but
   maintainer CI often tests a commit. Whether the spec takes a commit instead, and whether that maps
   to an unpublished artefact.
1. **SQA applications.** Which TO application names count as SQA, and whether TO should expose the
   role instead of the tool keeping a list.
1. **GitHub Action.** Whether to publish a thin action for maintainers, or document `uvx` only.
1. **UI filtering** of `source:` environments.
1. **Environment reviews.** How TO's environment review treats `source:` environments.

## Required changes elsewhere

Follow-ups, not part of this ADR:

- Supersede ADR 0000's environment format, ADR 0001's topologies section, and ADR 0003's topologies
  section and key:value rule. ADR 0001's feature table adds the grammar and marks `juju=` and
  `ubuntu=` as setup parameters that are never offered or matched; runner features return to
  `static/github-runners.yaml`.
- Amend ADR 0002
  ([canonical/test-scheduler#169](https://github.com/canonical/test-scheduler/pull/169)): the plan
  example; the `juju.channel` paragraph; offered features lose `juju=`; `--juju-channel` is replaced
  by the profile; "adding a feature never makes a build fail" covers matched features only; the
  major.minor check compares the host with each role; drop the out-of-scope
  bullet about pinning the Juju client; add the runner features registry.
- [#1328](https://github.com/canonical/charm-integration-testing/pull/1328): `model_topology` and
  `series` move to the profile.
- [#1459](https://github.com/canonical/charm-integration-testing/pull/1459): `--plan-only` reads
  spec, profile and offered features; `ubuntu=` maps to the base; the host skips the one-substrate
  check; the equal-juju check moves to profile validation; the plan gains `source`, `host` and
  `integration`.
- [#1414](https://github.com/canonical/charm-integration-testing/issues/1414): setup installs the
  pinned snap (mise cannot pin a snap revision, found in [#1438](https://github.com/canonical/charm-integration-testing/pull/1438)).
- [#1457](https://github.com/canonical/charm-integration-testing/pull/1457) and
  [#1443](https://github.com/canonical/charm-integration-testing/issues/1443): the dispatcher always
  passes runner labels.

## Consequences

- Maintainers report a suite run with one command from a results directory.
- Identity is deterministic from the spec and profile; the JUnit stays pure output.
- Topologies become implicit in the profile instead of a curated list.
- Existing SQA environment names are unchanged through the legacy table.
- New environment names are longer, and their render format becomes identity, so feature names are
  append-only.
- Each plan pins its Juju client.
- Maintainers pin a version of this repository to report, even for unit tests.
- Role detection is a convenience; SQA results are not isolated until TO scopes tokens.
