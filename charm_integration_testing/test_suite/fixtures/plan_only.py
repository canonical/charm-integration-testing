# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Plan a run (``--plan-only``): resolve a run spec against an environment into a locked run plan.

Exit codes: ``0`` plan written, ``4`` invalid input (permanent), ``6`` the spec cannot be satisfied
(the JUnit file records why), ``7`` a planning dependency failed and the run should be retried.
"""

import logging
import os
import platform
from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from subprocess import CalledProcessError  # nosec B404
from typing import Any, Protocol

import pytest
import requests
import yaml
from _pytest import junitxml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from test_observer_client import TestObserverClient, TestObserverClientError
from utils import normalize_string
from utils.git import GitClient

from bundle_builder_x import (
    AppSpec,
    Bundle,
    BundleBuilder,
    BundleBuildFailureDiagnostic,
    Charm,
    CharmChannel,
    CharmhubClient,
    CharmReleaseNotFoundException,
    EndpointType,
    IntegrationSpec,
    JujuVersion,
    ModelSpec,
    OverridesClient,
    Solution,
    SpecFile,
    UncompletableBundleError,
    UnexpectedStoreResponseError,
)
from bundle_builder_x.charmhub_http import UnparsableCharmException
from bundle_builder_x.snapstore_http import DEFAULT_SNAPCRAFT_API_URL
from test_suite.fixtures.run_spec import (
    REGISTERED_CAPABILITY_FEATURES,
    RUN_SPEC_KEY,
    SUBSTRATE_FEATURES,
    EnvironmentSpec,
    HostEnvironmentSpec,
    HostSpec,
    LockedNeighborAppSpec,
    LockedRunSpec,
    LockedTargetAppSpec,
    Role,
    RoleEnvironmentSpec,
    RunSpec,
    validate_arch,
    validate_channel,
    validate_features,
)

PLAN_REJECTED_EXIT_CODE = 6
PLAN_ERROR_EXIT_CODE = 7
USAGE_ERROR_EXIT_CODE = 4
DEFAULT_JUJU_CHANNEL = "3/stable"
_HOST_ARCHITECTURES = {
    "x86_64": "amd64",
    "aarch64": "arm64",
    "ppc64le": "ppc64el",
    "s390x": "s390x",
    "riscv64": "riscv64",
}
_ENDPOINT_ROLES: dict[EndpointType, Role] = {EndpointType.PROVIDES: "provider", EndpointType.REQUIRES: "requirer"}
_OPPOSITE_ROLE: dict[Role, Role] = {"provider": "requirer", "requirer": "provider"}

logger = logging.getLogger("test_suite.plan_only")


class PlanRejectedError(Exception):
    """The spec cannot be satisfied in this environment; recorded in the JUnit file (exit 6)."""

    def __init__(self, category: str, *reasons: str, diagnostics: Sequence[tuple[str, str]] = ()) -> None:
        super().__init__(f"{category}: {'; '.join(reasons)}")
        self.category = category
        self.reasons = reasons
        self.diagnostics = tuple(diagnostics)


class PlanInfrastructureError(Exception):
    """A planning dependency failed or was unreachable; the run should be retried (exit 7)."""


@dataclass(frozen=True)
class SnapRelease:
    version: str
    revision: int


class JujuReleases(Protocol):
    def resolve(self, channel: str, arch: str) -> SnapRelease:
        """The Juju snap released in ``channel`` for ``arch``.

        Raises ``PlanRejectedError`` if the channel has no such release and ``PlanInfrastructureError``
        if the Snap Store cannot be queried.
        """


class _SnapChannel(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: str
    architecture: str


class _SnapChannelMapEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")

    channel: _SnapChannel
    version: str
    revision: int


class _SnapInfo(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)

    channel_map: list[_SnapChannelMapEntry] = Field(alias="channel-map")


class SnapStoreJujuReleases:
    """Juju snap releases from the Snap Store, fetched once per instance."""

    def __init__(self, session: requests.Session | None = None, timeout: float = 30) -> None:
        self._session = session if session is not None else requests.Session()
        self._timeout = timeout
        self._releases: dict[tuple[str, str], SnapRelease] | None = None

    def _fetch(self) -> dict[tuple[str, str], SnapRelease]:
        try:
            response = self._session.get(
                f"{DEFAULT_SNAPCRAFT_API_URL}/v2/snaps/info/juju",
                headers={"Snap-Device-Series": "16"},
                timeout=self._timeout,
            )
            response.raise_for_status()
            info = _SnapInfo.model_validate(response.json())
        except (requests.RequestException, ValueError) as exc:
            raise PlanInfrastructureError(f"Snap Store query for juju failed: {exc}") from exc
        return {
            (entry.channel.name, entry.channel.architecture): SnapRelease(entry.version, entry.revision)
            for entry in info.channel_map
        }

    def resolve(self, channel: str, arch: str) -> SnapRelease:
        if self._releases is None:
            self._releases = self._fetch()
        try:
            return self._releases[(channel, arch)]
        except KeyError:
            raise PlanRejectedError("incompatible_juju", f"juju {channel} has no {arch} release") from None


class BundleSolver(Protocol):
    def build(self, spec: SpecFile) -> Solution: ...


class CharmStore(Protocol):
    def charm_from_store(
        self,
        charm_name: str,
        ubuntu_arch: str,
        juju_version: JujuVersion,
        features: frozenset[str],
        charm_track: str | None = None,
        charm_risk: str | None = None,
        charm_revision: int | None = None,
        ubuntu_version: str | None = None,
        charm_branch: str | None = None,
    ) -> Charm: ...


class ObserverHistory(Protocol):
    def iter_historical_revisions_with_passing_deploy(
        self, charm_name: str, stage: str, current_revision: int, track: str
    ) -> Any: ...


@dataclass(frozen=True)
class PlanDependencies:
    """The external services planning consults; tests replace them."""

    juju_releases: JujuReleases
    bundle_solver: BundleSolver
    charm_store: CharmStore
    open_test_observer: Callable[[str, str], AbstractContextManager[ObserverHistory]]
    suite_commit: Callable[[], str]


def _create_dependencies(config: pytest.Config) -> PlanDependencies:
    overrides = Path(config.getoption("--charm-overrides", default="./static/charm-overrides/")).resolve()
    charmhub_client = CharmhubClient(
        logger=logger, overrides_client=OverridesClient(overrides=overrides, logger=logger)
    )

    def suite_commit() -> str:
        try:
            return GitClient().run("-C", str(config.rootpath), "rev-parse", "HEAD").stdout.strip()
        except (OSError, CalledProcessError) as exc:
            raise PlanInfrastructureError(f"Cannot determine the suite commit: {exc}") from exc

    return PlanDependencies(
        juju_releases=SnapStoreJujuReleases(),
        bundle_solver=BundleBuilder(charmhub_client=charmhub_client, logger=logger),
        charm_store=charmhub_client,
        open_test_observer=lambda api_url, token: TestObserverClient(logger=logger, api_url=api_url, token=token),
        suite_commit=suite_commit,
    )


def _local_arch() -> str:
    machine = platform.machine()
    try:
        return _HOST_ARCHITECTURES[machine]
    except KeyError:
        pytest.exit(f"Unsupported host architecture {machine!r}.", returncode=USAGE_ERROR_EXIT_CODE)


def _parse_offered_features(value: str | None, role: str) -> RoleEnvironmentSpec:
    if value is None or not value:
        raise ValueError(f"--{role}-offered-features is required for --plan-only.")
    entries = value.split(",")
    if any(not feature or feature != feature.strip() for feature in entries):
        raise ValueError(f"--{role}-offered-features must not contain empty features or surrounding whitespace.")
    if len(set(entries)) != len(entries):
        raise ValueError(f"--{role}-offered-features must not contain duplicate features.")

    architectures = [feature.partition("=")[2] for feature in entries if feature.startswith("arch=")]
    if len(architectures) != 1 or not architectures[0]:
        raise ValueError(f"--{role}-offered-features must contain exactly one arch=<architecture>.")
    if any(feature == "juju" or feature.startswith("juju=") for feature in entries):
        raise ValueError(f"--{role}-offered-features must not contain juju=; use the run spec's juju channel instead.")
    if any("=" in feature and not feature.startswith("arch=") for feature in entries):
        raise ValueError(f"--{role}-offered-features only accepts arch=<architecture> as a valued entry.")

    features = [feature for feature in entries if not feature.startswith("arch=")]
    try:
        validate_arch(architectures[0])
        validate_features(features, require_substrate=True, allow_multiple_substrates=True)
    except ValueError as exc:
        raise ValueError(f"Invalid --{role}-offered-features: {exc}") from exc
    return RoleEnvironmentSpec(arch=architectures[0], features=features)


def _offered_environment(config: pytest.Config, spec: RunSpec) -> EnvironmentSpec:
    target = _parse_offered_features(config.getoption("--target-offered-features"), "target")
    neighbor_value = config.getoption("--neighbor-offered-features")
    if spec.topology == "single-model":
        if neighbor_value is not None:
            raise ValueError("--neighbor-offered-features is only valid when the spec has a neighbor model.")
        neighbor = None
    else:
        neighbor = _parse_offered_features(neighbor_value, "neighbor")
    return EnvironmentSpec(
        host=HostEnvironmentSpec(arch=_local_arch()),
        target=target,
        neighbor=neighbor,
    )


def _check_architectures(spec: RunSpec, environment: EnvironmentSpec) -> None:
    target_arch = environment.target.arch
    problems = []
    if environment.host.arch != target_arch:
        problems.append(f"host is {environment.host.arch} but target is {target_arch}")
    if environment.neighbor is not None and environment.neighbor.arch != target_arch:
        problems.append(f"neighbor is {environment.neighbor.arch} but target is {target_arch}")
    if spec.target.arch is not None and spec.target.arch != target_arch:
        problems.append(f"spec pins target.arch {spec.target.arch} but the environment offers {target_arch}")
    if problems:
        raise PlanRejectedError("incompatible_constraints", *problems)


def _check_offered(requested: Sequence[str] | None, offered: Sequence[str], role: str) -> None:
    if missing := sorted(set(requested or ()) - set(offered)):
        raise PlanRejectedError(
            "unmet_feature", *(f"{role} requires {feature}, which is not offered" for feature in missing)
        )


def _select_substrate(requested: Sequence[str] | None, offered: Sequence[str], role: str) -> str:
    """Pick the single substrate for ``role`` from ``requested`` (or unambiguous ``offered``)."""
    _check_offered(requested, offered, role)
    requested_substrates = [feature for feature in (requested or ()) if feature in SUBSTRATE_FEATURES]
    if requested_substrates:
        return requested_substrates[0]
    offered_substrates = [feature for feature in offered if feature in SUBSTRATE_FEATURES]
    if len(offered_substrates) == 1:
        return offered_substrates[0]
    raise PlanRejectedError(
        "incompatible_constraints",
        f"{role}.features must select a substrate when environment.{role}.features offers multiple: "
        f"{', '.join(offered_substrates)}",
    )


@dataclass(frozen=True)
class _JujuResolution:
    client_channel: str
    role_channel: str
    host: SnapRelease
    target: SnapRelease
    neighbor: SnapRelease | None


def _resolve_juju(
    spec: RunSpec, environment: EnvironmentSpec, releases: JujuReleases, client_channel: str
) -> _JujuResolution:
    role_channel = spec.target.juju or DEFAULT_JUJU_CHANNEL
    host = releases.resolve(client_channel, environment.host.arch)
    target = releases.resolve(role_channel, environment.target.arch)
    neighbor = None
    if spec.neighbor is not None:
        neighbor_arch = environment.neighbor.arch if environment.neighbor else environment.target.arch
        neighbor = releases.resolve(role_channel, neighbor_arch)

    versions = {"host": host, "target": target, **({"neighbor": neighbor} if neighbor else {})}
    series = {(parsed.major, parsed.minor) for parsed in (JujuVersion.parse(r.version) for r in versions.values())}
    if len(series) > 1:
        detail = ", ".join(f"{role} {release.version}" for role, release in versions.items())
        raise PlanRejectedError(
            "incompatible_juju",
            f"Juju client channel {client_channel} and role channel {role_channel} resolve to different "
            f"major.minor versions: {detail}",
        )
    return _JujuResolution(client_channel, role_channel, host, target, neighbor)


def _model_features(environment_role: RoleEnvironmentSpec, substrate: str) -> frozenset[str]:
    return frozenset({substrate} | (set(environment_role.features) - SUBSTRATE_FEATURES))


def _bundle_spec(
    spec: RunSpec,
    target_features: frozenset[str],
    neighbor_features: frozenset[str] | None,
    target_arch: str,
    target_juju: str,
    neighbor_arch: str | None,
    neighbor_juju: str | None,
) -> SpecFile:
    target, neighbor = spec.target, spec.neighbor
    target_name = spec.target_application or target.charm
    base = target.base.split("@", 1)[1] if target.base else None
    applications = {
        target_name: AppSpec(charm=target.charm, channel=target.channel, revision=target.revision, base=base)
    }
    if neighbor is None:
        return SpecFile(
            models=[
                ModelSpec(
                    name="target",
                    arch=target_arch,
                    juju=target_juju,
                    features=target_features,
                    applications=applications,
                )
            ]
        )

    neighbor_name = spec.neighbor_application or neighbor.charm
    neighbor_app = AppSpec(charm=neighbor.charm, channel=neighbor.channel, revision=neighbor.revision)
    integration = {
        "application": target_name,
        "endpoint": target.endpoint,
        "remote_application": neighbor_name,
        "remote_endpoint": neighbor.endpoint,
    }
    has_integration = target.endpoint is not None and neighbor.endpoint is not None
    if spec.topology == "single-model":
        return SpecFile(
            models=[
                ModelSpec(
                    name="target",
                    arch=target_arch,
                    juju=target_juju,
                    features=target_features,
                    applications={**applications, neighbor_name: neighbor_app},
                    integrations=[IntegrationSpec(**integration)] if has_integration else [],
                    integration_mode="none" if not has_integration else "automatic",
                )
            ]
        )

    assert neighbor_features is not None
    assert neighbor_arch is not None and neighbor_juju is not None
    target_controller, neighbor_controller = (
        ("controller", "controller") if spec.topology == "cross-model" else ("target-controller", "neighbor-controller")
    )
    return SpecFile(
        models=[
            ModelSpec(
                name="target",
                controller=target_controller,
                arch=target_arch,
                juju=target_juju,
                features=target_features,
                applications=applications,
                integrations=[
                    IntegrationSpec(**integration, remote_model="neighbor", remote_controller=neighbor_controller)
                ],
            ),
            ModelSpec(
                name="neighbor",
                controller=neighbor_controller,
                arch=neighbor_arch,
                juju=neighbor_juju,
                features=neighbor_features,
                applications={neighbor_name: neighbor_app},
            ),
        ]
    )


def _build_bundles(solver: BundleSolver, spec: SpecFile) -> Solution:
    from test_suite.conftest import _bundle_diagnostic_metadata

    try:
        return solver.build(spec)
    except UncompletableBundleError as exc:
        if any(isinstance(diagnostic, BundleBuildFailureDiagnostic) for diagnostic in exc.diagnostics):
            raise PlanInfrastructureError(str(exc)) from exc
        diagnostics = [entry for diagnostic in exc.diagnostics for entry in _bundle_diagnostic_metadata(diagnostic)]
        raise PlanRejectedError("build_bundle", str(exc), diagnostics=diagnostics) from exc
    except CharmReleaseNotFoundException as exc:
        raise PlanRejectedError("build_bundle", str(exc)) from exc
    except UnparsableCharmException as exc:
        raise PlanInfrastructureError(f"Charmhub metadata could not be parsed: {exc}") from exc
    except UnexpectedStoreResponseError as exc:
        if exc.error_code == "name-not-found":
            raise PlanRejectedError("build_bundle", str(exc)) from exc
        raise PlanInfrastructureError(f"Charmhub query failed: {exc}") from exc
    except requests.RequestException as exc:
        raise PlanInfrastructureError(f"Charmhub query failed: {exc}") from exc


def _bundle_for(solution: Solution, role: str) -> Bundle:
    for bundle in solution.bundles:
        if bundle.model is not None and bundle.model.rsplit("/", 1)[-1] == role:
            return bundle
    raise ValueError(f"Bundle builder returned no bundle for the {role} model.")


def _deployment(bundle: Bundle) -> dict[str, object]:
    return {"format": "juju-bundle", "bundle": bundle.to_dict()}


def _endpoint_role(charm: Charm, endpoint: str, application: str) -> tuple[Role, str]:
    metadata = charm.endpoints.get(endpoint)
    if metadata is None:
        raise PlanRejectedError("incompatible_constraints", f"{application} has no endpoint {endpoint!r}")
    if metadata.type not in _ENDPOINT_ROLES:
        raise PlanRejectedError("incompatible_constraints", f"{application}:{endpoint} is a peer endpoint")
    return _ENDPOINT_ROLES[metadata.type], metadata.interface


def _pin_problems(spec: RunSpec, role: Role, interface: str) -> list[str]:
    target = spec.target
    problems = []
    if target.role is not None and target.role != role:
        problems.append(f"spec pins target.role {target.role} but {target.endpoint} is a {role} endpoint")
    if target.interface is not None and target.interface != interface:
        problems.append(f"spec pins target.interface {target.interface} but {target.endpoint} uses {interface}")
    return problems


def _check_pins(spec: RunSpec, role: Role, interface: str) -> None:
    if problems := _pin_problems(spec, role, interface):
        raise PlanRejectedError("incompatible_constraints", *problems)


def _resolve_endpoints(spec: RunSpec, target_charm: Charm, neighbor_charm: Charm) -> tuple[Role, str, Role]:
    """The target role, the shared interface and the neighbor role of the integration."""
    target, neighbor = spec.target, spec.neighbor
    assert neighbor is not None and target.endpoint is not None and neighbor.endpoint is not None
    target_role, interface = _endpoint_role(target_charm, target.endpoint, spec.target_application or target.charm)
    neighbor_role, neighbor_interface = _endpoint_role(
        neighbor_charm, neighbor.endpoint, spec.neighbor_application or neighbor.charm
    )
    problems = _pin_problems(spec, target_role, interface)
    if neighbor_role != _OPPOSITE_ROLE[target_role]:
        problems.append(f"target {target.endpoint} and neighbor {neighbor.endpoint} are both {target_role} endpoints")
    if neighbor_interface != interface:
        problems.append(f"neighbor {neighbor.endpoint} uses {neighbor_interface} but target uses {interface}")
    if problems:
        raise PlanRejectedError("incompatible_constraints", *problems)
    return target_role, interface, neighbor_role


def _capabilities(
    bundle: Bundle, substrate: str, requested: Sequence[str] | None, offered: Sequence[str], role: str
) -> list[str]:
    required = (bundle.required_features & REGISTERED_CAPABILITY_FEATURES) - SUBSTRATE_FEATURES
    capabilities = sorted(required | {substrate} | set(requested or ()))
    _check_offered(capabilities, offered, role)
    return capabilities


def _channel_string(channel: CharmChannel, pinned: str | None) -> str:
    """The resolved channel, keeping the spelling of an equivalent pinned channel."""
    if pinned is not None and CharmChannel.model_validate(pinned).model_dump() == channel.model_dump():
        return pinned
    return "/".join(part for part in (channel.explicit_track, channel.risk, channel.branch) if part)


def _test_observer_api(config: pytest.Config) -> str | None:
    return config.getoption("--test-observer-api", default=None) or os.environ.get("TEST_OBSERVER_API") or None


def _resolve_downgrade_revision(
    config: pytest.Config,
    deps: PlanDependencies,
    target_charm: Charm,
    model_arch: str,
    juju_version: JujuVersion,
    model_features: frozenset[str],
) -> int | None:
    channel = target_charm.channel
    api_url = _test_observer_api(config)
    if not api_url:
        logger.warning("Test Observer is not configured; downgrade_revision is null.")
        return None
    if channel.branch:
        logger.warning("Channel %s has a branch; downgrade_revision is null.", channel)
        return None
    token = (os.environ.get("TEST_OBSERVER_TOKEN") or "").strip()
    if not token:
        logger.warning("TEST_OBSERVER_TOKEN is not set; downgrade_revision is null.")
        return None

    def supports_environment(revision: int) -> bool:
        try:
            deps.charm_store.charm_from_store(
                charm_name=target_charm.name,
                ubuntu_arch=model_arch,
                juju_version=juju_version,
                features=model_features,
                charm_track=channel.track,
                charm_risk=channel.risk,
                charm_revision=revision,
                ubuntu_version=target_charm.ubuntu_version,
            )
        except CharmReleaseNotFoundException:
            return False
        return True

    try:
        with deps.open_test_observer(api_url.strip(), token) as test_observer:
            for revision in test_observer.iter_historical_revisions_with_passing_deploy(
                charm_name=target_charm.name,
                stage=channel.risk or "stable",
                current_revision=target_charm.revision,
                track=channel.explicit_track,
            ):
                if supports_environment(revision):
                    return int(revision)
    except TestObserverClientError as exc:
        raise PlanInfrastructureError(f"Test Observer query failed: {exc}") from exc
    except requests.RequestException as exc:
        raise PlanInfrastructureError(f"Charmhub query failed: {exc}") from exc
    logger.warning(
        "No earlier revision of %s supports this environment; downgrade_revision is null.", target_charm.name
    )
    return None


def build_plan(
    config: pytest.Config, spec: RunSpec, environment: EnvironmentSpec, deps: PlanDependencies
) -> LockedRunSpec:
    """Resolve ``spec`` against ``environment``; raises ``PlanRejectedError`` or ``PlanInfrastructureError``."""
    _check_architectures(spec, environment)
    cross_model = spec.topology != "single-model"
    if cross_model and environment.neighbor is None:
        raise PlanRejectedError(
            "unmet_feature", f"topology {spec.topology} requires a neighbor slot, which is not offered"
        )
    neighbor_environment = environment.neighbor if cross_model else None

    target_substrate = _select_substrate(spec.target.features, environment.target.features, "target")
    neighbor_substrate = None
    if neighbor_environment is not None:
        neighbor_substrate = _select_substrate(
            spec.neighbor.features if spec.neighbor else None, neighbor_environment.features, "neighbor"
        )

    juju = _resolve_juju(
        spec,
        environment,
        deps.juju_releases,
        config.getoption("--juju-channel", default=DEFAULT_JUJU_CHANNEL),
    )
    target_features = _model_features(environment.target, target_substrate)
    neighbor_features = None
    if neighbor_environment is not None and neighbor_substrate is not None and juju.neighbor is not None:
        neighbor_features = _model_features(neighbor_environment, neighbor_substrate)

    solution = _build_bundles(
        deps.bundle_solver,
        _bundle_spec(
            spec,
            target_features,
            neighbor_features,
            target_arch=environment.target.arch,
            target_juju=juju.target.version,
            neighbor_arch=neighbor_environment.arch if neighbor_environment else None,
            neighbor_juju=juju.neighbor.version if juju.neighbor else None,
        ),
    )
    target_bundle = _bundle_for(solution, "target")
    neighbor_bundle = _bundle_for(solution, "neighbor") if cross_model else None
    target_name = spec.target_application or spec.target.charm
    target_charm = target_bundle.applications[target_name].charm

    neighbor_charm = None
    if spec.neighbor is not None:
        neighbor_name = spec.neighbor_application or spec.neighbor.charm
        neighbor_charm = (neighbor_bundle or target_bundle).applications[neighbor_name].charm

    target_capabilities = _capabilities(
        target_bundle, target_substrate, spec.target.features, environment.target.features, "target"
    )
    neighbor_capabilities = None
    if neighbor_bundle is not None and neighbor_environment is not None and neighbor_substrate is not None:
        neighbor_capabilities = _capabilities(
            neighbor_bundle,
            neighbor_substrate,
            spec.neighbor.features if spec.neighbor else None,
            neighbor_environment.features,
            "neighbor",
        )

    target_role = interface = neighbor_role = None
    if neighbor_charm is not None and spec.target.endpoint is not None:
        target_role, interface, neighbor_role = _resolve_endpoints(spec, target_charm, neighbor_charm)
    elif spec.target.endpoint is not None:
        target_role, interface = _endpoint_role(target_charm, spec.target.endpoint, target_name)
        _check_pins(spec, target_role, interface)

    downgrade_revision = _resolve_downgrade_revision(
        config, deps, target_charm, environment.target.arch, JujuVersion.parse(juju.target.version), target_features
    )

    locked_neighbor = None
    if spec.neighbor is not None and neighbor_charm is not None and juju.neighbor is not None:
        locked_neighbor = LockedNeighborAppSpec(
            charm=spec.neighbor.charm,
            application=spec.neighbor_application or spec.neighbor.charm,
            channel=_channel_string(neighbor_charm.channel, spec.neighbor.channel),
            revision=neighbor_charm.revision,
            arch=environment.neighbor.arch if environment.neighbor else environment.target.arch,
            juju=juju.role_channel,
            juju_version=juju.neighbor.version,
            base=f"ubuntu@{neighbor_charm.ubuntu_version}",
            features=neighbor_capabilities,
            endpoint=spec.neighbor.endpoint,
            role=neighbor_role,
            interface=interface,
            deployment=_deployment(neighbor_bundle) if neighbor_bundle is not None else None,
        )

    try:
        return LockedRunSpec(
            version=spec.version,
            topology=spec.topology,
            suite_commit=deps.suite_commit(),
            origin=spec,
            host=HostSpec(
                arch=environment.host.arch,
                juju=juju.client_channel,
                juju_version=juju.host.version,
                juju_revision=juju.host.revision,
            ),
            target=LockedTargetAppSpec(
                charm=spec.target.charm,
                application=target_name,
                channel=_channel_string(target_charm.channel, spec.target.channel),
                revision=target_charm.revision,
                downgrade_revision=downgrade_revision,
                arch=environment.target.arch,
                juju=juju.role_channel,
                juju_version=juju.target.version,
                base=f"ubuntu@{target_charm.ubuntu_version}",
                features=target_capabilities,
                endpoint=spec.target.endpoint,
                role=target_role,
                interface=interface,
                deployment=_deployment(target_bundle),
            ),
            neighbor=locked_neighbor,
            tests=spec.tests,
        )
    except ValidationError as exc:
        raise PlanRejectedError(
            "incompatible_constraints", f"the resolved plan does not fulfill the spec: {exc}"
        ) from exc


def write_plan(plan: LockedRunSpec, output: Path) -> None:
    document: dict[str, Any] = plan.model_dump(mode="json", exclude_none=True)
    # A locked plan requires the key, where null means that no downgrade candidate exists.
    document["target"].setdefault("downgrade_revision", None)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--target-offered-features",
        type=str,
        default=None,
        help="Comma-separated target environment offer: arch=<architecture> plus registered capability names.",
    )
    parser.addoption(
        "--neighbor-offered-features",
        type=str,
        default=None,
        help="Comma-separated neighbor environment offer: arch=<architecture> plus registered capability names.",
    )
    parser.addoption(
        "--juju-channel",
        type=str,
        default=DEFAULT_JUJU_CHANNEL,
        help="Juju client snap channel (default: 3/stable).",
    )
    parser.addoption(
        "--plan-only",
        action="store_true",
        default=False,
        help="Resolve --spec into a run plan at --plan-output and exit without running tests.",
    )
    parser.addoption(
        "--plan-output",
        type=Path,
        default=None,
        help="Path of the run plan written by --plan-only.",
    )


def pytest_configure(config: pytest.Config) -> None:
    plan_only: bool = config.getoption("--plan-only")
    if not plan_only:
        if config.getoption("--plan-output") is not None:
            raise pytest.UsageError("--plan-output requires --plan-only.")
        return
    if config.getoption("--plan-output") is None:
        raise pytest.UsageError("--plan-only requires --plan-output.")
    if config.getoption("--spec", default=None) is None:
        raise pytest.UsageError("--plan-only requires --spec.")
    if config.getoption("--locked", default=False):
        raise pytest.UsageError("--plan-only cannot be combined with --locked.")
    if config.getoption("--environment", default=None) is not None:
        raise pytest.UsageError("--plan-only cannot be combined with --environment; use offered-feature options.")
    if config.getoption("--test-observer-api", default=None) and not os.environ.get("TEST_OBSERVER_TOKEN"):
        raise pytest.UsageError("--test-observer-api requires TEST_OBSERVER_TOKEN.")
    try:
        validate_channel(config.getoption("--juju-channel"))
    except ValueError as exc:
        raise pytest.UsageError(f"Invalid --juju-channel: {exc}") from exc


def _record_rejection(config: pytest.Config, error: PlanRejectedError) -> None:
    reporter = config.stash.get(junitxml.xml_key, None)
    if reporter is None:
        return
    reporter.add_global_property("charm_qa:planning:failure:message", normalize_string(str(error)))
    for reason in error.reasons:
        reporter.add_global_property(f"charm_qa:planning:failure:{error.category}", normalize_string(reason))
    for name, value in error.diagnostics:
        property_name = name if name.startswith("failure:") else f"failure:{name}"
        reporter.add_global_property(f"charm_qa:planning:{property_name}", normalize_string(value))


def _record_infrastructure_failure(config: pytest.Config, error: PlanInfrastructureError) -> None:
    reporter = config.stash.get(junitxml.xml_key, None)
    if reporter is not None:
        reporter.add_global_property("charm_qa:planning:failure:message", normalize_string(str(error)))


def _clear_items(config: pytest.Config, items: list[pytest.Item]) -> None:
    if items:
        config.hook.pytest_deselected(items=items)
        items.clear()


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Plan the run instead of running it, before the scheduler plans the tests."""
    if not config.getoption("--plan-only"):
        return
    spec = config.stash[RUN_SPEC_KEY]
    assert isinstance(spec, RunSpec)

    unknown = set(spec.tests or ()) - {getattr(item, "originalname", item.name) for item in items}
    _clear_items(config, items)
    if unknown:
        pytest.exit(f"Run spec selects unknown tests: {', '.join(sorted(unknown))}.", returncode=USAGE_ERROR_EXIT_CODE)
    output = Path(config.getoption("--plan-output"))
    if not output.is_absolute():
        output = config.invocation_params.dir / output

    try:
        environment = _offered_environment(config, spec)
        write_plan(build_plan(config, spec, environment, _create_dependencies(config)), output)
    except PlanRejectedError as exc:
        _record_rejection(config, exc)
        pytest.exit(f"Run spec rejected: {exc}", returncode=PLAN_REJECTED_EXIT_CODE)
    except PlanInfrastructureError as exc:
        _record_infrastructure_failure(config, exc)
        pytest.exit(f"Planning failed: {exc}", returncode=PLAN_ERROR_EXIT_CODE)
    except ValueError as exc:
        pytest.exit(f"Invalid planning input: {exc}", returncode=USAGE_ERROR_EXIT_CODE)
    pytest.exit(f"Run plan written to {output}.", returncode=0)
