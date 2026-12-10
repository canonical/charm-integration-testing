Triage policies
===============

These policies decide how failed test results are investigated and tracked.
Use :doc:`../issue-categories` to frame and label issues in this repository.

Ownership
---------

Triage decides who owns a failure: the charm under test, a supporting charm,
Charm Integration Testing (including its validators), or the environment, such
as the substrate or shared infrastructure. Report charm defects to the charm's
maintainers. When ownership is not clear, say so rather than guessing.

Evidence
--------

- Investigate the first failing test in an execution. Tests skipped or failed
  because of an earlier failure are not independent failures, and a bootstrap
  or deployment failure says nothing about the operation a later test covers.
- Identify the exact revisions deployed, including supporting charms. Check
  the published revision, not the charm's latest source, to decide whether a
  fix is included.
- Keep observations, hypotheses, and reproduced causes separate. A plausible
  explanation is not a root cause until it is supported by evidence.

Attaching issues to results
---------------------------

- Attach an issue to the results that show its failure. Reuse a matching
  attachment rule on the issue rather than creating a duplicate.
- Scope attachment rules by the failure signature: the test case and a
  ``charm_qa:failure:*`` value from the
  :ref:`execution metadata in Test Observer <execution-metadata-test-observer>`.
  Every rule matches only ``FAILED`` results. A rule may match the symptom
  rather than only the confirmed cause, within reason, because the results
  attached to an issue are rerun when it is fixed. Specify charm revisions
  only for :doc:`known-bad revisions <known-bad-revisions>`.
- Create a new rule disabled and compare its match count with your own
  search. Enable it only if they agree; otherwise report the difference. Then
  attach the historical results it matches.
- Keep rules on long-lived issues, such as won't fix, narrow to the failure
  signature: they stay enabled and would otherwise hide unrelated failures.
- Preserve the original results. Do not mark failures as passed or request
  reruns to hide them.
- When an issue is fixed, rerun the executions attached to it.
- When an issue is closed, disable its attachment rule so new failures return
  to triage. Test Observer does not track the issue's state. Keep the
  historical attachments.

Scenarios
---------

.. toctree::
   :maxdepth: 1

   known-bad-revisions
   generic-issue-scenarios
   bootstrap-failures
