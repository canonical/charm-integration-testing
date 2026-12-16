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

``test_suite.environment.Environment`` describes concrete target and optional
neighbor controller and model names. Cloud names may be supplied when known.
Juju data and per-model kubeconfig values are references in ``file:`` or
``env:`` form, not credential contents. The contract does not resolve those
references or connect to a controller.
