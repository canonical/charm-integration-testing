---
name: triage-queue
description: Triage failed charm integration test results in Test Observer, decide who owns each failure, and track it with the right issue.
---

# Triage charm test failures

## Goal

Decide who owns each failure and which issue tracks it, with evidence that
supports the decision.

The policies are defined in
[triage policies](../../../docs/how-to/triage-policies.rst). Use
[issue categories](../../../docs/how-to/issue-categories.rst) for framing and
labels, and [file-issue](../file-issue/SKILL.md) when filing.

Only file issues, register issues in Test Observer, attach issues, create
attachment rules, or request reruns when the user authorizes it. Without authorization, report what you would do.

## Workflow

1. **Scope the queue.** Find the results to triage with explicit Test Observer
   filters; see [test-observer.md](test-observer.md). Count executions
   separately from results.
2. **Gather the facts.** For each execution, record the result and execution
   links, CI run, test plan, environment, Juju version, the tested charm's
   revision and channel, and supporting charm revisions from the execution
   metadata.
3. **Find the first failure.** Read the full JUnit traceback, the CI log
   (`gh run view <run-id> --repo canonical/charm-integration-testing --log`),
   and the Juju logs. Ignore failures and skips caused by an earlier one.
4. **Check existing tracking.** Search Test Observer issues and GitHub issues
   in this repository and the charm's repository. Check each candidate's
   state, linked fix, and whether the fix is in the deployed revision; see
   [charmhub.md](charmhub.md).
5. **Investigate.** Decide the owner. Use
   [run-charm-tests](../run-charm-tests/SKILL.md) or
   [reproduce-charm-bug](../reproduce-charm-bug/SKILL.md) when a live
   reproduction is needed and feasible. Use only run-owned models and
   resources, verify both Juju status and workload health, and clean up only
   what you created.
6. **Track it.** With authorization, file or reuse an issue, register it in
   Test Observer, and attach the reviewed results; see [test-observer.md](test-observer.md).

## Report

For each failure, report the owner, the issue, the evidence, and what is still
unverified. Distinguish static inspection from live reproduction.
