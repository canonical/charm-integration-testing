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

- One reporting path for SQA and maintainers, so `charm-testing.yaml` exercises what maintainers use.
- Any CI: no assumptions about GitHub Actions, Swift or log hosting.
- Deterministic: the same inputs give the same execution, environment, test plan and results.
- Mode-specific guardrails, e.g. maintainer results always land in a `source:` environment.
- Small install for maintainers: no framework checkout or Juju dependencies.

## Considered Options

1. **Publish the composite actions.** GitHub only, untestable, and no policy.
1. **A generic TO reporting CLI.** Reusable beyond charms, but cannot enforce charm conventions
   (artefact identity, `source:` environments, `integration/` test plans).
1. **A charm-specific CLI with modes, over a shared TO client** (chosen).

## Decision Outcome

### Packages

- `test_observer_client/` becomes its own uv workspace package, moved out of
  `charm_integration_testing`. It gains the write calls and is used by both the suite and the
  reporter. Only idempotent calls are retried.
- `charm_test_reporter/` is a new workspace package with the `charm-test-reporter` console script.
  It depends on the client, not on the suite.
- This repository runs it through a mise task; GitHub Actions call that task. Maintainers run it with
  `uvx --from "git+https://github.com/canonical/charm-integration-testing@<ref>#subdirectory=charm_test_reporter" charm-test-reporter`.

### Modes

| | `sqa` | `maintainer-qa` | `maintainer-tests` |
| --- | --- | --- | --- |
| For | SQA Charm QA | Charm QA suite in maintainer CI | Any JUnit from maintainer CI |
| Execution | Claimed by `--execution-id`, created by test-scheduler | Created by `start` | Created by `start` |
| Artefact | From the execution | `--charm`, `--revision`, `--channel`, `--arch` | Same as `maintainer-qa` |
| Environment | From the execution; must not contain `source:` | `source:<repo> juju:<channel> ubuntu:<version> <topology>` | `source:<repo>`, plus `juju:`/`ubuntu:` if given |
| Test plan | From the execution; must start with `integration/` | `--test-plan`, must be an `integration/` plan | `--test-plan`, must not start with `integration/` |
| Reruns | Allowed | Refused | Refused |

The tool builds environment names from parts; there is no free-form `--environment`. These checks are
guardrails against mistakes. Enforcement belongs in TO, with tokens scoped to an environment prefix.

### Command-line interface

```text
usage: charm-test-reporter [-h] [--version] [--api-url URL] [--token TOKEN]
                           [--state-file PATH] [--dry-run] [--output {text,json}]
                           COMMAND ...

Report charm test results to Test Observer.

commands:
  report     start, upload, link and finish in one call
  start      create or claim an execution and mark it IN_PROGRESS
  event      add a status event to the execution
  upload     upload JUnit XML results and testsuite properties
  link       add labelled links to the execution
  finish     mark the execution COMPLETED; TO derives PASSED or FAILED
  rerun      request a rerun of the execution (sqa mode only)
  validate   check inputs offline and print the requests that would be sent

modes (start, report, validate):
  sqa                SQA Charm QA; claims an execution created by test-scheduler
  maintainer-qa      Charm QA suite in a maintainer's CI; source: environment
  maintainer-tests   any JUnit from a maintainer's CI; source: environment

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
  2  invalid input or policy violation; nothing written
  3  Test Observer request failed
```

```text
usage: charm-test-reporter start --mode MODE [options]
       charm-test-reporter report --mode MODE --junit FILE [--junit FILE ...] [options]

sqa:
  --execution-id ID        execution created by test-scheduler

maintainer-qa and maintainer-tests:
  --charm NAME             charm under test
  --revision N             Charmhub revision under test
  --channel TRACK/RISK[/BRANCH]
                           channel the revision was taken from
  --arch ARCH              architecture [default: amd64]
  --source OWNER/REPO      reporting repository [default: from CI, e.g. GITHUB_REPOSITORY]
  --juju CHANNEL           adds juju:CHANNEL to the environment
  --ubuntu VERSION         adds ubuntu:VERSION to the environment
  --topology NAME          Charm QA topology (maintainer-qa only; required)
  --test-plan NAME         test plan

all modes:
  --ci-link URL            link to this CI job [default: from CI]
  --link LABEL=URL         link to add; repeatable
  --metadata KEY=VALUE     execution metadata to add; repeatable

report only:
  --fail-on-test-failure   exit 1 if any result FAILED
```

`event NAME [--detail TEXT]`, `upload --junit FILE...`, `link --link LABEL=URL...`, `finish` and
`rerun` act on the execution in the state file, or on `--execution-id`.

### Behaviour

- **Execution reuse.** TO reuses an execution by `ci_link`. In maintainer modes, the default
  `ci_link` is the CI job URL plus a fragment hashing the execution identity, so matrix legs differ and
  rerunning the reporter in one job reuses its execution. Each CI attempt has a new URL and so a new
  execution. `start` fails if the reused execution's identity differs from the request.
- **Results.** `upload` sends files unchanged to the JUnit endpoint, which merges per test case, so
  uploads can be repeated. `upload` fails if the JUnit's `charm_qa:charm:<charm>:revision` values do
  not include the execution's revision.
- **Links.** TO does not deduplicate links
  ([canonical/test_observer#1013](https://github.com/canonical/test_observer/issues/1013)), so `link`
  skips label and URL pairs the execution already has. The tool never builds log URLs; the step that
  uploaded the logs passes the link.
- **Events** are appended on every call. `finish` and `rerun` can be repeated.
- **CI detection** fills `--source` and `--ci-link` on GitHub Actions. Other CI systems pass them.

### `charm-testing.yaml` after the change

| Today | With `charm-test-reporter` |
| --- | --- |
| `patch-test-execution` (IN_PROGRESS, `ci_link`) | `start --mode sqa --execution-id ID --ci-link URL` |
| `post-events` (seven events) | `event NAME` |
| `post-execution-metadata`, `post-results` | `upload --junit junit.xml` |
| `post-links` (hardcoded Swift URL) | `link --link "Logs=<URL from the upload step>"` |
| `patch-test-execution` (COMPLETED) | `finish` |
| `trigger-rerun` | `rerun` |

Successful runs make nine TO calls instead of ten, plus a GET for each of `start` and `link`; the
JUnit is no longer parsed in the workflow. The composite actions are deleted.

## Open Questions

1. **Unpublished charms**
   ([SQT-1398](https://warthogs.atlassian.net/browse/SQT-1398)). `--revision` is required, but
   maintainer CI often tests a commit. A future `--commit SHA` could map to an unpublished artefact.
1. **Self-describing JUnit.** The suite could record the charm under test and test plan as
   testsuite properties, letting `report --mode maintainer-qa --junit junit.xml` need no identity
   flags. Today `charm_qa:integration` lists every integration, so it cannot identify the test plan.
1. **Topology validation.** `--topology` should be checked against `static/topologies.yaml` once it
   exists (ADR 0003 migration step 2).
1. **GitHub Action.** Whether to publish a thin action for maintainers, or document `uvx` only.

## Consequences

- SQA and maintainers share one tested reporting path; changes to it reach maintainers by `@<ref>`.
- Maintainers pin a version of this repository to report, even for unit tests.
- Guardrails are client-side until TO scopes tokens.
