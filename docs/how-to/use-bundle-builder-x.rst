Use bundle builder X
====================

Bundle builder X generates Juju-compatible bundles from a YAML spec file.
It fetches charm metadata from Charmhub, applies local overrides, and uses
a Z3 constraint solver to produce minimal, valid bundles.

Prerequisites
-------------

Complete the `repository setup
<https://github.com/canonical/charm-integration-testing#getting-started>`_
or use the development sandbox. Run the bundle-builder task from the repository
root::

    mise run bundle:build-x -- --help

Writing a spec file
-------------------

Create a YAML file describing your models and the applications you want in each
one. See :doc:`/reference/spec-file` for the full format. A minimal example:

.. code-block:: yaml

   version: 2
   models:
     - name: my-app
       juju: '3.6.30'
       k8s: required
       applications:
         db:
           charm: postgresql-k8s
         app:
           charm: kratos

The builder auto-discovers required integrations and pulls in additional charms
as needed.

Running the CLI
---------------

.. code-block:: bash

   mise run bundle:build-x -- \
       --spec my-spec.yaml \
       --output-bundles output/ \
       --output-mermaid output/diagram.md \
       --log-level INFO

Arguments:

``--spec`` (required)
    Path to the spec YAML file.

``--overrides``
    Path to a directory of per-charm YAML files. Each file is named
    ``<charm-name>.yaml`` and may contain endpoint overrides, constraints,
    proxy declarations, config defaults, and resource values.

    Example override file with resources:

    .. code-block:: yaml

       overrides:
         - configs:
             namespace: [my-namespace]
             queue: [my-queue]
           resources:
             my-image: [ghcr.io/canonical/my-image:v1.0]
           constraints:
             - 'set(config[namespace]) and set(config[queue])'
             - 'set(resource[my-image])'

``--output-bundles``
    Directory to write per-model bundle YAML files. One file per model,
    named ``<model-name>.yaml``.

``--output-mermaid``
    File path for a Mermaid diagram of the solution. If the path ends in
    ``.md``, the diagram is wrapped in a Markdown fenced code block.

``--output-timeline``
    File path for a Mermaid Gantt chart of build timing. Useful for
    profiling slow solves.

``--log-level``
    One of ``DEBUG``, ``INFO``, ``WARNING``, ``ERROR``, ``CRITICAL``.
    Default is ``INFO``.

Reading the output
------------------

Each model produces a standard Juju bundle YAML:

.. code-block:: yaml

   bundle: kubernetes
   applications:
     postgresql-k8s:
       charm: postgresql-k8s
       channel: 14/stable
       revision: 495
       scale: 1
       base: ubuntu@22.04
     temporal-worker-k8s:
       charm: temporal-worker-k8s
       channel: 1/stable
       revision: 12
       scale: 1
       base: ubuntu@22.04
       options:
         namespace: my-namespace
         queue: my-queue
       resources:
         temporal-worker-image: ghcr.io/canonical/my-image:v1.0
   relations:
     - - kratos:pg-database
       - postgresql-k8s:database

The Mermaid output shows all models, their applications, and the integrations
between them, including cross-model relations.

Generate a bundle with a local charm
------------------------------------

Set ``local_charm`` to the path of a packed ``.charm`` file. The builder reads
the charm's metadata, configuration and bases from the file, so ``charm`` must
match the name in its ``metadata.yaml``:

.. code-block:: yaml

   version: 2
   models:
     - name: local-test
       k8s: required
       arch: amd64
       juju: '3.6.30'
       applications:
         target:
           charm: my-charm
           local_charm: /absolute/path/my-charm.charm
           channel: 8.4/stable
           local_resources:
             workload-image: registry.example/my-charm:test

``channel`` and ``revision`` are used only to select overrides and evaluate
constraints; they do not refer to a published release. If omitted, ``revision``
is ``0`` and ``channel`` is chosen as for a published charm, or
``latest/stable`` if the charm is not on Charmhub. If the channel cannot be
resolved for another reason, set ``channel`` explicitly.

Give every required resource a value in ``local_resources`` or an override file.
The exported bundle uses absolute paths for the charm and file resources,
preserves OCI image references, and omits the local charm's channel and revision.
Keep these files in place until you deploy.

Revision-equality constraints still apply. For example, MongoDB's sharding and
config-server integrations require matching peer revisions. Set ``revision`` to
match the published peer when needed; Juju still assigns its own local revision.
The solver never replaces the local artifact with a published charm.

To run the integration suite with a local artifact, see :ref:`test-local-charm`.

Using the Python API
--------------------

You can also drive the builder programmatically:

.. code-block:: python

   from bundle_builder_x.spec import SpecFile
   from bundle_builder_x.charmhub import CharmhubClient
   from bundle_builder_x.overrides import OverridesClient
   from bundle_builder_x.bundle_builder import BundleBuilder

   spec = SpecFile.load("my-spec.yaml")
   overrides = OverridesClient(overrides="static/charm-overrides")
   charmhub = CharmhubClient(overrides_client=overrides)
   builder = BundleBuilder(charmhub_client=charmhub)

   solution = builder.build(spec)

   for bundle in solution.bundles:
       print(bundle.export())

Handling failures
~~~~~~~~~~~~~~~~~

If the solver cannot produce a valid bundle, ``BundleBuilder.build()`` raises
``UncompletableBundleError``. Its immutable ``diagnostics`` tuple contains every
non-redundant structured reason the bundle could not be completed. Diagnostic
types cover unfulfilled endpoints, feature mismatches, unresolved applications
and integrations, required-application release failures, and internal solver or
optimization failures:

.. code-block:: python

   from bundle_builder_x import ApplicationReleaseDiagnostic, UncompletableBundleError

   try:
       solution = builder.build(spec)
   except UncompletableBundleError as e:
       print(e)
       for diagnostic in e.diagnostics:
           print(f"  {diagnostic.description}")
           if isinstance(diagnostic, ApplicationReleaseDiagnostic):
               print(f"    release rejection: {diagnostic.error}")
