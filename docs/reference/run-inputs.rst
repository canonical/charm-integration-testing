Run input groups
================

This is a proposal for the `run inputs issue <https://warthogs.atlassian.net/browse/SQT-1464>`_.
Implemented options are documented on their own reference pages. The
scheduler-side counterpart is architecture decision records 0001 and 0002 in
``canonical/test-scheduler#169`` (internal).

The run spec describes what the suite owns and sets up. Resources set up
outside the suite are supplied separately. If the suite later takes over a
resource, its intent can be added to the spec while an externally provided
resource remains usable as an override.

Run spec: test intent
---------------------

The reusable spec contains a target, optional neighbor, test selection, and
``model_topology``. Omitting test selection runs the full suite. The spec is
not versioned for now. ``model_topology`` is one of:

* ``single-model`` (default): target and optional neighbor share a model.
* ``cross-model``: separate models share a controller.
* ``cross-controller``: separate models use separate controllers.

Both multi-model values require a neighbor. The suite currently calls either
value CMR, and it requires ``--neighbor-cloud`` for both, since the neighbor
cloud is an environment input.

.. literalinclude:: run-spec.example.yaml
   :language: yaml

State: overrides
----------------

State describes what already exists: ``current_state``, the target and
neighbor bundles, and existing controllers and models. It stays as the suite's
existing arguments, such as ``--current-state``, ``--target-bundle`` and
``--target-controller``, rather than a state file. The workflow mirrors them
with inputs such as ``current_state``, ``target_bundle`` and
``neighbor_bundle``, which carry bundle contents and are written to files for
the suite. Supplied state replaces what the suite would otherwise create and
must be checked against the spec and live state before mutation.

The scheduler supplies its built bundles and starts the run at
``no_controller``; the run does not rebuild them. Selected tests that cannot
be reached from the starting state, such as ``test_build_bundle`` in this case,
are to be skipped, as tests that become unreachable mid-run already are. The
suite currently rejects such a selection instead; skipping is proposed in
`#1384 <https://github.com/canonical/charm-integration-testing/pull/1384>`_.
Validation of supplied state and cleanup ownership of existing resources are
open.

Supplied bundles are standard Juju bundles. Because a bundle does not create
the controllers or models it is deployed to, supplied bundles use placeholder
names in ``saas`` offer URLs instead of real controller, model and owner names.
The ``target`` and ``neighbor`` placeholders refer to the run's models; the
suite owns their real names and substitutes them before deployment. Service
placeholders, such as a future ``cos``, refer to offers provided by the
environment and are substituted by the extension for that service. An unknown
placeholder fails before deployment. Bundles therefore do not depend on the
selected environment or generated names.

Environment and setup: where
----------------------------

Each model role selects an environment in ``static/environments.yaml``. The
setup configuration supplies the runner, setup mode, credential references,
and bootstrap and model configuration. Setup provides clouds and S3
configuration when needed, and supplies the effective platform and
architecture to the suite.

The proposed setup contract takes per-role features: exactly one substrate
(``k8s-api``, ``lxd-api``, or ``o7k-api``) and zero or more services such as
``s3-api`` or a future ``cos``. Service requirements come from the planned
bundle, not the topology. An environment advertises a service by name and keeps
its details, such as credential references or offer URLs, separately.
Architecture is also a feature (``arch-*``), but not a setup input: each
environment has exactly one architecture, so it is used for matching, and setup
passes the environment's architecture to the suite. A substrate is a setup
input because one environment, such as a hosted runner, can provide several.
Single-model runs need only target model features, even when they have a
neighbor charm. This would replace the workflow's fixed ``CLOUD_FEATURES``.

The proposed environment catalogue declares features, CMR compatibility
groups, and slot-sharing rules for scheduler matching. Requirements use Juju's
``assumes`` vocabulary, including feature expressions and Juju version
constraints. They combine topology requirements, bundle charms' ``assumes``,
and derived requirements such as ``s3-api``. Project-specific feature names
must not clash with Juju's.

Today setup installs the Juju client using ``juju_channel``. In the proposed
contract the channel remains the Test Observer identity, while the dispatcher
resolves it once per scheduling pass to a concrete version or snap revision,
using the channel mapping in CIT at the resolved commit. The builder uses the
concrete version and setup installs the pinned version or revision rather than
the moving channel. Reporting records the resolved version alongside the
channel. An environment may restrict supported channels, particularly for
remote controllers. Bootstrap uses the agent version matching the installed
client by default. A controller reused through a state override must also meet
the run's requirements.

The proposed ``reservation_id`` is opaque scheduler bookkeeping, written to
the workflow run name; neither setup nor the suite interprets it.

Reporting and run options
-------------------------

Reporting uses ``execution_id`` and ``test_observer_environment``. Debug
settings, log level and ad-hoc filters such as ``-k`` are run options rather
than reusable test intent.

Current workflow inputs
-----------------------

The following maps today's ``charm-testing.yaml`` inputs to the proposed
groups.

.. list-table::
   :header-rows: 1
   :widths: 60 40

   * - Current inputs
     - Proposed group
   * - ``charm_under_test``, ``charm_endpoint``, ``neighbor``,
       ``neighbor_endpoint``, ``channel``, ``revision``,
       ``downgrade_revision``, ``series``, ``same_controller``
     - Run spec; ``same_controller`` is represented by ``model_topology``
   * - ``target_environment``, ``neighbor_environment``, ``juju_channel``
     - Environment and setup
   * - ``execution_id``, ``test_observer_environment``
     - Reporting
   * - ``debug_sleep_after``, ``debug_extra_ssh_imports``,
       ``debug_sleep_seconds``, ``log_level``
     - Run options

The current environment inputs also identify slots in the workflow run name.
The proposed ``reservation_id`` separates that bookkeeping from setup. The
proposed ``current_state``, ``target_bundle`` and ``neighbor_bundle`` inputs
carry state.

GitHub limits a dispatch to 25 inputs and a 65,535-character payload. Adding
the proposed setup, reservation and state inputs to today's 18 inputs reaches
that limit, and both bundles share the payload limit. State stays as arguments
for now, avoiding new inputs where possible; a state file can replace them
later if these limits are reached.
