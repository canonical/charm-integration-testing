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

   models:
     - name: my-app
       platform: kubernetes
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
----------------------------------------

Set ``local_charm`` on an application to the path of a packed ``.charm`` file.
The builder reads its metadata, configuration schema, and runtime bases directly
from the archive. For example:

.. code-block:: yaml

   models:
     - name: local-test
       platform: kubernetes
       arch: amd64
       juju: '3.6.30'
       applications:
         target:
           charm: my-charm
           local_charm: /absolute/path/my-charm.charm
           channel: 8.4/stable
           local_resources:
             workload-image: registry.example/my-charm:test

Use the name from ``metadata.yaml`` in the artifact for ``charm``. The channel
and revision supply compatibility context for overrides and solver constraints;
they do not identify a published version of the artifact. An omitted revision
defaults to ``0``. An omitted channel uses the configured override default, or
the existing published-release default selection for the requested base and
architecture. If Charmhub reports that the charm name is not found, the channel
defaults to ``latest/stable`` for compatibility rules only; this does not imply
that a published release exists. Other release-selection failures still require
an explicit channel, and HTTP authentication or server errors are not ignored.

The exported application uses the absolute path to the artifact and omits channel and
revision. Keep the artifact available at that path. Required resources must have
values from ``local_resources`` or the applicable overrides. The solver cannot
replace the local artifact with a published release to satisfy a constraint.
Use ``./``, ``../``, ``~/`` or an absolute path for file resources. These paths
are saved as absolute paths when exporting the bundle, so changing the working
directory when resuming does not select a different file. Image references and
published resource revision values are preserved.

Existing revision-equality constraints still apply. For example, MongoDB's
sharding and config-server integrations require matching peer revisions as well
as matching tracks and risks. The local default of ``0`` cannot satisfy a match
with a published peer at a different revision. Supply the intended compatibility
revision explicitly using ``revision`` or ``--target-revision`` when appropriate.
This does not change the artifact or the revision assigned by Juju, and a
successful bundle build does not establish runtime compatibility.

For test-suite bundle generation, use ``--target-charm-file`` with the existing
``--target-charm``, ``--target-channel``, and ``--target-revision`` options.
Supply resource values with repeated ``--target-resource NAME=VALUE`` options.
The generated bundle uses the existing deployment path. Local target metadata
is reused for post-deployment checks when Juju reports a local origin; the
observed Juju revision remains separate from the compatibility revision.
For a local target, the refresh cycle uses ``--target-downgrade-revision`` as
the published comparison revision. If omitted, it resolves the release on the
compatibility channel for the target base and architecture. If no compatible
published release exists, the cycle is skipped.

The return refresh uses the original artifact and its bundle resources, and
waits for local origin rather than assuming Juju assigns revision ``0``.

When the test suite writes a local target bundle, it also writes
``<bundle-stem>.local-charm.json`` beside it. Keep both files and the original
artifact when resuming with ``--target-bundle`` and ``--current-state``.
The context file preserves the selected compatibility channel, revision, base
and architecture, so resume does not resolve a new default channel. Resources
come from the saved bundle. Missing artifacts or context, and mismatched paths,
bases or architectures, fail instead of falling back to a published charm.
Keep the artifact unchanged between runs. Resume does not require repeating
``--target-charm-file``, ``--target-channel`` or ``--target-revision``.

Source-based checks read the source URL and packed ``version`` from the original
local artifact instead of downloading a published revision. They retain the existing
requirement for an HTTPS Git repository and a clean, retrievable source revision;
uncommitted local source changes are not reconstructed from the packed charm.
The checked-out repository must contain the charm metadata at its root;
selecting a charm subdirectory in a monorepo is not supported. Missing source
provenance fails source-based checks even if the artifact can be deployed.
Execution metadata records Juju-assigned local revisions under
``charm:<name>:local_revision`` and the origin under ``charm:<name>:origin``.
The existing ``charm:<name>:revision`` key records only published revisions.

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
