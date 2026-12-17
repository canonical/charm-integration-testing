Spec file reference
===================

The spec file is a YAML document that describes the models, applications, and
integrations you want bundle builder X to solve. The builder reads this file,
fetches charm metadata from Charmhub, and produces a bundle for each model.
For version 2 inputs, the Python ``Bundle`` reports selected capabilities as
``k8s``, ``lxd``, ``openstack``, and ``s3`` booleans. Legacy inputs report a
``Bundle.features`` set instead. An unselected capability was not forbidden.
The builder checks declared assumptions and overrides; it cannot infer
undeclared requirements from charm metadata.
Unknown or unsupported Juju assumptions are not offered and must be satisfied
by another branch of the assumption expression for a build to succeed.

Charm overrides may use ``assumes`` to replace upstream assumptions, or
``assumes_add`` to add requirements without discarding them.

Structure
---------

.. code-block:: yaml

   version: 2
   models:
     - name: my-model
       arch: amd64                # default: amd64
       juju: 3.6.4                # concrete Juju version or snap channel
       k8s: required              # available and retained
       s3: optional               # available but removable
       integration_mode: none     # optional; build without relations or endpoint constraints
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

Version 2 accepts ``k8s``, ``lxd``, ``openstack``, and ``s3`` as named
capability decisions. Each is ``required`` or ``optional``; omission means
unavailable. The builder evaluates charm assumptions using the offered
capabilities and returns selected booleans on each ``Bundle``. A selected
``k8s`` renders a Kubernetes bundle; otherwise it renders a machine bundle.
``juju`` accepts a concrete version or snap channel. Channels resolve for the
model architecture once per build; the returned bundle records the version.
Version 2 rejects suffixed versions until their exact value can be preserved.
``integration_mode`` defaults to ``automatic``; ``none`` builds only the listed
applications and ignores endpoint requirements and endpoint-referencing charm
constraints. It cannot be combined with explicit integrations.

Unversioned input retains the version 1 defaults below. Use ``version: 2``
even when all capabilities are omitted: an unversioned spec can still default
to Kubernetes. Version 2 rejects the legacy ``platform``, ``features``, and
``assumes`` fields.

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
   * - ``platform``
     - no
     - ``kubernetes``
     - Legacy input used only when ``features`` is omitted.
   * - ``arch``
     - no
     - ``amd64``
     - Target architecture.
   * - ``juju``
     - no
     - ``3/stable``
     - Concrete Juju version or snap channel for version resolution.
   * - ``features``
     - no
     - --
     - Available presence-only features. ``k8s-api`` selects a Kubernetes
       bundle; without it the bundle is for a machine model. An empty list
       offers no API features. For compatibility, legacy lists may instead
       include exactly one of ``k8s-api``, ``lxd-api``, or ``o7k-api``, plus
       one ``arch=<architecture>`` and concrete ``juju=<version>``. These
       legacy values override the corresponding explicit fields.
   * - ``assumes``
     - no
     - ``[]``
     - Model requirements evaluated alongside the selected charms' assumptions.
       Entries can be feature names, Juju version comparisons, or nested
       ``all-of`` and ``any-of`` lists. Versioned API features are not supported.
       The selected features are returned on each built ``Bundle``; they are
       not included in its Juju bundle export. Callers must also retain
       explicit requests and provisioning prerequisites.
   * - ``controller``
     - no
     - --
     - Controller name (metadata only, not used by the solver).
   * - ``admin``
     - no
     - ``admin``
     - Admin user (metadata only).
   * - ``integration_mode``
     - no
     - ``automatic``
     - ``none`` disables automatic relation discovery and relation-dependent
       endpoint constraints. Explicit integrations must be absent.
   * - ``applications``
     - yes
     - --
     - Map of application name to app spec.
   * - ``integrations``
     - no
     - ``[]``
     - List of explicit integrations.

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
- Unknown model fields are rejected.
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
       features: [k8s-api]
       applications:
         pg:
           charm: postgresql-k8s

This produces a single-model bundle containing PostgreSQL with all auto-discovered
dependencies resolved.
