Suite spec
==========

``test_suite.spec.Spec`` represents unresolved suite intent. It is not yet wired
to the existing test-suite CLI or a planner.

The version 1 document identifies a target charm and optionally a neighbor,
their release and endpoint selectors, model architecture, Juju version or
channel, and named model capability requirements. ``topology`` defaults to
``single-model``; ``cross-model`` and ``cross-controller`` require a neighbor.
Each participant's ``requires`` list accepts ``k8s``, ``lxd``, ``openstack``,
and ``s3``; every listed capability is required, and omission adds no
requirement. These describe test needs, not offered infrastructure or Juju
assumptions. Neighbor requirements remain valid in a single-model run.

The future planner combines test requirements with executor, provisioner, and
cleanup requirements per model, including both participants for a shared
model. It checks that each required capability is offered, passes required
ones to the builder as ``required``, other offered capabilities as ``optional``,
and omits unavailable ones. The builder alone translates names to Juju
assumptions and returns the selected configuration with the bundle. This
contract does not implement that planner.

.. code-block:: yaml

   target:
     charm: example
     requires: [k8s, s3]
   neighbor:
     charm: neighbor
     requires: [lxd]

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
