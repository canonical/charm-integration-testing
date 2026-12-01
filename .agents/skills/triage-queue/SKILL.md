---
name: triage-queue
description: Triage failed charm integration test results in Test Observer, decide who owns each failure, and track it with the right issue, including known-bad charm revisions and specific scenarios of generic project issues.
---

# Triage charm test failures

## Goal

Decide who owns each failure and which issue tracks it, with evidence that
supports the decision.

The policies are defined in
[triage policies](../../../docs/how-to/triage/index.rst). Use
[issue categories](../../../docs/how-to/issue-categories.rst) for framing and
labels, and [file-issue](../file-issue/SKILL.md) when filing.

Only file issues, link sub-issues, or write to Test Observer when the user
authorizes it. Without authorization, report what you would do. This applies
to every step and file in this skill.

## Workflow

1. **Scope the queue.** Find the results to triage with explicit Test Observer
   filters; see
   [execution metadata in Test Observer](../../../docs/reference/execution-metadata.rst#in-test-observer).
   Count executions separately from results.
2. **Gather the facts.** For each execution, record the result and execution
   links, CI run, test plan, environment, Juju version, the tested charm's
   revision and channel, and supporting charm revisions from the execution
   metadata.
3. **Check for a known-bad revision.** If a sub-issue of
   [#235](https://github.com/canonical/charm-integration-testing/issues/235)
   covers the exact charm and revision of any charm deployed, tested or
   supporting, follow
   [known-bad-revision.md](known-bad-revision.md) and stop.
4. **Find the first failure.** Read the full JUnit traceback, the CI log
   (`gh run view <run-id> --repo canonical/charm-integration-testing --log`),
   and the Juju logs. If the Juju logs are unavailable, say so.
5. **Check existing tracking.** Search Test Observer issues and GitHub issues
   in this repository and the charm's repository. Check each candidate's
   state, linked fix, and whether the fix is in the deployed revision; see
   [charmhub.md](charmhub.md).
6. **Investigate.** Decide the owner. Use
   [reproduce-test](../reproduce-test/SKILL.md) or
   [reproduce-charm-bug](../reproduce-charm-bug/SKILL.md) when a live
   reproduction is needed and feasible.
7. **Track it.** File or reuse an issue, register it in Test Observer, and
   attach the reviewed results; see
   [attaching issues to results](../../../docs/how-to/triage/index.rst#attaching-issues-to-results).

## Scenarios

- A charm bug is fixed, but the deployed revision lacks the fix:
  [known-bad-revision.md](known-bad-revision.md).
- A failure is a specific case of a generic issue in this repository:
  [generic-issue-scenarios.md](generic-issue-scenarios.md).

## Report

For each failure, report the owner, the issue, the evidence, and what is still
unverified.
