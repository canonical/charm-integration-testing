---
name: investigate-deployment-failures
description: Investigate, group, reproduce, and fix Test Observer deployment failures attributed to one charm, record each signature in a GitHub issue linked in Test Observer, and summarize in Jira. Use when asked to work a Jira ticket such as "Investigate and fix deployment failures caused by <charm>" (e.g. under epic SQT-1253), or to verify such an investigation after its fix merged.
---

# Task: investigate deployment failures caused by a charm

## Goal

Turn the `test_deploy` failures attributed to one charm X into a small set of
failure signatures, reproduce each one, fix it once at the correct layer, verify
the fix, and record each signature in its own GitHub issue in
`canonical/charm-integration-testing`, linked to its results in Test Observer.
Jira gets one summary comment that links those issues. Every signature must
end fixed, tracked, or won't fix (with a reason). Example: SQT-1341
(opentelemetry-collector-k8s) is the pilot of the process defined in SQT-1340
for epic SQT-1253.

**Inputs:** the Jira key of the investigation ticket (preferred), or a charm
name. Any failure count in the ticket description is context only; the
baseline is the query below.

## Definitions

**Counted failure:** a FAILED `test_deploy` result whose execution metadata has
`failure:charm` = X, where `test_build_bundle` PASSED in the same execution.
Exclude results already linked to open `wontfix` issues in
`canonical/charm-integration-testing`; those are already won't fix.

- Query with `search_test_results`, using
  `template_ids=["charm_integration_testing.test_suite.test_deploy"]`,
  `test_result_statuses=["FAILED"]`, and `execution_metadata` entries of the form
  `base64(category):base64(value)`. Keys in this skill are written without the
  `charm_qa:` prefix that CI adds when posting them, but Test Observer stores
  them prefixed, so the filter category must include it. For example,
  `base64("charm_qa:failure:charm"):base64("<X>")`. An unprefixed category
  matches nothing.
- `failure:charm` is only emitted for `JujuWaitTimeoutError`
  (`record_failure_execution_metadata` in
  `charm_integration_testing/test_suite/conftest.py`). Other exceptions emit
  `failure:cli:*`, `failure:validator:interface:*`, `failure:build_bundle:*`,
  or `resource_discrepancy:*` instead.
- X being noncompliant at timeout does not prove X caused the failure; it may
  be waiting on another app. Keep the **initial label** (from metadata)
  separate from the **confirmed cause** (from evidence).

TODO: confirm whether the "typical filtering" behind the epic pass rate
excludes anything beyond `wontfix`.

**Signature (failure category):** a subset of Test Observer attachment-rule
filter fields; results matching the same filter are the same category:

- `test_case_names`: normally `test_deploy`;
- `execution_metadata`: `failure:charm: X`, plus `failure:charm:<X>:status`
  (values like `unit:<status>:<normalized message>`) or other `failure:*` keys
  only when needed to separate distinct failures. Status values are already
  normalized (`XXX`, `<APP>`, `<POD>`), but each result carries several of
  them, including transient ones such as
  `unit_agent:executing:running <hook> hook`. Group on one stable element
  (usually the `application:` value), not on the whole set of values;
- `environment_names`: optional.

Keep signatures attachment-rule compatible: step 7 turns each one into a Test
Observer attachment rule on the signature's issue.

## Workflow

0. **Intake (read-only).** Read the Jira ticket and its epic. Check related
   Jira tickets, open PRs in this repo and the charm's repo, and existing
   `static/charm-overrides/` entries for X. Do not duplicate in-flight work;
   link to it instead.

1. **Baseline.** Run the counting query with `search_test_results`, then
   intersect execution IDs with PASSED `test_build_bundle` results and drop
   results linked to open `wontfix` issues. Test Observer reports linked issues' status
   and labels as `unknown`/`null`, so check them with
   `gh issue view <n> -R canonical/charm-integration-testing --json state,labels`;
   only open `wontfix` issues are excluded. Record the exact filters (including the
   encoded metadata filters), the date run, the resulting executions, and the
   affected bundles (target/neighbor charm pairs, environments).

2. **Group into signatures.** Group by the metadata values above, then pick one
   representative execution per signature. Check that the representative's
   own status values match its signature before reproducing it. Record each
   signature's latest occurrence. If a signature has stopped occurring, check
   newer executions of the same target/neighbor pair and merged changes
   (e.g. overrides) before reproducing; it may already be fixed or excluded. Use `get_test_execution`,
   `download_and_extract_juju_logs`, `search_juju_logs`, and
   `read_juju_log_file` to look past `JujuWaitTimeoutError` to the app and
   status actually blocking the deployment. Record the initial label now; the
   confirmed cause is filled in later from reproduction evidence.

3. **Reproduce each representative.** The investigation itself needs no
   approval, but destructive environment actions (e.g. destroying or
   replacing an existing sandbox VM) still follow the setup skills' approval
   rules. Follow
   `reproduce-charm-bug` rules: isolated model, settle before judging,
   collect evidence, clean up only run-owned resources. Use `run-charm-tests`
   to map the execution's parameters.
   - **Replay attempt (first):** reuse the bundle the failing execution
     deployed. CI copies `generated-target-bundle.yaml` and
     `generated-neighbor-bundle.yaml` into `logs/`, uploaded to the `charm-qa`
     Swift bucket under `<test_observer_environment>/<execution_id>`; fetch
     them with `download_and_extract_juju_logs`. If that fails, record why
     (do not bypass access errors) and fall back to the CI job log, which
     prints both bundles after `Bundle content:`; fetch it with
     `gh api repos/canonical/charm-integration-testing/actions/jobs/<job_id>/logs`.
     This is logged text at INFO level, not the saved file; if no
     `Bundle content:` section is present, record replay as blocked. The
     neighbor bundle's `saas` URLs name the original models. Replay
     bootstraps fresh local controllers, so CI resources are not reused: pin
     `--target-controller`, `--target-model` and `--neighbor-model` to local
     names, keep the original topology (`--same-controller` or separate
     controllers), and rewrite every `saas` URL to match. Run with
     `--target-bundle` / `--neighbor-bundle`, `--current-state no_controller`,
     and `-k "test_deploy and not old_revision"`. The scheduler then plans
     bootstrap, create model, and `test_deploy`. Without `-k`,
     `test_build_bundle` stays selected and the scheduler aborts with
     "No path from state NO_CONTROLLER". Match the original Juju version with
     `mise run juju:channel`. Bundles using `s3-integrator` need local S3
     (`setup-s3`, `S3_CONFIG_<cloud>`). If the bundles can't be fetched,
     record that and use the current-code attempt. Replay still applies the
     current overrides and extensions (e.g. `istio_mesh` adds charms, and
     assumes checks use current overrides), so it is not an exact replay. If
     those block the deploy, record `blocked-other-error` with the commit that
     introduced the block; do not edit overrides to get around it.
   - **Current-code attempt (second, or instead):** generate a new bundle from
     current code (`--current-state no_bundle`). This answers "does current
     code still fail". A bundle-generation failure means the original deploy
     error was never reached.
   - If local reproduction is not feasible (substrate unavailable, e.g.
     OpenStack, or sandbox capacity), record why, then continue at step 4
     (approval) and step 5 (fix, including its STOP before a PR). Skip step 6
     and verify through step 8 after a human merges the fix. Never merge.

   Record per attempt:
   - kind (replay / current-code / fix-verification) and what it checks;
   - inputs: execution link, bundle source, CIT commit, charm revisions,
     Juju and Kubernetes versions;
   - environment differences from the original run;
   - phase reached: bundle-gen, deploy, settle, or validate;
   - outcome, one of `same-error`, `not-reproduced`, `blocked-other-error`
     (the other error becomes a new signature), `inconclusive`, or
     `fix-confirmed` (only from a before/after pair under the same
     conditions);
   - what matches, differs, or is unknown, with evidence links.

4. **STOP for approval.** Present per-signature findings, confirmed cause,
   cause class, and proposed fix. Do not start fixing until the user approves.

5. **Fix at the correct layer**, routed by cause class:

   | Cause class | Route |
   | --- | --- |
   | Charm bug | `fix-charm-bug` in the upstream charm repo |
   | Topology, metadata, optional endpoints | `charm-override-investigator` |
   | Regressed neighbor charm | Pin via `charm-override-investigator`; no pin without an upstream issue and a review date. If nothing moves in about 3 months, the charm becomes a delisting candidate |
   | Bundle generation bug | Change `bundle_builder_x` following repo conventions. TODO: no dedicated skill yet |
   | Upstream (Juju, external) | `file-issue` |
   | Infrastructure | Escalate; record as tracked (escalation link), not ours to fix |
   | Known, not worth fixing | Record as won't fix, with the reason; step 7 files or reuses an issue labelled `wontfix` and leaves it open |

   STOP before opening a PR or filing an upstream issue; use `file-pr` or
   `file-issue`, which have their own authorization rules. Do not default to
   longer timeouts, retries, or relaxed checks.

6. **Sandbox verification.** Repeat the reproducing attempt with the fix under
   the same conditions. Success means the run gets past the point of the
   original error. A later, different error is recorded as a new signature,
   not a failed fix. A pass or non-reproduction alone is not a fix.

7. **Report: GitHub issues and Jira summary.** Give each signature a stable
   ID (`S1`, `S2`, ...) and use it everywhere. Residuals and groups too small
   for a signature get a summary row only, no issue.
   - **Draft.** For each signature, search this repo's issues
     (`gh issue list --state all --limit 1000 --search "<X> in:title,body"`,
     plus a search on the signature's key status or error text) and Test Observer `search_issues` for one
     already covering it. If found, draft a comment there (and a reopen, if it
     is closed but the signature still occurs); otherwise draft a new issue
     following `file-issue` and `file-as-agent` (`bug_report.yml`, label
     `charm-deployment`, plus `bundle-generation` for bundle builder causes;
     no new labels). This search and the batch STOP below replace
     `file-issue`'s per-issue duplicate stop. If the cause is upstream (charm
     repo, Juju), link the upstream issue or PR instead of repeating its
     content. Use the Jira MCP server to read the ticket's comments, find the
     summary comment by its `**Summary for <JIRA-KEY>**` heading (page through
     all comments if the server limits how many it returns), and draft its
     new text.
   - **STOP once for the batch:** show all drafted issues, comments, reopens,
     the summary, and the Test Observer rules below. Act only after approval.
   - **File** the issues, comments, and reopens. Edit the existing summary
     comment in place through the Jira MCP server, using its comment ID;
     create one only if none exists. Never post a second summary comment.
   - **Link in Test Observer** (requires the VPN), per signature issue:
     1. `register_issue(issue_url)` gives the issue ID (existing ID if already
        registered).
     2. For a reused issue, check the attachment rules on its existing
        attachments. If one already matches the signature, reuse it
        (re-enable it with `update_attachment_rule` if disabled) and skip to
        step 4; never create a duplicate.
     3. `get_attachment_rule_filters` on the representative result, then
        run `search_test_results` with the rule's filters to get the expected
        count (its `execution_metadata` uses base64 `category:value` pairs, as
        in Definitions). It differs from the baseline, which excludes `wontfix` results
        and requires a passing `test_build_bundle`. Then
        `create_attachment_rule(issue_id, enabled=false, ...)` with the
        signature's filters, so it does not auto-attach before the check:
        `test_case_names` or `template_ids`, `test_result_statuses=["FAILED"]`,
        `execution_metadata`, optional `environment_names`. Here
        `execution_metadata` maps the prefixed category to raw (not base64)
        values, e.g. `{"charm_qa:failure:charm": ["<X>"],
        "charm_qa:failure:charm:<X>:status": ["application:error:..."]}`. A rule
        without filters matches everything; always include a failure-signature
        dimension. A slightly broad rule is acceptable on an issue expected to
        be fixed and rerun, but keep rules on `wontfix` or other long-lived
        issues narrow to the signature: they stay open and would otherwise
        hide unrelated failures indefinitely. If `matching_test_results_count`
        is 0, or differs from the expected count without an explanation, leave
        the rule disabled, then STOP and report. Otherwise enable it with
        `update_attachment_rule(issue_id, attachment_rule_id, enabled=true)`.
     4. `attach_issue_to_test_results(issue_id, attachment_rule=<rule id>,
        test_results_filters=<same filters>)` to attach historic results.
        Always pass `attachment_rule`; filters that do not reproduce the rule
        over-attach.

     If a call is denied (e.g. 403), stop, ask the user to enable the VPN,
     and retry. Never skip linking or leave it for triage.
   - **Later updates** (attempts, fixes, PRs, reruns): draft an issue comment
     from the update template, body edits refreshing the header fields
     (e.g. confirmed cause, status), and the matching row edit in the same
     summary comment. STOP once per batch of updates and show all drafts.
   - **Status:** keep status as text in the issue body; the only status label
     is `wontfix`. Won't fix issues get `wontfix` and stay open, because the
     baseline only excludes results linked to open `wontfix` issues. Tracked
     issues close when the upstream fix lands; fixed ones after step 8.

8. **Pipeline verification (separate entry point,** e.g. "verify SQT-xxxx"),
   after the fix merged. Resume by reading the ticket's Jira summary comment
   and the signature issues it links.
   Request reruns of the representative executions only with
   `create_rerun_requests` (`test_execution_ids`), skipping executions whose
   `get_test_execution` shows `is_rerun_requested` (`get_rerun_requests` is
   capped at 1000 rows, so absence there proves nothing). If the request is denied, report it to
   the user and stop. When the
   reruns finish, check
   whether each rerun still matches its signature; getting past the original
   error is success. STOP before posting: show the drafted rerun comment on
   each signature issue, body and summary-row edits, and which fixed issues
   to close; apply them only after the user approves.

### Summary comment template

One row per signature, plus rows for follow-ups split from a signature (e.g.
`S1 follow-up`) and for results not in any signature (`Residuals`). Use
exactly the three columns below; do not add others (e.g. result counts).
Link each
signature's issue in the Signature cell with its full URL; Jira does not link
`#<n>`. Start each Status cell with a status
value from the signature issue template, then a short detail with links. Write
"None." when there is no next step.

```markdown
**Summary for <JIRA-KEY>** (updated <YYYY-MM-DD>; baseline <N> results, run <YYYY-MM-DD>)

| Signature | Status | Next step |
| --- | --- | --- |
| S1 (<short name>) [#<n>](https://github.com/canonical/charm-integration-testing/issues/<n>) | tracked: <upstream link>; <short detail> | <action and owner, or "None."> |
| S2 (<short name>) [#<n>](https://github.com/canonical/charm-integration-testing/issues/<n>) | PR open: <PR link>; <short detail> | <action> |
| Residuals | won't fix: <reason> | <condition to revisit, or "None."> |
```

### Signature issue template

Fill `bug_report.yml`: this record goes under Bug Description; put
reproduction steps, log excerpts, and the Test Observer rule in the remaining
fields.

```markdown
**ID:** S<n> (<short name>)
**Signature:** `test_deploy` | `failure:charm: <X>` | `failure:charm:<X>:status: <value>` | env: <optional>
**Representative execution(s):** <links>
**Baseline:** <N> results, query `<filters>`, run <YYYY-MM-DD>
**Initial label:** <from metadata>
**Confirmed cause:** <cause or "not yet confirmed"> (class: <cause class>)
**Status:** fixed (PR merged) | PR open | tracked (<link>) | won't fix (<reason>)

- Confirmed facts: <observations with evidence links>
- Hypotheses: <unconfirmed explanations>
- Not verified: <item> - <reason> - <follow-up link, or "won't verify" with reason>
```

### Update comment template

One new comment on the signature issue per update.

```markdown
**Update <YYYY-MM-DD>:** attempt | fix | PR | rerun
**Kind / checks:** <attempt kind and what it checks>
**Inputs:** <execution, bundle source, CIT commit, charm revisions, Juju/K8s versions>
**Differences from original:** <list or "none known">
**Phase reached:** bundle-gen | deploy | settle | validate
**Outcome:** same-error | not-reproduced | blocked-other-error (<new signature>) | inconclusive | fix-confirmed
**Matches / differs / unknown:** <short list>
**Evidence:** <links>
```

## Definition of done

- Every confirmed issue is fixed or tracked.
- Every remaining unknown is linked to a follow-up issue or explicitly marked
  won't investigate, with a reason.
- Reruns were done for fixed signatures.

Exceptions are allowed only when stated explicitly, with a reason, in the
signature's issue.

## Guardrails

- Evidence over speculation; separate observations from hypotheses.
- A setup, bootstrap, or bundle-generation failure is not a reproduction.
- Clean up only run-owned resources; inspect state first.
- Do not present non-reproduction or a passing run as a fix.
- Do not commit, push, open PRs, file or comment on issues, create Test
  Observer rules or links, or post to Jira without the stops above.

## Skill notes (temporary)

Collect evidence for the future log-triage and `bundle_builder_x` skills.
Append to `$HOME/.local/share/charm-qa-investigations/<jira-key>.md`, one
heading per signature, after diagnosing it (steps 2–3) and after any
`bundle_builder_x` fix (step 5). These notes stay local; never post them to
Jira or commit them. Keep each item to one line; write "n/a" when it does not
apply.

- **Log triage:** logs and files that helped; searches or patterns that found
  the blocking cause; chain from the timeout to the cause (status, app, log
  line); dead ends; whether the initial label named the wrong charm.
- **Bundle builder:** symptom, and whether it appeared at bundle generation or
  at deploy; faulty module or function; how it was confirmed; fix PR and
  tests added.

Remove this section once both skills are drafted.

## Known gaps (v0)

- TODO: dedicated skill for `bundle_builder_x` fixes (collecting evidence via
  Skill notes).
- TODO: dedicated log-triage skill for `JujuWaitTimeoutError` (collecting
  evidence via Skill notes).
- TODO: "typical filtering" for the epic pass rate beyond `wontfix`.

## Output

- Ticket, baseline query, date, and counted results.
- Per signature: filter, representative execution, initial label, confirmed
  cause and class, attempts with outcomes, fix and status.
- Drafted (or, if approved, filed) signature issues and comments, Test
  Observer rules and attachments, and the Jira summary comment.
- Path of the local skill notes file.
- Cleanup status; state clearly what was not committed, pushed, or posted.
