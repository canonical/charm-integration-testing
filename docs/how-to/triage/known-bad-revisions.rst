Known-bad revisions
===================

A charm revision is known bad when it contains a charm bug that has been fixed
in newer charm source or a newer revision. Do not triage other failures in
results that test or deploy a known-bad revision, even if that revision is
still the latest on a channel. This applies whether the charm is the one under
test or a supporting charm.

Track each known-bad revision set as a sub-issue of
`#235 <https://github.com/canonical/charm-integration-testing/issues/235>`_.
The sub-issue explains why the revisions are obsolete: the exact affected
revisions, channels and bases, the original bug, the fix, and whether a fixed
revision is published. Results for revisions outside the set, including newly
published revisions, return to the normal triage queue. If triage shows that
such a revision also lacks the fix, verify it and add it to the set.

Match the exact charm and revisions only; do not infer revision ranges. A
fixed revision on one base or track does not fix the revisions published on
others.

A revision is not known bad only because its channel is old, because it
failed, or because it has an open bug without a fix.

Attach the sub-issue to the failed results of the known-bad revisions without
a failure signature. Scope the tested charm by its artefact and exact artefact
versions, and a supporting charm by exact revision with
``charm_qa:charm:<name>:revision``. Do not scope the tested charm by its
revision metadata: it includes the
:ref:`downgrade revision <execution-metadata-test-observer>`, so the rule
would also match fixed revisions. Review and attach individually a result
where a known-bad revision was only the downgrade revision.
