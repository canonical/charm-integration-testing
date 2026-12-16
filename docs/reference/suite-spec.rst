Suite spec
==========

``test_suite.spec.Spec`` represents unresolved suite intent. It is not yet wired
to the existing test-suite CLI or a planner.

The version 1 document identifies a target charm and optionally a neighbor,
their release and endpoint selectors, model architecture, Juju version or
channel, and requested API capabilities. ``topology`` defaults to
``single-model``; ``cross-model`` and ``cross-controller`` require a neighbor.
Capability flags describe requests, not available infrastructure: ``true`` requires
the capability; ``false`` or omission adds no requirement. Neighbor requests are
valid even in a single-model run.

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
not fixed target or neighbor slots. Each context identifies a controller and
optionally its cloud, Juju data and kubeconfig. Juju data and kubeconfig values
are ``file:`` or ``env:`` references, not credential contents:

.. code-block:: yaml

   version: 1
   environments:
     ps7-lxd:
       controller: lxd-controller
       juju_data: file:/private/juju
     ps7-k8s:
       controller: k8s-controller
       kubeconfig: env:KUBECONFIG

``test_suite.environment.bind_environments(plan, environment,
target_environment=..., neighbor_environment=...)`` returns a mapping from
logical model roles to contexts. A target binding is required; cross-model and
cross-controller plans also require a neighbor binding. Unknown names and a
neighbor binding for a single-model plan are rejected. A single-model neighbor
application uses the target model and needs no neighbor binding. Cross-model
roles can select the same context; they still represent distinct Juju models.
Cross-controller roles cannot select the same context.

The function validates data only. It does not resolve references, choose an
environment, create a model, or connect to a controller. Binding validation
must run before infrastructure mutation. Different context names do not prove
distinct controllers: a future cross-controller runner must resolve and verify
their actual controller identities before mutation, rejecting a shared
controller. Wiring these checks into a recorded-plan runner is future work;
the existing suite CLI is unchanged.
