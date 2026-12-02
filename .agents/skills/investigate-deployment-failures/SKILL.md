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

This is a triage campaign: the
[triage policies](../../../docs/how-to/triage/index.rst) apply, and
[triage-result](../triage-result/SKILL.md) triages each
representative. This skill adds the counting, grouping, reproduction,
tracking, and reporting for one charm.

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
wontfix issues)". Results that deploy a
[known-bad revision](../../../docs/how-to/triage/known-bad-revisions.rst)
drop out once attached to its sub-issue; track any that are not yet tracked
that way with
[known-bad-revision.md](../triage-queue/known-bad-revision.md) rather
than grouping them.

- Query with `search_untriaged_test_results`. Unlike `search_test_results`, it
  has no `test_result_statuses` parameter: it returns only FAILED results with
  no linked issue, and `families` defaults to `["charm"]`. Page with `limit`
  (up to 1000) and `offset`. Use
  `template_ids=["charm_integration_testing.test_suite.test_deploy"]` and
  `execution_metadata` entries of the form
  `base64(category):base64(value)` (canonical/test-observer-mcp#206). Keys in
  this skill omit the `charm_qa:` prefix, but filters must include it; see
  [execution metadata in Test Observer](../../../docs/reference/execution-metadata.rst#in-test-observer).
  For example, `base64("charm_qa:failure:charm"):base64("<X>")`.
- `failure:charm` is only recorded for Juju wait timeouts; see
  [failure information](../../../docs/reference/execution-metadata.rst#failure-information).
- X being noncompliant at timeout does not prove X caused the failure; see
  [triage-result](../triage-result/SKILL.md#pitfalls). Keep the
  **initial label** (from metadata) separate from the **confirmed cause**
  (from evidence).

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

### Outcomes

Each attempt (step 3), sandbox verification (step 6) and pipeline verification
(step 8) records one outcome, measured against the original error point:

- `same-error`: the original failure occurred. Before a fix, it reproduced;
  in a run that deployed the fix, the fix failed.
- `not-reproduced`: before a fix, the original failure was not observed.
- `blocked-other-error`: a different error before the original error point.
  It becomes a new signature, and any fix stays unconfirmed.
- `inconclusive`: the run did not reach the original error point for another
  reason (e.g. setup or bootstrap), or did not deploy the fix it verifies.
- `fix-confirmed`: a run that deployed the fix (charm revision and test suite
  commit) got past the original error point with X settled, from a
  before/after pair under the same conditions or a step 8 run, with its
  differences from the original recorded.

A different error after the original error point is filed as a new signature
and does not change the outcome. A pass or non-reproduction alone is not a fix.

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
   (e.g. overrides) before reproducing; it may already be fixed or excluded.
   Triage each representative with
   [triage-result](../triage-result/SKILL.md) to look past
   `JujuWaitTimeoutError` to the app and status actually blocking the
   deployment. Record the initial label now; the
   confirmed cause is filled in later from reproduction evidence.

3. **Reproduce each representative** with
   [reproduce-test](../reproduce-test/SKILL.md). State the mode per signature
   so it does not ask each time; its own gates still apply. Before its
   preview, select the original Juju channel with `mise run juju:channel`;
   report a mismatch as a material difference. Bundles using `s3-integrator`
   need local S3 (`setup-s3`).
   - **Replay (first):** `original-saved-bundle`. Live data (e.g. Charmhub
     state, charm metadata used by assumes checks) can still differ from the
     original run.
   - **Current-code (second, or instead if no bundle is available):**
     `current-code-generation`. This answers "does current code still fail".
     A bundle-generation failure means the original deploy error was never
     reached. If the checkout's current overrides or extensions (e.g.
     `istio_mesh` adds charms) block the deploy, record `blocked-other-error`
     with the commit that introduced the block; do not edit overrides to get
     around it.
   - If local reproduction is not feasible (substrate unavailable, e.g.
     OpenStack, or sandbox capacity), record why, then continue at step 4
     (approval) and step 5 (fix, including its STOP before a PR). Skip step 6
     and verify through step 8 after a human merges the fix. Never merge.

   Record per attempt:
   - kind (replay / current-code / fix-verification) and what it checks;
   - inputs: execution link, bundle source, test suite commit, charm
     revisions, Juju and Kubernetes versions;
   - environment differences from the original run;
   - phase reached: bundle-gen, deploy, settle, or validate;
   - [outcome](#outcomes);
   - what matches, differs, or is unknown, with evidence links.

   Add [skill notes](skill-notes.md) after diagnosing each signature.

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
   | Known, not worth fixing | Record status "won't fix (<reason>)"; step 7 files or reuses an issue and leaves it open as the tracking target |

   STOP before opening a PR or filing an upstream issue; use `file-pr` or
   `file-issue`, which have their own authorization rules. Do not default to
   longer timeouts, retries, or relaxed checks. After a `bundle_builder_x`
   fix, add [skill notes](skill-notes.md).

6. **Sandbox verification.** Compare before and after under the same
   conditions. For a test-suite fix, run `reproduce-test` `current-code-generation`
   on the fix's parent commit (before) and on the fix commit (after); a
   replay cannot carry the fix, since `original-saved-bundle` uses the
   original test-suite commit. If only the replay reproduced and the current-code
   "before" run does not, record `inconclusive` and verify in step 8. For a
   charm fix, use `fix-charm-bug`'s live verification (reproduce-test does
   not substitute charm revisions). Record the [outcome](#outcomes).

7. **Report: GitHub issues and Jira summary.** Give each signature a stable
   ID (`S1`, `S2`, ...) and use it everywhere. Residuals and groups too small
   for a signature get a summary row only, no issue.
   - **Draft.** For each signature, start from the representative's
     triage-result match, also searching
     for X and for the signature's key status or error text. If found, draft
     a comment there (and a reopen, if it is closed but the signature still
     occurs); otherwise draft a new issue
     following `file-issue`, `file-as-agent` and the
     [signature issue template](templates.md#signature-issue-template) (label
     `charm-deployment`, plus `bundle-generation` for bundle builder causes;
     no new labels). If the signature is a specific case of a generic issue
     in this repo, file it as a sub-issue; see
     [generic-issue-scenarios.md](../triage-queue/generic-issue-scenarios.md).
     Frame and label it per
     [issue categories](../../../docs/how-to/issue-categories.rst), with
     `needs clarity` until the cause is confirmed. A cause outside the test
     suite (charm bug, regressed neighbor, upstream, infrastructure) gets no
     category once it is tracked upstream or escalated; link the upstream
     issue, PR or escalation instead of repeating its content. This search
     and the batch STOP below replace `file-issue`'s per-issue duplicate
     stop. For each reused issue, also check the attachment rules on its
     existing attachments now (see Link in Test Observer) so any re-enable
     and reopen are part of this batch. Use the Jira MCP server to read the ticket's comments, find the
     summary comment by its `**Summary for <JIRA-KEY>**` heading (page through
     all comments if the server limits how many it returns), and draft its
     new text. Without Jira MCP, ask the user for the current summary text
     (or confirmation that none exists) instead.
   - **STOP once for the batch:** show all drafted issues, comments, reopens,
     label changes, the
     [summary](templates.md#summary-comment-template), and the Test Observer rules below. Act only
     after approval.
   - **File** the issues, comments, and reopens. Edit the existing summary
     comment in place through the Jira MCP server, using its comment ID;
     create one only if none exists. Never post a second summary comment.
     Without Jira MCP, give the user the replacement text and ask them to
     edit that comment in place.
   - **Link in Test Observer** (requires the VPN) each signature issue with a
     rule built from the signature's filters (`test_case_names` or
     `template_ids`, `FAILED`, `execution_metadata`, optional
     `environment_names`), following
     [attaching issues to results](../../../docs/how-to/triage/index.rst#attaching-issues-to-results).
     The expected count comes from `search_test_results` with the rule's
     filters; it differs from the baseline, which excludes results with any
     issue attached and requires a passing `test_build_bundle`. Re-enabling a
     disabled rule on a reused issue, and reopening that issue, must already
     be in the approved batch. If the count check fails, leave the rule
     disabled, then STOP and report. If a call is denied (e.g. 403), stop, ask
     the user to enable the VPN, and retry. Never skip linking or leave it for
     triage.
   - **Later updates** (attempts, fixes, PRs, verification): draft an issue comment
     from the [update template](templates.md#update-comment-template), body edits refreshing the header fields
     (e.g. confirmed cause, status), label changes, and the matching row edit
     in the same summary comment. STOP once per batch of updates and show all
     drafts.
   - **Status:** keep status as text in the issue body. Won't fix issues stay
     open as a reference. Tracked issues close when the upstream fix lands;
     fixed ones after step 8 confirms the fix.

8. **Pipeline verification** is a separate entry point (e.g. "verify
   SQT-xxxx") after the fix merged; see [verification.md](verification.md).

## Definition of done

- Every confirmed issue is fixed or tracked.
- Every remaining unknown is linked to a follow-up issue or explicitly marked
  won't investigate, with a reason.
- Every fixed signature has a step 8 verification outcome; only
  `fix-confirmed` closes its issue.

Exceptions are allowed only when stated explicitly, with a reason, in the
signature's issue.

## Guardrails

- Follow the [triage policies](../../../docs/how-to/triage/index.rst) on
  evidence and [outcomes](#outcomes); do not present non-reproduction or a
  passing run as a fix.
- Do not use `wontfix` to exclude results from the baseline.
- Do not commit, push, open PRs, file or comment on issues, create Test
  Observer rules or links, or post to Jira without the stops above.

## Known gaps (v0)

- TODO: dedicated skill for `bundle_builder_x` fixes (collecting evidence via
  [skill notes](skill-notes.md)).
- TODO: dedicated log-triage skill for `JujuWaitTimeoutError` (collecting
  evidence via [skill notes](skill-notes.md)).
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
  run (revision and test suite commit), and status.
- Drafted (or, if approved, filed) signature issues and comments, Test
  Observer rules and attachments, and the Jira summary comment.
- Path of the local [skill notes](skill-notes.md) file.
- Cleanup status; state clearly what was not committed, pushed, or posted.
