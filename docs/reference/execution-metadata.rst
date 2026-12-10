Execution Metadata
==================

Execution metadata are arbitrary attributes automatically collected during test execution and written to JUnit XML reports as test suite properties. These properties provide rich context about test runs, including charm versions, warnings, and failure details.

Overview
--------

The ``execution_metadata`` fixture is available in all tests and provides an ``add(category, value)`` function. Metadata is collected throughout test execution and written to JUnit properties, with one property per unique value recorded by each test. A category appears as a repeated property name, within a test and across tests.

The fixture prefixes every category with ``charm_qa:`` when writing the JUnit property, for example ``charm_qa:charm``. Categories on this page are shown without the prefix.

Normalization
-------------

Many metadata values are automatically normalized to ensure consistency across test runs. Normalization removes variable data like timestamps, IP addresses, UUIDs, and numeric sequences, replacing them with placeholder tokens. This makes metadata suitable for aggregation and analysis across multiple test executions.

The ``normalize_string()`` function applies these transformations:

- **Kubernetes pod names**: ``pod=<podName>_<namespace>(<uid>)`` → ``pod=<POD>``
- **UUIDs**: ``a1b2c3d4-e5f6-...`` → ``<UUID>``
- **Temporary file paths**: ``/tmp5d7rg3qj`` → ``/tmp<TEMP>``
- **MinIO probe URLs**: ``probe-bsign-a1b2c3`` → ``probe-bsign-<NONCE>``
- **OCI image digests**: ``sha256:a1b2c3...`` → ``sha256:<DIGEST>``
- **IP addresses**: IPv4 (``192.168.1.1``) and IPv6 (``2001:db8::1``) → ``<IP>``
- **Timestamps**: ISO 8601, dates, times → ``<TIMESTAMP>``
- **Container names**: ``container=katib-controller`` → ``container=<CONTAINER>``
- **Hook failure app/endpoint**: ``hook failed: "install" for app:endpoint`` → ``hook failed: "install" for <APP>:<ENDPOINT>``
- **Relation version errors**: ``versions not found for apps: app-name`` → ``versions not found for apps: <APP>``
- **Juju Charmhub refresh errors**: Bundle deployment errors omit the charm or bundle name and resolution context before the refresh request, so the endpoint and failure reason survive truncation (for example, ``ERROR cannot deploy bundle: Post "https://api.charmhub.io/vXXX/charms/refresh": EOF``).
- **Kubernetes service accounts**: ``system:serviceaccount:namespace:sa-name`` → ``system:serviceaccount:<NAMESPACE>:<SA>``
- **Forbidden secret errors**: ``secrets "t0jekcfse9ecf9rtmgeg-1" is forbidden`` → ``secrets "<SECRET>" is forbidden``; ``in the namespace "ns"`` → ``in the namespace "<NAMESPACE>"``
- **Kubernetes cluster DNS names**: ``service.namespace.svc.cluster.local`` → ``<SERVICE>.<NAMESPACE>.svc.cluster.local``
- **Numeric sequences**: ``12345`` → ``XXX`` (excludes technical terms like ``k8s``, ``s3``)
- **Truncation**: Values longer than 150 characters are truncated with ``...``

The ``normalize_string_multiline()`` function extends this to multi-line strings by applying ``normalize_string()`` to each line individually, and returns a list of normalized strings.

See ``charm_integration_testing/utils/normalization.py`` for implementation details.

Collected Metadata Categories
------------------------------

The following tables document all execution metadata categories that are automatically collected by the test framework.

Juju Information
~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 40 15 20

   * - Category
     - Description
     - Normalized
     - Example Value
   * - ``juju:version``
     - Version of the Juju controller. Collected automatically during test execution.
     - No
     - ``3.5.0``

Charm Information
~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 40 15 20

   * - Category
     - Description
     - Normalized
     - Example Value
   * - ``charm``
     - Name of each charm deployed in the test model. Collected at start and end of test.
     - No
     - ``postgresql``
   * - ``charm:<name>:revision``
     - Revision number for a specific charm. Dynamic category based on charm name (e.g., ``charm:postgresql:revision``). Collected at start and end of test.
     - No
     - ``123``
   * - ``charm:<name>:track``
     - Channel track for a specific charm (e.g., ``charm:postgresql:track``). Only collected when channel information is available from Juju status and the channel has an explicit track set.
     - No
     - ``14``
   * - ``charm:<name>:risk``
     - Channel risk for a specific charm (e.g., ``charm:postgresql:risk``). Only collected when channel information is available from Juju status.
     - No
     - ``stable``

Integration Information
~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 40 15 20

   * - Category
     - Description
     - Normalized
     - Example Value
   * - ``integration``
     - Integrations between charms involved in the test model, including cross-model relations (CMRs) where one side is a remote SAAS entry backed by a consumed offer. Each integration is recorded in the format ``<provider>:<provider_endpoint>/<interface>/<requirer>:<requirer_endpoint>``. Collected at start and end of test. Peer integrations are automatically excluded. For CMRs, the remote side's charm is resolved by checking the offering model's status, so it is recorded identically to a same-model integration (i.e. by charm name, not by the offer URL). Offer URLs embed randomly generated controller/model names and are never used for this value, since that would make it unique per run and useless for matching. If the offering model can't be reached to resolve the charm, the offer's local alias is recorded instead, in the form ``offer:<alias>:<endpoint>``.
     - No
     - ``postgresql:db/postgresql/app:database``

Pipeline Information
~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 40 15 20

   * - Category
     - Description
     - Normalized
     - Example Value
   * - ``pipeline:ref``
     - Git commit hash (short) of the repository at test execution time. Collected from the current git HEAD.
     - No
     - ``e484374``
   * - ``pipeline:tag``
     - Git tag pointing to the current commit, if one exists. Only collected when the commit has an exact tag match.
     - No
     - ``v1.2.3``
   * - ``pipeline:workflow_hash``
     - Git hash of the ``.github/workflows/charm-testing.yaml`` workflow file. Provides version tracking of the testing pipeline itself.
     - No
     - ``a1b2c3d4e5f6...``

Warning Information
~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 40 15 20

   * - Category
     - Description
     - Normalized
     - Example Value
   * - ``warning:message``
     - Warning messages emitted during test execution. Captures all Python warnings. Format: ``<WarningCategory>: <message>``
     - Yes
     - ``UserWarning: Deprecated function``

Failure Information
~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 40 15 20

   * - Category
     - Description
     - Normalized
     - Example Value
   * - ``failure:message``
     - Failure message when a test fails. Contains the error message from failed tests.
     - Yes
     - ``AssertionError: Expected 'active'``
   * - ``failure:charm``
     - Name of a charm involved in a Juju wait timeout failure. Recorded for every noncompliant application, unit, or unit agent so failures can be filtered by charm regardless of the specific status value.
     - No
     - ``postgresql``
   * - ``failure:charm:<name>:status``
     - Status information for a specific charm when a test times out waiting for Juju. Format: ``application:<status>:<message>``, ``unit:<status>:<message>``, or ``unit_agent:<status>:<message>``. The message portion is normalized.
     - Partial
     - ``application:blocked:Init failed``
   * - ``failure:migration:status``
     - The source controller's latest migration status (``juju show-model``) when waiting for a model migration times out. ``not reported by source controller`` when no status is available or the lookup fails.
     - Yes
     - ``aborted, removing model from target controller: model data transfer failed, failed to migrate binaries: ...``
   * - ``failure:migration:cause``
     - Each ``: ``-separated component of the source migration status, or ``migration status lookup failed: <error>`` if the lookup fails. Not recorded when no status or lookup error is available.
     - Yes
     - ``model <UUID> has been removed``
   * - ``failure:cli:cmd``
     - The command that failed when a test fails due to a CLI error. Contains the command string.
     - Yes
     - ``juju deploy postgresql``
   * - ``failure:cli:return_code``
     - The return code from a failed command.
     - No
     - ``1``
   * - ``failure:cli:stdout``
     - Standard output from a failed command. Only recorded when stdout is present.
     - Yes, multi-line normalized
     - ``Error: unit not found``
   * - ``failure:cli:stderr``
     - Standard error from a failed command. Only recorded when stderr is present.
     - Yes, multi-line normalized
     - ``ERROR connection refused``
   * - ``failure:validator:interface:<interface>``
     - Validation result status for a specific interface when a test fails validation. Dynamic category based on interface name (e.g., ``failure:validator:interface:postgresql_client``). Value is ``FAIL`` or ``ERROR``.
     - No
     - ``FAIL``
   * - ``failure:validator:interface:<interface>:check``
     - Details of a specific failed validation check for an interface. Format: ``<check_name>: <message>``. Multiple values may be recorded per interface.
     - Yes
     - ``connect: could not connect to server``
   * - ``failure:validator:interface:<interface>:error``
     - Error string from a validation result with status ``ERROR``. Only recorded when ``ValidationResult.error`` is set.
     - Yes
     - ``Unexpected exception during validation``
   * - ``failure:build_bundle:unresolved_application``
     - An application whose declared charm could not be resolved to exactly one charm during bundle building. Collected when ``UncompletableBundleError`` is raised. Value is the charm name (not the generic application name from the spec). Multiple values may be recorded.
     - No
     - ``kafka``
   * - ``failure:build_bundle:release_resolution``
     - Stable failure kind for a required charm release that could not be resolved. If the failure does not match a more specific classification, the kind is recorded as ``release_not_found``. Additional fixed categories under ``failure:build_bundle:release_resolution:<dimension>`` record only relevant dimensions, such as ``charm``, ``requested_platform``, ``supported_platform``, ``requirement``, ``requested_base``, ``supported_base``, ``requested_architecture``, ``supported_architecture``, ``channel``, ``track``, ``revision``, and ``error_code``. Values are atomic so attachment rules can match them directly. Application aliases, model names, and free-form server messages are excluded. Aggregate track searches emit metadata from their unique leaf failures.
     - No
     - ``platform_mismatch``
   * - ``failure:build_bundle:release_resolution:charm``
     - Charm name associated with a release-resolution failure. Unlike an application alias, this remains stable across equivalent specs.
     - No
     - ``aodh``
   * - ``failure:build_bundle:release_resolution:<dimension>``
     - Atomic value for a relevant release-resolution dimension. A failure can emit multiple entries for plural dimensions, such as supported platforms or unmet ``assumes`` requirements.
     - No
     - ``machine``
   * - ``failure:build_bundle:unresolved_integration``
     - A user-specified integration whose named endpoint(s) could not be mapped to any charm integration, most commonly because the endpoint no longer exists on the resolved charm (e.g. renamed/removed upstream). Collected when ``UncompletableBundleError`` is raised. Format: ``<charm>:<endpoint_name>/<charm>:<endpoint_name>``, using charm names (not the generic application names from the spec). Multiple values may be recorded.
     - No
     - ``easyrsa:client/kafka:trusted-certificate``
   * - ``failure:build_bundle:unfulfilled_endpoint``
     - An application endpoint that could not be fulfilled during bundle building. Collected when ``UncompletableBundleError`` is raised. Format: ``<charm>:<endpoint_name>``. Multiple values may be recorded.
     - No
     - ``postgresql:db``
   * - ``failure:build_bundle:unfulfilled_interface``
     - Interface name for an unfulfilled application endpoint. Collected when ``UncompletableBundleError`` is raised. Multiple values may be recorded.
     - No
     - ``postgresql_client``
   * - ``failure:build_bundle:feature_mismatch``
     - Two integrated endpoints declared incompatible ``features:`` tags (see :doc:`constraint-dsl`). Format: ``<requires charm>:<requires endpoint>/<provides charm>:<provides endpoint>``. Multiple values may be recorded.
     - No
     - ``katib-controller:k8s-service-info/kfp-viz:kfp-viz``
   * - ``failure:build_bundle:feature_mismatch:feature``
     - The feature name that could not be reconciled. Collected alongside ``failure:build_bundle:feature_mismatch``. Multiple values may be recorded.
     - No
     - ``katib-service``
   * - ``failure:build_bundle:peer_channel_mismatch``
     - An endpoint requires its integration peer to be on a specific track/risk/channel/revision that the resolved peer does not satisfy. Format: ``<charm>:<endpoint>/<peer charm>``. Multiple values may be recorded.
     - No
     - ``kfp-persistence:kfp-api/kfp-viz``
   * - ``failure:build_bundle:peer_channel_mismatch:required_track``
     - Required track for the peer charm. Collected alongside ``failure:build_bundle:peer_channel_mismatch`` only when set.
     - No
     - ``2.15``
   * - ``failure:build_bundle:peer_channel_mismatch:required_risk``
     - Required risk for the peer charm. Collected alongside ``failure:build_bundle:peer_channel_mismatch`` only when set.
     - No
     - ``edge``
   * - ``failure:build_bundle:peer_channel_mismatch:required_channel``
     - Required full channel for the peer charm. Collected alongside ``failure:build_bundle:peer_channel_mismatch`` only when set.
     - No
     - ``2.15/edge``
   * - ``failure:build_bundle:peer_channel_mismatch:required_revision``
     - Required revision for the peer charm. Collected alongside ``failure:build_bundle:peer_channel_mismatch`` only when set.
     - No
     - ``42``
   * - ``failure:build_bundle:subordinate_base_mismatch``
     - A subordinate charm's endpoint requires the same base as its principal, but the resolved bases differ. Format: ``<subordinate charm>:<endpoint>/<principal charm>:<endpoint>``. Multiple values may be recorded.
     - No
     - ``nrpe:general-info/postgresql:juju-info``
   * - ``failure:build_bundle:subordinate_base_mismatch:subordinate_base``
     - Base resolved for the subordinate charm. Collected alongside ``failure:build_bundle:subordinate_base_mismatch``.
     - No
     - ``ubuntu@22.04``
   * - ``failure:build_bundle:subordinate_base_mismatch:principal_base``
     - Base resolved for the principal charm. Collected alongside ``failure:build_bundle:subordinate_base_mismatch``.
     - No
     - ``ubuntu@24.04``
   * - ``resource_discrepancy:<resource_type>:<qualifier>``
     - A Kubernetes resource discrepancy detected between two visits to the same scheduler state. Collected when ``ResourceDiscrepancyError`` is raised. ``<resource_type>`` identifies the tracked resource (e.g. ``pvc``) and ``<qualifier>`` is the drift kind: the generic presence kinds ``missing`` or ``extra``, or a resource-specific modification kind (e.g. ``resized``, ``image_changed``, ``scaled``, ``keys_changed``). Run-specific context is carried in the value as ``state=<state> controller=<controller> model=<model> <resource_type>=<name>`` followed by the resource's attributes: whole for presence kinds, or only the changed attributes as ``key=old->new`` for modification kinds. The controller is included because model names are only unique within a controller. Multiple values may be recorded. See :doc:`../explanation/resource-tracking`.
     - Yes
     - ``state=deployed controller=<controller> model=<model> pvc=<name> requested_storage=1Gi->2Gi``

Skip Information
~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 25 40 15 20

   * - Category
     - Description
     - Normalized
     - Example Value
   * - ``skipped:message``
     - Message explaining why a test was skipped. Captured when tests are skipped or marked as xfail.
     - Yes
     - ``Model not idle after XXXs``

Using Execution Metadata
-------------------------

Automatic Collection
~~~~~~~~~~~~~~~~~~~~

Most metadata is collected automatically through pytest fixtures. You don't need to do anything special to get charm information, warnings, failures, or skip data.

Manual Collection
~~~~~~~~~~~~~~~~~

Tests can also add custom execution metadata using the ``execution_metadata`` fixture:

.. code-block:: python

    def test_custom_metadata(execution_metadata):
        # Record custom metadata
        execution_metadata("custom:category", "custom-value")
        execution_metadata("operation", "backup")
        execution_metadata("operation", "restore")
        
        # The fixture handles deduplication automatically
        execution_metadata("operation", "backup")  # Won't create duplicate

Accessing Metadata
~~~~~~~~~~~~~~~~~~

Execution metadata is written to JUnit XML files as properties:

.. code-block:: xml

    <testsuite name="pytest">
        <properties>
            <property name="charm_qa:charm" value="postgresql"/>
            <property name="charm_qa:charm" value="vault"/>
            <property name="charm_qa:charm:postgresql:revision" value="123"/>
            <property name="charm_qa:integration" value="postgresql:db/postgresql/app:database"/>
            <property name="charm_qa:warning:message" value="DeprecationWarning: ..."/>
        </properties>
    </testsuite>

Values are written as is, not JSON-encoded. Test Observer's JUnit endpoint stores each property as one value of the category named by the property.

.. _execution-metadata-test-observer:

In Test Observer
~~~~~~~~~~~~~~~~

CI posts suite and test case properties to the Test Observer test execution
under their JUnit names, which already carry the ``charm_qa:`` prefix, for
example ``charm_qa:charm:postgresql:revision``. Values are merged across properties,
so the metadata describes the whole execution rather than one test result. An
attachment rule that matches execution metadata matches every result in a
matching execution unless it also filters by test case or result status.

The tested charm revision is the artefact version. Its
``charm:<name>:revision`` values also include the older revision that
downgrade tests deploy, for example ``["287", "301"]`` for revision 301. A run
that fails before the model has applications records no
``charm:<name>:revision`` values.

Implementation Details
----------------------

- Metadata values are stored in sets to automatically deduplicate entries
- All values are converted to strings before storage
- Values are sorted alphabetically before serialization
- String normalization is applied to messages to ensure consistent formatting
- JUnit properties are written after test completion (teardown phase)
