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
``ubuntu@<series>``, ``features`` lists capabilities (``k8s-api``,
``lxd-api``, ``o7k-api`` and ``s3-api``) with at most one substrate, and
``application`` defaults to the charm name (``<charm>-neighbor`` when the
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
   The architecture of the ``host`` and the ``arch`` and ``features`` (at least
   one substrate) of the ``target`` and, unless the topology is
   ``single-model``, the ``neighbor``.

``--plan-only --plan-output FILE``
   Resolve ``--spec`` into a ``LockedRunSpec`` written to ``FILE``, then exit
   without running tests. Exclusive with ``--locked``. ``--plan-only`` and
   ``--plan-output`` require each other.

``--test-observer-api URL``
   Test Observer API base URL, defaulting to ``TEST_OBSERVER_API``. Planning
   uses it, with ``TEST_OBSERVER_TOKEN``, to resolve ``downgrade_revision``.
   Passing it without the token is a usage error.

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
``channel``, ``revision`` and ``features``, and the ``--environment``
architecture and features are validated but not yet used to resolve the run;
these are left to the planner and bundle builder work that follows ADR 0004.

The replaced options and inputs are deprecated and will be removed (`#1386
<https://github.com/canonical/charm-integration-testing/issues/1386>`_).

JUnit spec properties
---------------------

When ``--spec`` and ``--junitxml`` are given, the suite writes
``charm_qa:test_suite=charm-integration-testing`` and ``charm_qa:spec:<field>``
``<testsuite>`` properties taken from the unresolved spec (``origin`` when
``--locked`` is set, so resolved plan fields never leak into the recorded
spec). Multi-value fields (``target.features``, ``neighbor.features`` and
``tests``) emit one ``<property>`` per sorted value, and ``*.application`` is
emitted only when explicitly set to a non-default name. ``RunSpec`` can
reconstruct the spec from those properties via ``RunSpec.from_junit_properties``.

Planning a run
--------------

``--plan-only`` resolves the spec against the ``--environment`` (without one,
the local host serves every slot) and writes the plan with these fields filled
in:

* ``origin``: the unresolved spec. The plan must fulfill it, so the pinned
  ``features`` stay a subset of the plan's.
* ``host``: ``arch``, ``juju`` (channel), ``juju_version`` and
  ``juju_revision`` of the Juju snap on the host. The host, target and neighbor
  must resolve ``juju`` to the same ``major.minor`` version.
* ``target`` and ``neighbor``: the resolved ``channel``, ``revision``,
  ``base``, ``juju_version``, ``role``, ``interface``, the capability
  ``features`` the bundle needs (including ``s3-api`` when required) and the
  ``deployment`` bundle. The neighbor of a ``single-model`` plan has no
  ``features`` or ``deployment``.
* ``target.downgrade_revision``: the newest earlier revision with a passing
  deploy in Test Observer that is compatible with the environment, or an
  explicit ``null`` when Test Observer is not configured, the channel has a
  branch, or no such revision exists.

Exit codes:

``0``
   The plan was written. No tests ran, and the ``--junitxml`` file, if any,
   holds the spec properties only.

``4``
   Invalid input, which retrying cannot fix: bad options, an invalid spec or
   environment, or ``tests`` that are not in the suite.

``6``
   The spec cannot be satisfied in this environment. No plan is written. With
   ``--junitxml``, each reason is a ``charm_qa:planning:failure:<category>``
   ``<testsuite>`` property, one per reason. Categories include
   ``unmet_feature``, ``incompatible_constraints``, ``incompatible_juju`` and
   ``build_bundle``.

``7``
   A dependency (Snap Store, Charmhub, Test Observer or git) failed. No plan
   or failure properties are written; retry the run.
