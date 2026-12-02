---
name: reproduce-test
description: Reproduce a Test Observer charm execution using an explicitly selected original or current-code baseline. Use an execution ID or result link to collect evidence, compare environments, run the selected CIT checkout, and report the outcome.
---

# Reproduce a Test Observer execution

Example: `/reproduce-test <execution-id>`.
Own evidence gathering, previews, command construction and execution; the user
chooses the mode and answers material questions, rather than assembling flags.
Do not modify charm source as part of reproduction.

## Choose the baseline

Before gathering inputs, use the user's stated choice or ask them to choose:

- `original-saved-bundle`: use the original saved bundle and its CIT commit.
  Do not regenerate the bundle or substitute current revisions.
- `current-code-generation`: generate a bundle with a specified current CIT
  commit. Explain that this checks current behavior, not the original inputs.

For preview-only requests, collect evidence, prepare the supported preview and
save findings, then stop. Do not ask for permission to advance beyond that scope.

## Recover inputs and check support

Use connected Test Observer and CI tools to retrieve the execution/result,
original failure phase and signature, linked CI run, bundle and configuration.
For where CI keeps the bundles, see
[saved bundles](../../../docs/how-to/run-and-debug-tests-locally.rst#saved-bundles).
Record sources for the CIT SHA, charm/resource revisions, test selection,
timeouts, Juju/substrate versions and bootstrap/model settings. Distinguish
unavailable evidence from evidence not yet fetched. Unknown original values or
checksums are not verified differences; never fill gaps by guessing.

Use a clean, separate checkout of the full selected SHA without resetting the
user's checkout. Preserve the original bundle and use a byte-identical working
copy with its SHA256 recorded. Inspect all applications, relations and resource
pins; disclose unresolved resource selections rather than claiming exact replay.
Keep run-specific bundles, configuration files, diagram outputs, previews and
logs outside the selected checkout. The helper rejects tracked changes and
Git-reported untracked files before collection and again before execution.
Do not delete user files to satisfy this check. Ignored files such as virtual
environments remain outside this check; it does not guarantee full isolation.

Determine topology from arguments and both bundles. For CMR, preserve the original
clouds and same-controller versus separate-controller topology. Supply explicit,
unique run-owned controller/model names and both absolute bundle paths; retain
the same names from generation through deployment. Do not reuse live CI resources.
For saved-bundle replay, preserve both originals. If their `saas` URLs reference
CI models, prepare separate working copies with only those references mapped to
the local identities. Inspect every offer URL, including bidirectional relations.
Fingerprint originals with `--input-file`, supply the working copies' hashes with
`--bundle-sha256` and `--neighbor-bundle-sha256`, and disclose the exact mapping
with `--difference`. Never describe rewritten copies as byte-identical originals.
If the user requires unchanged bytes and local references cannot match, stop and
explain the conflict. The helper does not rewrite or validate offer URLs; verify
them against the explicit controller/model arguments before execution.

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

Read the [execution guide](../../../docs/how-to/run-and-debug-tests-locally.rst)
for command options. Use this repository's `mise run reproduce-test --` entry
point even when the selected historical checkout predates it.

- Replay: provide the saved bundle hash and `--current-state no_controller`.
- Generate: use a new output path, `--current-state no_bundle` and
  `-k test_build_bundle`. When the selected test uses `bundle_mermaid_output`,
  also pass `--mermaid-output PATH` for its diagram, separate from the bundle.
  Inspect the generated applications, resources and
  relations before deployment. Keep `current-code-generation` mode, use that
  exact bundle's hash and `no_controller` for the deployment preview; never
  regenerate the inspected bundle.

Save with `--plan-output PATH`. Review `material_gaps` and report other material
unknowns/differences with `--missing`/`--difference`; automatic detection is limited.
The helper hashes model/bootstrap configuration files automatically. Register
other external inputs, including kubeconfigs, with `--input-file PATH`.
Use file paths for secrets because arguments are recorded verbatim.
Move `PYTEST_ADDOPTS` and `PYTEST_PLUGINS` into explicit suite arguments.
Do not supply `--collect-only` or `--co`; the helper previews automatically.

Preview uses the selected checkout's parser and scheduler without running fixtures
or test bodies, but imports its code/plugins: use a trusted checkout and prepared
dependencies. Cache-dependent selection is unsupported. Parsed options and initial
schedules do not resolve fixture defaults, live revisions, runtime skips or
recovery. Verify provenance, environment readiness and unresolved inputs separately;
do not assume historical runners behave like current code or silently fall back.

When authorized and ready, execute the same inputs with `--execute`,
`--reviewed-plan PATH` and a new absolute `--output-dir`. Add
`--accept-differences` only when consent covers every remaining reported or detected
material gap; never remove an unaccepted entry to bypass the gate. The helper
does not classify readiness blockers, so this flag does not establish readiness.
Input changes require a fresh preview; inspect it while retaining still-applicable
consent. Do not automatically retry with changed conditions after failure.

## Report the outcome

Keep `execution.json`, `runner.log`, suite logs/JUnit and the evidence summary.
Report the actual phase reached and whether the selected test ran: same failure,
different failure, original failure not observed, or target test not reached.
Neither a nonzero exit identifies the cause nor a zero exit proves the bug fixed
or tests unskipped. Separate facts, hypotheses and missing evidence; include
actual environment differences and cleanup status for this run's resources.
Never publish credentials or post to GitHub/Jira without authorization.
