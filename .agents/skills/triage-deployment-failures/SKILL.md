---
name: triage-deployment-failures
description: Investigate, group, reproduce, and fix Test Observer deployment failures attributed to one charm, and track progress in the user's chosen destination. Use for a charm investigation or to verify one after a fix merges.
---

# Task: investigate deployment failures caused by a charm

## Goal

Turn the `test_deploy` failures attributed to one charm X into a small set of
failure signatures, reproduce each one, fix it once at the correct layer, verify
the fix, and track progress in the user's chosen destination. Every signature
must end fixed, tracked, or won't fix (with a reason). SQA campaigns normally
track signatures in `canonical/charm-integration-testing` issues linked to
Test Observer results, subject to the user's tracking choices and authorization.
Example: SQT-1341
(opentelemetry-collector-k8s) is the pilot of the process defined in SQT-1340
for epic SQT-1253.

This is a triage campaign: the
[triage policies](../../../docs/how-to/triage/index.rst) apply, and
[triage-queue](../triage-queue/SKILL.md) groups and triages the results and,
when requested, tracks them. This skill defines the queue and its groups for
one charm, and adds reproduction, fixing, verification and a summary.

**Inputs:** a charm name or an investigation reference that identifies it,
and optionally a destination for progress. A provided Jira ticket is the
destination; if the user requests a GitHub issue or Markdown file, use that
instead. If no destination is specified, ask the user to choose Jira, a GitHub
issue, or a Markdown file; do not silently choose one. Ask for the repository
or file path if needed. Any previously reported failure count is context
only; the baseline is the query below.

**Prerequisites:** the production Test Observer MCP server for the baseline;
Jira MCP only for Jira, and `gh` authentication only for GitHub operations.
Test Observer writes require the VPN. If a selected service is unavailable,
ask the user for the existing summary or confirmation that none exists, and
give them the draft to post or edit.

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

Signatures are the groups `triage-queue` uses for this queue. Keep them
attachment-rule compatible for campaigns that link results in Test Observer.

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

0. **Intake (read-only).** Read the supplied investigation and any linked
   context. In one request, ask for any choices not already provided:

   - The summary destination and whether to create and update it automatically.
   - Whether to track individual failure groups in separate GitHub issues,
     reusing existing issues, and which repository to use for new issues.
     Offer `canonical/charm-integration-testing` for SQA campaigns; do not
     assume it for other investigations.
   - Whether to link matching results in Test Observer and whether to create
     rules for future matches. Explain that rules may affect future results.
   - Whether issue and Test Observer writes need approval for each batch, or
     may be performed automatically within the selected scope.

   Briefly explain that the summary tracks the investigation, while issues
   track individual groups and Test Observer links mark results as tracked.
   A shared symptom does not establish a common cause. A preference alone is
   not authorization to write. Record the choices and explicit authorization
   scope in the local investigation notes; preserve them across the campaign
   and do not ask again unless the scope changes or a decision is ambiguous.
   If the user needs examples to choose, continue read-only through grouping
   and triage, then ask only for the unresolved choices.

   Check related issues, open PRs in this repo and the charm's repo, and
   existing `static/charm-overrides/` entries for X. Do not duplicate
   in-flight work; link to it instead.

1. **Baseline (scope the queue).** Run the counting query with
   `search_untriaged_test_results`,
   then intersect execution IDs with PASSED `test_build_bundle` results
   (`search_test_results` with
   `template_ids=["charm_integration_testing.test_suite.test_build_bundle"]`,
   `test_result_statuses=["PASSED"]`, and the same metadata filters). Record the exact filters of both queries as used
   (including the encoded metadata filters and any `families` or date
   bounds), the date run, the resulting executions, and the
   affected bundles (target/neighbor charm pairs, environments).

2. **Group** with `triage-queue` step 2, using signatures as the groups. Check
   that each representative's own status values match its signature. Record each
   signature's latest occurrence. If a signature has stopped occurring, check
   newer executions of the same target/neighbor pair and merged changes
   (e.g. overrides) before reproducing; it may already be fixed or excluded.
   **Progress:** After grouping, draft a
   [summary](templates.md#summary-template) with the baseline,
   provisional signatures, unknown causes and next steps; do not wait for
   fixes or signature issues. Check the chosen destination first:

   - **Jira:** page through all comments and look for an existing summary,
     including one without the template heading. Update it in place; create
     a comment only after confirming none exists.
   - **GitHub:** for an existing issue, inspect its body and all comments for
     a summary; preserve unrelated content and ask which to update if needed.
     For a new issue, check for duplicates and follow `github-file-issue`.
   - **Markdown:** inspect the requested path. Update the existing summary
     without overwriting unrelated content; create a file only if absent.

   If the intended summary is ambiguous, ask the user which to update rather
   than creating another. With explicit automatic authorization from intake,
   create or update the unambiguous summary without another prompt. Otherwise,
   show the draft and existing content, if any, and ask to create or update it;
   offer automatic future updates if not already decided. Do not treat summary
   authorization as permission for other Jira, GitHub or Test Observer writes.
   If declined, keep the draft and continue without posting or repeatedly asking.
   After attempts, fixes or other material progress, refresh the summary and
   apply it under the authorized scope, or ask for approval when needed.
   Read the current content before drafting and again before an update; if
   it changed, re-draft or ask rather than overwriting the intervening edit.

   Triage each representative with `triage-queue` step 3. `triage-result`
   looks past `JujuWaitTimeoutError` to the app and status actually blocking
   deployment, and returns known-bad revisions and existing issues. Record
   the initial label now; the confirmed cause follows from reproduction.
   If intake left tracking choices unresolved, use these findings to explain
   them and ask only for those choices.

3. **Reproduce each representative**; this is the reproduction
   `triage-result` calls for. Use [test-reproduce](../test-reproduce/SKILL.md).
   State the mode per signature so it does not ask each time; its own gates
   still apply. Before its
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
   | Charm bug | `charm-bug-fix` in the upstream charm repo |
   | Topology, metadata, optional endpoints | `charm-override-investigate` |
   | Regressed neighbor charm | Pin via `charm-override-investigate`; no pin without an upstream issue and a review date. If nothing moves in about 3 months, the charm becomes a delisting candidate |
   | Bundle generation bug | Change `bundle_builder_x` following repo conventions; a dedicated skill is tracked in [#1404](https://github.com/canonical/charm-integration-testing/issues/1404) |
   | Upstream (Juju, external) | `github-file-issue` |
   | Infrastructure | Escalate; record as tracked (escalation link), not ours to fix |
   | Known, not worth fixing | Record status "won't fix (<reason>)" in the chosen tracker; leave any tracking issue open |

   STOP before opening a PR or filing an upstream issue; use `github-file-pr` or
   `github-file-issue`, which have their own authorization rules. Do not default to
   longer timeouts, retries, or relaxed checks. After a `bundle_builder_x`
   fix, add [skill notes](skill-notes.md).

6. **Sandbox verification.** Compare before and after under the same
   conditions. For a test-suite fix, run `test-reproduce` `current-code-generation`
   on the fix's parent commit (before) and on the fix commit (after); a
   replay cannot carry the fix, since `original-saved-bundle` uses the
   original test-suite commit. If only the replay reproduced and the current-code
   "before" run does not, record `inconclusive` and verify in step 8. For a
   charm fix, use `charm-bug-fix`'s live verification (test-reproduce does
   not substitute charm revisions). Record the [outcome](#outcomes).

7. **Report.** Give each signature a stable ID (`S1`, `S2`, ...) and use it
   everywhere. Residuals and groups too small for a signature get a summary
   row only, no issue. Update the chosen summary under the authorization in
   step 2. If the user wants separate signature issues, follow the draft and
   file steps below; otherwise record findings in the chosen tracker without
   creating them. Link results in Test Observer only if requested. SQA
   campaigns normally use both kinds of tracking. Test Observer links need a
   matching issue; do not attach a broad summary issue to unrelated results.
   - **Draft** the requested issue tracking with `triage-queue` step 4,
     without acting on it; perform its Test Observer linking only if requested.
     When tracking a signature separately, link its upstream issue, PR or
     escalation if applicable. Also search for X and for the signature's key
     status or error text, and draft a reopen if a matching issue is closed
     but the signature still occurs. Use the selected repository; ask if it
     is unclear. New issues in this repository get the `charm-deployment`
     label, plus `bundle-generation` for bundle builder causes, and
     `needs clarity` until the cause is confirmed; link the investigation
     reference if one exists. This search and the batch STOP below replace
     `github-file-issue`'s per-issue duplicate stop. For each reused issue,
     also check existing attachment rules so any re-enable and reopen are
     part of this batch.
   - **Approve the batch:** show drafted issues, comments, reopens, label
     changes, the [summary](templates.md#summary-template), and any Test
     Observer links or rules. Act on writes explicitly authorized for
     automatic execution at intake; otherwise STOP once for approval of the
     remaining batch. Never infer authorization for a different repository,
     upstream issue, PR, rule, or other action from the tracking choices.
   - **File** the approved issues, comments, and reopens. Update the selected
     summary in place as described in step 2.
   - **Link in Test Observer, if requested** (requires the VPN), only results
     explained by the issue. Create a rule for future matches only if separately
     requested and its filters distinguish the failure from unrelated cases.
     Build it from the signature's filters (`test_case_names` or `template_ids`,
     `FAILED`, `execution_metadata`, optional `environment_names`), following
     [attaching issues to results](../../../docs/how-to/triage/index.rst#attaching-issues-to-results).
     For a rule, the expected count comes from `search_test_results` with its
     filters; it differs from the baseline, which excludes results with any
     issue attached and requires a passing `test_build_bundle`. Re-enabling a
     disabled rule on a reused issue, and reopening that issue, must already
     be in the approved batch. If the count check fails, leave the rule
     disabled, then STOP and report. If a call is denied (e.g. 403), stop, ask
     the user to enable the VPN, and retry. Never skip linking or leave it for
     triage.
   - **Later updates** (attempts, fixes, PRs, verification): draft an issue
     comment from the [update template](templates.md#update-comment-template),
     label changes, and the matching row edit in the summary. Apply writes
     covered by explicit automatic authorization; otherwise STOP once per
     batch of updates and show the remaining drafts for approval.
   - **Status:** the summary row holds each signature's status. Won't fix
     issues stay open as a reference. Tracked issues close when the upstream
     fix lands; fixed ones after step 8 confirms the fix.

8. **Pipeline verification** is a separate entry point after the fix merged;
   see [verification.md](verification.md).

## Definition of done

- Every confirmed issue is fixed or tracked.
- Every remaining unknown is recorded with a follow-up or explicitly marked
  won't investigate, with a reason.
- Every fixed signature has a step 8 verification outcome; only
  `fix-confirmed` closes its issue, if one exists.

Exceptions are allowed only when stated explicitly, with a reason, in the
chosen tracker.

## Guardrails

- Follow the [triage policies](../../../docs/how-to/triage/index.rst) on
  evidence and [outcomes](#outcomes); do not present non-reproduction or a
  passing run as a fix.
- Do not use `wontfix` to exclude results from the baseline.
- Do not commit, push, open PRs, file or comment on issues, create Test
  Observer rules or links, or post to Jira without the stops above.

## Output

- Progress destination, baseline queries with the exact filters used
  (`search_untriaged_test_results` and the `test_build_bundle`
  `search_test_results` intersection), date, and counted results.
- Per signature: filter, representative execution, initial label, confirmed
  cause and class, issue labels, attempts with outcomes, fix, verification
  run (revision and test suite commit), and status.
- Drafted (or, if approved, published) summary, signature issues and comments,
  and Test Observer rules and attachments, as applicable.
- Path of the local [skill notes](skill-notes.md) file.
- Cleanup status; state clearly what was not committed, pushed, or posted.
