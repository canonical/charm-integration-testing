# Charm QA Workshop SDK

Puts this toolkit and its agent skills into a Workshop, so an agent can test and
investigate Juju charms from any project. It installs no agent, controller or
local substrate. Ubuntu 24.04 amd64 only. Not yet published to the Store.

## Build and try

On a dedicated Ubuntu host with Workshop's
[prerequisites](https://github.com/canonical/workshop#installation) and an
initialized LXD:

```bash
mise run setup -- --group workshop   # LXD, Workshop, SDKcraft; may refresh LXD
mise run workshop:pack -- --try HEAD # committed files only
```

Copy `workshop.yaml` into another project as `.workshop/charm-qa.yaml`, then:

```bash
workshop launch
workshop shell
```

The example adds the [Copilot SDK](https://github.com/canonical/copilot-sdk);
replace or remove it as you like.

## Use

The toolkit is at `CHARM_QA_ROOT`; `/project` remains yours. Skills are linked
into `~/.agents/skills` and `~/.claude/skills`. Run tasks from the toolkit and
pass absolute paths:

```bash
workspace="$PWD"
mise -C "$CHARM_QA_ROOT" run test:suite -- --log-dir "$workspace/test-logs" ...
```

Launch installs the `runtime`, `integration` and `skills` setup groups. Add
others, such as `cloud-k8s`, when a task needs them. Provide your own clouds and
credentials; local Kubernetes and LXD inside the Workshop are untested.

A refresh rebuilds the Workshop: toolkit changes, later installs, Juju client
state and `~/.kube` are discarded. Record or destroy live deployments first.

## Changing the toolkit

Start the agent inside a writable charm-integration-testing checkout. Skills
then use that checkout; set it up once with `mise trust` and
`mise run setup -- --group development integration`. Claude Code keeps using the
installed skills (see
[agent setup](../CONTRIBUTING.md#agent-tools-and-skills)).
