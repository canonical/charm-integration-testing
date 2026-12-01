# Test Observer

Use the production Test Observer MCP tools unless the user names another
instance.

## Finding results

- `search_untriaged_test_results` lists failed results with no attached
  issue. `search_test_results` and `search_test_executions` take explicit
  filters.
- Searches default to unarchived artefacts, the latest execution, and no
  pending rerun. `execution_is_latest=false` returns only non-latest
  executions, not all of them. For a complete history, query each value of
  `execution_is_latest`, `artefact_is_archived`, and `rerun_is_requested` and
  combine the results.
- `execution_metadata` search values are `base64(category) + ":" +
  base64(value)`, not `base64("category:value")`. Repeated values for the same
  category are combined with AND, so search each value separately and combine
  the results.
- Paginate with `limit` and `offset`. Counts go stale; record when you counted.

## Reading an execution

- `get_test_execution` gives the CI link, test plan, Juju version, and
  execution metadata, including supporting charm revisions as
  `charm_qa:charm:<name>:revision`. Do not use the tested artefact's revision
  for a supporting charm.
- `get_test_results` gives each result's status, logs, and attached issues in
  its `issues` field.
- `download_and_extract_juju_logs`, then `search_juju_logs` or
  `read_juju_log_file`, for unit, controller, and Kubernetes logs. If the
  download fails, for example with HTTP 403, use the JUnit and CI logs and say
  the Juju logs were unavailable.
- A missing `charm_qa:integration` value does not prove the relation was
  absent. Before #1363, the suite did not record it on Juju 4.1.

## Attaching issues

1. Check existing tracking with `search_issues` and `get_issue`, including the
   issue's attachment rules. Register a new GitHub issue with
   `register_issue`.
2. Before creating a rule, call `get_attachment_rule_filters(artefact_id,
   test_execution_id, test_result_id)` for a representative result. Build the
   narrowest rule that covers the failure, for example the failure signature,
   test case, `FAILED`, and `charm` family. Scope the tested charm with exact
   `artefact_versions`, and a supporting charm with
   `charm_qa:charm:<name>:revision`. Scope by track only when the failure is
   expected for every revision in that track, such as an incompatibility with
   the track's workload version.
3. Check the rule's `matching_test_results_count` against your own search. If
   they differ, find out why before attaching.
4. Review the matching results, then attach with explicit `test_result_ids`.
   Pass `attachment_rule` for attribution only; it does not limit which
   results are attached. Leave results that already have an accurate issue.
5. If a request times out, check the result's attachments before retrying; the
   request may have succeeded.
6. Verify the final attachments with `get_test_results` or `get_issue`.
