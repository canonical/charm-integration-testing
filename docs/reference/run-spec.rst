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

``--identity FILE``
   Rebuild the run spec from a ``CharmTestIdentity`` YAML file. Exclusive with
   ``--spec``.

``--environment FILE``
   The architecture of the ``host`` and the ``arch`` and ``features`` (exactly
   one substrate) of the ``target`` and, unless the topology is
   ``single-model``, the ``neighbor``.

Without ``--spec`` and ``--identity``, the individual charm options
(``--target-charm``, ``--target-application``, ``--neighbor-endpoint`` and so
on) and ``--same-controller`` are converted to a spec. They cannot be combined
with ``--spec`` or ``--identity``. A ``cross-model`` or ``cross-controller``
spec requires ``--neighbor-cloud``.

The ``charm-testing.yaml`` workflow takes the spec contents as the
``run_spec`` input, in place of the charm inputs and ``same_controller``, and
stores it in the run logs as ``run-spec.yaml``.

The replaced options and inputs are deprecated and will be removed (`#1386
<https://github.com/canonical/charm-integration-testing/issues/1386>`_).

Charm test identity
-------------------

A spec that sets the Charm QA fields (marked in the example) describes what it
tests as a ``CharmTestIdentity``. When ``--junitxml`` is given, the run writes
it as ``charm_qa:identity:*`` ``<testsuite>`` properties, taken from the
unresolved spec (``origin`` for a plan). A partial local spec still runs but
writes no identity. ``--identity`` and ``--locked`` require a complete one.

To convert specs to identities without network access, pass YAML documents on
stdin:

.. code-block:: bash

   mise run spec-to-identity < run-spec.yaml
