Run spec options
================

``--spec FILE`` takes a run spec describing test intent: a target, an optional
neighbor, ``topology`` and the tests to run. Omitting ``tests`` runs the full
suite, and test names that are not in the suite are rejected. ``topology`` is
one of:

* ``single-model`` (default): target and optional neighbor share a model.
* ``cross-model``: separate models share a controller.
* ``cross-controller``: separate models use separate controllers.

Both multi-model values require a neighbor and both endpoints. The suite
currently calls either value CMR.

.. literalinclude:: run-spec.example.yaml
   :language: yaml

Only ``target.charm`` is required. Unknown fields are rejected. ``base`` is
``ubuntu@<series>``. Each role requests capabilities with the top-level flags
``k8s-api``, ``lxd-api``, ``o7k-api`` and ``s3-api`` set to ``true``, with at
most one substrate. Omit a flag when the role does not care; ``false`` is
rejected. The neighbor flags are only allowed across models.
``application`` defaults to the charm name (``<charm>-neighbor`` when the
neighbor is the target charm in a single model). ``target.role`` and
``target.interface`` require ``target.endpoint``; with an endpoint they may be
omitted.

Options
-------

``--spec FILE``
   The run spec.

Without ``--spec``, the individual charm options (``--target-charm``,
``--target-application``, ``--neighbor-endpoint`` and so on) and
``--same-controller`` are converted to a spec. They cannot be combined with
``--spec``. A ``cross-model`` or ``cross-controller`` spec requires
``--neighbor-cloud``.

The ``charm-testing.yaml`` workflow takes the spec contents as the
``run_spec`` input, in place of the charm inputs and ``same_controller``, and
stores it in the run logs as ``run-spec.yaml``.

The suite currently needs a neighbor and both endpoints to run: a spec
without them is valid, but the run fails when it requires them. Endpoint-free
and single-charm runs are left to the planner work.

The suite currently consumes the target and neighbor charm, application and
endpoint, ``topology`` and ``tests``, and for the target ``channel``,
``revision``, ``base``, ``arch`` and the substrate flag (``k8s-api`` selects the
Kubernetes platform, ``lxd-api`` and ``o7k-api`` the machine platform). ``s3-api`` and the
neighbor ``channel``, ``revision`` and capability flags are validated and recorded but
not yet used to resolve the run; that is left to the planner and bundle builder
work that follows the run spec design.

The replaced options and inputs are deprecated and will be removed (`#1386
<https://github.com/canonical/charm-integration-testing/issues/1386>`_).

JUnit spec properties
---------------------

When ``--spec`` and ``--junitxml`` are given, the suite writes
``charm_qa:test_suite=charm-integration-testing`` and ``charm_qa:spec:<path>``
``<testsuite>`` properties, one per set field, where ``<path>`` is the field
path in the spec (``target.charm``, ``neighbor.k8s-api``, ``tests``).
``tests`` emits one ``<property>`` per sorted value, and a capability flag is
emitted as ``true`` only when requested (an omitted key is a don't-care).
Fields that are not set are omitted. ``to_extras`` and ``from_extras`` in
``test_suite.fixtures.run_spec`` convert between a spec and these properties as
a ``dict[str, list[str]]``; conflicting duplicate values and ``false`` flags
are rejected. Unknown ``charm_qa:spec:*`` keys are also rejected.

.. note::

   Earlier revisions of this proposal wrote ``charm_qa:spec:<role>.features``
   properties. Whether any Test Observer execution recorded them has not been
   checked, so ``from_extras`` rejects them and no migration is provided. If
   such executions exist, they need a separate one-off conversion to the
   capability-flag keys.
