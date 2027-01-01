---
name: setup-charm-tests
description: Install charm testing prerequisites, including Chaos Mesh for Kubernetes sandbox tests, cloud substrates, and logging tools. The test suite handles controller bootstrap.
---

# Skill: setup-charm-tests

## Goal

Prepare the substrates needed for charm integration tests, with logging tools
available regardless of substrate.

## Setup

Work inside the prepared environment, not from an external host managing it.
Run the examples from the toolkit: the current checkout if it is
charm-integration-testing, otherwise `CHARM_QA_ROOT`:

```bash
toolkit="$(git rev-parse --show-toplevel 2>/dev/null)"
[[ -x "$toolkit/mise-tasks/setup" && -d "$toolkit/charm_integration_testing" ]] || toolkit="$CHARM_QA_ROOT"
cd "${toolkit:?ask the user to select a toolkit}"
```

See `CONTRIBUTING.md` there (Agent tools and skills) for shared setup.

Check `mise exec -- juju clouds --client` and use provided clouds and credentials.
Skip provisioning if the required clouds exist. Otherwise provision only with
user authorization in a supported environment; do not change a shared host's
firewall, snaps or LXD configuration.

To reproduce another Juju client version, follow
[persistent channel selection](../../../CONTRIBUTING.md#selecting-the-juju-client)
before provisioning.

Choose the requested `--platform` for `/setup-charm-tests`:

- `machine`: follow [LXD setup](../setup-lxd/SKILL.md).
- `kubernetes`: follow [Kubernetes setup](../setup-k8s/SKILL.md).
- `mixed` or omitted: follow both.

Use only the prerequisite-installation and substrate-provisioning steps in those
skills, not their manual controller/model bootstrap steps. Wait for provisioning
to finish successfully. With `--current-state "no_bundle"` or
`--current-state "no_controller"`, the test suite creates the controllers.

Kubernetes setup (`mise run setup-k8s`) also installs or checks Chaos Mesh;
do not run it a second time.
For an existing sandbox cluster that only needs Chaos Mesh, follow the
[existing-cluster procedure](../setup-k8s/SKILL.md#set-up-chaos-mesh-on-an-existing-cluster).

## Logging prerequisites

The `integration` setup group installs both crashdump tools for machine and Kubernetes logs.
Keep both available even for single-substrate tests, since log collection can
cross cloud boundaries. Their installation sources are declared in the root
`mise.toml` and are selected by the `integration` setup group.
The `kubectl` snap is installed only for Kubernetes or Chaos Mesh setup, not for
LXD-only environments. To use a provided Kubernetes cloud, install it with
`mise run setup -- --group cloud-k8s` from the toolkit.

## Running Tests After Setup

Test controllers in the VM should have a 5 GB root disk on both LXD and
Kubernetes. Pass `--target-controller-bootstrap-constraints '{"root-disk":"5G"}'`
and, for a separate neighbor controller,
`--neighbor-controller-bootstrap-constraints '{"root-disk":"5G"}'`.

For Kubernetes tests, set `KUBECONFIG_<cloud>` to the provided kubeconfig path.
For a locally provisioned `local-k8s` cloud this is normally
`KUBECONFIG_local_k8s=$HOME/.kube/config`.
Tests request experiments through `require_chaos_tool`, which selects a
supporting client. Chaos Mesh CPU and memory experiments require the
StressChaos CRD, while I/O latency requires the IOChaos CRD. If no configured
client supports an experiment, it skips when requested. Missing Kubernetes
configuration and API errors fail rather than skip. CRD presence does not
prove that a chaos experiment will succeed.

Follow [test-run](../test-run/SKILL.md) for complete single-cloud
and cross-model test commands.

---

## Verification

### Check Logging Tools

```bash
juju-crashdump --help
juju-k8s-crashdump --help  # Should show help without errors
kubectl version --client
```

Check `kubectl version --client` only for Kubernetes or mixed-platform tests.
The `local-k8s` setup group installs it; it is not required for LXD-only tests.

### Check Cloud Setup (after running tests)

Once you run tests, controllers will be created and you can verify:

```bash
# Check what clouds are registered
juju clouds

# List controllers (will be auto-created by test suite)
juju controllers
```

---

## Troubleshooting

### Problem: "LXD is already installed"

This is fine. `/setup-lxd` is idempotent:

```bash
cd "${toolkit:?}" && mise run setup-lxd
```

### Problem: "Cannot install juju-k8s-crashdump"

Check access to the pinned source repository, then rerun the shared setup:

```bash
git ls-remote https://github.com/canonical/juju-k8s-crashdump.git HEAD
mise -C "${toolkit:?}" run setup -- --group integration
```

### Problem: "kubeconfig not found"

If `$HOME/.kube/config` doesn't exist:

```bash
# Re-run K8s setup
cd "${toolkit:?}" && mise run setup-k8s

# Verify location
ls -la "$HOME/.kube/config"
```

### Problem: "juju-crashdump: command not found"

Rerun the shared setup and verify the mise-managed executable:

```bash
mise -C "${toolkit:?}" run setup -- --group integration
mise -C "${toolkit:?}" exec -- juju-crashdump --help
```

### Problem: "Controller bootstrap timeout"

LXD and K8s bootstrap can take 5-10 minutes on first run. If timeout occurs:

```bash
# Check controller status
juju controllers

# Wait and retry
juju bootstrap localhost lxd-ctrl --bootstrap-constraints root-disk=5G

# Or check logs
juju debug-log -c lxd-ctrl --limit 50
```

---

## Key References

- **charm-testing.yaml**: Official workflow that shows the canonical setup process
- **mise-tasks/setup-lxd**: `mise run setup-lxd`
- **mise-tasks/setup-k8s**: `mise run setup-k8s`
- **Issue #693**: Mixed-cloud CMR logging (requires juju-k8s-crashdump)

---

## Environment Details

- **Project**: charm-integration-testing
- **Tool versions and snap channels**: root `mise.toml`, `mise.lock` and `.mise/locks/`
- **System**: Linux (Ubuntu 22.04+)

---

**Skill Version**: 1.0  
**Last Updated**: July 3, 2026
