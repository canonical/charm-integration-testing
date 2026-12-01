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

Attaching an issue to a test result classifies the failure; it does not prove
that every attached result has the same cause.

- Attach an issue only to results it explains, and keep attachment rules
  narrow, for example by failure signature, test case, and revision.
- Do not replace an existing accurate attachment with a broader one.
- Preserve the original results. Do not mark failures as passed or request
  reruns to hide them.
- When a fix is released, make sure the attachment rule no longer matches new
  revisions, so their results return to triage. Keep the historical
  attachments.
