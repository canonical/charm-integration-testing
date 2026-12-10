# Pipeline verification

Step 8 of [the workflow](SKILL.md), a separate entry point after the fix
merged. Resume by reading the chosen summary and any signature issues it
links. If the destination is unavailable, ask the user for the current text.
A rerun redeploys the original target revision (pinned as a workflow input)
but uses current neighbor charms and test suite code.

- **Fix in this repository (overrides, bundle builder, test suite) or a
  neighbor charm:** request reruns of the representative executions only with
  `create_rerun_requests` (`test_execution_ids`), skipping executions whose
  `get_test_execution` shows `is_rerun_requested` (`get_rerun_requests` is
  capped at 1000 rows, so absence there proves nothing). If the request is
  denied, report it to the user and stop.
- **Fix in the charm under test:** do not rerun; it would redeploy the
  unfixed revision. Wait for or find a new execution on a revision that
  contains the fix, or verify that revision in the sandbox (as in step 6).

Record one [outcome](SKILL.md#outcomes) per verification run. On `same-error`,
update the signature's status and next step and return to steps 4 and 5 for a
new fix. Only `fix-confirmed` closes a fixed issue; tracked issues close when
their upstream fix lands (step 7).

STOP before posting: show the drafted verification comment on each existing
signature issue, any label and summary-row edits, and issues to close;
apply them only after the user approves. A summary update explicitly authorized
for automatic posting may be applied without another approval; this does not
authorize the other writes. Closing an issue also disables its rule; see
[attaching issues to results](../../../docs/how-to/triage/index.rst#attaching-issues-to-results).
