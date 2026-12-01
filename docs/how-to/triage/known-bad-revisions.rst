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
a failure signature, scoped by exact revision with
``charm_qa:charm:<name>:revision``. If the tested charm can fail before it is
deployed, add a rule on its artefact and exact artefact versions. For example,
`#1377 <https://github.com/canonical/charm-integration-testing/issues/1377>`_
covers ``forgejo-k8s`` revisions 4 and 9, which report "Waiting for ingress
relation" without an ingress relation. Its rule matches
``charm_qa:charm:forgejo-k8s:revision`` in ``[4, 9]`` on failed results,
including runs testing ``postgresql-k8s``.
