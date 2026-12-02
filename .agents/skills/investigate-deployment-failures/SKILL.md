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

**Prerequisites:** the Test Observer and Jira MCP servers (in the dev sandbox,
add the `Jira (SQA)` and `Test Observer MCP (local, prod)` entries from
`development-sandbox/mcp.json.sample` to `development-sandbox/mcp.json`), the
VPN for Test Observer writes, and `gh` authenticated for this repo. If the
Jira MCP server is unavailable, follow the step 7 and 8 fallbacks: the user
supplies the current summary text and applies your edits to that comment.

## Definitions

**Counted failure:** a FAILED `test_deploy` result with no issue attached,
whose execution metadata has `failure:charm` = X, where `test_build_bundle`
PASSED in the same execution. Results with any attached issue are already
classified and drop out, whatever that issue's labels or state. This
deliberately departs from the epic's "typical filtering (e.g. excluding open
wontfix issues)".

- Query with `search_untriaged_test_results`. Unlike `search_test_results`, it
  has no `test_result_statuses` parameter: it returns only FAILED results with
  no linked issue, and `families` defaults to `["charm"]`. Page with `limit`
  (up to 1000) and `offset`. Use
  `template_ids=["charm_integration_testing.test_suite.test_deploy"]` and
  `execution_metadata` entries of the form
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

1. **Baseline.** Run the counting query with `search_untriaged_test_results`,
   then intersect execution IDs with PASSED `test_build_bundle` results
   (`search_test_results` with
   `template_ids=["charm_integration_testing.test_suite.test_build_bundle"]`,
   `test_result_statuses=["PASSED"]`, and the same metadata filters). Record the exact filters of both queries as used
   (including the encoded metadata filters and any `families` or date
   bounds), the date run, the resulting executions, and the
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

3. **Reproduce each representative** with `reproduce-test`, which owns
   bundle and CIT-commit recovery, topology and unique local names (including
   `saas` mapping), version and readiness checks, previews, command
   construction and execution. Supply the mode per signature as the stated
   choice, so the loop does not ask for it each time; reproduce-test's own
   decision and authorization gates still apply. Destructive environment
   actions (e.g. replacing a sandbox VM) follow the setup skills' approval
   rules. Follow `reproduce-charm-bug` rules: settle before judging, collect
   evidence, clean up only run-owned resources. Before the preview, select
   the original Juju channel with `mise run juju:channel` (see
   `run-charm-tests`); if it cannot be matched, report it to reproduce-test
   as a material difference.
   - **Replay (first):** `original-saved-bundle`. CI saves
     `generated-target-bundle.yaml` and `generated-neighbor-bundle.yaml` in
     the logs (`download_and_extract_juju_logs`); if that fails, record why
     (do not bypass access errors) and use the CI job log's
     `Bundle content:` section (logged text, not the saved file). Bundles
     using `s3-integrator` need local S3 (`setup-s3`). Live data (e.g.
     Charmhub state, charm metadata used by assumes checks) can still differ
     from the original run.
   - **Current-code (second, or instead if no bundle is available):**
     `current-code-generation`. This answers "does current code still fail".
     A bundle-generation failure means the original deploy error was never
     reached. The suite applies the checkout's current overrides and
     extensions (e.g. `istio_mesh` adds charms); if they block the deploy,
     record `blocked-other-error` with the commit that introduced the block;
     do not edit overrides to get around it.
   - If local reproduction is not feasible (substrate unavailable, e.g.
     OpenStack, or sandbox capacity), record why, then continue at step 4
     (approval) and step 5 (fix, including its STOP before a PR). Skip step 6
     and verify through step 8 after a human merges the fix. Never merge.

   Map reproduce-test results: same failure to `same-error`; a different
   failure before the original error point to `blocked-other-error`; a
   different failure after it to `not-reproduced` before a fix, or
   `fix-confirmed` (per its rule below) in a run that deployed the fix, with
   the later error filed as a new signature either way; original failure
   not observed to `not-reproduced` (or `fix-confirmed` per
   its rule below); target test not reached for another reason (e.g. setup
   or bootstrap) to `inconclusive`.

   Record per attempt:
   - kind (replay / current-code / fix-verification) and what it checks;
   - inputs: execution link, bundle source, CIT commit, charm revisions,
     Juju and Kubernetes versions;
   - environment differences from the original run;
   - phase reached: bundle-gen, deploy, settle, or validate;
   - outcome, one of `same-error` (before a fix: the failure reproduced; in
     any run that deployed the fix, step 6 or 8: the fix failed), `not-reproduced`, `blocked-other-error` (a different error
     before the original error point; the other error becomes a new
     signature and a fix stays unconfirmed), `inconclusive`, or
     `fix-confirmed` (from a before/after pair under the same conditions, or
     from a step 8 verification run that meets its confirmation rule, with
     its differences from the original recorded);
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
   | Known, not worth fixing | Record status "won't fix (<reason>)"; step 7 files or reuses an issue, labelled per `docs/how-to/issue-categories.rst` (`wontfix` only for an out-of-scope project limitation), and leaves it open as the tracking target |

   STOP before opening a PR or filing an upstream issue; use `file-pr` or
   `file-issue`, which have their own authorization rules. Do not default to
   longer timeouts, retries, or relaxed checks.

6. **Sandbox verification.** Compare before and after under the same
   conditions. For a CIT fix, run `reproduce-test` `current-code-generation`
   on the fix's parent commit (before) and on the fix commit (after); a
   replay cannot carry the fix, since `original-saved-bundle` uses the
   original CIT commit. If only the replay reproduced and the current-code
   "before" run does not, record `inconclusive` and verify in step 8. For a
   charm fix, use `fix-charm-bug`'s live verification (reproduce-test does
   not substitute charm revisions). Success means the run gets past the
   point of the original error. A later, different error is recorded as a new signature,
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
     no new labels). Add a category label per
     `docs/how-to/issue-categories.rst`: `needs clarity` until the cause is
     confirmed, then `bug` (CIT defect), `enhancement`, or `wontfix`
     (out-of-scope project limitation only). `needs clarity` may stay
     alongside a category while details are still unclear. Causes outside
     CIT (charm bug, regressed neighbor, upstream, infrastructure) fit
     neither `bug` nor `wontfix`: once confirmed and tracked upstream or
     escalated, remove `needs clarity` and add no category label. Frame the
     issue per that doc's "Framing issues": project-side observation first,
     the charm as evidence, linking the upstream issue or escalation. This
     search and the batch STOP below replace `file-issue`'s per-issue
     duplicate stop. If the cause is upstream (charm repo, Juju), link the
     upstream issue or PR instead of repeating its content; a charm defect is
     reported to its maintainers with `file-issue` upstream. For each reused
     issue, also check the attachment rules on its existing attachments now
     (see Link in Test Observer, sub-step 2) so any re-enable and reopen are
     part of this batch. Use the Jira MCP server to read the ticket's comments, find the
     summary comment by its `**Summary for <JIRA-KEY>**` heading (page through
     all comments if the server limits how many it returns), and draft its
     new text. Without Jira MCP, ask the user for the current summary text
     (or confirmation that none exists) instead.
   - **STOP once for the batch:** show all drafted issues, comments, reopens,
     label changes, the summary, and the Test Observer rules below. Act only
     after approval.
   - **File** the issues, comments, and reopens. Edit the existing summary
     comment in place through the Jira MCP server, using its comment ID;
     create one only if none exists. Never post a second summary comment.
     Without Jira MCP, give the user the replacement text and ask them to
     edit that comment in place.
   - **Link in Test Observer** (requires the VPN), per signature issue:
     1. `register_issue(issue_url)` gives the issue ID (existing ID if already
        registered).
     2. For a reused issue, check the attachment rules on its existing
        attachments. If one already matches the signature, reuse it and skip
        to step 4; never create a duplicate. A disabled rule may have been
        disabled on purpose (failed count check, or its issue closed): before
        re-enabling it with `update_attachment_rule`, repeat the step 3 count
        check; its re-enable and the issue's reopen must already be in the
        approved batch.
     3. `get_attachment_rule_filters` on the representative result, then
        run `search_test_results` with the rule's filters to get the expected
        count (its `execution_metadata` uses base64 `category:value` pairs, as
        in Definitions). It differs from the baseline, which excludes results
        with any issue attached and requires a passing `test_build_bundle`.
        Then
        `create_attachment_rule(issue_id, enabled=false, ...)` with the
        signature's filters, so it does not auto-attach before the check:
        `test_case_names` or `template_ids`, `test_result_statuses=["FAILED"]`,
        `execution_metadata`, optional `environment_names`. Here
        `execution_metadata` maps the prefixed category to raw (not base64)
        values, e.g. `{"charm_qa:failure:charm": ["<X>"],
        "charm_qa:failure:charm:<X>:status": ["application:error:..."]}`. A rule
        without filters matches everything; always include a failure-signature
        dimension. A slightly broad rule is acceptable on an issue expected to
        be fixed and rerun, but keep rules on won't fix or other long-lived
        issues narrow to the signature: their rules stay enabled and would
        otherwise keep hiding unrelated failures from the baseline. If `matching_test_results_count`
        is 0, or differs from the expected count without an explanation, leave
        the rule disabled, then STOP and report. Otherwise enable it with
        `update_attachment_rule(issue_id, attachment_rule_id, enabled=true)`.
     4. `attach_issue_to_test_results(issue_id, attachment_rule=<rule id>,
        test_results_filters=<same filters>)` to attach historic results.
        Always pass `attachment_rule`; filters that do not reproduce the rule
        over-attach.

     If a call is denied (e.g. 403), stop, ask the user to enable the VPN,
     and retry. Never skip linking or leave it for triage.
   - **Later updates** (attempts, fixes, PRs, verification): draft an issue comment
     from the update template, body edits refreshing the header fields
     (e.g. confirmed cause, status), label changes, and the matching row edit
     in the same summary comment. STOP once per batch of updates and show all
     drafts.
   - **Status:** keep status as text in the issue body. Won't fix issues stay
     open as a reference, with their rules enabled. Tracked issues close when
     the upstream fix lands; fixed ones after step 8 confirms the fix. When
     closing either, disable its attachment rule with
     `update_attachment_rule(issue_id, attachment_rule_id, enabled=false)`:
     Test Observer does not know the issue is closed and would keep attaching
     new failures, hiding regressions from the baseline.

8. **Pipeline verification (separate entry point,** e.g. "verify SQT-xxxx"),
   after the fix merged. Resume by reading the ticket's Jira summary comment
   (without Jira MCP, ask the user for its text)
   and the signature issues it links. A rerun redeploys the original target
   revision (pinned as a workflow input) but uses current neighbor charms and
   CIT code.
   - **Fix in CIT code (overrides, bundle builder, test suite) or a neighbor
     charm:** request reruns of the representative executions only with
     `create_rerun_requests` (`test_execution_ids`), skipping executions whose
     `get_test_execution` shows `is_rerun_requested` (`get_rerun_requests` is
     capped at 1000 rows, so absence there proves nothing). If the request is
     denied, report it to the user and stop.
   - **Fix in the charm under test:** do not rerun; it would redeploy the
     unfixed revision. Wait for or find a new execution on a revision that
     contains the fix, or verify that revision in the sandbox (as in step 6).

   Record one outcome per verification run:
   - `fix-confirmed`: the run deployed a charm revision and CIT commit that
     contain the fix, reached deploy, and got past the original error point
     with X settled. A different later failure is filed as a new signature
     and does not change this outcome.
   - `same-error`: the run deployed the fix but hit the original error. The
     fix did not work; keep the issue open, update its status and next step,
     and return to steps 4–5 for a new fix.
   - `blocked-other-error`: a different error before the original error
     point. File it as a new signature; the fix stays unconfirmed and the
     issue stays open.
   - `inconclusive`: the run did not deploy the fix, or did not reach the
     original error point for a reason other than an earlier error. The
     issue stays open.

   STOP before posting: show the drafted verification comment on each
   signature issue, body, label and summary-row edits, which fixed issues to
   close, and the attachment rules to disable with them; apply them only
   after the user approves.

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
| Residuals | won't fix (<reason>) | <condition to revisit, or "None."> |
```

### Signature issue template

Fill `bug_report.yml`: this record goes under Bug Description; put
reproduction steps, log excerpts, and the Test Observer rule in the remaining
fields. Write the opening paragraph for readers who don't know the
investigation ticket: what breaks, in which charm, channel, or bundle setup,
and its impact, without jargon.

```markdown
<What goes wrong and why, in plain words: e.g. "The bundle builder can relate
X's `<endpoint>` without `<required endpoint>`, so X stays blocked and
`test_deploy` fails for every bundle that does this.">

Below is the investigation record from [<JIRA-KEY>](<Jira link>), which
investigates `test_deploy` failures caused by <X>. Failures are grouped into
signatures: the test case plus the Test Observer metadata (failing charm and
its status) they share. The ID is the signature's label in that ticket;
the baseline counts the failed `test_deploy` results with no issue attached
in Test Observer.

**ID:** S<n> (<short name>)
**Signature:** `test_deploy` | `failure:charm: <X>` | `failure:charm:<X>:status: <value>` | env: <optional>
**Representative execution(s):** <links>
**Baseline:** <N> results, query `<filters>`, run <YYYY-MM-DD>
**Initial label:** <from metadata>
**Confirmed cause:** <cause or "not yet confirmed"> (class: <cause class>)
**Status:** fixed (PR merged) | PR open | fix failed (<PR link>; same-error) | tracked (<link>) | won't fix (<reason>)

- Confirmed facts: <observations with evidence links>
- Hypotheses: <unconfirmed explanations>
- Not verified: <item> - <reason> - <follow-up link, or "won't verify" with reason>
```

### Update comment template

One new comment on the signature issue per update.

```markdown
**Update <YYYY-MM-DD>:** attempt | fix | PR | verification (rerun / new execution / sandbox)
**Kind / checks:** <attempt kind and what it checks>
**Inputs:** <execution, bundle source, CIT commit, charm revisions (and whether they contain the fix), Juju/K8s versions>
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
- Every fixed signature has a step 8 verification outcome (reruns only for
  CIT or neighbor-charm fixes): `fix-confirmed` closes the issue;
  `same-error` keeps it open and sends it back to steps 4–5;
  `blocked-other-error` keeps it open and files the other error as a new
  signature; `inconclusive` keeps it open. Closed issues have their
  attachment rules disabled.

Exceptions are allowed only when stated explicitly, with a reason, in the
signature's issue.

## Guardrails

- Evidence over speculation; separate observations from hypotheses.
- A setup, bootstrap, or bundle-generation failure is not a reproduction.
- Clean up only run-owned resources; inspect state first.
- Do not present non-reproduction or a passing run as a fix.
- Do not rerun to verify a fix in the charm under test; reruns redeploy the
  pinned original revision.
- Use `wontfix` only for out-of-scope project limitations, never to mark a
  charm defect or to exclude results from the baseline.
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
- TODO: `reproduce-test` cannot deploy a patched or substituted charm
  revision; step 6 uses `fix-charm-bug` for charm fixes.
- TODO: the baseline counts results with no attached issue, which departs
  from the epic's "typical filtering (e.g. excluding open wontfix issues)";
  align the epic pass-rate definition with it.

## Output

- Ticket, baseline queries with the exact filters used
  (`search_untriaged_test_results` and the `test_build_bundle`
  `search_test_results` intersection), date, and counted results.
- Per signature: filter, representative execution, initial label, confirmed
  cause and class, issue labels, attempts with outcomes, fix, verification
  run (revision and CIT commit), and status.
- Drafted (or, if approved, filed) signature issues and comments, Test
  Observer rules and attachments, and the Jira summary comment.
- Path of the local skill notes file.
- Cleanup status; state clearly what was not committed, pushed, or posted.
