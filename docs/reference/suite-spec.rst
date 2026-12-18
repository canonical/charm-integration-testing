Suite spec
==========

``test_suite.spec.Spec`` represents unresolved suite intent. It is not wired to
the existing test-suite CLI. ``test_suite.composer.compose`` consumes a spec
and an offered provisioning recipe to build a model-level plan without
provisioning infrastructure or executing tests.

The version 1 document identifies a target charm and optionally a neighbor,
their release and endpoint selectors, model architecture, Juju version or
channel, selected test names, an optional chosen downgrade revision for
either participant, and named model capability requirements. ``topology`` defaults to
``single-model``; ``cross-model`` and ``cross-controller`` require a neighbor.
Each participant's ``requires`` list accepts ``k8s``, ``lxd``, ``openstack``,
and ``s3``; every listed capability is required, and omission adds no
requirement. These describe test needs, not offered infrastructure or Juju
assumptions. Neighbor requirements remain valid in a single-model run.

The planner combines test requirements with executor, provisioner, and
cleanup requirements per model, including both participants for a shared
model. It checks that each required capability is offered, passes required
ones to the builder as ``required``, other offered capabilities as ``optional``,
and omits unavailable ones. The builder alone translates names to Juju
assumptions and returns the selected configuration with the bundle.

.. code-block:: yaml

   target:
     charm: example
     downgrade_revision: 42
     requires: [k8s, s3]
     juju: 3/stable
   neighbor:
     charm: neighbor
     requires: [lxd]
   tests: [test_deploy, test_upgrade]

Local charm and resource values, and optional per-model ``bundles`` supplied by
the caller, are file references; loading a spec does not read the referenced
files or record their digests. Provisioning, concrete runtime connections, and
caller-owned provenance are not part of this document.

Suite plan
----------

``test_suite.plan.Plan`` contains resolved application and endpoint selectors
and authoritative Juju bundle YAML text keyed by model role. Single-model
plans have one target bundle; multi-model plans also have a neighbor bundle.
Bundle text is retained verbatim, including overlays. Do not put secret
contents in bundle configuration.

Runtime environment
-------------------

``test_suite.environment.Environment`` holds named runtime access contexts,
not fixed target or neighbor slots. Each context may specify a cloud, Juju data
and kubeconfig. Juju data and kubeconfig values are ``file:`` or ``env:``
references, not credential contents. A context does not identify an execution
controller or model:

.. code-block:: yaml

   version: 1
   environments:
     ps7-lxd:
       cloud: lxd-cloud
       juju_data: file:/private/juju
     ps7-k8s:
       cloud: k8s-cloud
       kubeconfig: env:KUBECONFIG

``test_suite.environment.bind_environments(plan, environment,
target_environment=..., neighbor_environment=...)`` returns a mapping from
logical model roles to contexts. A target binding is required; cross-model and
cross-controller plans also require a neighbor binding. Unknown names and a
neighbor binding for a single-model plan are rejected. A single-model neighbor
application uses the target model and needs no neighbor binding. Cross-model
and cross-controller roles can select the same context.

The function validates data only. It does not resolve references, choose an
environment, create a model, or connect to a controller. Binding validation
must run before infrastructure mutation. Context names do not determine
controller or model identity. A future runner must allocate or verify distinct
execution models and, for cross-controller plans, distinct controllers, even
when roles share a context. Recorded-plan execution is future work; the
existing suite CLI is unchanged.

Composition
-----------

The composer validates required capabilities against offered services before
building. It combines suite requirements with caller-supplied infrastructure
prerequisites. A single-model run combines target and neighbor requirements
on its one model. Selected bundle text must match the complete solver output,
including overlays; unresolved local charm staging is rejected.

Juju selectors may be concrete versions or Snap Store channels. When omitted,
the composer uses ``3/stable``. The builder resolves channels for each model's
architecture, and the composer records the exact selected model version in
that model's selected provisioning recipe, including any version suffix. For
single-model runs, target and neighbor selectors must resolve to the same version.

For cross-model runs, or single-model runs with at least one requested endpoint,
the composer resolves a missing endpoint only when the selected charms expose
exactly one compatible pair. It rebuilds with that pair pinned and records the
resolved endpoints in the plan. If no pair or multiple pairs match, composition
is rejected. A single-model neighbor with no endpoints does not imply an
integration.

The optional downgrade revision is carried into the plan for each participant;
this contract does not discover historical revisions. Bundle references must be
resolved to bundle text by the caller before composition. Recorded-plan
execution and integration with the existing CLI remain future work.
