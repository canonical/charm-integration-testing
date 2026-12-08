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

## Decision Drivers

- Reporting a suite run takes only the JUnit file: `charm-test-reporter report junit.xml`.
- One reporting path for SQA and maintainers, so `charm-testing.yaml` exercises what maintainers use.
- Any CI: no assumptions about GitHub Actions, Swift or log hosting.
- Deterministic: the same JUnit and token give the same execution, environment, test plan and results.
- Small install for maintainers: no framework checkout or Juju dependencies.

## Considered Options

1. **Publish the composite actions.** GitHub only, untestable, and every caller passes identity.
1. **A generic TO reporting CLI.** Reusable beyond charms, but cannot apply charm conventions
   (artefact identity, `source:` environments, `integration/` test plans).
1. **A charm CLI with explicit modes** (`--mode sqa|maintainer-qa|maintainer-tests`). Callers
   repeat what the JUnit and token already say.
1. **A charm CLI that infers identity from the JUnit and the role from the token** (chosen).

## Decision Outcome

### Packages

- `test_observer_client/` becomes its own uv workspace package, moved out of
  `charm_integration_testing`. It gains the write calls and is used by both the suite and the
  reporter. Only idempotent calls are retried.
- `charm_test_reporter/` is a new workspace package with the `charm-test-reporter` console script.
  It depends on the client, not on the suite.
- The TO environment and test plan naming moves from test-scheduler's `charm_qa/environment.py` and
  `charm_qa/integration.py` into this repository, which test-scheduler imports, so names stay
  byte-identical. This continues moving Charm QA logic from test-scheduler into this repository.
- This repository runs it through a mise task; GitHub Actions call that task. Maintainers run it with
  `uvx --from "git+https://github.com/canonical/charm-integration-testing@<ref>#subdirectory=charm_test_reporter" charm-test-reporter`.

### The suite's JUnit describes its execution

The suite writes these testsuite properties, which mark the JUnit as a Charm QA suite run. It takes
them from the run plan it executed (ADR 0002). When planning fails there is no plan, so it takes them
from the run spec and offered features instead.

| Property | Example | From the run plan |
| --- | --- | --- |
| `charm_qa:report:charm` | `postgresql-k8s` | target role's application in its bundle |
| `charm_qa:report:revision` | `495` | same bundle entry |
| `charm_qa:report:channel` | `14/edge` | same bundle entry |
| `charm_qa:report:arch` | `amd64` | `arch=` in the target's required features |
| `charm_qa:report:juju` | `3/stable` | `juju.channel`; the channel, not the agent version |
| `charm_qa:report:ubuntu` | `24.04` | target bundle entry's `base` |
| `charm_qa:report:topology` | `kubernetes` | new plan field |
| `charm_qa:report:test_plan` | `integration/postgresql-k8s:database/postgresql_client/app:db` | role endpoints, plus new interface and orientation fields |
| `charm_qa:report:run_plan_version` | `1` | `version` |
| `charm_qa:report:run_plan_sha256` | `9f86d08...` | SHA-256 of the plan as JSON with sorted keys and compact separators |

The hash records exactly which plan produced the JUnit. The plan itself cannot travel in the JUnit:
TO metadata values are at most 200 characters, and the JUnit endpoint ignores testsuite
`<system-out>`. The workflow stores the plan as a CI artifact and links it from the execution, and
the hash outlives the artifact's retention. If TO gains execution attachments, the plan moves there.

Rules for suite JUnit:

- Each `charm_qa:report:*` property has one value; the reporter rejects a JUnit with two.
- They are also stored as execution metadata, which is add-only. Planning JUnits for one execution
  (one per scheduling attempt, with no test cases) must repeat the same values.
- A planning failure that never resolved a revision omits `charm_qa:report:revision`; it can then
  only be reported into an existing execution.
- The reporter never renames results, so ADR 0002's `test_build_bundle` contract is kept.

Any other JUnit needs `--charm`, `--revision`, `--channel` and `--test-plan`. `--charm` defaults to
the name in `./charmcraft.yaml`. The `integration/` test plan prefix is reserved for suite JUnit.
Flags given alongside suite JUnit must match the inferred values.

### The token decides the role

`charm-test-reporter` calls `GET /v1/applications/me` and compares the application name with a list
of SQA applications kept in the tool:

| Role | Environment | Execution |
| --- | --- | --- |
| SQA | `juju:<channel> ubuntu:<version> <topology>`, as test-scheduler names it | `--execution-id`, or a new one |
| Maintainer | `source:<owner>/<repo>` plus the parts the JUnit has, e.g. `source:o/r juju:3/stable ubuntu:24.04 kubernetes` | Always a new one |

An environment without `source:` implicitly means `source:canonical/charm-integration-testing`.
SQA environment names stay unchanged; they may later be migrated to the explicit form.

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
                           [--state-file PATH] [--dry-run] [--output {text,json}]
                           COMMAND ...

Report charm test results to Test Observer.

The token decides where results go: SQA applications report to SQA environments,
other applications to source:OWNER/REPO environments. JUnit written by
charm-integration-testing names its own charm, environment and test plan.

commands:
  report     report JUnit files: start, upload, link and finish in one call
  start      claim or create the execution and mark it IN_PROGRESS
  event      add a status event to the started execution
  upload     upload JUnit files to the started execution
  link       add labelled links to the started execution
  finish     mark the started execution COMPLETED; TO derives PASSED or FAILED
  rerun      request a rerun of the started execution (SQA only)
  whoami     print the token's application name and role
  validate   print the inferred identity and the requests, without writing

options:
  --api-url URL          Test Observer API URL [env: TEST_OBSERVER_API]
  --token TOKEN          Test Observer API token [env: TEST_OBSERVER_TOKEN]
  --state-file PATH      execution state written by start and read by later commands
                         [env: CHARM_TEST_REPORTER_STATE; default: .charm-test-reporter.json]
  --dry-run              print requests instead of sending writes
  --output {text,json}   output format [default: text]

exit status:
  0  reported
  1  reported, with failed tests (only with --fail-on-test-failure)
  2  invalid input, identity mismatch or role mismatch; nothing written
  3  Test Observer request failed
```

```text
usage: charm-test-reporter report [options] JUNIT [JUNIT ...]
       charm-test-reporter start [options] [JUNIT ...]

identity, inferred from suite JUnit and required otherwise:
  --charm NAME               charm under test [default: name in ./charmcraft.yaml]
  --revision N               Charmhub revision under test
  --channel TRACK/RISK[/BRANCH]
                             channel the revision was taken from
  --arch ARCH                architecture [default: amd64]
  --test-plan NAME           test plan; integration/ is reserved for suite JUnit
  --juju CHANNEL             adds juju:CHANNEL to the environment
  --ubuntu VERSION           adds ubuntu:VERSION to the environment

execution:
  --execution-id ID          report into this execution (SQA only)
  --source OWNER/REPO        reporting repository (maintainers only)
                             [default: from CI, e.g. GITHUB_REPOSITORY]
  --ci-link URL              link to this CI job [default: from CI]
  --link LABEL=URL           link to add; repeatable
  --metadata KEY=VALUE       execution metadata to add; repeatable
  --expect-role {sqa,maintainer}
                             fail if the token has a different role

report only:
  --fail-on-test-failure     exit 1 if any result FAILED
```

`start` without JUnit needs `--execution-id` or the identity flags. `event NAME [--detail TEXT]`,
`upload JUNIT...`, `link --link LABEL=URL...`, `finish` and `rerun` act on the execution in the state
file.

### Behaviour

- **Execution reuse.** TO reuses an execution by `ci_link`. For maintainers, the default `ci_link`
  is the CI job URL plus a fragment hashing the execution identity, so matrix legs differ and
  rerunning the reporter in one job reuses its execution. Each CI attempt has a new URL and so a new
  execution. The tool fails if a reused or claimed execution's identity differs from the JUnit's.
- **Results.** `upload` sends files unchanged to the JUnit endpoint, which merges per test case, so
  uploads can be repeated.
- **Links.** TO does not deduplicate links
  ([canonical/test_observer#1013](https://github.com/canonical/test_observer/issues/1013)), so `link`
  skips label and URL pairs the execution already has. The tool never builds log URLs; the step that
  uploaded the logs passes the link.
- **Events** are appended on every call. `finish` and `rerun` can be repeated.
- **CI detection** fills `--source` and `--ci-link` on GitHub Actions. Other CI systems pass them.

### `charm-testing.yaml` after the change

| Today | With `charm-test-reporter --expect-role sqa` |
| --- | --- |
| `patch-test-execution` (IN_PROGRESS, `ci_link`) | `start --execution-id ID --ci-link URL` |
| `post-events` (seven events) | `event NAME` |
| `post-execution-metadata`, `post-results` | `upload junit.xml`, which checks the JUnit matches the execution |
| `post-links` (hardcoded Swift URL) | `link --link "Logs=<URL from the upload step>"` |
| `patch-test-execution` (COMPLETED) | `finish` |
| `trigger-rerun` | `rerun` |

Successful runs make nine TO writes instead of ten, plus a few reads; the JUnit is no longer parsed in
the workflow. The composite actions are deleted.

## Open Questions

1. **Unpublished charms**
   ([SQT-1398](https://warthogs.atlassian.net/browse/SQT-1398)). `--revision` is required, but
   maintainer CI often tests a commit. A future `--commit SHA` could map to an unpublished artefact.
1. **SQA applications.** Which TO application names count as SQA, and whether TO should expose the
   role instead of the tool keeping a list.
1. **Run plan fields.** The plan (#1431, #1418) has no topology, interface or provider/requirer
   orientation yet; ADR 0002's plan `version` is bumped to add them. The topology should be checked
   against `static/topologies.yaml` once it exists (ADR 0003 migration step 2).
1. **GitHub Action.** Whether to publish a thin action for maintainers, or document `uvx` only.

## Consequences

- Maintainers report a suite run with one command and no identity flags.
- The suite's JUnit becomes the record of what ran; a mismatch with the scheduler's execution fails
  the report instead of filing results under the wrong artefact.
- Maintainers pin a version of this repository to report, even for unit tests.
- Role detection is a convenience; SQA results are not isolated until TO scopes tokens.
