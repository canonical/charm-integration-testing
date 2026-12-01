# Known-bad revision

Steps for the
[known-bad revisions policy](../../../docs/how-to/triage/known-bad-revisions.rst).

## Verify

1. Find the original bug report and the merged fix.
2. Inspect the published archives to find which exact revisions lack the fix,
   and read the channel map for every base and track; see
   [charmhub.md](charmhub.md).

## Track

Reuse a sub-issue of #235 that covers the revisions, or create one with the
content the policy lists and [link it](linking-sub-issues.md).

## Classify results

Create the rules the policy describes. Search each revision separately to
check a rule's match count.
