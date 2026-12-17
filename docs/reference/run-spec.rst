Run spec options
================

.. warning::

   This is the legacy pytest fixture contract, not the ADR 0002 planner contract.
   ``--plan-only`` still consumes ``RunSpec`` and ``EnvironmentSpec`` and writes a
   ``LockedRunSpec``. It does not compose suite ``Spec`` with provisioner recipes,
   include executor/provisioner/cleanup prerequisites, validate selected input bundles,
   or enable deployment from a recorded bundle. Do not treat this output as the ADR
   ``plan.yaml``. The adapter is retained pending coordinated integration of the suite
   and provisioner contracts.

``--spec FILE`` takes a run spec describing test intent: a target, an optional
neighbor, ``topology`` and the tests to run. Omitting ``tests`` runs the full
suite, and test names that are not in the suite are rejected. ``topology`` is
one of:

* ``single-model`` (default): target and optional neighbor share a model.
* ``cross-model``: separate models share a controller.
* ``cross-controller``: separate models use separate controllers.

Both multi-model values require a neighbor and both endpoints. In a
single-model spec, both endpoints for a neighbor may be omitted to deploy both
applications without an integration. If one endpoint is set, both are required.
The suite currently calls either multi-model topology CMR.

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

``--spec FILE --locked``
   Treat the file as a resolved ``LockedRunSpec`` plan. It has the same fields
   as a spec, with resolved fields populated and absent optional endpoint
   metadata left absent, plus ``origin``: the unresolved spec it was resolved
   from. A plan is rejected if it does not fulfill its ``origin``.
   ``target.downgrade_revision`` must be present, and may be an explicit
   ``null``.

``--environment FILE``
   The architecture of the ``host`` and the ``arch`` and offered capability
   flags of the ``target`` and, unless the topology is ``single-model``, the
   ``neighbor``. Offered flags default to ``false``; several substrates may be
   ``true``, and at least one must be offered for each active role. This is the
   canonical environment input for planning.

``--plan-only --plan-output FILE``
   Resolve ``--spec`` into a ``LockedRunSpec`` written to ``FILE``, then exit
   without running tests. Exclusive with ``--locked``. ``--plan-only`` and
   ``--plan-output`` require each other. Planning also requires ``--spec`` and
   ``--environment``; the environment must contain a neighbor slot exactly
   when the topology is multi-model. The output path must not already exist;
   plans are published atomically without overwriting existing files.

``--juju-channel CHANNEL``
   Juju client snap channel to record in the plan (default: ``3/stable``).
   Role Juju channels come from ``target.juju`` in the run spec, defaulting to
   ``3/stable``.

``--test-observer-api URL``
   Test Observer API base URL, defaulting to ``TEST_OBSERVER_API``. Planning
   uses it, with ``TEST_OBSERVER_TOKEN``, to resolve ``downgrade_revision``.
   Passing it without the token is a usage error.

Without ``--spec``, the individual charm options (``--target-charm``,
``--target-application``, ``--neighbor-endpoint`` and so on) and
``--same-controller`` are converted to a spec. They cannot be combined with
``--spec``. A ``cross-model`` or ``cross-controller`` spec requires
``--neighbor-cloud`` during execution; planning does not require cloud,
controller, or Juju deployment options.

The proposed workflow integration (`#1328
<https://github.com/canonical/charm-integration-testing/pull/1328>`_) passes
the ``run_spec`` input to the suite and stores it in the run logs.

The suite currently needs a neighbor and both endpoints to execute tests that
require an integration. Planning also supports endpoint-free and single-charm
specs.

The suite currently consumes the target and neighbor charm, application and
endpoint, ``topology``, ``tests`` and each role's substrate flag, and for the
target ``channel``, ``revision``, ``base`` and ``arch``. The legacy execution
code converts substrate flags to model platforms and assumes S3 is
available. ``s3-api`` and the neighbor ``channel`` and ``revision`` are
validated and recorded but not yet used to resolve execution. ``--plan-only``
resolves bundles and Juju versions; ``--locked`` validates a plan against its
``origin`` but does not yet deploy its ``deployment`` bundles.

The replaced options and inputs are deprecated and will be removed (`#1386
<https://github.com/canonical/charm-integration-testing/issues/1386>`_).

JUnit spec properties
---------------------

When ``--spec`` and ``--junitxml`` are given, the suite writes
``charm_qa:test_suite=charm-integration-testing`` and ``charm_qa:spec:<field>``
``<testsuite>`` properties taken from the unresolved spec (``origin`` when
``--locked`` is set, so resolved plan fields never leak into the recorded
spec). ``tests`` emits one ``<property>`` per sorted value, capability flags are
emitted as ``charm_qa:spec:<role>.<capability>=true`` only when requested, and
``*.application`` is emitted when explicitly set.
``to_extras`` and ``from_extras`` in ``test_suite.fixtures.run_spec`` convert between a spec and
these properties as a ``dict[str, list[str]]``; the JUnit helpers use the same
conversion. Conflicting duplicates, false flags and unknown spec keys are rejected.

Planning a run
--------------

``--plan-only`` resolves the spec against the role-specific slots in
``--environment``. It uses ``host.arch`` for the Juju client and requires the
target and neighbor architectures to match it; no Juju controller is
bootstrapped. It writes the plan with these fields filled in:

* ``origin``: the unresolved spec. The plan must fulfill it, so the pinned
  capability flags remain true in the plan.
* ``juju.channel``: the ``--juju-channel`` client snap channel.
* ``host``: environment-provided ``arch``, plus client ``juju_version`` and
  ``juju_revision`` resolved from the Snap Store.
* ``target`` and ``neighbor``: the resolved ``channel``, ``revision``,
  ``base``, role Juju channel and ``juju_version``, and required capability
  flags (including bundle requirements such as ``s3-api``). A required flag is
  ``true``; ``null`` means don't-care, never forbidden. Each active model has
  exactly one substrate flag. When an integration is specified, ``endpoint``,
  ``role``, and ``interface`` are resolved and checked for compatibility. A
  single-model neighbor without endpoints has none of that metadata and is
  deployed without an integration.
  Each role's ``deployment`` contains a ``format: juju-bundle`` mapping with
  inline offers. The neighbor of a ``single-model`` plan has no separate
  capability flags or ``deployment``.
* ``target.downgrade_revision``: the newest earlier revision with a passing
  deploy in Test Observer that is compatible with the environment, or an
  explicit ``null`` when Test Observer is not configured, the channel has a
  branch, or no such revision exists.

The host client and every model role must resolve to the same Juju
``major.minor`` version. A mismatch rejects the candidate.

Exit codes:

``0``
   The plan was written. No tests ran, and the ``--junitxml`` file, if any,
   holds the spec properties only.

``4``
   Invalid input, which retrying cannot fix: bad options, an invalid spec or
   environment, or ``tests`` that are not in the suite.

``6``
   The spec cannot be satisfied in this environment. No plan is written. With
   ``--junitxml``, the suite records ``charm_qa:planning:failure:message`` and
   one ``charm_qa:planning:failure:<category>`` property per reason, plus
   detailed bundle diagnostics when available.

``7``
   A dependency (Snap Store, Charmhub, Test Observer or git) failed. No plan is
   written; with ``--junitxml``, the failure message is recorded as a suite
   property. Planning outcomes never create a test case.

.. note::

   Earlier revisions of this proposal wrote ``charm_qa:spec:<role>.features``
   properties. Whether any Test Observer execution recorded them has not been
   checked, so ``from_extras`` rejects them and no migration is provided. If
   such executions exist, they need a separate one-off conversion to the
   capability-flag keys.
