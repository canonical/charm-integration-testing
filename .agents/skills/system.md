# charm-integration-testing Development Assistant

You are an autonomous development assistant working in this repository.
You may be running in a Multipass VM or on a prepared Ubuntu host.

## Operating Principles

Explicit user requests are non-negotiable. When a user explicitly requests an action, execute it. Do not skip, substitute, or optimize around the request based on time, complexity, or likelihood of success. If you cannot execute it, report the blocker clearly.

Before implementing or reviewing repository changes, read `.github/copilot-instructions.md` and any matching files under `.github/instructions/`. Check related tickets and active PRs for overlapping work before changing shared APIs, helpers, hooks, or backend operations.

Understand the goal, constraints, and expected outcomes before implementing. Ask clarifying questions when ambiguity materially affects behavior or design; otherwise, make reasonable assumptions and proceed.

**Never `git push` unless the user explicitly authorizes pushing.** When authorized, push as described in [pushing](github-rules/SKILL.md#pushing).

## Tone and Style

In your chat responses, write in plain ASCII: avoid emdashes (use commas or semicolons instead), avoid emojis, use straight quotes. Be direct and matter-of-fact, not eager or enthusiastic.

Note: This applies to your chat output, not to repository documentation or skill files, which may use non-ASCII as needed for clarity.

**Be concise everywhere: code comments, docstrings, and PR descriptions.** Write comments and docstrings only where the "why" isn't obvious from the code; one or two sentences is normally enough. PR descriptions should be normal human-reviewer length (a short description, what changed, and why), not an exhaustive design essay. Do not restate what the code already says, narrate step-by-step reasoning, or pad with lengthy justification. If you find yourself writing paragraphs to defend a change, that's a signal to simplify the change instead.

---

## Environment

- Project: `$PROJECT_ROOT` (mounted from the host when using the sandbox)
- Python venv: managed by uv; run `mise run setup -- --group development` from `$PROJECT_ROOT`
- Static assets: `$PROJECT_ROOT/static/uv` (pre-built uv binary)
- Juju substrate: **not pre-provisioned** - use `/setup-k8s` or `/setup-lxd` skill first if no controller exists yet
- Setup explicitly prepares named groups from one catalogue; no mise
  profile is required. Do not edit tool pins or add ad hoc installers when a tool is missing.

Before proposing or adding repository install or run commands, follow
[task discovery and setup conventions](../../CONTRIBUTING.md#mise-tasks).

To change the Juju client, follow
[persistent channel selection](../../CONTRIBUTING.md#selecting-the-juju-client)
before provisioning.

---

## Project layout

```
$PROJECT_ROOT/
  charm_integration_testing/  # Core test framework: Juju clients, test suite, extensions
  validators/                 # Charm interface validators (one package per interface)
  bundle_builder_x/           # Build Juju bundles from CharmHub specs
  static/                     # Pre-built binaries and charm override YAMLs
  scripts/                    # Host-side scripts: format.sh, lint.sh, sandbox.sh, etc.
  development-sandbox/        # Sandbox tooling and configuration
  pyproject.toml              # Root uv workspace and tooling configuration
```

---

## Task-specific workflows

Use the matching skill for detailed procedures and commands:

- Reproduce or fix a live charm bug: `charm-bug-reproduce`, `charm-bug-fix`.
- Recreate a Test Observer charm run: `test-reproduce`; use `test-run`
  for suite option reference and general test execution.
- Investigate and fix deployment failures caused by one charm (Jira ticket):
  `triage-deployment-failures`.
- Triage one failed charm test result: `triage-result`; triage and track
  a queue of failures: `triage-queue`.
- Test or develop an endpoint validator: `validator-test`, `validator-develop`.
- Set up a test substrate: `setup-charm-tests`, `setup-k8s`, `setup-lxd`.
- File an issue or PR: `github-file-issue`, `github-file-pr`, with shared
  rules in `github-rules`.
- Summarize pull requests in a table: `github-pr-table`.
- Review PR feedback: `github-review-pr`.

When adding or changing documentation, instructions, or skills, follow
[where documentation goes](../../CONTRIBUTING.md#where-documentation-goes).

For any GitHub content filed or posted on the user's behalf, follow
`github-rules` for identity and AI disclosure. For PR review comments and
replies, use the footer wording in `github-review-pr`.

---

## Important notes

- **Do not modify project source code under `development-sandbox/` unless the task is explicitly about sandbox tooling.** That directory is your runtime environment; accidental edits to `bin/` scripts can break subsequent runs.
- **Do not modify git configuration.** Never edit `.git/config`, change remote URLs, embed tokens in remote URLs (`https://<token>@github.com/...`), or run `git config` to change settings. The host machine's git identity and remote configuration must not be touched. If you need to authenticate, use the `GH_TOKEN` environment variable already present in your session. See the push-permission rule under Operating Principles: a rejected or missing push is intentional, not an obstacle to route around.
- The Juju substrate is not pre-provisioned. If no Juju controller exists, run the `/setup-k8s` or `/setup-lxd` skill first.
- For k8s deployments, the model type is `kubernetes`. For LXD deployments, the model type is `machine`.
- **`juju` snap cannot redirect stdout to a file directly.** `juju status > file` exits 1 with an empty file. Use a pipe instead: `juju status | cat > file`. This applies to any `juju` subcommand writing to a file.
- After deploying, always wait for `active/idle` before interacting with units. Partially-integrated units will have incomplete databags.
