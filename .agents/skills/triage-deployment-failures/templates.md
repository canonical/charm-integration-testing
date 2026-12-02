# Report templates

Templates for step 7 of [the workflow](SKILL.md).

## Summary comment template

One row per signature, plus rows for follow-ups split from a signature (e.g.
`S1 follow-up`) and for results not in any signature (`Residuals`). Use
exactly the three columns below; do not add others (e.g. result counts).
Link each
signature's issue in the Signature cell with its full URL; Jira does not link
`#<n>`. Start each Status cell with a status
value from the signature issue template, then a short detail with links. Write
"None." when there is no next step.

```markdown
**Summary for <JIRA-KEY>** (updated <YYYY-MM-DD>; baseline <N> results, run <YYYY-MM-DD>)

| Signature | Status | Next step |
| --- | --- | --- |
| S1 (<short name>) [#<n>](https://github.com/canonical/charm-integration-testing/issues/<n>) | tracked: <upstream link>; <short detail> | <action and owner, or "None."> |
| S2 (<short name>) [#<n>](https://github.com/canonical/charm-integration-testing/issues/<n>) | PR open: <PR link>; <short detail> | <action> |
| Residuals | won't fix (<reason>) | <condition to revisit, or "None."> |
```

## Signature issue template

Fill `bug_report.yml`: this record goes under Bug Description; put
reproduction steps, log excerpts, and the Test Observer rule in the remaining
fields. Write the opening paragraph for readers who don't know the
investigation ticket: what breaks, in which charm, channel, or bundle setup,
and its impact, without jargon.

```markdown
<What goes wrong and why, in plain words: e.g. "The bundle builder can relate
X's `<endpoint>` without `<required endpoint>`, so X stays blocked and
`test_deploy` fails for every bundle that does this.">

Below is the investigation record from [<JIRA-KEY>](<Jira link>), which
investigates `test_deploy` failures caused by <X>. Failures are grouped into
signatures: the test case plus the Test Observer metadata (failing charm and
its status) they share. The ID is the signature's label in that ticket;
the baseline counts the failed `test_deploy` results with no issue attached
in Test Observer.

**ID:** S<n> (<short name>)
**Signature:** `test_deploy` | `failure:charm: <X>` | `failure:charm:<X>:status: <value>` | env: <optional>
**Representative execution(s):** <links>
**Baseline:** <N> results, query `<filters>`, run <YYYY-MM-DD>
**Initial label:** <from metadata>
**Confirmed cause:** <cause or "not yet confirmed"> (class: <cause class>)
**Status:** fixed (PR merged) | PR open | fix failed (<PR link>; same-error) | tracked (<link>) | won't fix (<reason>)

- Confirmed facts: <observations with evidence links>
- Hypotheses: <unconfirmed explanations>
- Not verified: <item> - <reason> - <follow-up link, or "won't verify" with reason>
```

## Update comment template

One new comment on the signature issue per update.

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
