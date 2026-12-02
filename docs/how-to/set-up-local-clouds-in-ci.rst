Set up local Juju clouds in CI
==============================

Product-team workflows can run this repository's Mise setup tasks directly to
prepare a local Kubernetes or LXD cloud for Juju. The optional setup action
checks out the framework and installs its pinned Mise. Optional ``groups``,
``tools`` and ``packages`` inputs call the shared setup task; ``juju-channel``
selects a Juju client channel before installing them. With none of these inputs,
the action installs only Mise. Cloud provisioning stays in tasks.

The tasks change the host. Concierge sets the ``iptables`` ``FORWARD`` policy to
``ACCEPT`` and may refresh existing snaps. Run them only on disposable runners or
on machines where these changes are acceptable.

In a workflow
-------------

See the `sample workflow
<https://github.com/canonical/charm-integration-testing/blob/main/.github/workflows/local-clouds-example.yaml>`_.
The setup action uses the same revision for the checkout and Mise configuration.
It exports the checkout as ``CHARM_QA_ROOT``, configures trust and
isolates it from your repository's Mise configuration. Use ``mise -C`` with that
path to run tasks without changing your other steps' working directories.
It also exports ``VALIDATORS_PATH`` and ``CHARM_OVERRIDES_PATH`` for the bundled
validators and overrides, preserving any values the caller has already set.
If the framework is already checked out, pass its path as ``working-directory``
to skip cloning, as ``charm-testing.yaml`` does.

The action installs the requested tools; the remaining steps run ``setup-k8s``
and the test suite with this :doc:`run spec </reference/run-spec>`:

.. literalinclude:: local-clouds-run-spec.yaml
   :language: yaml

The spec selects deployment; the scheduler adds bundle building, bootstrap and
model creation. Deployment also validates the endpoints. Omit ``tests`` for the
full suite. The task defaults the diagram path to ``generated-bundle.mmd`` and
reads ``CHARM_OVERRIDES_PATH``; explicit arguments override those defaults.

The example passes ``--output "$GITHUB_ENV"`` to ``setup-k8s``. This makes
``CLOUD_NAME`` and ``KUBECONFIG_<cloud_name>`` available to later steps, which
use ``--target-cloud "$CLOUD_NAME"``. Hyphens become underscores in the variable
name. CMR tests on the same cloud reuse that kubeconfig. If several clouds are
prepared, their kubeconfig entries coexist; ``CLOUD_NAME`` names the last one.

Use ``--output "$GITHUB_OUTPUT"`` to expose the following values as step
outputs:

- ``setup-k8s``: ``cloud-name``, ``kubeconfig-path`` and ``platform``.
- ``setup-lxd``: ``cloud-name`` and ``platform``.

Run ``mise run setup-k8s -- --help`` for the other options, such as
``--cloud-name``, ``--kubeconfig`` and ``--no-chaos-mesh``.

Using an existing Juju client
-----------------------------

Add ``--no-packages`` so that setup installs only the tools and leaves the
installed Juju client unchanged:

.. code:: bash

   mise run setup -- --group local-k8s --no-packages
   mise run setup-k8s

``setup-k8s`` uses whichever ``juju`` is on ``PATH``.

Using an existing cloud
-----------------------

If the cloud is already registered with Juju, skip the setup tasks. For a
Kubernetes cloud, point the test suite at its kubeconfig:

.. code:: bash

   export KUBECONFIG_my_k8s=/path/to/kubeconfig  # Juju cloud "my-k8s"

In a local shell
----------------

From a checkout, run ``mise trust`` once, then the same ``mise run``
commands. Re-running the tasks is safe; an already registered cloud is kept.
