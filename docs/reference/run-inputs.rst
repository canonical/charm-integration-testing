Run spec
========

This is a proposal for the `run inputs issue <https://warthogs.atlassian.net/browse/SQT-1464>`_.
Implemented options are documented on their own reference pages.

The run spec describes test intent: a target, optional neighbor, test
selection, and ``model_topology``. Omitting test selection runs the full
suite. The spec is not versioned for now. ``model_topology`` is one of:

* ``single-model`` (default): target and optional neighbor share a model.
* ``cross-model``: separate models share a controller.
* ``cross-controller``: separate models use separate controllers.

Both multi-model values require a neighbor. The suite currently calls either
value CMR.

.. literalinclude:: run-spec.example.yaml
   :language: yaml

Environment, bundles, state and reporting are covered by the scheduler
architecture decision records in ``canonical/test-scheduler#169`` (internal).
