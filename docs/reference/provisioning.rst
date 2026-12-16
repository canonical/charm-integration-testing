Provisioning planning contracts
===============================

The ``charm-provisioner`` distribution owns provisioning recipes. Its
``charm_provisioner.models`` module depends only on Pydantic, not pytest, the
suite planner, or infrastructure clients. It validates data without reading
credentials, contacting services, or creating resources.

These contracts do not replace the existing environment catalogue or
``setup-cloud`` action. Runtime provisioning and the suite-owned
``environment.yaml`` connection contract are separate work.

Recipes
-------

``EnvironmentRecipe`` validates a catalogue environment's nested
``provisioning`` mapping. Catalogue executor selection, environment identity,
capacity, and topology are not recipe fields. The proposed suite calling
contract supplies runtime environment names and ``--target-environment`` /
``--neighbor-environment`` bindings; these are not provisioning-model fields.

``Provisioning`` validates both offered and selected ``provisioning.yaml``
documents using the same schema:

.. code-block:: yaml

   version: 1
   host:
     arch: amd64
   target:
     arch: amd64
     k8s:
       mode: local
     lxd:
       mode: local
     s3:
       mode: local
     juju:
       bootstrap-config: {}
       bootstrap-constraints: {}
       model-config:
         logging-config: DEBUG

``host`` and ``target`` are required. ``neighbor`` is an optional additional
environment recipe. Each environment requires its declared architecture and
may include ``k8s``, ``lxd``, ``openstack``, ``s3``, and ``juju``. Unknown fields,
unsupported versions, and incomplete service descriptions are rejected.

Local services use ``mode: local``. Remote Kubernetes requires a
``kubeconfig`` reference; other remote services require a ``config`` reference.
OpenStack supports remote mode only.

.. code-block:: yaml

   arch: amd64
   k8s:
     mode: remote
     kubeconfig: env:PROD_PS7_KUBECONFIG
   lxd:
     mode: remote
     config: file:/run/private/lxd.yaml

Private references have the form ``env:VARIABLE_NAME`` or ``file:PATH``.
Validation preserves references without resolving them or checking their
availability. Credential documents must not be embedded in recipes.
``bootstrap-config`` and ``model-config`` accept either a private reference
or a mapping of non-secret scalar settings. ``bootstrap-constraints`` is a
scalar mapping. Protect saved recipes and their referenced files; schema
validation is not a secret scanner.

The caller loads YAML and passes the resulting mapping to
``Provisioning.model_validate()`` or ``EnvironmentRecipe.model_validate()``.
Export YAML-facing data with
``model_dump(mode="json", by_alias=True, exclude_none=True)``.

Selecting provisioning
-----------------------

Selected provisioning retains the offered recipe's structure. A composer
may remove a role or service only after proving it unused, retaining explicit
requests and execution, provisioning, and cleanup prerequisites. This package
does not make those suite-domain decisions.

Validate the selected mapping again with ``Provisioning.model_validate()``.
It is a recipe, not runtime access: cloud registration names, controller
connections, and resolved credentials do not belong in it.

Capability projection
---------------------

``charm_provisioner.capabilities.project_capabilities(recipe)`` returns one
environment's declared architecture and an immutable feature set. ``k8s``,
``lxd``, ``openstack``, and ``s3`` map respectively to ``k8s-api``, ``lxd-api``,
``o7k-api``, and ``s3-api``. Local and remote service recipes offer the same
feature. Missing services offer nothing; no implicit dependencies are added.

Project each role's recipe separately. Projection does not combine target
and neighbor capabilities or decide whether they share infrastructure.
The result's JSON serialization sorts features for stable saved data.

This is declared capability projection, not evidence that a service is
reachable, that the host architecture matches, or that a deployment is
compatible. The suite planner decides compatibility and the caller remains
responsible for validating concrete runtime access.
