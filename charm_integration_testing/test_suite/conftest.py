# Copyright 2024-2026 Canonical Ltd.
# See LICENSE file for licensing details.


import hashlib
import json
import logging
import os
import tempfile
import warnings
from datetime import timedelta
from pathlib import Path
from subprocess import CalledProcessError  # nosec B404
from typing import Any, Callable, Iterator

import pytest
import yaml
from chaos_client import ResourceConstraintsClient
from extensions import (
    ConfigureLivepatchServerExtension,
    IstioMeshExtension,
    LegoExtension,
    MetacontrollerExtension,
    MysqlDatabaseReplicationExtension,
    MysqlK8sDatabaseReplicationExtension,
    PostgresqlDatabaseReplicationExtension,
    PostgresqlK8sDatabaseReplicationExtension,
    RemoteLoggingExtension,
    S3IntegratorExtension,
    SupersetSigningSecretExtension,
    UnsealVaultJujuExtension,
    UnsealVaultK8sJujuExtension,
    ValidatorInjectorExtension,
)
from juju import (
    JujuApplicationInfo,
    JujuBackend,
    JujuClient,
    JujuConsumedOfferInfo,
    JujuIntegrationApplication,
    JujuValidationError,
    JujuVersion,
    JujuWaitTimeoutError,
)
from juju.resource_registry import (
    JujuControllerHandle,
    JujuCrashdumpCollector,
    JujuModelHandle,
    JujuResourceRegistryExtension,
)
from juju_jubilant import JubilantBackend
from kubernetes_client import KubernetesClient, KubernetesClientRegistry
from pytest import StashKey
from resource_registry import ResourceRegistry, ResourceTeardownWarning
from resource_tracking import DiscrepancyEntry, ResourceDiscrepancyError
from s3_storage import S3Provider, S3ProviderRegistry, S3ResourceRegistry
from test_observer_client import TestObserverClient as TestObserverAPIClient
from test_observer_client import TestObserverClientError
from utils import generate_juju_name, normalize_string, normalize_string_multiline
from utils.git import GitClient
from utils.juju_releases import (
    fetch_stable_juju_versions,
    select_upgrade_target,
)

from bundle_builder_x import (
    ApplicationReleaseDiagnostic,
    ArchitectureMismatchError,
    AssumesMismatchError,
    BaseMismatchError,
    BundleBuilder,
    BundleDiagnostic,
    Charm,
    CharmhubClient,
    CharmReleaseNotFoundException,
    FeatureMismatchDiagnostic,
    OverridesClient,
    PeerChannelMismatchDiagnostic,
    PlatformMismatchError,
    ReleaseUnavailableError,
    ReleaseUnavailableKind,
    SubordinateBaseMismatchDiagnostic,
    UncompletableBundleError,
    UnfulfilledEndpointDiagnostic,
    UnresolvedApplicationDiagnostic,
    UnresolvedIntegrationDiagnostic,
    leaf_release_errors,
    unpack_charm_artifact,
)
from bundle_builder_x import (
    JujuVersion as BundleJujuVersion,
)
from bundle_builder_x.charmhub_http import CharmMetadata
from test_suite.fixtures.controller_spec import needs_same_controller_cloud_registration
from test_suite.fixtures.juju import get_juju_client_for_registered_models
from test_suite.remote_logging import (
    build_remote_logging_endpoints_by_controller,
    remote_logging_existing_state_warning,
)
from test_suite.scheduler.states import STATES_WITHOUT_EXISTING_CONTROLLER, STATES_WITHOUT_EXISTING_MODEL, State

pytest_plugins = [
    "test_suite.scheduler.plugin",
    "test_suite.fixtures.bundle",
    "test_suite.fixtures.charm_source",
    "test_suite.fixtures.controller_spec",
    "test_suite.fixtures.integration_spec",
    "test_suite.fixtures.chaos_tools",
    "test_suite.fixtures.resource_tracking",
    "test_suite.fixtures.s3",
]


@pytest.fixture
def test_observer_api() -> str:
    """Test Observer API base URL from environment."""
    value = os.environ.get("TEST_OBSERVER_API")
    if not value:
        pytest.skip("Test Observer API URL is not configured (TEST_OBSERVER_API).")
    return value.strip()


@pytest.fixture
def test_observer_token() -> str:
    """Test Observer API token from environment."""
    value = os.environ.get("TEST_OBSERVER_TOKEN")
    if not value:
        pytest.skip("Test Observer API token is not configured (TEST_OBSERVER_TOKEN).")
    return value.strip()


@pytest.fixture
def test_observer_client(
    logger: logging.Logger,
    test_observer_api: str,
    test_observer_token: str,
) -> Iterator[TestObserverAPIClient]:
    """Test Observer API client."""
    try:
        client = TestObserverAPIClient(
            logger=logger,
            api_url=test_observer_api,
            token=test_observer_token,
        )
    except TestObserverClientError as exc:
        pytest.skip(f"Test Observer API client is not configured properly: {exc}")
    try:
        yield client
    finally:
        client.close()


@pytest.fixture(scope="session")
def logger() -> logging.Logger:
    jubilant_logger = logging.getLogger("jubilant")
    jubilant_logger.setLevel(logging.WARNING)

    jubilant_logger_wait = logging.getLogger("jubilant.wait")
    jubilant_logger_wait.setLevel(logging.WARNING)

    return logging.getLogger()


@pytest.fixture(scope="session")
def cloud_kubeconfigs() -> dict[str, Path]:
    """Map of Juju cloud name to kubeconfig path, sourced from KUBECONFIG_<cloud> env vars.

    Cloud name conventions: hyphens in Juju cloud names are represented as
    underscores in env var names (e.g. KUBECONFIG_local_k8s for cloud local-k8s).
    """
    result: dict[str, Path] = {}
    for key, val in os.environ.items():
        if key.startswith("KUBECONFIG_"):
            cloud = key[len("KUBECONFIG_") :].lower().replace("_", "-")
            stripped = val.strip()
            if stripped:
                result[cloud] = Path(stripped)
    return result


@pytest.fixture(scope="session")
def cloud_definitions() -> dict[str, tuple[Path, Path]]:
    """Map of Juju cloud name to (cloud-definition, credentials) file paths.

    Sourced from paired CLOUD_DEFINITION_<cloud>/CLOUD_CREDENTIALS_<cloud> env vars, for
    registering non-Kubernetes clouds (e.g. OpenStack) on an existing controller. Same
    cloud name convention as ``cloud_kubeconfigs``.
    """
    definitions: dict[str, Path] = {}
    credentials: dict[str, Path] = {}
    for key, val in os.environ.items():
        stripped = val.strip()
        if not stripped:
            continue
        if key.startswith("CLOUD_DEFINITION_"):
            definitions[key[len("CLOUD_DEFINITION_") :].lower().replace("_", "-")] = Path(stripped)
        elif key.startswith("CLOUD_CREDENTIALS_"):
            credentials[key[len("CLOUD_CREDENTIALS_") :].lower().replace("_", "-")] = Path(stripped)
    return {cloud: (path, credentials[cloud]) for cloud, path in definitions.items() if cloud in credentials}


@pytest.fixture(scope="session")
def kubernetes_client_registry(cloud_kubeconfigs: dict[str, Path]) -> KubernetesClientRegistry:
    """Own the shared Kubernetes clients used by Juju, chaos, and resource tracking."""
    return KubernetesClientRegistry(cloud_kubeconfigs)


@pytest.fixture(scope="session")
def juju_backend(
    kubernetes_client_registry: KubernetesClientRegistry,
    cloud_definitions: dict[str, tuple[Path, Path]],
) -> JujuBackend:
    return JubilantBackend(
        kubernetes_client_registry=kubernetes_client_registry,
        cloud_definitions=cloud_definitions,
    )


@pytest.fixture(scope="session")
def unseal_vault_k8s_extension(juju_backend: JujuBackend, logger: logging.Logger) -> UnsealVaultK8sJujuExtension:
    return UnsealVaultK8sJujuExtension(juju_backend, logger)


@pytest.fixture(scope="session")
def register_test_clouds(
    juju_backend: JujuBackend,
    unseal_vault_k8s_extension: UnsealVaultK8sJujuExtension,
    cloud_kubeconfigs: dict[str, Path],
    cloud_definitions: dict[str, tuple[Path, Path]],
    target_cloud: str,
    neighbor_cloud: str | None,
) -> None:
    """Register configured test clouds with the local Juju client before Juju operations."""
    clouds = {target_cloud}
    if neighbor_cloud is not None:
        clouds.add(neighbor_cloud)
    for cloud in clouds:
        if cloud not in cloud_kubeconfigs and cloud not in cloud_definitions:
            continue
        juju_backend.register_cloud(cloud=cloud)


@pytest.fixture
def kubernetes_client(
    kubernetes_client_registry: KubernetesClientRegistry,
    target_model_ref: JujuModelHandle,
    juju_backend: JujuBackend,
) -> KubernetesClient | None:
    """Return the shared KubernetesClient for the target model."""
    cloud = juju_backend.kubernetes_cloud_for_model(target_model_ref)
    if cloud is None:
        return None
    return kubernetes_client_registry.client_for_cloud(cloud)


@pytest.fixture(scope="session")
def log_dir(request: pytest.FixtureRequest) -> Path | None:
    """Session-scoped log directory for resource registry output.

    Set via ``--log-dir``. Returns ``None`` when not provided; log collection
    is skipped but resource cleanup still runs.
    """
    value = request.config.getoption("--log-dir", default=None)
    if not value:
        return None
    assert isinstance(value, str)
    path = Path(value).resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture(scope="session")
def session_resource_registry(
    log_dir: Path | None,
    logger: logging.Logger,
    juju_backend: JujuBackend,
    kubernetes_client_registry: KubernetesClientRegistry,
) -> Iterator[ResourceRegistry]:
    """Session-scoped resource registry covering all workflow controllers."""
    registry = ResourceRegistry(
        global_collectors=[
            JujuCrashdumpCollector(
                logger,
                juju_backend,
                output_dir=log_dir,
                kubernetes_client_registry=kubernetes_client_registry,
            ),
        ],
        logger=logger,
    )
    try:
        yield registry
    finally:
        try:
            registry.teardown_all()
        except Exception as exc:
            warnings.warn(f"session_resource_registry teardown_all raised: {exc}", ResourceTeardownWarning)


@pytest.fixture(scope="session", autouse=True)
def register_preexisting_resources(
    request: pytest.FixtureRequest,
    session_resource_registry: ResourceRegistry,
    target_controller: str,
    model: str,
    is_cmr_test: bool,
    neighbor_controller: str | None,
    neighbor_model: str | None,
) -> None:
    """Register controllers/models that already exist when --current-state skips bootstrap/create_model."""
    current_state = State(request.config.getoption("--current-state"))

    if current_state in STATES_WITHOUT_EXISTING_CONTROLLER:
        return

    target_ctrl_handle = JujuControllerHandle(controller=target_controller)
    if not session_resource_registry.is_registered(target_ctrl_handle):
        session_resource_registry.register(handle=target_ctrl_handle, destroyer=None)

    if is_cmr_test and neighbor_controller is not None:
        neighbor_ctrl_handle = JujuControllerHandle(controller=neighbor_controller)
        if not session_resource_registry.is_registered(neighbor_ctrl_handle):
            session_resource_registry.register(handle=neighbor_ctrl_handle, destroyer=None)

    if current_state in STATES_WITHOUT_EXISTING_MODEL:
        return

    session_resource_registry.register(
        handle=JujuModelHandle(controller=target_controller, model=model),
        parent=target_ctrl_handle,
    )

    if is_cmr_test and neighbor_controller is not None and neighbor_model is not None:
        neighbor_ctrl_handle = JujuControllerHandle(controller=neighbor_controller)
        session_resource_registry.register(
            handle=JujuModelHandle(controller=neighbor_controller, model=neighbor_model),
            parent=neighbor_ctrl_handle,
        )


@pytest.fixture(scope="session")
def persistence_extension(
    validators_path: Path | None,
    juju_backend: JujuBackend,
    logger: logging.Logger,
    uv_file: Path | None,
) -> ValidatorInjectorExtension:
    """Session-scoped validator injector, and the owner of the canary persistence state.

    One instance is shared by the session-scoped ``juju_client`` fixture,
    so the state it holds is the single source of truth. The persistence op is auto-decided from
    that state: no state for a model means "prepare" (seed canary data), state means "checkpoint"
    (verify and advance it), and the pre-removal hooks run "cleanup" (drop it) when a model's
    applications or integrations are torn down. It also re-keys itself on model migration, so
    tests never touch the state directly.
    """
    return ValidatorInjectorExtension(validators_path, juju_backend, logger, uv_file)


@pytest.fixture(scope="session", autouse=True)
def register_preexisting_neighbor_cloud(
    request: pytest.FixtureRequest,
    juju_backend: JujuBackend,
    is_cmr_test: bool,
    same_controller: bool,
    target_cloud: str,
    target_controller: str,
    neighbor_cloud: str | None,
) -> None:
    """Register the same-controller neighbor cloud when --current-state skips
    test_bootstrap_controller (the target controller, and any cloud it needs beyond
    its own, must already exist before test_create_model runs). When the controller
    is bootstrapped in this session instead, test_bootstrap_controller performs this
    same registration itself right after bootstrap.
    """
    current_state = State(request.config.getoption("--current-state"))
    if current_state in STATES_WITHOUT_EXISTING_CONTROLLER:
        return
    if needs_same_controller_cloud_registration(
        is_cmr_test=is_cmr_test,
        same_controller=same_controller,
        neighbor_cloud=neighbor_cloud,
        target_cloud=target_cloud,
    ):
        assert neighbor_cloud is not None
        juju_backend.add_cloud(cloud=neighbor_cloud, controller=target_controller)


@pytest.fixture(scope="session")
def juju_client(
    juju_backend: JujuBackend,
    istio_mesh_extension: IstioMeshExtension,
    register_test_clouds: None,
    target_controller: str,
    logger: logging.Logger,
    ubuntu_pro_token: str | None,
    session_resource_registry: ResourceRegistry,
    persistence_extension: ValidatorInjectorExtension,
    remote_logging_endpoints_by_controller: dict[str, str],
    kubernetes_client_registry: KubernetesClientRegistry,
    unseal_vault_k8s_extension: UnsealVaultK8sJujuExtension,
    s3_provider_registry: S3ProviderRegistry,
    s3_resources_for_provider: Callable[[S3Provider], S3ResourceRegistry],
) -> JujuClient:
    return JujuClient(
        juju_backend,
        logger,
        extensions=[
            ConfigureLivepatchServerExtension(juju_backend, logger, ubuntu_pro_token),
            istio_mesh_extension,
            LegoExtension(juju_backend, logger),
            MetacontrollerExtension(juju_backend, logger),
            MysqlDatabaseReplicationExtension(juju_backend, logger),
            MysqlK8sDatabaseReplicationExtension(juju_backend, logger),
            PostgresqlDatabaseReplicationExtension(juju_backend, logger),
            PostgresqlK8sDatabaseReplicationExtension(juju_backend, logger),
            S3IntegratorExtension(juju_backend, s3_provider_registry, s3_resources_for_provider, logger),
            SupersetSigningSecretExtension(juju_backend, logger),
            UnsealVaultJujuExtension(juju_backend, logger),
            unseal_vault_k8s_extension,
            persistence_extension,
            JujuResourceRegistryExtension(juju_backend, session_resource_registry),
            RemoteLoggingExtension(
                juju_backend,
                kubernetes_client_registry,
                remote_logging_endpoints_by_controller,
                session_resource_registry,
            ),
        ],
    )


@pytest.fixture(scope="session", autouse=True)
def seed_persistence_state_for_resumed_run(
    request: pytest.FixtureRequest,
    target_model_ref: JujuModelHandle,
    is_cmr_test: bool,
    neighbor_model_ref: JujuModelHandle | None,
    register_preexisting_resources: None,
) -> None:
    """Seed the persistence state when ``--current-state`` resumes past ``test_deploy``.

    The state is normally populated by ``test_deploy`` calling ``prepare()``. When a run resumes
    directly at ``State.DEPLOYED`` (the app is already deployed, so ``test_deploy`` never runs this
    session), it would otherwise stay empty: disruptive tests' "checkpoint" calls would then pass
    no refs at all, which the runner treats as trivially successful, silently skipping persistence
    validation for the whole run.

    To avoid that silent gap, re-run "prepare" against the already-deployed target application as
    soon as the session starts. ``State.NEIGHBOR_ONLY`` needs no seeding because every test that
    can run from it calls ``prepare()`` itself. Resuming into any other post-deploy state is not
    handled here (the application topology at those states isn't guaranteed), so persistence
    validation is skipped for those runs with a loud warning rather than a silent one.
    """
    current_state = State(request.config.getoption("--current-state"))
    if current_state in STATES_WITHOUT_EXISTING_MODEL or current_state == State.EMPTY_MODEL:
        # test_deploy will run this session (or there's no model yet to seed against).
        return

    if current_state == State.NEIGHBOR_ONLY:
        # Handled by whichever test transitions out of this state (see the docstring above) -
        # no seeding and no warning needed.
        return

    if current_state != State.DEPLOYED:
        warnings.warn(
            f"Resuming at --current-state={current_state.value} does not seed persistence state; "
            "data persistence validation will be skipped for this run since test_deploy did not "
            "run and no seeding is implemented for this resume point.",
            UserWarning,
        )
        return

    client: JujuClient = request.getfixturevalue("juju_client")
    models = [target_model_ref]
    if is_cmr_test and neighbor_model_ref is not None:
        models.append(neighbor_model_ref)
    # prepare() writes through relation credentials, which can race hooks still settling when
    # resuming with --current-state=deployed. test_deploy always waits for the model(s) to go idle
    # first - match that here.
    client.multi_model_idle_for_period(models, timeout=timedelta(minutes=15))
    for model_ref in models:
        client.validate_model(model=model_ref, level=None)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--log-dir",
        type=str,
        default=None,
        help="Directory to write resource logs (e.g. crashdumps) to. When omitted, log collection is skipped but cleanup still runs.",
    )
    parser.addoption(
        "--target-bundle",
        type=str,
        default=None,
        help="File path for the target model's bundle YAML (generated by test_build_bundle or provided externally).",
    )
    parser.addoption(
        "--neighbor-bundle",
        type=str,
        default=None,
        help="File path for the neighbor model's bundle YAML. Required for CMR tests.",
    )
    parser.addoption(
        "--mermaid-output",
        type=str,
        default=None,
        help="File path to save the generated mermaid output.",
    )
    parser.addoption(
        "--target-application",
        type=str,
        default=None,
        help="Application under test (used by integration tests).",
    )
    parser.addoption(
        "--target-endpoint",
        type=str,
        default=None,
        help="Endpoint on the target application used for the integration under test.",
    )
    parser.addoption(
        "--neighbor-application",
        type=str,
        default=None,
        help="Neighbor application that integrates with the target (used by integration tests).",
    )
    parser.addoption(
        "--neighbor-endpoint",
        type=str,
        default=None,
        help="Endpoint on the neighbor application used for the integration under test.",
    )
    parser.addoption("--target-charm-file", type=str, default=None, help="Built local .charm artifact for the target.")
    parser.addoption(
        "--target-resource",
        action="append",
        default=[],
        help="Local target resource NAME=VALUE; repeat for multiple resources.",
    )
    parser.addoption(
        "--target-image-registry", type=str, default=None, help="Registry prefix for local target OCI image resources."
    )
    parser.addoption(
        "--target-charm",
        type=str,
        default=None,
        help="Charmhub name of the charm under test (used by bundle building).",
    )
    parser.addoption(
        "--neighbor-charm",
        type=str,
        default=None,
        help="Charmhub name of the neighbor charm (used by bundle building).",
    )
    parser.addoption(
        "--target-channel",
        type=str,
        default="default",
        help="Channel of the charm under test, e.g. '2/stable'. Use 'default' to defer to charm-default-versions.",
    )
    parser.addoption(
        "--target-revision",
        type=str,
        default="default",
        help="Revision of the charm under test (integer). Use 'default' to defer to charm-default-versions.",
    )
    parser.addoption(
        "--target-downgrade-revision",
        type=str,
        default="default",
        help="Revision to downgrade to (integer). Use 'default' to query Test Observer for a historical revision with a passing deploy.",
    )
    parser.addoption(
        "--target-series",
        type=str,
        default="default",
        help="Ubuntu base series for the charm under test, e.g. '22.04'. Use 'default' to let the builder decide.",
    )
    parser.addoption(
        "--target-platform",
        type=str,
        default="kubernetes",
        choices=["kubernetes", "machine"],
        help="Platform to deploy on: 'kubernetes' or 'machine' (default: 'kubernetes').",
    )
    parser.addoption(
        "--neighbor-platform",
        type=str,
        default=None,
        choices=["kubernetes", "machine"],
        help="Platform for the neighbor model in CMR tests: 'kubernetes' or 'machine'. Defaults to --target-platform value.",
    )
    parser.addoption(
        "--target-arch",
        type=str,
        default="amd64",
        help="Architecture for the target model, e.g. 'amd64' or 'arm64' (default: 'amd64').",
    )
    parser.addoption(
        "--neighbor-arch",
        type=str,
        default=None,
        help="Architecture for the neighbor model in CMR tests, e.g. 'amd64' or 'arm64'. Defaults to --target-arch value.",
    )
    parser.addoption(
        "--target-remote-logging-endpoint",
        type=str,
        default=None,
        help="Optional Loki base URL (e.g. http://host:3100) for remote logging on the target controller model.",
    )
    parser.addoption(
        "--neighbor-remote-logging-endpoint",
        type=str,
        default=None,
        help="Optional Loki base URL (e.g. http://host:3100) for remote logging on the neighbor controller model.",
    )
    parser.addoption(
        "--charm-overrides",
        type=str,
        default="./static/charm-overrides/",
        help="Path to the unified charm overrides directory used by bundle-builder-x.",
    )
    parser.addoption(
        "--charm-resource-constraints",
        type=str,
        default="./static/charm-resource-constraints/",
        help="Path to the per-charm chaos resource constraints directory (e.g. stress amounts).",
    )
    parser.addoption(
        "--juju-upgrade-target-version",
        type=str,
        default=None,
        help="Explicit Juju version to upgrade the controller to, e.g. '3.6.21'. "
        "When omitted, an upgrade target is resolved from GitHub, preferring stable patch releases "
        "in the current minor version before higher minor releases.",
    )


@pytest.fixture(scope="session")
def target_bundle(request: pytest.FixtureRequest) -> Path:
    """Path to the target model's bundle YAML. Defaults to ``generated-target-bundle.yaml``."""
    value = request.config.getoption("--target-bundle")
    if not value:
        path = Path(request.config.rootpath) / "generated-target-bundle.yaml"
    else:
        assert isinstance(value, str)
        path = Path(value).resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.fixture
def neighbor_bundle(request: pytest.FixtureRequest, is_cmr_test: bool) -> Path | None:
    """Path to the neighbor model's bundle YAML for CMR tests.

    Returns ``None`` when neighbor routing options are absent (non-CMR test).
    Defaults to ``generated-neighbor-bundle.yaml`` when not explicitly provided.
    """
    if not is_cmr_test:
        return None

    value = request.config.getoption("--neighbor-bundle")
    if not value:
        ppath = Path(request.config.rootpath) / "generated-neighbor-bundle.yaml"
    else:
        assert isinstance(value, str)
        ppath = Path(value).resolve()
    ppath.parent.mkdir(parents=True, exist_ok=True)
    return ppath


@pytest.fixture(scope="session")
def target_application(request: pytest.FixtureRequest) -> str:
    """Name of the charm application under test, passed via ``--target-application``."""
    value = request.config.getoption("--target-application")
    if not value:
        pytest.fail("--target-application is required by this test but was not provided.")
    assert isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def target_endpoint(request: pytest.FixtureRequest) -> str:
    """Juju endpoint on the target application, passed via ``--target-endpoint``."""
    value = request.config.getoption("--target-endpoint")
    if not value:
        pytest.fail("--target-endpoint is required by this test but was not provided.")
    assert isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def neighbor_application(request: pytest.FixtureRequest) -> str:
    """Name of the neighbor application, passed via ``--neighbor-application``."""
    value = request.config.getoption("--neighbor-application")
    if not value:
        pytest.fail("--neighbor-application is required by this test but was not provided.")
    assert isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def neighbor_endpoint(request: pytest.FixtureRequest) -> str:
    """Juju endpoint on the neighbor application, passed via ``--neighbor-endpoint``."""
    value = request.config.getoption("--neighbor-endpoint")
    if not value:
        pytest.fail("--neighbor-endpoint is required by this test but was not provided.")
    assert isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def validators_path() -> Path | None:
    file_path_env = os.environ.get("VALIDATORS_PATH")
    if not file_path_env:
        return None
    file_path = Path(file_path_env.strip())
    assert file_path.is_dir(), f"Validators path is invalid: {file_path}"
    return file_path


def _unpack_local_charm_artifact(artifact: Path, project_root: Path, juju_snap_common: Path | None) -> Path:
    """Return a stable, project-scoped unpacked charm directory readable by Juju."""
    project_root = project_root.resolve()
    artifact_bytes = artifact.read_bytes()
    artifact_hash = hashlib.sha256(artifact_bytes).hexdigest()
    if juju_snap_common is None:
        artifact_root = project_root / ".pytest_cache" / "charm-artifacts"
    else:
        project_name = project_root.name or "project"
        project_hash = hashlib.sha256(str(project_root).encode()).hexdigest()[:16]
        artifact_root = juju_snap_common / "charm-artifacts" / f"{project_name}-{project_hash}"

    charm_dir = artifact_root / artifact_hash / "charm"
    if charm_dir.is_dir():
        return charm_dir
    if charm_dir.exists():
        raise ValueError(f"Local charm cache path is not a directory: {charm_dir}")

    charm_dir.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=charm_dir.parent) as staging:
        snapshot = Path(staging) / "artifact.charm"
        snapshot.write_bytes(artifact_bytes)
        staged_charm = unpack_charm_artifact(snapshot, Path(staging) / "charm")
        try:
            os.rename(staged_charm, charm_dir)
        except OSError:
            # Concurrent test agents may unpack the same artifact at once. The rename is
            # atomic, so an existing destination means another agent already finished it.
            if not charm_dir.is_dir():
                raise
        record = Path(staging) / "artifact.sha256"
        record.write_text(artifact_hash, encoding="ascii")
        os.replace(record, charm_dir.with_suffix(".sha256"))
    return charm_dir


@pytest.fixture(scope="session")
def local_target_charm(request: pytest.FixtureRequest) -> Path | None:
    """Unpacked ``--target-charm-file`` artifact, or ``None`` when the target comes from Charmhub."""
    value = request.config.getoption("--target-charm-file")
    if value is None:
        return None
    artifact = Path(value).resolve()
    if artifact.suffix != ".charm":
        pytest.fail("--target-charm-file must point to a packed .charm artifact.")
    juju_snap_common = Path.home() / "snap/juju/common"
    # Juju installed as a snap cannot read pytest's usual /tmp-based fixture directories.
    try:
        charm_dir = _unpack_local_charm_artifact(
            artifact=artifact,
            project_root=Path(request.config.rootpath),
            juju_snap_common=juju_snap_common if Path("/snap/juju/current").exists() else None,
        )
    except (OSError, ValueError) as exc:
        pytest.fail(f"Unable to prepare local charm artifact {artifact}: {exc}")
    return charm_dir


@pytest.fixture(scope="session")
def local_target_resources(request: pytest.FixtureRequest, local_target_charm: Path | None) -> dict[str, str]:
    values = request.config.getoption("--target-resource")
    registry = request.config.getoption("--target-image-registry")
    if local_target_charm is None:
        if values or registry:
            raise ValueError("Local resource options require --target-charm-file.")
        return {}
    metadata = CharmMetadata.model_validate(yaml.safe_load((local_target_charm / "metadata.yaml").read_text()))
    definitions = metadata.resources
    result = {}
    for value in values:
        name, separator, resource = value.partition("=")
        if not separator or not resource or name not in definitions:
            raise ValueError(f"Expected a declared local resource NAME=VALUE, got {value!r}")
        if name in result:
            raise ValueError(f"Duplicate local resource: {name}")
        if definitions[name].type == "oci-image":
            if registry:
                resource = f"{registry.rstrip('/')}/{resource.lstrip('/')}"
        else:
            path = Path(resource).expanduser().resolve()
            if not path.is_file():
                raise ValueError(f"Local file resource does not exist: {path}")
            resource = str(path)
        result[name] = resource
    return result


@pytest.fixture(scope="session")
def local_target_context(request: pytest.FixtureRequest) -> Charm | None:
    if State(request.config.getoption("--current-state")) == State.NO_BUNDLE:
        if not request.config.getoption("--target-charm-file"):
            return None
    elif not request.getfixturevalue("target_bundle_charm_selectors").is_local:
        return None
    result: Charm | None = request.getfixturevalue("target_resolved_charm")
    return result if result is not None and result.source_path is not None else None


@pytest.fixture(scope="session")
def local_target_artifact_sha256(local_target_context: Charm | None) -> str | None:
    """Read recorded archive provenance; an arbitrary local directory has no archive hash."""
    if local_target_context is None or local_target_context.source_path is None:
        return None
    record = local_target_context.source_path.with_suffix(".sha256")
    if not record.is_file():
        return None
    digest = record.read_text(encoding="ascii").strip()
    if len(digest) != 64 or any(character not in "0123456789abcdef" for character in digest):
        raise ValueError(f"Invalid local artifact SHA256 record: {record}")
    return digest


@pytest.fixture(scope="session")
def target_charm(request: pytest.FixtureRequest) -> str:
    """Charmhub name of the charm under test, passed via ``--target-charm``."""
    value = request.config.getoption("--target-charm")
    if not value:
        pytest.fail("--target-charm is required by this test but was not provided.")
    assert isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def neighbor_charm(request: pytest.FixtureRequest) -> str:
    """Charmhub name of the neighbor charm, passed via ``--neighbor-charm``."""
    value = request.config.getoption("--neighbor-charm")
    if not value:
        pytest.fail("--neighbor-charm is required by this test but was not provided.")
    assert isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def target_channel(request: pytest.FixtureRequest) -> str | None:
    """Channel of the charm under test.

    Returns ``None`` when the value is ``"default"``, which tells
    ``CharmhubClient.charm_from_store`` to defer to ``charm-default-versions.yaml``.
    """
    value = request.config.getoption("--target-channel")
    return None if value == "default" else value


@pytest.fixture(scope="session")
def target_revision(request: pytest.FixtureRequest) -> int | None:
    """Revision of the charm under test.

    Returns ``None`` when the value is ``"default"``, which tells
    ``CharmhubClient.charm_from_store`` to defer to ``charm-default-versions.yaml``.
    """
    value = request.config.getoption("--target-revision")
    return None if value == "default" else int(value)


@pytest.fixture
def target_downgrade_revision(request: pytest.FixtureRequest) -> int | None:
    """Revision to downgrade to for the charm under test.

    When ``--target-downgrade-revision`` is an explicit integer, that value is
    used. When the value is ``"default"``, Test Observer is queried for a
    historical revision with a passing deploy for the target charm. Either way,
    the selected revision is validated against the base the target is deployed
    on. Returns ``None`` when the refresh cycle cannot be run.
    """
    target: Charm | None = request.getfixturevalue("target_resolved_charm_for_refresh")
    if target is None:
        return None
    target_charm = target.name
    target_arch: str = request.getfixturevalue("target_arch")
    target_platform: str = request.getfixturevalue("target_platform")
    juju_cli_version: JujuVersion = request.getfixturevalue("juju_cli_version")
    charmhub_client: CharmhubClient = request.getfixturevalue("charmhub_client")

    target_base = target.ubuntu_version
    resolved_channel = target.channel
    bundle_juju_version = BundleJujuVersion.parse(str(juju_cli_version))

    def supports_target_environment(revision: int) -> bool:
        try:
            charmhub_client.charm_from_store(
                charm_name=target_charm,
                ubuntu_arch=target_arch,
                platform=target_platform,
                juju_version=bundle_juju_version,
                charm_track=resolved_channel.track,
                charm_risk=resolved_channel.risk,
                charm_branch=resolved_channel.branch or None,
                charm_revision=revision,
                ubuntu_version=target_base,
            )
        except CharmReleaseNotFoundException:
            return False
        return True

    value = request.config.getoption("--target-downgrade-revision")
    if value != "default":
        previous_revision = int(value)
        if not supports_target_environment(previous_revision):
            return None
        return previous_revision
    if target.source_path is not None and target.revision <= 1:
        return None
    if resolved_channel.branch:
        return None
    test_observer_client: TestObserverAPIClient = request.getfixturevalue("test_observer_client")
    try:
        historical_revisions = test_observer_client.iter_historical_revisions_with_passing_deploy(
            charm_name=target_charm,
            stage=resolved_channel.risk or "stable",
            current_revision=target.revision,
            track=resolved_channel.explicit_track,
        )
        for candidate_revision in historical_revisions:
            if supports_target_environment(candidate_revision):
                return candidate_revision
    except TestObserverClientError as exc:
        raise RuntimeError(f"Test Observer query failed: {exc}") from exc

    # No usable historical revision, for example when all earlier releases use another base.
    return None


@pytest.fixture(scope="session")
def target_series(request: pytest.FixtureRequest) -> str | None:
    """Ubuntu base series for the charm under test.

    Returns ``None`` when the value is ``"default"``, which tells
    ``CharmhubClient.charm_from_store`` to pick a series based on the charm metadata.
    """
    value = request.config.getoption("--target-series")
    return None if value == "default" else value


@pytest.fixture(scope="session")
def target_platform(request: pytest.FixtureRequest) -> str:
    value = request.config.getoption("--target-platform")
    if not value:
        pytest.fail("--target-platform is required by this test but was not provided.")
    assert isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def target_arch(request: pytest.FixtureRequest) -> str:
    value = request.config.getoption("--target-arch")
    assert isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def target_remote_logging_endpoint(request: pytest.FixtureRequest) -> str | None:
    value = request.config.getoption("--target-remote-logging-endpoint")
    assert value is None or isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def neighbor_remote_logging_endpoint(request: pytest.FixtureRequest) -> str | None:
    value = request.config.getoption("--neighbor-remote-logging-endpoint")
    assert value is None or isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def remote_logging_endpoints_by_controller(
    target_controller: str,
    target_remote_logging_endpoint: str | None,
    neighbor_controller: str | None,
    neighbor_remote_logging_endpoint: str | None,
) -> dict[str, str]:
    return build_remote_logging_endpoints_by_controller(
        target_controller,
        target_remote_logging_endpoint,
        neighbor_controller,
        neighbor_remote_logging_endpoint,
    )


@pytest.fixture(scope="session", autouse=True)
def warn_remote_logging_unsupported_for_existing_state(
    request: pytest.FixtureRequest,
) -> None:
    """Warn when the requested starting state bypasses complete remote logging setup."""
    current_state = State(request.config.getoption("--current-state"))
    remote_logging_configured = bool(
        request.config.getoption("--target-remote-logging-endpoint")
        or request.config.getoption("--neighbor-remote-logging-endpoint")
    )
    message = remote_logging_existing_state_warning(
        remote_logging_configured,
        controller_already_exists=current_state not in STATES_WITHOUT_EXISTING_CONTROLLER,
    )
    if message is not None:
        warnings.warn(message, UserWarning)


@pytest.fixture
def target_juju_version(juju_backend: JujuBackend, target_model_ref: JujuModelHandle) -> JujuVersion:
    return juju_backend.version(target_model_ref)


@pytest.fixture
def neighbor_juju_version(juju_backend: JujuBackend, neighbor_model_ref: JujuModelHandle | None) -> JujuVersion | None:
    if neighbor_model_ref is None:
        return None
    return juju_backend.version(neighbor_model_ref)


@pytest.fixture(scope="session")
def juju_cli_version(juju_backend: JujuBackend) -> JujuVersion:
    """Juju version resolved from the installed Juju CLI."""
    return juju_backend.cli_version()


@pytest.fixture(scope="session")
def charm_overrides(request: pytest.FixtureRequest) -> Path:
    """Path to the unified charm overrides directory, passed via ``--charm-overrides``."""
    value = request.config.getoption("--charm-overrides")
    if not value:
        pytest.fail("--charm-overrides is required by this test but was not provided.")
    assert isinstance(value, str)
    ppath = Path(value).resolve()
    if not ppath.exists():
        pytest.fail(f"Provided path for --charm-overrides does not exist: {ppath}")
    return ppath


@pytest.fixture(scope="session")
def overrides_client(charm_overrides: Path, logger: logging.Logger) -> OverridesClient:
    """Client for reading the charm-overrides YAML, shared by any fixture that needs it."""
    return OverridesClient(overrides=charm_overrides, logger=logger)


@pytest.fixture
def resource_constraints_client(request: pytest.FixtureRequest, logger: logging.Logger) -> ResourceConstraintsClient:
    """Client for reading per-charm chaos resource constraints, tolerating a missing directory.

    Unlike ``--charm-overrides``, an absent or unset ``--charm-resource-constraints`` directory is
    not an error: it simply means no charm has customized its chaos parameters yet.
    """
    value = request.config.getoption("--charm-resource-constraints")
    constraints_dir: Path | None = None
    if value:
        assert isinstance(value, str)
        candidate = Path(value)
        if not candidate.is_absolute():
            candidate = Path(request.config.rootpath) / candidate
        candidate = candidate.resolve()
        if candidate.is_dir():
            constraints_dir = candidate
    return ResourceConstraintsClient(constraints_dir=constraints_dir, logger=logger)


@pytest.fixture(scope="session")
def charmhub_client(overrides_client: OverridesClient, logger: logging.Logger) -> CharmhubClient:
    """Client for resolving canonical charm metadata (with overrides merged) from Charmhub."""
    return CharmhubClient(logger=logger, overrides_client=overrides_client)


@pytest.fixture(scope="session")
def istio_mesh_extension(
    charmhub_client: CharmhubClient,
    juju_backend: JujuBackend,
    logger: logging.Logger,
) -> IstioMeshExtension:
    """Wire the control-plane extension with the backend and store client."""
    return IstioMeshExtension(juju_backend, logger, charmhub_client)


@pytest.fixture(scope="session")
def bundle_builder(charmhub_client: CharmhubClient, logger: logging.Logger) -> BundleBuilder:
    """Builder that resolves a ``SpecFile`` into deployable Juju bundles."""
    return BundleBuilder(charmhub_client=charmhub_client, logger=logger)


@pytest.fixture(scope="session")
def neighbor_platform(request: pytest.FixtureRequest, target_platform: str) -> str:
    """Platform for the neighbor model in CMR tests. Falls back to --target-platform."""
    value = request.config.getoption("--neighbor-platform")
    if not value:
        return target_platform
    assert isinstance(value, str)
    return value


@pytest.fixture(scope="session")
def neighbor_arch(
    request: pytest.FixtureRequest,
    target_arch: str,
    neighbor_model_ref: JujuModelHandle | None,
) -> str:
    """Architecture for the neighbor model in CMR tests. Falls back to --target-arch.

    In non-CMR tests there is no neighbor model: the neighbor application is deployed
    into the target model, so it necessarily uses ``target_arch``.
    """
    if neighbor_model_ref is None:
        return target_arch
    value = request.config.getoption("--neighbor-arch")
    if not value:
        return target_arch
    assert isinstance(value, str)
    return value


@pytest.fixture
def bundle_mermaid_output(request: pytest.FixtureRequest) -> Path:
    """Path where the generated bundle Mermaid diagram is written by ``test_build_bundle``."""
    value = request.config.getoption("--mermaid-output")
    if not value:
        pytest.fail("--mermaid-output is required by this test but was not provided.")
    assert isinstance(value, str)
    ppath = Path(value).resolve()
    # Ensures parents path exists for the output when calling .write_text
    ppath.parent.mkdir(parents=True, exist_ok=True)
    return ppath


@pytest.fixture(scope="session")
def uv_file() -> Path | None:
    file_path = os.environ.get("UV_FILE")
    if file_path:
        file_path = file_path.strip()
    return Path(file_path) if file_path else None


@pytest.fixture(scope="session")
def ubuntu_pro_token() -> str | None:
    token = os.environ.get("UBUNTU_PRO_TOKEN")
    if token:
        token = token.strip()
    return token if token else None


failure_message: StashKey[str] = StashKey()
skipped_message: StashKey[str] = StashKey()
failure_exception: StashKey[BaseException] = StashKey()


# Get failure message for logging
@pytest.hookimpl(tryfirst=True, hookwrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo[Any]) -> Iterator[None]:
    result = yield
    assert result is not None
    report = result.get_result()

    # Save failure message
    if report.failed:
        # Adapted from https://docs.pytest.org/en/stable/_modules/_pytest/junitxml.html
        reprcrash = getattr(report.longrepr, "reprcrash", None)
        if reprcrash is not None:
            item.stash[failure_message] = reprcrash.message
        else:
            item.stash[failure_message] = str(report.longrepr)

    # Save skip message
    if report.skipped:
        # Adapted from https://docs.pytest.org/en/stable/_modules/_pytest/junitxml.html
        if hasattr(report, "wasxfail"):
            item.stash[skipped_message] = report.wasxfail.removeprefix("reason: ")
        else:
            if isinstance(report.longrepr, tuple) and len(report.longrepr) >= 3:
                _, _, skipreason = report.longrepr
            else:
                skipreason = str(report.longrepr)
            item.stash[skipped_message] = skipreason.removeprefix("Skipped: ")

    # Save failure exception
    if call.excinfo:
        item.stash[failure_exception] = call.excinfo.value


@pytest.fixture(autouse=True)
def print_setup_and_teardown_info(
    request: pytest.FixtureRequest,
    logger: logging.Logger,
    session_resource_registry: ResourceRegistry,
    record_execution_metadata: None,
    require_temp_juju_controller_alive: None,
) -> Iterator[None]:
    def _print_all_model_statuses() -> None:
        client_and_models = get_juju_client_for_registered_models(request, session_resource_registry)
        if client_and_models is None:
            return
        juju_client, model_handles = client_and_models
        for handle in model_handles:
            try:
                juju_client.print_status(model=handle)
            except Exception:
                logger.warning(f"Failed to print status for model '{handle.uri}'")

    # Print starting state for all registered models
    _print_all_model_statuses()

    # Log starting
    logger.info(f"Starting {request.node.name}")

    yield

    # Log outcome
    if failure_message in request.node.stash:
        logger.error(f"Failure in {request.node.name}: {request.node.stash[failure_message]}")
    elif skipped_message in request.node.stash:
        logger.info(f"Skipped {request.node.name}: {request.node.stash[skipped_message]}")
    else:
        logger.info(f"Successfully ran {request.node.name}")

    # Log ending state for all registered models
    _print_all_model_statuses()


@pytest.fixture
def execution_metadata(record_property: Callable[[str, object], None]) -> Iterator[Callable[[str, str], None]]:
    # Create a function for adding and deduplicating metadata
    metadata: dict[str, set[str]] = {}

    def add(category: str, value: str) -> None:
        if not category.strip() or not value.strip():
            return
        if category not in metadata:
            metadata[category] = set()
        metadata[category].add(value)

    # Provide the function
    yield add

    # After the test, record all the metadata
    for category, values in metadata.items():
        # JUnit properties are key value, where one key can only be mapped to one value
        # Execution metadata is category value, where one category can be mapped to multiple values
        # So just store the values as a list in the single key
        # and use JSON to ensure characters are escaped properly
        record_property(category, json.dumps([value for value in sorted(values)]))


@pytest.fixture(autouse=True)
def record_execution_metadata(
    record_warning_execution_metadata: None,
    record_failure_execution_metadata: None,
    record_juju_execution_metadata: None,
    record_charm_info_execution_metadata: None,
    record_pipeline_version_execution_metadata: None,
) -> None:
    pass


@pytest.fixture
def record_warning_execution_metadata(execution_metadata: Callable[[str, str | int], None]) -> Iterator[None]:
    # Capture all warnings
    # Pytest normally captures warnings, but does not expose them until after the test report is made
    captured_warnings = []
    with warnings.catch_warnings(record=True) as warnings_list:
        # Let the test run
        yield

        # Save all warnings
        for warning in warnings_list:
            execution_metadata("warning:message", normalize_string(f"{warning.category.__name__}: {warning.message}"))
            captured_warnings.append(warning)

    # Re-emit all warnings so they show up in the test summary
    for warning in captured_warnings:
        warnings.warn_explicit(
            message=warning.message,
            category=warning.category,
            filename=warning.filename,
            lineno=warning.lineno,
            source=warning.source,
        )


def _integration_endpoint_str(
    juju_client: JujuClient,
    side: JujuIntegrationApplication,
    applications: dict[str, JujuApplicationInfo],
    consumed_offers: dict[str, JujuConsumedOfferInfo],
    resolved_offer_applications: dict[str, JujuApplicationInfo | None],
) -> str:
    """Render one side of an integration as ``<charm>:<endpoint>``, normalized for matching.

    Local applications are identified by charm name. Remote SAAS entries backed by a consumed
    offer are resolved to the actual charm behind the offer (via a status check against the
    offering model), so cross-model integrations are recorded identically to same-model ones.
    The offer URL itself is never used for this: it embeds the offering controller/model names,
    which are randomly generated per test run and would make the recorded value useless for
    matching across runs. If the offering model can't be resolved (e.g. unreachable controller),
    fall back to the offer's local alias, which -- unlike the URL -- is stable across runs.

    ``resolved_offer_applications`` caches resolutions by offer alias across calls for the same
    model, so each consumed offer is only resolved (i.e. status-queried) at most once per
    recording pass, even if it's referenced by multiple integrations or by both integration sides.
    """
    if side.application in applications:
        return f"{applications[side.application].charm}:{side.endpoint}"
    if side.application in consumed_offers:
        if side.application not in resolved_offer_applications:
            resolved_offer_applications[side.application] = juju_client.resolve_consumed_offer_application(
                consumed_offers[side.application]
            )
        offer_application = resolved_offer_applications[side.application]
        if offer_application is not None:
            return f"{offer_application.charm}:{side.endpoint}"
        return f"offer:{side.application}:{side.endpoint}"
    raise KeyError(f"'{side.application}' is neither a known application nor a consumed offer")


def record_charm_info_execution_metadata_instantaneous(
    juju_client: JujuClient,
    model: JujuModelHandle,
    execution_metadata: Callable[[str, str], None],
    local_target: Charm | None = None,
    artifact_sha256: str | None = None,
) -> None:
    # Get all charm version information
    applications = juju_client.list_applications(model=model)
    for application_info in applications.values():
        # Save the charm
        execution_metadata("charm", application_info.charm)
        if application_info.origin == "local":
            execution_metadata(f"charm:{application_info.charm}:origin", "local")
            execution_metadata(f"charm:{application_info.charm}:local-revision", str(application_info.revision))
            if local_target is not None and application_info.charm == local_target.name:
                if artifact_sha256 is not None:
                    execution_metadata(f"charm:{application_info.charm}:artifact-sha256", artifact_sha256)
                execution_metadata(f"charm:{application_info.charm}:test-channel", str(local_target.channel))
                execution_metadata(f"charm:{application_info.charm}:test-revision", str(local_target.revision))
            continue
        # Save the revision
        execution_metadata(f"charm:{application_info.charm}:revision", str(application_info.revision))
        # Save channel info if available
        if application_info.channel:
            # Save the track if explicitly set
            if application_info.channel.track:
                execution_metadata(f"charm:{application_info.charm}:track", application_info.channel.track)
            # Risk is always present in a valid channel string
            execution_metadata(f"charm:{application_info.charm}:risk", application_info.channel.risk)

    consumed_offers = juju_client.list_consumed_offers(model=model)
    resolved_offer_applications: dict[str, JujuApplicationInfo | None] = {}

    # Get all integrations (including CMRs) and record them.
    # Only integrations actually reported by ``list_integrations`` are recorded, so
    # consumed offers that aren't integrated with anything are naturally excluded.
    for integration in juju_client.list_integrations(model=model):
        # Record integration in format: provider:endpoint/interface/requirer:endpoint
        provider_str = _integration_endpoint_str(
            juju_client, integration.provider, applications, consumed_offers, resolved_offer_applications
        )
        requirer_str = _integration_endpoint_str(
            juju_client, integration.requirer, applications, consumed_offers, resolved_offer_applications
        )
        execution_metadata("integration", f"{provider_str}/{integration.interface}/{requirer_str}")


@pytest.fixture
def record_charm_info_execution_metadata(
    request: pytest.FixtureRequest,
    session_resource_registry: ResourceRegistry,
    execution_metadata: Callable[[str, str], None],
    require_temp_juju_controller_alive: None,
) -> Iterator[None]:
    def _record_all() -> None:
        client_and_models = get_juju_client_for_registered_models(request, session_resource_registry)
        if client_and_models is None:
            return
        juju_client, model_handles = client_and_models
        local_target = request.getfixturevalue("local_target_context")
        digest = request.getfixturevalue("local_target_artifact_sha256")
        for handle in model_handles:
            record_charm_info_execution_metadata_instantaneous(
                juju_client, handle, execution_metadata, local_target, digest
            )

    # Save all charms and revisions at start of test
    _record_all()

    yield

    # Save all charms and revisions at end of test
    _record_all()


def _format_discrepancy_attributes(entry: DiscrepancyEntry) -> str:
    """Render a discrepancy entry's descriptive attributes for its metadata value.

    For modification qualifiers (``entry.baseline`` set) only the attributes that
    actually changed are emitted, as ``key=old->new`` so a report shows what
    drifted.  For presence qualifiers (``missing``/``extra``) ``entry.snapshot``'s
    attributes are emitted whole -- for ``extra`` that is the re-entry snapshot,
    for ``missing`` the first-visit snapshot, since the resource is absent on
    re-entry.
    """
    current = entry.snapshot.report_attributes()
    if entry.baseline is None:
        return " ".join(f"{key}={value}" for key, value in sorted(current.items()))
    baseline = entry.baseline.report_attributes()
    return " ".join(
        f"{key}={baseline.get(key, '')}->{value}"
        for key, value in sorted(current.items())
        if baseline.get(key) != value
    )


def _release_resolution_metadata(error: CharmReleaseNotFoundException, charm_name: str) -> set[tuple[str, str]]:
    """Return stable atomic metadata for release failures.

    ``charm_name`` is the caller's authoritative charm name (e.g. from
    ``ApplicationReleaseDiagnostic.charm_name``), used instead of ``error.request.charm_name``
    since ``request`` is optional on ``CharmReleaseNotFoundException`` and may be unset.
    """
    prefix = "failure:build_bundle:release_resolution"
    entries: set[tuple[str, str]] = {(f"{prefix}:charm", charm_name)}

    def add(category: str, value: str | int | None) -> None:
        if value is not None:
            entries.add((f"{prefix}:{category}", str(value)))

    for leaf in leaf_release_errors(error):
        request = leaf.request
        kind = "release_not_found"
        if isinstance(leaf, PlatformMismatchError):
            kind = "platform_mismatch"
            add("requested_platform", leaf.requested_platform)
            for platform in leaf.supported_platforms:
                add("supported_platform", platform)
        elif isinstance(leaf, AssumesMismatchError):
            kind = "assumes_mismatch"
            for requirement in leaf.unmet_requirements:
                add("requirement", requirement)
            if request is not None:
                add("juju_version", request.juju_version)
        elif isinstance(leaf, BaseMismatchError):
            kind = "base_mismatch"
            add("requested_base", leaf.requested_base)
            for base in leaf.supported_bases:
                add("supported_base", base)
            if request is not None:
                add("architecture", request.architecture)
        elif isinstance(leaf, ArchitectureMismatchError):
            kind = "architecture_mismatch"
            if request is not None:
                add("requested_architecture", request.architecture)
            for architecture in leaf.supported_architectures:
                add("supported_architecture", architecture)
        elif isinstance(leaf, ReleaseUnavailableError):
            kind = leaf.kind.value
            add("error_code", leaf.error_code)
            if request is not None:
                request_fields_by_kind = {
                    ReleaseUnavailableKind.MISSING_BASES: ("channel", "revision"),
                    ReleaseUnavailableKind.CHANNEL_BASE_UNSUPPORTED: (
                        "architecture",
                        "base",
                        "channel",
                        "revision",
                    ),
                    ReleaseUnavailableKind.REVISION_NOT_FOUND: ("revision",),
                    ReleaseUnavailableKind.NO_SUITABLE_CHANNEL: ("architecture", "base", "revision"),
                    ReleaseUnavailableKind.CHANNEL_NOT_FOUND: ("architecture", "base", "channel"),
                    ReleaseUnavailableKind.TRACK_NOT_FOUND: ("architecture", "base", "track", "revision"),
                    ReleaseUnavailableKind.DEFAULT_RELEASE_NOT_FOUND: ("architecture", "base"),
                }
                for field in request_fields_by_kind[leaf.kind]:
                    add(field, getattr(request, field))

        entries.add((prefix, kind))
    return entries


def _bundle_diagnostic_metadata(diagnostic: BundleDiagnostic) -> list[tuple[str, str]]:
    """Translate one bundle diagnostic into execution metadata entries."""
    if isinstance(diagnostic, ApplicationReleaseDiagnostic):
        return sorted(_release_resolution_metadata(diagnostic.error, diagnostic.charm_name))
    if isinstance(diagnostic, UnresolvedApplicationDiagnostic):
        return [("failure:build_bundle:unresolved_application", diagnostic.charm_name)]
    if isinstance(diagnostic, UnresolvedIntegrationDiagnostic):
        return [
            (
                "failure:build_bundle:unresolved_integration",
                "/".join(f"{endpoint.charm_name}:{endpoint.endpoint}" for endpoint in diagnostic.endpoints),
            )
        ]
    if isinstance(diagnostic, UnfulfilledEndpointDiagnostic):
        entries = [
            (
                "failure:build_bundle:unfulfilled_endpoint",
                f"{diagnostic.endpoint.charm_name}:{diagnostic.endpoint.endpoint}",
            )
        ]
        if diagnostic.interface:
            entries.append(("failure:build_bundle:unfulfilled_interface", diagnostic.interface))
        return entries
    if isinstance(diagnostic, FeatureMismatchDiagnostic):
        return [
            (
                "failure:build_bundle:feature_mismatch",
                f"{diagnostic.requires.charm_name}:{diagnostic.requires.endpoint}"
                f"/{diagnostic.provides.charm_name}:{diagnostic.provides.endpoint}",
            ),
            ("failure:build_bundle:feature_mismatch:feature", diagnostic.feature),
        ]
    if isinstance(diagnostic, PeerChannelMismatchDiagnostic):
        entries = [
            (
                "failure:build_bundle:peer_channel_mismatch",
                f"{diagnostic.charm_name}:{diagnostic.endpoint}/{diagnostic.peer_charm_name}",
            )
        ]
        if diagnostic.required_track:
            entries.append(("failure:build_bundle:peer_channel_mismatch:required_track", diagnostic.required_track))
        if diagnostic.required_risk:
            entries.append(("failure:build_bundle:peer_channel_mismatch:required_risk", diagnostic.required_risk))
        if diagnostic.required_channel:
            entries.append(("failure:build_bundle:peer_channel_mismatch:required_channel", diagnostic.required_channel))
        if diagnostic.required_revision is not None:
            entries.append(
                (
                    "failure:build_bundle:peer_channel_mismatch:required_revision",
                    str(diagnostic.required_revision),
                )
            )
        return entries
    if isinstance(diagnostic, SubordinateBaseMismatchDiagnostic):
        return [
            (
                "failure:build_bundle:subordinate_base_mismatch",
                f"{diagnostic.subordinate_charm_name}:{diagnostic.subordinate_endpoint}"
                f"/{diagnostic.principal_charm_name}:{diagnostic.principal_endpoint}",
            ),
            ("failure:build_bundle:subordinate_base_mismatch:subordinate_base", diagnostic.subordinate_base),
            ("failure:build_bundle:subordinate_base_mismatch:principal_base", diagnostic.principal_base),
        ]
    return []


@pytest.fixture
def record_failure_execution_metadata(
    request: pytest.FixtureRequest, execution_metadata: Callable[[str, str | int], None]
) -> Iterator[None]:
    # Let the test run
    yield

    # Save the failure message
    if failure_message in request.node.stash:
        execution_metadata("failure:message", normalize_string(request.node.stash[failure_message]))

    # Save the skip message
    if skipped_message in request.node.stash:
        execution_metadata("skipped:message", normalize_string(request.node.stash[skipped_message]))

    # Save extra metadata from exception
    if failure_exception in request.node.stash:
        exc = request.node.stash[failure_exception]

        if isinstance(exc, JujuWaitTimeoutError):
            for application in exc.wait_state.noncompliant_applications.values():
                if application is None:
                    continue
                execution_metadata("failure:charm", application.charm)
                execution_metadata(
                    f"failure:charm:{application.charm}:status",
                    f"application:{application.status}:{normalize_string(application.message)}",
                )
            for unit in exc.wait_state.noncompliant_units.values():
                if unit is None:
                    continue
                execution_metadata("failure:charm", unit.charm)
                execution_metadata(
                    f"failure:charm:{unit.charm}:status",
                    f"unit:{unit.status}:{normalize_string(unit.message)}",
                )
            for unit_agent in exc.wait_state.noncompliant_unit_agents.values():
                if unit_agent is None:
                    continue
                execution_metadata("failure:charm", unit_agent.charm)
                execution_metadata(
                    f"failure:charm:{unit_agent.charm}:status",
                    f"unit_agent:{unit_agent.status}:{normalize_string(unit_agent.message)}",
                )
        elif isinstance(exc, CalledProcessError):
            cmd = " ".join(exc.cmd) if isinstance(exc.cmd, (list, tuple)) else exc.cmd
            execution_metadata("failure:cli:cmd", normalize_string(cmd))
            execution_metadata("failure:cli:return_code", str(exc.returncode))
            if exc.stdout:
                for line in normalize_string_multiline(exc.stdout):
                    execution_metadata("failure:cli:stdout", line)
            if exc.stderr:
                for line in normalize_string_multiline(exc.stderr):
                    execution_metadata("failure:cli:stderr", line)
        elif isinstance(exc, JujuValidationError):
            for results in exc.failed_validations.values():
                for result in results:
                    execution_metadata(f"failure:validator:interface:{result.interface}", result.status)
                    for check in result.checks:
                        if not check.passed:
                            execution_metadata(
                                f"failure:validator:interface:{result.interface}:check",
                                normalize_string(f"{check.name}: {check.message}"),
                            )
                    if result.error:
                        execution_metadata(
                            f"failure:validator:interface:{result.interface}:error",
                            normalize_string(result.error),
                        )
        elif isinstance(exc, UncompletableBundleError):
            for diagnostic in exc.diagnostics:
                for category, value in _bundle_diagnostic_metadata(diagnostic):
                    execution_metadata(category, value)
        elif isinstance(exc, ResourceDiscrepancyError):
            # Only the generically-applicable dimensions (resource_type and
            # qualifier) go in the key so downstream attachment rules can select
            # on them; run-specific context (state, model, snapshot detail) is
            # carried in the value.
            for discrepancy in exc.discrepancies:
                for entry in discrepancy.entries():
                    detail = (
                        f"state={entry.state} controller={entry.controller} model={entry.model} "
                        f"{entry.resource_type}={entry.snapshot.name}"
                    )
                    attributes = _format_discrepancy_attributes(entry)
                    value = f"{detail} {attributes}" if attributes else detail
                    execution_metadata(
                        f"resource_discrepancy:{entry.resource_type}:{entry.qualifier}",
                        normalize_string(value),
                    )


@pytest.fixture
def record_juju_execution_metadata(
    request: pytest.FixtureRequest,
    session_resource_registry: ResourceRegistry,
    execution_metadata: Callable[[str, str | int], None],
    require_temp_juju_controller_alive: None,
) -> Iterator[None]:
    yield

    # Save Juju version for each registered model
    client_and_models = get_juju_client_for_registered_models(request, session_resource_registry)
    if client_and_models is not None:
        juju_client, model_handles = client_and_models
        for handle in model_handles:
            execution_metadata("juju:version", str(juju_client.version(handle)))


@pytest.fixture(scope="session")
def git_client(logger: logging.Logger) -> GitClient | None:
    try:
        return GitClient(logger)
    except FileNotFoundError:
        return None


@pytest.fixture
def record_pipeline_version_execution_metadata(
    execution_metadata: Callable[[str, str | int], None],
    request: pytest.FixtureRequest,
    git_client: GitClient | None,
) -> None:
    if git_client is None:
        warnings.warn("Git is not installed; pipeline version metadata is unavailable.", stacklevel=2)
        return
    pipeline_path: Path = Path(request.config.rootpath) / ".github" / "workflows" / "charm-testing.yaml"
    repository_path = str(request.config.rootpath)

    # Get repository commit hash
    repository_result = git_client.run(
        "-C", repository_path, "--no-pager", "log", "-n", "1", "--pretty=format:%h", check=False
    )
    if repository_result.returncode == 0:
        execution_metadata("pipeline:ref", repository_result.stdout.strip())
    else:
        warnings.warn(f"Failed to get git commit hash: {repository_result.stderr.strip()}", stacklevel=2)

    # Get repository tag if it exists
    if repository_result.returncode == 0:
        repository_tag_result = git_client.run(
            "-C", repository_path, "describe", "--tags", "--exact-match", repository_result.stdout.strip(), check=False
        )
        if repository_tag_result.returncode == 0:
            execution_metadata("pipeline:tag", repository_tag_result.stdout.strip())
        elif "no tag exactly matches" in repository_tag_result.stderr.lower():
            warnings.warn("No tag exists in git repo pointing to this commit.", stacklevel=2)
        else:
            warnings.warn(f"Failed to get git tag: {repository_tag_result.stderr.strip()}", stacklevel=2)
    # Get pipeline workflow hash if file exists
    if pipeline_path.exists():
        pipeline_result = git_client.run(
            "-C",
            repository_path,
            "hash-object",
            "--",
            str(pipeline_path.resolve()),
            check=False,
        )
        if pipeline_result.returncode == 0:
            execution_metadata("pipeline:workflow_hash", pipeline_result.stdout.strip())
        else:
            warnings.warn(f"Failed to get pipeline workflow hash: {pipeline_result.stderr.strip()}", stacklevel=2)
    else:
        warnings.warn(f"Pipeline file not found: {pipeline_path}", stacklevel=2)


@pytest.fixture
def _is_running_on_kubernetes(juju_backend: JujuBackend, target_model_ref: JujuModelHandle) -> None:
    if not juju_backend.is_k8s_model(target_model_ref):
        pytest.skip("Not running on kubernetes.")


@pytest.fixture(scope="function")
def temp_juju_controller(
    juju_client: JujuClient,
    target_cloud: str,
    target_controller_bootstrap_constraints: dict[str, str],
    target_controller_bootstrap_config: dict[str, str],
    target_controller_bootstrap_metadata_source: Path | None,
    prefix: str,
    logger: logging.Logger,
) -> Iterator[str]:
    temp_controller_name = generate_juju_name(prefix)
    logger.info(f"Creating temporary fixture controller '{temp_controller_name}'.")
    juju_client.bootstrap_controller(
        cloud=target_cloud,
        controller=temp_controller_name,
        controller_constraints=target_controller_bootstrap_constraints,
        bootstrap_configuration=target_controller_bootstrap_config,
        metadata_source=target_controller_bootstrap_metadata_source,
    )

    yield temp_controller_name
    logger.info(f"Destroying temporary fixture controller '{temp_controller_name}'.")
    juju_client.kill_controller(controller=temp_controller_name)


@pytest.fixture
def require_temp_juju_controller_alive(request: pytest.FixtureRequest) -> None:
    """Ensure temp_juju_controller is set up before the depending fixture.

    Any fixture that queries model state during its teardown should depend on
    this so that the temporary controller is still alive when it runs (LIFO).
    """
    if "temp_juju_controller" in request.fixturenames:
        request.getfixturevalue("temp_juju_controller")


@pytest.fixture(scope="function")
def juju_controller_at_version(
    juju_client: JujuClient,
    target_cloud: str,
    target_controller_bootstrap_constraints: dict[str, str],
    target_upgrade_version: JujuVersion,
    target_controller_bootstrap_config: dict[str, str],
    target_controller_bootstrap_metadata_source: Path | None,
    prefix: str,
    logger: logging.Logger,
) -> Iterator[str]:
    """Bootstrap a controller pinned to the upgrade target version."""
    temp_controller_name = generate_juju_name(prefix)
    agent_version = str(target_upgrade_version)
    logger.info(f"Bootstrapping controller '{temp_controller_name}' at Juju {agent_version}.")
    juju_client.bootstrap_controller(
        cloud=target_cloud,
        controller=temp_controller_name,
        controller_constraints=target_controller_bootstrap_constraints,
        agent_version=agent_version,
        bootstrap_configuration=target_controller_bootstrap_config,
        metadata_source=target_controller_bootstrap_metadata_source,
    )

    yield temp_controller_name


@pytest.fixture
def target_upgrade_version(
    juju_client: JujuClient,
    juju_cli_version: JujuVersion,
    target_controller: str,
    request: pytest.FixtureRequest,
    logger: logging.Logger,
) -> JujuVersion | None:
    """Resolve the Juju version the controller should be upgraded to.

    Uses ``--juju-upgrade-target-version`` if provided, otherwise queries
    the GitHub releases API for the latest stable release above the current
    controller version.

    Returns ``None`` when no upgrade target is available (the controller is
    already at or above the latest stable release). Tests that consume this
    fixture should treat ``None`` as "nothing to do" and skip the
    upgrade-specific test flow.

    Cross-major upgrades are not supported.  Both the explicit and
    auto-detection paths restrict the target to the same major version as
    the current controller.
    """
    explicit = request.config.getoption("--juju-upgrade-target-version")
    controller_model = JujuModelHandle(controller=target_controller, model="controller")
    current = juju_client.version(controller_model)
    logger.info(f"Current Juju controller version: {current} (CLI: {juju_cli_version})")

    if explicit:
        target = JujuVersion.parse(str(explicit))
        if target <= current:
            logger.info(f"Explicit target {target} is not higher than current {current}; no upgrade needed.")
            return None
        if target.major != current.major:
            logger.info(
                f"Explicit target {target} has a different major version than current {current}; "
                "cross-major upgrades are not supported."
            )
            return None
        if target.major != juju_cli_version.major:
            pytest.skip(
                f"Cannot upgrade to {target}: the installed Juju client ({juju_cli_version}) "
                f"can only bootstrap {juju_cli_version.major}.x controllers. "
                "Install a Juju client at the target major version first."
            )
        logger.info(f"Selected explicit upgrade target: {target}")
        return target

    try:
        available = fetch_stable_juju_versions()
    except Exception as exc:
        pytest.skip(f"Unable to fetch Juju releases from GitHub: {exc}")

    logger.info(f"Fetched {len(available)} stable Juju releases from GitHub.")
    target_version = select_upgrade_target(current, available, allow_higher_major=False)
    if target_version is None:
        logger.info(f"No upgrade target above current version {current}; controller is already up to date.")
        return None

    logger.info(f"Selected upgrade target: {target_version}")
    return target_version
