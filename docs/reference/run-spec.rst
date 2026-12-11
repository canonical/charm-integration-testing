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

Only ``target.charm`` is required. Unknown fields are rejected, including the
fields a plan fills in (``suite_commit``, ``origin``, ``host``,
``target.downgrade_revision`` and ``*.deployment``). ``base`` is
``ubuntu@<series>``. Each role requests capabilities with the top-level flags
``k8s-api``, ``lxd-api``, ``o7k-api`` and ``s3-api`` set to ``true``, with at
most one substrate. Omit a flag when the role does not care; ``false`` is
rejected. The neighbor flags are only allowed across models. ``application`` defaults to the charm name (``<charm>-neighbor`` when the
neighbor is the target charm in a single model).

Options
-------

``--spec FILE``
   The run spec.

``--spec FILE --locked``
   Treat the file as a resolved ``LockedRunSpec`` plan. It has the same fields
   as a spec, all of them populated, plus ``origin``: the unresolved spec it was
   resolved from. A plan is rejected if it does not fulfill its ``origin``.
   ``target.downgrade_revision`` must be present, and may be an explicit
   ``null``.

``--environment FILE``
   The architecture of the ``host``, and the ``arch`` and the offered
   capability flags of the ``target`` and, unless the topology is
   ``single-model``, the ``neighbor``. Each flag says whether the slot
   actually offers (default ``false``); several substrates may be ``true``, and
   at least one is required.

Without ``--spec``, the individual charm options (``--target-charm``,
``--target-application``, ``--neighbor-endpoint`` and so on) and
``--same-controller`` are converted to a spec. They cannot be combined with
``--spec``. A ``cross-model`` or ``cross-controller`` spec requires
``--neighbor-cloud``.

The ``charm-testing.yaml`` workflow takes the spec contents as the
``run_spec`` input, in place of the charm inputs and ``same_controller``, and
stores it in the run logs as ``run-spec.yaml``.

The suite currently consumes the target and neighbor charm, application and
endpoint, ``topology`` and ``tests``. ``--locked`` validates a plan against its
``origin`` but does not yet deploy its ``deployment`` bundles. The ``juju`` and
``juju_version`` fields (the suite uses the installed Juju client), neighbor
``channel``, ``revision`` and capability flags, and the ``--environment``
architecture and capability flags are validated but not yet used to resolve the run;
these are left to the planner and bundle builder work that follows the run spec design.

The replaced options and inputs are deprecated and will be removed (`#1386
<https://github.com/canonical/charm-integration-testing/issues/1386>`_).

JUnit spec properties
---------------------

When ``--spec`` and ``--junitxml`` are given, the suite writes
``charm_qa:test_suite=charm-integration-testing`` and ``charm_qa:spec:<field>``
``<testsuite>`` properties taken from the unresolved spec (``origin`` when
``--locked`` is set, so resolved plan fields never leak into the recorded
spec). ``tests`` emits one ``<property>`` per sorted value, a capability flag
is emitted as ``charm_qa:spec:<role>.<capability>=true`` only when requested
(an omitted key is a don't-care), and ``*.application`` is emitted only when
explicitly set to a non-default name. ``RunSpec.to_extras`` and
``RunSpec.from_extras`` convert between a spec and these properties as a
``dict[str, list[str]]``; conflicting duplicate values and ``false`` flags are
rejected. Unknown ``charm_qa:spec:*`` keys are also rejected.

.. note::

   Earlier revisions of this proposal wrote ``charm_qa:spec:<role>.features``
   properties. Whether any Test Observer execution recorded them has not been
   checked, so ``from_extras`` rejects them and no migration is provided. If
   such executions exist, they need a separate one-off conversion to the
   capability-flag keys.

A locked plan carries the requested flags merged with the flags the bundle
builder requires: ``true`` when needed and ``null`` for don't-care, never
``false``. A target and a cross-model neighbor need exactly one substrate flag.
