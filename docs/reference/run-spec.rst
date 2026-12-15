Run spec options
================

``--spec FILE`` takes a run spec describing test intent: a target, an optional
neighbor, ``topology`` and the tests to run. Omitting ``tests`` runs the full
suite, and test names that are not in the suite are rejected. ``topology`` is
one of:

* ``single-model`` (default): target and optional neighbor share a model.
* ``cross-model``: separate models share a controller.
* ``cross-controller``: separate models use separate controllers.

Both multi-model values require a neighbor; the current suite also requires
both endpoints. The suite currently calls either value CMR.

.. literalinclude:: run-spec.example.yaml
   :language: yaml

Only ``target.charm`` is required. Unknown fields are rejected. ``base`` is
``ubuntu@<series>``. Each role requests capabilities with the top-level flags
``k8s-api``, ``lxd-api``, ``o7k-api`` and ``s3-api`` set to ``true``, with at
most one substrate. Omit a flag when the role does not care; ``false`` is
rejected. The neighbor flags are only allowed across models.
``application`` defaults to the charm name (``<charm>-neighbor`` when the
neighbor is the target charm in a single model). Endpoint metadata may be
partially specified, but the current suite rejects ``role`` and ``interface``
until it can enforce them.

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

The suite currently consumes the target and neighbor charm, application,
channel, revision and endpoint, ``topology``, ``tests`` and each role's
substrate flag, and for the target ``base`` and ``arch``. The legacy execution
code converts substrate flags to model platforms and assumes S3 is available.
Target release constraints and neighbor release pins require
``--current-state=no_bundle``; resuming from an existing bundle does not yet
verify that those selections were applied. The schema also accepts selected
deployments, Juju versions, origin and other resolved details, but normal suite
execution rejects fields it cannot yet enforce.

Planning
--------

Use ``--spec FILE --environment FILE --plan-only --plan-output FILE`` to resolve
a spec without deploying or running tests. The output is another run spec with
selected charm releases, Juju versions, bundles and the original request in
``origin``. The output path must not already exist. An environment can offer
multiple substrates, but each model must request one when the choice is
ambiguous. Missing endpoints are selected only when a unique pair matches.

Supplied charm revisions and downgrade revisions are checked. The planner uses
the application selectors in supplied bundles to constrain the solver and
preserves the supplied documents when they match its complete output. It cannot
yet validate arbitrary bundle options or other differences from that output.
The Snap Store can verify a revision against its architecture and reported
channel; version-only pins need a candidate revision from the host selection
or the store's current channel map. If these checks cannot verify a selection,
planning rejects it rather than replacing it.
``--locked`` execution is unavailable until recorded bundles can be deployed
(`#1418 <https://github.com/canonical/charm-integration-testing/issues/1418>`_).
Planning uses exit code 0 on success, 4 for invalid input, 6 for unsatisfied or
unverifiable constraints, and 7 for dependency failures.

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
The encoder represents selected deployments as JSON; do not put secrets in
them because spec properties can be published in JUnit artifacts.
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
