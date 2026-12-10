# Skill notes (temporary)

Collect evidence for the future log-triage
([#1403](https://github.com/canonical/charm-integration-testing/issues/1403))
and `bundle_builder_x`
([#1404](https://github.com/canonical/charm-integration-testing/issues/1404))
skills. Append to `$HOME/.local/share/charm-qa-investigations/<investigation-id>.md`,
using a single filesystem-safe component for `<investigation-id>`: a Jira key,
an `owner-repo-number` slug for a GitHub issue, or a descriptive charm-specific
slug. For example, use `canonical-charm-integration-testing-123` for
`canonical/charm-integration-testing#123`. Create or reuse it when recording
the progress decision and keep it separate from a user-selected Markdown
summary. Append one heading per signature after diagnosing it (steps 2–3) and
after any `bundle_builder_x` fix (step 5). These notes stay local; never post or
commit them. Keep each item to one line; write "n/a" when it does not apply.

- **Tracking authorization:** date; summary destination and automatic
  create/update permission; signature issue repository and permitted writes;
  Test Observer result links and rule permissions; exclusions or undecided
  choices. Check this entry before each automatic write and update it when
  the user changes the scope.
- **Log triage:** logs and files that helped; searches or patterns that found
  the blocking cause; chain from the timeout to the cause (status, app, log
  line); dead ends; whether the initial label named the wrong charm.
- **Bundle builder:** symptom, and whether it appeared at bundle generation or
  at deploy; faulty module or function; how it was confirmed; fix PR and
  tests added.

Remove this file once both skills are drafted.
