---
name: triage-queue
description: Triage a queue of failed charm integration test results in Test Observer. Group them, triage each group with triage-result, and track the results with the right issues, including known-bad charm revisions and specific scenarios of generic project issues.
---

# Triage charm test failures

## Goal

Make sure every failed result in a queue is tracked by an issue that explains
it. [triage-result](../triage-result/SKILL.md) triages a single result;
this skill finds the results, groups them, and acts on the triage results.

The policies are defined in
[triage policies](../../../docs/how-to/triage/index.rst). Use
[issue categories](../../../docs/how-to/issue-categories.rst) for framing and
labels, and [github-file-issue](../github-file-issue/SKILL.md) when filing.

Only file issues, link sub-issues, or write to Test Observer when the user
authorizes it. Without authorization, report what you would do.

## Workflow

1. **Scope the queue.** Find the results to triage with explicit Test Observer
   filters; see
   [execution metadata in Test Observer](../../../docs/reference/execution-metadata.rst#in-test-observer).
   Count executions separately from results.
2. **Group.** Group results that share the tested charm revision, supporting
   charm revisions, environment, failing test and failure metadata, unless the
   calling skill defines the groups. Pick one representative per group. A
   shared error does not prove a shared cause; split a group when the
   triage results differ.
3. **Triage each representative** with
   [triage-result](../triage-result/SKILL.md).
4. **Track it.** Act on the recommended handling:
   - a known-bad revision: [known-bad-revision.md](known-bad-revision.md);
   - a scenario of a generic issue:
     [generic-issue-scenarios.md](generic-issue-scenarios.md);
   - otherwise, reuse or file an issue in the owner's repository.

   Then register the issue in Test Observer and attach the group's results;
   see
   [attaching issues to results](../../../docs/how-to/triage/index.rst#attaching-issues-to-results).

## Report

For each group, report the result count, the triage result, the issue, and
what is still unverified.
