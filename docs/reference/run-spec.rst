Run spec option
===============

The suite takes a run spec with ``--run-spec FILE``. A run spec describes test
intent: a target, an optional neighbor, ``model_topology`` and the tests to
run. Omitting ``tests`` runs the full suite, and test names that are not in the
suite are rejected. The spec is not versioned for now. ``model_topology`` is
one of:

* ``single-model`` (default): target and optional neighbor share a model.
* ``cross-model``: separate models share a controller.
* ``cross-controller``: separate models use separate controllers.

Both multi-model values require a neighbor. The suite currently calls either
value CMR.

.. literalinclude:: run-spec.example.yaml
   :language: yaml

Without ``--run-spec``, the individual charm options (``--target-charm``,
``--target-application``, ``--neighbor-endpoint`` and so on) and
``--same-controller`` are converted to a spec. They cannot be combined with
``--run-spec``. A ``cross-model`` or ``cross-controller`` spec requires
``--neighbor-cloud``.

The ``charm-testing.yaml`` workflow takes the spec contents as the
``run_spec`` input, in place of the charm inputs and ``same_controller``, and
stores it in the run logs as ``run-spec.yaml``.

Planning without running tests
------------------------------

Use ``--plan-only`` with ``--run-spec`` to build a run plan during collection.
It does not require cloud, controller or model options and does not run any
tests. The plan is written to ``run-plan.yaml`` by default; ``--plan-output``
selects another path.

Each model role must be offered a comma-separated feature set. For example:

.. code-block:: bash

   pytest charm_integration_testing/test_suite \
     --plan-only \
     --run-spec docs/reference/run-spec.example.yaml \
     --target-offered-features arch=amd64,juju=3.6.4,k8s-api,s3-api \
     --juju-channel 3/stable \
     --junitxml run-plan.junit.xml

For ``cross-model`` and ``cross-controller`` specs, also pass
``--neighbor-offered-features``. The suite currently registers ``k8s-api``,
``lxd-api``, ``o7k-api`` and ``s3-api`` as offered feature names.
Each role must offer exactly one substrate, one supported ``arch=`` value and
one concrete ``juju=`` version. CMR roles must offer the same Juju agent
version. ``--juju-channel`` records the Juju client snap channel in the plan.

A successful plan exits with status 0 and contains no test results. A bundle
that cannot be built exits with status 6; other planning errors use status 7
and are recorded as ``charm_qa:planning:failure:*`` JUnit suite properties.
The plan stores CMR offers inline in each role's bundle mapping. Before
deployment, the suite can convert that mapping to the base and overlay YAML
documents expected by the existing two-phase deployment path.

The replaced options and inputs are deprecated and will be removed (`#1386
<https://github.com/canonical/charm-integration-testing/issues/1386>`_).
