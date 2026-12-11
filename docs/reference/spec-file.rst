Spec file reference
===================

The spec file is a YAML document that describes the models, applications, and
integrations you want bundle builder X to solve. The builder reads this file,
fetches charm metadata from Charmhub, and produces a bundle for each model.
The Python ``Bundle`` reports ``k8s_api``, ``lxd_api``, ``o7k_api``, and
``s3_api`` when selected charms or their dependencies declare those requirements.
A false flag means no requirement was declared, not that the service is forbidden.
The builder checks assumptions and overrides but cannot infer undeclared requirements
or guarantee that a charm without substrate assumptions works on every substrate.

Structure
---------

.. code-block:: yaml

   models:
     - name: my-model
       k8s-api: true
       s3-api: true
       arch: amd64
       juju: 3.6.29
       controller: my-controller  # optional
       admin: admin               # optional
       applications:
         app-name:
           charm: charm-name
           channel: latest/stable # optional, overrides default channel
           revision: 42           # optional, pin to a specific revision
           base: ubuntu@22.04     # optional, pin to a specific base
       integrations:
         # Local integration (same model)
         - application: app-a
           endpoint: database
           remote_application: app-b
           remote_endpoint: db

         # Cross-model integration (in-spec)
         - application: app-a
           endpoint: certificates
           remote_application: vault
           remote_endpoint: vault-pki
           remote_model: pki-infra        # must match another model's name
           offer_name: vault-pki-offer    # optional if url is omitted; required (and must match
                                           # the offer name embedded in url) if url is set

         # Cross-model integration (external)
         - application: app-a
           endpoint: certificates
           remote_application: vault
           remote_endpoint: vault-pki
           remote_model: external-pki
           url: prod-k8s:admin/external-pki.vault-offer

Fields
------

Model
~~~~~

.. list-table::
   :header-rows: 1
   :widths: 15 10 12 63

   * - Field
     - Required
     - Default
     - Description
   * - ``name``
     - yes
     - --
     - Unique name for the model. Used in output filenames and CMR references.
   * - ``arch``
     - no
     - ``amd64``
     - Target architecture.
   * - ``juju``
     - no
     - ``3/stable``
     - Juju version or snap channel.
   * - ``features``
     - no
     - --
     - Legacy offered Juju assumption names. Do not combine with the capability
       flags. Retained for callers offering other Juju assumptions.
   * - ``k8s-api``, ``lxd-api``, ``o7k-api``, ``s3-api``
     - no
     - --
     - Boolean capabilities offered to this model. If any flag is specified,
       exactly one substrate flag must be true. They cannot be combined with
       ``features``. One substrate must be selected through flags or legacy features.
   * - ``controller``
     - no
     - --
     - Controller name (metadata only, not used by the solver).
   * - ``admin``
     - no
     - ``admin``
     - Admin user (metadata only).
   * - ``applications``
     - yes
     - --
     - Map of application name to app spec.
   * - ``integrations``
     - no
     - ``[]``
     - List of explicit integrations.

When exporting a Python ``ModelSpec``, use ``by_alias=True`` for YAML-style
hyphenated capability names. The legacy ``Bundle.required_features`` remains
available for callers that report other Juju assumption names.
The former ``platform`` input is no longer accepted: replace ``kubernetes`` with
``k8s-api: true`` and choose ``lxd-api`` or ``o7k-api`` explicitly for a machine
model. The suite's legacy platform options continue to be adapted separately.

Application
~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 15 10 12 63

   * - Field
     - Required
     - Default
     - Description
   * - ``charm``
     - yes
     - --
     - Charmhub charm name.
   * - ``channel``
     - no
     - --
     - Channel override (e.g. ``14/stable``).
   * - ``revision``
     - no
     - --
     - Pin to a specific revision.
   * - ``base``
     - no
     - --
     - Pin to a specific base (e.g. ``ubuntu@22.04``).

Integration
~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 20 10 25 45

   * - Field
     - Required
     - Default
     - Description
   * - ``application``
     - yes
     - --
     - Local application name (must exist in this model's ``applications``).
   * - ``endpoint``
     - yes
     - --
     - Endpoint name on the local application.
   * - ``remote_application``
     - yes
     - --
     - Remote application name.
   * - ``remote_endpoint``
     - yes
     - --
     - Endpoint name on the remote application.
   * - ``remote_model``
     - no
     - --
     - If set, this is a cross-model integration.
   * - ``remote_controller``
     - no
     - --
     - Controller hosting the remote model. When set, the remote model is identified as ``remote_controller/remote_model`` in the domain.
   * - ``offer_name``
     - conditional
     - synthesized (see below)
     - CMR offer name. Required for in-spec CMRs that also set ``url`` (and must match the
       offer name embedded in ``url``); otherwise optional. If omitted for an in-spec CMR,
       Bundle Builder X reuses any explicit ``offer_name`` already declared by another active
       cross-model integration between the same provider/requirer charm pair; only if the pair
       has no declared name does it synthesize
       ``<providing_charm>-<providing_endpoint>-<interface>-offer``, with every underscore in
       those three components replaced by a hyphen. If omitted for an external CMR, it
       defaults to ``<remote_application>-offer``.
   * - ``url``
     - no
     - --
     - Required for external CMRs (model not in this spec).

Validation rules
----------------

The spec is validated on load. The following rules are enforced:

- At least one model must be defined.
- Every model must have a unique, non-empty name.
- Every model must have at least one application.
- Application names within a model must be unique (enforced by YAML map keys).
- Local integrations must reference applications defined in the same model.
- Cross-model integrations where ``remote_model`` matches another model in the spec
  must reference an application that exists in that remote model.
- Duplicate local integrations (same pair of app:endpoint) are rejected.
- Duplicate cross-model integrations (same local app, endpoint, remote model,
  remote app, remote endpoint) are rejected.
- A cross-model integration cannot target the current model.
- An in-spec cross-model integration that sets ``url`` must also set ``offer_name``,
  and the two must agree: ``offer_name`` must equal the offer name embedded in ``url``
  (the segment after the last ``.``).
- Cross-model integrations that declare an explicit ``url`` -- whether in-spec or
  external -- must agree on ``offer_name`` for any two integrations that declare the
  exact same ``url`` (they consume the same offer), and conversely must not resolve to
  the same ``offer_name`` while declaring different ``url`` values (a single remote
  application may legitimately expose multiple distinct offers, but Bundle Builder X
  keys each requiring model's emitted SAAS entries by ``offer_name`` alone, so reusing a
  name across different urls would silently make one relation consume the wrong offer).
  An external CMR that omits ``offer_name`` defaults to ``<remote_application>-offer``
  for this comparison. In-spec CMRs that omit ``url`` are not covered by this
  spec-validation-time check -- this includes both an in-spec CMR that omits
  ``offer_name`` too (whose name is only resolved once Bundle Builder X selects a
  charm-pair anchor at build time) and one that declares ``offer_name`` explicitly
  without a ``url`` (whose declared name is retained, but not yet checked against
  other CMRs here since this check is keyed by ``url``) -- see below.
- After Bundle Builder X resolves every cross-model integration's offer_name and url
  (including in-spec CMRs that omitted both and rely on synthesis), the same
  bidirectional agreement rule is re-checked once more for the fully-resolved values in
  each requiring model. This catches cases the spec-validation-time check above cannot
  see -- for example, two different instances of the same provider charm, endpoint, and
  interface each synthesizing the same default offer_name while pointing at different
  provider models -- and rejects the build rather than silently emitting a bundle with
  one relation consuming the wrong offer.

Minimal example
---------------

.. code-block:: yaml

   models:
     - name: my-app
       features: [k8s-api, s3-api]
       arch: amd64
       juju: 3.6.29
       applications:
         pg:
           charm: postgresql-k8s

This produces a single-model bundle containing PostgreSQL with all auto-discovered
dependencies resolved.
