Provisioning planning contracts
===============================

The ``environment-provisioner`` distribution owns provisioning recipes. Its
``environment_provisioner.models`` module depends only on Pydantic, not pytest, the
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

Translation of declared recipe properties into bundle-builder inputs belongs
to the planner, not this package.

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

For each model role, ``juju.version`` can record the concrete model/agent
version selected by planning, for example ``3.6.21`` or ``4.1.0-beta1-c7c73d7``.
The field is optional in the shared recipe schema, including offered recipes;
when present, it requires a major, minor and patch version, not a channel.
Suffixes are preserved. Selected-plan execution must require this field for each
model and enforce the recorded version. This package only validates the
document; runtime enforcement is not implemented.

Validate the selected mapping again with ``Provisioning.model_validate()``.
It is a recipe, not runtime access: cloud registration names, controller
connections, and resolved credentials do not belong in it.
