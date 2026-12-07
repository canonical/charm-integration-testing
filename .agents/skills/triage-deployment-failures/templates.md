# Report templates

Templates for [the workflow](SKILL.md).

## Summary template

One row per signature, plus rows for follow-ups split from a signature (e.g.
`S1 follow-up`) and for results not in any signature (`Residuals`). Use
exactly the three columns below; do not add others (e.g. result counts).
Link each signature's issue in the Signature cell with its full URL once one
exists; Jira does not link `#<n>`. Until then, identify the signature without
an issue link. Start each Status cell with one of: investigating, PR open,
PR merged (verification pending), fixed (`fix-confirmed`), fix failed
(`same-error`), tracked, or won't fix (reason); then a short detail with links. Write
"None." when there is no next step.

```markdown
**Summary for <investigation reference or charm>** (updated <YYYY-MM-DD>; baseline <N> results, run <YYYY-MM-DD>)

| Signature | Status | Next step |
| --- | --- | --- |
| S1 (<short name>) [#<n>](https://github.com/canonical/charm-integration-testing/issues/<n>) | tracked: <upstream link>; <short detail> | <action and owner, or "None."> |
| S2 (<short name>) [#<n>](https://github.com/canonical/charm-integration-testing/issues/<n>) | PR open: <PR link>; <short detail> | <action> |
| Residuals | won't fix (<reason>) | <condition to revisit, or "None."> |
```

## Update comment template

One new comment on the signature's issue per update.

```markdown
**Update <YYYY-MM-DD>:** attempt | fix | PR | verification (rerun / new execution / sandbox)
**Kind / checks:** <attempt kind and what it checks>
**Inputs:** <execution, bundle source, test suite commit, charm revisions (and whether they contain the fix), Juju/K8s versions>
**Differences from original:** <list or "none known">
**Phase reached:** bundle-gen | deploy | settle | validate
**Outcome:** same-error | not-reproduced | blocked-other-error (<new signature>) | inconclusive | fix-confirmed
**Matches / differs / unknown:** <short list>
**Evidence:** <links>
```
