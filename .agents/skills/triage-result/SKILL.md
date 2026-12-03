---
name: triage-result
description: Triage one failed charm integration test result. Find the first failure, check for existing issues, decide the owner, and return a triage result. Does not file issues or write to Test Observer. Use when a parent workflow, such as triage-queue, or the user needs one result triaged.
---

# Triage a charm test

## Goal

Decide who owns one failed result, what caused it, and how it should be
handled, with evidence. Return the result; do not file or comment on issues,
link sub-issues, attach issues, or create rules in Test Observer. The caller
does that.

The policies are defined in
[triage policies](../../../docs/how-to/triage/index.rst).

**Input:** a failed Test Observer result or execution.

## Workflow

1. **Gather the facts.** Record the result and execution links, CI run, test
   plan, environment, Juju version, the tested charm's revision and channel,
   and supporting charm revisions from the
   [execution metadata](../../../docs/reference/execution-metadata.rst).
2. **Find the first failure.** Read the full JUnit traceback, the CI log
   (`gh run view <run-id> --repo canonical/charm-integration-testing --log`),
   and the Juju logs. If the Juju logs are unavailable, say so.
3. **Check existing tracking.** Search Test Observer issues and GitHub issues
   in this repository and the charm's repository. Check each candidate's
   state, linked fix, and whether the fix is in the deployed revision; see
   [charmhub.md](charmhub.md).
4. **Investigate.** Decide the owner. Unless existing tracking or the logs
   already confirm the cause, reproduce it with
   [reproduce-test](../reproduce-test/SKILL.md) or
   [reproduce-charm-bug](../reproduce-charm-bug/SKILL.md); if you cannot, say
   why.

## Pitfalls

- `failure:charm` names every app that was noncompliant when a Juju wait timed
  out. That app may be waiting on another one; follow its status and
  relations to the app actually blocking.
- `test_deploy_target_old_revision` deploys the tested charm at an older
  revision. Use the revision the failing test deployed, not the execution's
  tested revision.
- A failure seen in other charms' executions in the same window or substrate
  is evidence against a cause in the tested charm. Compare their shared
  supporting charms and validators before assigning it to the environment or
  the test suite.

## Result

Return, for the result:

- **Facts:** the links and revisions from step 1.
- **First failure:** the test, the error, and the evidence links.
- **Match:** an existing issue (with its state and whether the fix is
  deployed), or none.
- **Owner:** the charm under test, a supporting charm, this repository, the
  environment, or unclear.
- **Cause:** marked as observed, hypothesis, or reproduced.
- **Recommended handling:** for example, attach to an existing issue, file a new
  issue in a named repository, or gather more evidence.
- **Unverified:** what was not checked, and why.
