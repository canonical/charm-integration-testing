---
name: test-reproduce
description: Reproduce a Test Observer charm execution using an explicitly selected original or current-code baseline. Use an execution ID or result link to collect evidence, compare environments, run the selected test suite checkout, and report the outcome.
---

# Reproduce a Test Observer execution

Example: `/test-reproduce <execution-id>`.
Own evidence gathering, previews, command construction and execution; the user
chooses the mode and answers material questions, rather than assembling flags.
Do not modify charm source as part of reproduction.

## Choose the baseline

Before gathering inputs, use the user's stated choice or ask them to choose:

- `original-saved-bundle`: use the original saved bundle and its test suite commit.
  Do not regenerate the bundle or substitute current revisions.
- `current-code-generation`: generate a bundle with a specified current test
  suite commit. Explain that this checks current behavior, not the original inputs.

For preview-only requests, collect evidence, prepare the supported preview and
save findings, then stop. Do not ask for permission to advance beyond that scope.

## Recover inputs and check support

Use connected Test Observer and CI tools to retrieve the execution/result,
original failure phase and signature, linked CI run, bundle and configuration.
For where CI keeps the bundles, see
[saved bundles](../../../docs/how-to/run-and-debug-tests-locally.rst#saved-bundles).
Record sources for the test suite commit, charm/resource revisions, test selection,
timeouts, Juju/substrate versions and bootstrap/model settings. Distinguish
unavailable evidence from evidence not yet fetched. Unknown original values or
checksums are not verified differences; never fill gaps by guessing.

Prepare the checkout and run files as the
[execution task reference](../../../docs/how-to/run-and-debug-tests-locally.rst#execution-task-reference)
describes, without resetting the user's checkout. Preserve the original bundle
and use a byte-identical working copy with its SHA256 recorded. Inspect all
applications, relations and resource pins; disclose unresolved resource
selections rather than claiming exact replay.

Determine topology from arguments and both bundles. For CMR, preserve the original
clouds and same-controller versus separate-controller topology. Supply explicit,
unique run-owned controller/model names and both absolute bundle paths; retain
the same names from generation through deployment. Do not reuse live CI resources.
For saved-bundle replay, map `saas` URLs that reference CI models as the
execution task reference describes. Inspect every offer URL, including
bidirectional relations, and verify them against the explicit controller/model
arguments before execution. Never describe rewritten copies as byte-identical
originals.

## Check readiness and obtain decisions

Inspect the selected runner and dependency setup, including historical Poetry
requirements. Check cloud access, Juju/substrate versions, CPU/memory, storage
capacity, configuration/proxies, validators and collectors. Use
[setup-charm-tests](../setup-charm-tests/SKILL.md) for supported preparation.
Use unique run-owned resources; shared-infrastructure changes require explicit
authorization. Do not silently change versions, timeouts, models or tests.

Prepare the available preview and show the baseline, scheduled tests and findings:

- **Blockers:** missing required inputs, incompatible dependencies, collection
  errors, unavailable cloud access, insufficient capacity or unresolved ownership.
  Explain the evidence and required remedy; consent cannot make a prerequisite
  optional. Separate measured shortages from estimated headroom risks, and
  required tools from collectors whose absence only limits diagnostics.
- **Material differences or missing evidence:** explain their effect on the
  comparison. Accept them only with consent and within the user's constraints;
  a no-substitution requirement still applies.
- **Harmless unknowns:** generated names and eventual outcomes need no blanket
  approval. Reconcile the helper's `not_verified` list with recovered evidence;
  it describes helper coverage, not proof that independently verified data is missing.

Use the interactive question tool (`ask_user` where available) for a needed
decision. Offer only feasible choices: proceed with disclosed differences when
ready, prepare a closer environment within a concrete scope, or stop and save.
Omit Proceed while blocked. Do not offer a mode switch that leaves the blocker.
Wait for an actual answer; cancellation, silence or ambiguity is not consent.

Record the decision, date, execution ID, mode, preview path/hash, accepted gaps
and authorized scope in existing notes, not a new run-spec or edited preview JSON.
Carry out the chosen step. Preparation permission is not deployment permission;
after preparation, recheck readiness and continue without waiting for another
prompt. Preserve prior authorization and ask again only for new material choices.
New blockers suspend execution. If the user chooses to stop, save findings and stop.

## Preview and execute

Build the replay, generation and execution commands from the
[execution task reference](../../../docs/how-to/run-and-debug-tests-locally.rst#execution-task-reference).
Use this repository's `mise run reproduce-test --` entry point even when the
selected historical checkout predates it.

- For generation, inspect the generated applications, resources and relations
  before deployment, then deploy that exact bundle; never regenerate it.
- Report material unknowns and differences that the preview did not detect
  with `--missing`/`--difference`.
- Add `--accept-differences` only when consent covers every remaining material
  gap; never remove an unaccepted entry to bypass the gate. It does not
  establish readiness.
- Input changes require a fresh preview; keep still-applicable consent. Do not
  automatically retry with changed conditions after failure.

## Report the outcome

Keep `execution.json`, `runner.log`, suite logs/JUnit and the evidence summary.
Report the actual phase reached and whether the selected test ran: same failure,
different failure, original failure not observed, or target test not reached.
Neither a nonzero exit identifies the cause nor a zero exit proves the bug fixed
or tests unskipped. Separate facts, hypotheses and missing evidence; include
actual environment differences and cleanup status for this run's resources.
Never publish credentials or post to GitHub/Jira without authorization.
