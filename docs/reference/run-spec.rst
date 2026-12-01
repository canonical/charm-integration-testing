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

The replaced options and inputs are deprecated and will be removed (`#1386
<https://github.com/canonical/charm-integration-testing/issues/1386>`_).
