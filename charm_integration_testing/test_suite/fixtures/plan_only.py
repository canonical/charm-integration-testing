# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Plan a run (``--plan-only``): resolve a run spec against an environment into a locked run plan.

Exit codes: ``0`` plan written, ``4`` invalid input (permanent), ``6`` the spec cannot be satisfied
(the JUnit file records why), ``7`` a planning dependency failed and the run should be retried.
"""

import logging
import os
import tempfile
from collections.abc import Callable, Collection, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from subprocess import CalledProcessError  # nosec B404
from typing import Any, Protocol

import pytest
import requests
import yaml
from _pytest import junitxml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from test_observer_client import TestObserverClient, TestObserverClientError
from utils import normalize_string
from utils.git import GitClient

from bundle_builder_x import (
    Bundle,
    BundleBuilder,
    BundleBuildFailureDiagnostic,
    Charm,
    CharmChannel,
    CharmhubClient,
    CharmReleaseNotFoundException,
    EndpointType,
    JujuVersion,
    OverridesClient,
    Solution,
    SpecFile,
    UncompletableBundleError,
    UnexpectedStoreResponseError,
)
from bundle_builder_x.charmhub_http import UnparsableCharmException
from bundle_builder_x.snapstore_http import DEFAULT_SNAPCRAFT_API_URL
from test_suite.fixtures.environment import CAPABILITIES, SUBSTRATE_CAPABILITIES, EnvironmentSpec, RoleEnvironmentSpec
from test_suite.fixtures.run_spec.builder import to_builder_spec
from test_suite.fixtures.run_spec.locked import _check_pins as _validate_requested_pins
from test_suite.fixtures.run_spec.locked import validate_resolved
from test_suite.fixtures.run_spec.plugin import ENVIRONMENT_SPEC_KEY, RUN_SPEC_KEY
from test_suite.fixtures.run_spec.schema import (
    AppSpec,
    ExplicitChannel,
    HostSpec,
    JujuClientSpec,
    NeighborAppSpec,
    Role,
    RunSpec,
    requested_capabilities,
)

PLAN_REJECTED_EXIT_CODE = 6
PLAN_ERROR_EXIT_CODE = 7
USAGE_ERROR_EXIT_CODE = 4
DEFAULT_JUJU_CHANNEL = "3/stable"
_ENDPOINT_ROLES: dict[EndpointType, Role] = {EndpointType.PROVIDES: "provider", EndpointType.REQUIRES: "requirer"}
_OPPOSITE_ROLE: dict[Role, Role] = {"provider": "requirer", "requirer": "provider"}

logger = logging.getLogger("test_suite.plan_only")


def capabilities(role: AppSpec) -> frozenset[str]:
    return frozenset(name.replace("_", "-") for name in requested_capabilities(role))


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
        *,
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


def _check_architectures(spec: RunSpec, environment: EnvironmentSpec) -> None:
    target_arch = environment.target.arch
    problems = []
    if environment.host.arch != target_arch:
        problems.append(f"host is {environment.host.arch} but target is {target_arch}")
    if (
        spec.topology != "single-model"
        and environment.neighbor is not None
        and environment.neighbor.arch != target_arch
    ):
        problems.append(f"neighbor is {environment.neighbor.arch} but target is {target_arch}")
    if spec.target.arch is not None and spec.target.arch != target_arch:
        problems.append(f"spec pins target.arch {spec.target.arch} but the environment offers {target_arch}")
    if spec.host is not None and spec.host.arch is not None and spec.host.arch != environment.host.arch:
        problems.append(f"spec pins host.arch {spec.host.arch} but the environment offers {environment.host.arch}")
    if spec.neighbor is not None and spec.neighbor.arch is not None:
        offered = environment.neighbor.arch if spec.topology != "single-model" and environment.neighbor else target_arch
        if spec.neighbor.arch != offered:
            problems.append(f"spec pins neighbor.arch {spec.neighbor.arch} but the environment offers {offered}")
    if problems:
        raise PlanRejectedError("incompatible_constraints", *problems)


def _check_offered(requested: Collection[str], offered: Collection[str], role: str) -> None:
    if missing := sorted(set(requested or ()) - set(offered)):
        raise PlanRejectedError(
            "unmet_feature", *(f"{role} requires {feature}, which is not offered" for feature in missing)
        )


def _select_substrate(requested: Collection[str], offered: Collection[str], role: str) -> str:
    """Pick the single substrate for ``role`` from ``requested`` (or unambiguous ``offered``)."""
    _check_offered(requested, offered, role)
    requested_substrates = sorted(set(requested) & set(SUBSTRATE_CAPABILITIES))
    if requested_substrates:
        return requested_substrates[0]
    offered_substrates = sorted(set(offered) & set(SUBSTRATE_CAPABILITIES))
    if len(offered_substrates) == 1:
        return offered_substrates[0]
    raise PlanRejectedError(
        "incompatible_constraints",
        f"{role} must select a substrate when environment.{role} offers multiple: {', '.join(offered_substrates)}",
    )


@dataclass(frozen=True)
class _JujuResolution:
    client_channel: str
    role_channel: str
    neighbor_channel: str
    host: SnapRelease
    target: SnapRelease
    neighbor: SnapRelease | None


def _resolve_juju(
    spec: RunSpec, environment: EnvironmentSpec, releases: JujuReleases, client_channel: str | None
) -> _JujuResolution:
    if spec.juju is not None and spec.juju.channel is not None:
        if client_channel is not None and client_channel != spec.juju.channel:
            raise PlanRejectedError("incompatible_juju", "specified Juju client channels conflict")
        client_channel = spec.juju.channel
    client_channel = client_channel or DEFAULT_JUJU_CHANNEL
    role_channel = spec.target.juju or DEFAULT_JUJU_CHANNEL
    neighbor_channel = spec.neighbor.juju if spec.neighbor and spec.neighbor.juju else role_channel
    host = releases.resolve(client_channel, environment.host.arch)
    target = releases.resolve(role_channel, environment.target.arch)
    neighbor = None
    if spec.neighbor is not None:
        neighbor_arch = (
            environment.neighbor.arch
            if spec.topology != "single-model" and environment.neighbor
            else environment.target.arch
        )
        neighbor = releases.resolve(neighbor_channel, neighbor_arch)
        if spec.topology == "single-model" and (neighbor_channel != role_channel or neighbor.version != target.version):
            raise PlanRejectedError("incompatible_juju", "applications in one model must use the same Juju release")

    pins = (
        ("host.juju_version", spec.host.juju_version if spec.host else None, host.version),
        ("host.juju_revision", spec.host.juju_revision if spec.host else None, host.revision),
        ("target.juju_version", spec.target.juju_version, target.version),
        (
            "neighbor.juju_version",
            spec.neighbor.juju_version if spec.neighbor else None,
            neighbor.version if neighbor else None,
        ),
    )
    for name, requested, current in pins:
        if requested is not None and requested != current:
            raise PlanRejectedError(
                "incompatible_juju",
                f"cannot verify {name} {requested} against the current channel release {current}",
            )

    versions = {"host": host, "target": target, **({"neighbor": neighbor} if neighbor else {})}
    try:
        parsed_versions = [JujuVersion.parse(release.version) for release in versions.values()]
    except ValueError as exc:
        raise PlanInfrastructureError(f"Snap Store returned an invalid Juju version: {exc}") from exc
    series = {(parsed.major, parsed.minor) for parsed in parsed_versions}
    if len(series) > 1:
        detail = ", ".join(f"{role} {release.version}" for role, release in versions.items())
        raise PlanRejectedError(
            "incompatible_juju",
            f"Juju client channel {client_channel} and role channel {role_channel} resolve to different "
            f"major.minor versions: {detail}",
        )
    return _JujuResolution(client_channel, role_channel, neighbor_channel, host, target, neighbor)


def _model_features(environment_role: RoleEnvironmentSpec, substrate: str) -> frozenset[str]:
    return frozenset({substrate} | (set(environment_role.capabilities) - set(SUBSTRATE_CAPABILITIES)))


def _required_capability_flags(capabilities: Collection[str]) -> dict[str, bool]:
    return {capability.replace("-", "_"): True for capability in capabilities}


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
    documents = list(yaml.safe_load_all(bundle.export()))
    result: dict[str, object] = {"format": "juju-bundle", "bundle": documents[0]}
    if len(documents) > 1:
        result["overlays"] = documents[1:]
    return result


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
    if neighbor.role is not None and neighbor.role != neighbor_role:
        problems.append(
            f"spec pins neighbor.role {neighbor.role} but {neighbor.endpoint} is a {neighbor_role} endpoint"
        )
    if neighbor.interface is not None and neighbor.interface != neighbor_interface:
        problems.append(
            f"spec pins neighbor.interface {neighbor.interface} but {neighbor.endpoint} uses {neighbor_interface}"
        )
    if problems:
        raise PlanRejectedError("incompatible_constraints", *problems)
    return target_role, interface, neighbor_role


def _fill_endpoints(spec: RunSpec, target_charm: Charm, neighbor_charm: Charm) -> RunSpec:
    assert spec.neighbor is not None
    candidates = []
    for target_name, target_endpoint in target_charm.endpoints.items():
        target_role = _ENDPOINT_ROLES.get(target_endpoint.type)
        if target_role is None or spec.target.endpoint not in (None, target_name):
            continue
        if spec.target.role not in (None, target_role) or spec.target.interface not in (
            None,
            target_endpoint.interface,
        ):
            continue
        for neighbor_name, neighbor_endpoint in neighbor_charm.endpoints.items():
            neighbor_role = _ENDPOINT_ROLES.get(neighbor_endpoint.type)
            if neighbor_role != _OPPOSITE_ROLE[target_role] or neighbor_endpoint.interface != target_endpoint.interface:
                continue
            if spec.neighbor.endpoint not in (None, neighbor_name):
                continue
            if spec.neighbor.role not in (None, neighbor_role) or spec.neighbor.interface not in (
                None,
                neighbor_endpoint.interface,
            ):
                continue
            candidates.append((target_name, neighbor_name))
    if len(candidates) != 1:
        raise PlanRejectedError(
            "incompatible_constraints", f"cannot uniquely resolve endpoints: {len(candidates)} matching pairs"
        )
    target_name, neighbor_name = candidates[0]
    return spec.model_copy(
        update={
            "target": spec.target.model_copy(update={"endpoint": target_name}),
            "neighbor": spec.neighbor.model_copy(update={"endpoint": neighbor_name}),
        }
    )


def _capabilities(
    bundle: Bundle, substrate: str, requested: Collection[str], offered: Collection[str], role: str
) -> list[str]:
    required = {capability for capability in CAPABILITIES if getattr(bundle, capability.replace("-", "_")) is True}
    capabilities = sorted(required | {substrate} | set(requested))
    _check_offered(capabilities, offered, role)
    return capabilities


def _channel_string(channel: CharmChannel, pinned: str | None) -> str:
    """The resolved channel, keeping the spelling of an equivalent pinned channel."""
    if pinned is not None and CharmChannel.model_validate(pinned).model_dump() == channel.model_dump():
        return pinned
    return "/".join(part for part in (channel.explicit_track, channel.risk, channel.branch) if part)


def _test_observer_api(config: pytest.Config) -> str | None:
    return config.getoption("--test-observer-api", default=None) or os.environ.get("TEST_OBSERVER_API") or None


def _supports_downgrade(
    deps: PlanDependencies, charm: Charm, arch: str, juju: JujuVersion, features: frozenset[str], revision: int
) -> bool:
    channel = charm.channel
    try:
        deps.charm_store.charm_from_store(
            charm_name=charm.name,
            ubuntu_arch=arch,
            juju_version=juju,
            features=features,
            charm_track=channel.track,
            charm_risk=channel.risk,
            charm_revision=revision,
            ubuntu_version=charm.ubuntu_version,
            charm_branch=channel.branch,
        )
    except CharmReleaseNotFoundException:
        return False
    except UnparsableCharmException as exc:
        raise PlanInfrastructureError(f"Charmhub metadata could not be parsed: {exc}") from exc
    except UnexpectedStoreResponseError as exc:
        if exc.error_code == "name-not-found":
            return False
        raise PlanInfrastructureError(f"Charmhub query failed: {exc}") from exc
    except requests.RequestException as exc:
        raise PlanInfrastructureError(f"Charmhub query failed: {exc}") from exc
    return True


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

    try:
        with deps.open_test_observer(api_url.strip(), token) as test_observer:
            for revision in test_observer.iter_historical_revisions_with_passing_deploy(
                charm_name=target_charm.name,
                stage=channel.risk or "stable",
                current_revision=target_charm.revision,
                track=channel.explicit_track,
            ):
                if _supports_downgrade(deps, target_charm, model_arch, juju_version, model_features, revision):
                    return int(revision)
    except TestObserverClientError as exc:
        raise PlanInfrastructureError(f"Test Observer query failed: {exc}") from exc
    except requests.RequestException as exc:
        raise PlanInfrastructureError(f"Charmhub query failed: {exc}") from exc
    logger.warning(
        "No earlier revision of %s supports this environment; downgrade_revision is null.", target_charm.name
    )
    return None


def build_plan(config: pytest.Config, spec: RunSpec, environment: EnvironmentSpec, deps: PlanDependencies) -> RunSpec:
    """Resolve ``spec`` against ``environment``; raises ``PlanRejectedError`` or ``PlanInfrastructureError``."""
    _check_architectures(spec, environment)
    cross_model = spec.topology != "single-model"
    if cross_model and environment.neighbor is None:
        raise PlanRejectedError(
            "unmet_feature", f"topology {spec.topology} requires a neighbor slot, which is not offered"
        )
    neighbor_environment = environment.neighbor if cross_model else None

    target_requested = capabilities(spec.target)
    _check_offered(target_requested, environment.target.capabilities, "target")
    target_substrate = _select_substrate(
        target_requested.intersection(SUBSTRATE_CAPABILITIES), environment.target.capabilities, "target"
    )
    neighbor_substrate = None
    if neighbor_environment is not None:
        if spec.neighbor is not None:
            _check_offered(capabilities(spec.neighbor), neighbor_environment.capabilities, "neighbor")
        neighbor_substrate = _select_substrate(
            capabilities(spec.neighbor).intersection(SUBSTRATE_CAPABILITIES) if spec.neighbor else frozenset(),
            neighbor_environment.capabilities,
            "neighbor",
        )

    juju = _resolve_juju(
        spec,
        environment,
        deps.juju_releases,
        config.getoption("--juju-channel", default=None),
    )
    target_features = _model_features(environment.target, target_substrate)
    neighbor_features = None
    if neighbor_environment is not None and neighbor_substrate is not None and juju.neighbor is not None:
        neighbor_features = _model_features(neighbor_environment, neighbor_substrate)

    def solve(candidate: RunSpec) -> Solution:
        return _build_bundles(
            deps.bundle_solver,
            to_builder_spec(
                candidate,
                target_features,
                neighbor_features,
                target_arch=environment.target.arch,
                target_juju=juju.target.version,
                neighbor_arch=neighbor_environment.arch if neighbor_environment else None,
                neighbor_juju=juju.neighbor.version if juju.neighbor else None,
            ),
        )

    planned_spec = spec
    solution = solve(planned_spec)
    target_bundle = _bundle_for(solution, "target")
    neighbor_bundle = _bundle_for(solution, "neighbor") if cross_model else None
    target_name = spec.target_application or spec.target.charm
    target_charm = target_bundle.applications[target_name].charm

    neighbor_charm = None
    if spec.neighbor is not None:
        neighbor_name = spec.neighbor_application or spec.neighbor.charm
        neighbor_charm = (neighbor_bundle or target_bundle).applications[neighbor_name].charm
        needs_integration = (
            cross_model
            or spec.target.endpoint is not None
            or spec.neighbor.endpoint is not None
            or spec.target.role is not None
            or spec.neighbor.role is not None
            or spec.target.interface is not None
            or spec.neighbor.interface is not None
        )
        if needs_integration and (spec.target.endpoint is None or spec.neighbor.endpoint is None):
            planned_spec = _fill_endpoints(spec, target_charm, neighbor_charm)
            solution = solve(planned_spec)
            target_bundle = _bundle_for(solution, "target")
            neighbor_bundle = _bundle_for(solution, "neighbor") if cross_model else None
            target_charm = target_bundle.applications[target_name].charm
            neighbor_charm = (neighbor_bundle or target_bundle).applications[neighbor_name].charm

    target_capabilities = _capabilities(
        target_bundle, target_substrate, target_requested, environment.target.capabilities, "target"
    )
    neighbor_capabilities = None
    if neighbor_bundle is not None and neighbor_environment is not None and neighbor_substrate is not None:
        neighbor_capabilities = _capabilities(
            neighbor_bundle,
            neighbor_substrate,
            capabilities(spec.neighbor) if spec.neighbor else frozenset(),
            neighbor_environment.capabilities,
            "neighbor",
        )

    target_role = interface = neighbor_role = None
    if neighbor_charm is not None and planned_spec.target.endpoint is not None:
        target_role, interface, neighbor_role = _resolve_endpoints(planned_spec, target_charm, neighbor_charm)

    downgrade_revision = (
        spec.target.downgrade_revision
        if "downgrade_revision" in spec.target.model_fields_set
        else _resolve_downgrade_revision(
            config,
            deps,
            target_charm,
            environment.target.arch,
            JujuVersion.parse(juju.target.version),
            frozenset({"juju", *target_features}),
        )
    )
    if "downgrade_revision" in spec.target.model_fields_set and downgrade_revision is not None:
        if downgrade_revision >= target_charm.revision or not _supports_downgrade(
            deps,
            target_charm,
            environment.target.arch,
            JujuVersion.parse(juju.target.version),
            frozenset({"juju", *target_features}),
            downgrade_revision,
        ):
            raise PlanRejectedError("incompatible_constraints", "the pinned downgrade revision is not compatible")

    locked_neighbor = None
    if spec.neighbor is not None and neighbor_charm is not None and juju.neighbor is not None:
        locked_neighbor = NeighborAppSpec(
            charm=spec.neighbor.charm,
            application=spec.neighbor_application or spec.neighbor.charm,
            channel=_channel_string(neighbor_charm.channel, spec.neighbor.channel),
            revision=neighbor_charm.revision,
            arch=neighbor_environment.arch if neighbor_environment else environment.target.arch,
            juju=juju.neighbor_channel,
            juju_version=juju.neighbor.version,
            base=f"ubuntu@{neighbor_charm.ubuntu_version}",
            **_required_capability_flags(neighbor_capabilities or ()),
            endpoint=planned_spec.neighbor.endpoint if planned_spec.neighbor else None,
            role=neighbor_role,
            interface=interface,
            deployment=_deployment(neighbor_bundle) if neighbor_bundle is not None else None,
        )

    try:
        plan = RunSpec(
            version=spec.version,
            topology=spec.topology,
            suite_commit=deps.suite_commit(),
            origin=spec.origin or spec,
            juju=JujuClientSpec(channel=juju.client_channel),
            host=HostSpec(
                arch=environment.host.arch,
                juju_version=juju.host.version,
                juju_revision=juju.host.revision,
            ),
            target={
                "charm": spec.target.charm,
                "application": target_name,
                "channel": _channel_string(target_charm.channel, spec.target.channel),
                "revision": target_charm.revision,
                "downgrade_revision": downgrade_revision,
                "arch": environment.target.arch,
                "juju": juju.role_channel,
                "juju_version": juju.target.version,
                "base": f"ubuntu@{target_charm.ubuntu_version}",
                **_required_capability_flags(target_capabilities),
                "endpoint": planned_spec.target.endpoint,
                "role": target_role,
                "interface": interface,
                "deployment": _deployment(target_bundle),
            },
            neighbor=locked_neighbor,
            tests=spec.tests,
        )
        _validate_requested_pins(plan, spec, "")
        validate_resolved(plan)
        return plan
    except (ValidationError, ValueError) as exc:
        raise PlanRejectedError(
            "incompatible_constraints", f"the resolved plan does not fulfill the spec: {exc}"
        ) from exc


def write_plan(plan: RunSpec, output: Path) -> None:
    document: dict[str, Any] = plan.model_dump(mode="json", by_alias=True, exclude_none=True)
    document["target"].setdefault("downgrade_revision", None)
    if plan.origin is not None and "downgrade_revision" in plan.origin.target.model_fields_set:
        document["origin"]["target"]["downgrade_revision"] = plan.origin.target.downgrade_revision
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent, delete=False) as handle:
            temporary = Path(handle.name)
            yaml.safe_dump(document, handle, sort_keys=False)
        os.link(temporary, output)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--juju-channel",
        type=str,
        default=None,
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
    output = Path(config.getoption("--plan-output"))
    if not output.is_absolute():
        output = config.invocation_params.dir / output
    if os.path.lexists(output):
        raise pytest.UsageError(f"--plan-output already exists: {output}; choose a new path.")
    if config.getoption("--spec", default=None) is None:
        raise pytest.UsageError("--plan-only requires --spec.")
    if config.getoption("--locked", default=False):
        raise pytest.UsageError("--plan-only cannot be combined with --locked.")
    if config.getoption("--environment", default=None) is None:
        raise pytest.UsageError("--plan-only requires --environment.")
    if config.getoption("--test-observer-api", default=None) and not os.environ.get("TEST_OBSERVER_TOKEN"):
        raise pytest.UsageError("--test-observer-api requires TEST_OBSERVER_TOKEN.")
    try:
        channel = config.getoption("--juju-channel")
        if channel is not None:
            TypeAdapter(ExplicitChannel).validate_python(channel)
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
        environment = config.stash.get(ENVIRONMENT_SPEC_KEY, None)
        if environment is None:
            pytest.exit("Invalid planning input: --plan-only requires --environment.", returncode=USAGE_ERROR_EXIT_CODE)
        write_plan(build_plan(config, spec, environment, _create_dependencies(config)), output)
    except PlanRejectedError as exc:
        _record_rejection(config, exc)
        pytest.exit(f"Run spec rejected: {exc}", returncode=PLAN_REJECTED_EXIT_CODE)
    except PlanInfrastructureError as exc:
        _record_infrastructure_failure(config, exc)
        pytest.exit(f"Planning failed: {exc}", returncode=PLAN_ERROR_EXIT_CODE)
    except OSError as exc:
        error = PlanInfrastructureError(f"Cannot write plan to {output}: {exc}")
        _record_infrastructure_failure(config, error)
        pytest.exit(f"Planning failed: {error}", returncode=PLAN_ERROR_EXIT_CODE)
    except ValueError as exc:
        pytest.exit(f"Invalid planning input: {exc}", returncode=USAGE_ERROR_EXIT_CODE)
    pytest.exit(f"Run plan written to {output}.", returncode=0)
