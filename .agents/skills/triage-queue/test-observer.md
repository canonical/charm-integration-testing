# How the test suite uses Test Observer

Each Test Observer test execution is one run of a test plan by the suite against
the tested charm revision, which is the artefact. Each test case is a test result.
The suite records [execution metadata](../../../docs/reference/execution-metadata.rst),
which Test Observer stores per execution with a `charm_qa:` prefix.

## Reading a run

- The artefact version is the tested charm's revision.
  `charm_qa:charm:<name>:revision` records every deployed charm, tested and
  supporting, once the model has applications; a run that fails earlier has
  only the artefact version.
- `charm_qa:failure:*` summarizes why the run failed: charm statuses after a
  Juju wait timeout, failed CLI commands, validator checks, and bundle
  building diagnostics. It is merged across test cases, so use the test
  result's own traceback to find the first failure.
- Get the run's Juju logs with `download_and_extract_juju_logs`. If they are
  unavailable, for example HTTP 403, say so and use the JUnit and CI logs.
- Before #1363, runs on Juju 4.1 did not record `charm_qa:integration`, so its
  absence does not prove the relation was absent.

## Attachment rules

Scope rules with the categories the suite records:

- tested charm: `artefacts` and exact `artefact_versions`; use a track only
  when the failure applies to every revision in it;
- any deployed charm, tested or supporting: `charm_qa:charm:<name>:revision`;
- failure signature: a `charm_qa:failure:*` value, together with
  `test_case_names` and `FAILED`, because execution metadata matches every
  result in the execution.

Compare the rule's match count with your own search, then attach explicit,
reviewed result IDs.

## Tool behavior to watch

- `execution_metadata` search values are `base64(category) + ":" +
  base64(value)`, not `base64("category:value")`. Repeated values for one
  category are combined with AND; search each value and combine the results.
- `execution_is_latest=false` returns only non-latest executions. For full
  history, also query the other value of each default filter.
- A timed-out attach request may have succeeded; check before retrying.
