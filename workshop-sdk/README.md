# Charm QA Workshop SDK

The Charm QA SDK prepares a Workshop for testing and investigating Juju charms.
It packages this toolkit and its agent skills separately from the project at
`/project`. It installs no agent, controller or local substrate.

Mise owns tool versions and snap channels; uv owns Python dependencies.
SDK hooks handle only Workshop bootstrap, writable source and persistent mounts,
then call the repository's shared Mise setup tasks.

## Build and try

On a dedicated Ubuntu host with a configured LXD builder and Workshop's
[prerequisites](https://github.com/canonical/workshop#installation):

```bash
mise run setup -- --group workshop
# Packaging uses committed files only.
mise run workshop:pack -- --try HEAD
```

The `workshop` group installs LXD, Workshop and SDKcraft. It can refresh an
existing LXD snap to the catalogue channel; it does not initialize LXD.
Do not run it on a shared host without approval.

Packaging exports a committed snapshot into a temporary build directory.
Local credentials, virtualenvs and untracked files are excluded. Artifacts
go to `dist/workshop/`; the source commit identifies the SDK version.
Use `mise run workshop:pack -- REF` to pack without installing in the try area.

Copy `workshop.yaml` into a separate project's `.workshop/charm-qa.yaml`:

```bash
workshop launch
workshop shell
```

Run agents and QA commands **inside** that environment. The example uses
`lxd-container` and composes Canonical's published
[Copilot SDK](https://github.com/canonical/copilot-sdk).
Authenticate using that SDK's documented mechanism, then run `copilot` from
the project directory. Remove Copilot from the definition for tools-only usage
or compose another agent SDK. The example's `agent` action does not use `--yolo`.

To use [OMP](https://github.com/PietroPasotti/omp-workshop-sdk) instead, replace
the Copilot SDK entry with `omp` and run `omp` inside the Workshop. OMP discovers
the registered skills from `~/.agents/skills`; configure its authentication
separately. The example's `agent` action is specific to Copilot and should be
removed or changed when replacing it.

The SDK is not published to the Store. After registration and release,
consumers would select `charm-qa` instead of `try-charm-qa`.

## One toolkit, different workspaces

`CHARM_QA_ROOT` identifies the installed toolkit. Login sessions, Workshop
commands and actions receive it along with the SDK's isolated Mise environment.
`/project` remains the consumer's checkout:

```bash
workspace="$PWD"
mise -C "$CHARM_QA_ROOT" tasks ls
mise -C "$CHARM_QA_ROOT" run test:suite -- --help
mise -C "$CHARM_QA_ROOT" exec -- juju clouds --client
```

Tasks execute from the toolkit. Use absolute paths for charm inputs and outputs,
for example `--log-dir "$workspace/test-logs"`. For Python commands, use
`mise -C "$CHARM_QA_ROOT" exec -- uv run --no-sync --all-packages ...`.
No separate QA CLI or global Mise configuration is required.

The SDK packages its build commit; launch does not clone a moving branch.

## Framework development

To change the framework, start the agent inside a writable
charm-integration-testing checkout: the Workshop project itself, or one
repository or worktree among several under `/project`. Skills then run that
checkout's tasks instead of the packaged toolkit's. Prepare each checkout once:

```bash
mise trust
mise run setup -- --group development integration cloud-k8s
```

The checkout's Python environment is its `.venv`. Do not share one `.venv`
between the Workshop and the host; each would rebuild it for itself.

OMP, Copilot CLI and OpenCode prefer the checkout's skills over the installed
ones of the same name. Codex lists both. Claude Code uses the installed ones
(see [agent setup](../CONTRIBUTING.md#agent-tools-and-skills)).

## Setup and agents

Launch prepares the `development`, `integration`, `cloud-k8s` and `skills`
groups. See [agent setup](../CONTRIBUTING.md#agent-tools-and-skills) for skill
registration and optional agent installation. The existing `mise run agent`
launcher is for trusted framework development and uses `--yolo`; it is not the
Workshop default.

These registrations are inside Workshop, not on the external host. Do not mount
the host's agent settings or skill directories into it. Additional user skills
need a persistent mount, such as the separate
[Skills SDK](https://github.com/raineszm/skills-sdk); this SDK does not own those
shared directories. The two test-running/setup skills use the common toolkit
interface. Other skills still need a portability audit; registration alone
does not prove a workflow works.

## Substrates and state

Use explicitly provided clouds and credentials. Local Kubernetes and LXD
provisioning inside the container has not been validated. Do not follow
VM-specific provisioning instructions there or forward the host's LXD socket.
Substrate tasks change firewalls and system services; run them only in a
supported environment with authorization.

Persistent mounts cover source copies and their Python environments, Mise/uv data,
Juju state, `~/.kube`, Juju channel preferences and the skill-registration source.
Do not mount host credential directories onto these paths. User skill directories
are not mounted by this SDK.

Workshop-managed mounts survive stop, start and refresh, but are removed with
the Workshop. Back up state that must outlive removal; a recreated Workshop
gets new managed mounts. OMP separately mounts its skill directory, so its
contents persist through refresh too. Toolkit links in that directory refer to
paths inside the Workshop and are not usable on the host.

Setup switches the active toolkit after dependency installation succeeds.
Previous source revisions remain; no live infrastructure is automatically
destroyed. Kubeconfigs outside `~/.kube` and local substrate disks need separate
preservation. Refreshing a live QA deployment is not a supported workflow.
