# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Shared test infrastructure for offline logic tests.

These tests use a stub CharmhubClient that serves charms from an in-memory
registry, making all tests fully offline and deterministic.
"""

from bundle_builder_x import CharmReleaseNotFoundException
from bundle_builder_x.bundle import Bundle, Solution
from bundle_builder_x.bundle_builder import BundleBuilder
from bundle_builder_x.charm import (
    Charm,
    CharmChannel,
    CharmConfigValue,
    CharmEndpoint,
    CharmEndpointProxy,
    CharmResourceValue,
    EndpointType,
)
from bundle_builder_x.charmhub import CharmhubClient
from bundle_builder_x.constraints_dsl import parse_constraint
from bundle_builder_x.juju_version import JujuVersion
from bundle_builder_x.spec import AppSpec, IntegrationSpec, ModelSpec, SpecFile

# A representative Juju version string used by all logic tests.
# Uses an explicit version (no "/") so DomainBuilder parses it directly
# without calling the Snapstore API.
JUJU_VERSION = "3.6.0"


class CharmhubClientStub(CharmhubClient):
    """A drop-in stub for CharmhubClient that serves charms from an in-memory registry.

    Accepts multiple Charm objects at construction time.  When multiple charms
    share the same name (e.g. two versions on different channels), the stub
    attempts to match on track/risk first before falling back to the first
    registered entry.

    Does NOT make any network calls, so tests are fully offline.
    """

    def __init__(self, *charms: Charm) -> None:
        super().__init__()
        self._by_name: dict[str, list[Charm]] = {}
        for charm in charms:
            self._by_name.setdefault(charm.name, []).append(charm)

    def charm_from_store(
        self,
        charm_name: str,
        ubuntu_arch: str,
        juju_version: JujuVersion | None = None,
        platform: str | None = None,
        charm_track: str | None = None,
        charm_risk: str | None = None,
        charm_revision: int | None = None,
        ubuntu_version: str | None = None,
        charm_branch: str | None = None,
        features: frozenset[str] | None = None,
    ) -> Charm:
        candidates = self._by_name.get(charm_name, [])
        if not candidates:
            raise CharmReleaseNotFoundException(f"No charm {charm_name!r} in stub registry")

        # Prefer exact track + risk match.
        if charm_track is not None:
            for c in candidates:
                if c.channel.explicit_track == charm_track:
                    if charm_risk is None or c.channel.risk == charm_risk:
                        if ubuntu_version is None or c.ubuntu_version == ubuntu_version:
                            return c

        # Fall back to risk-only match.
        if charm_risk is not None:
            for c in candidates:
                if c.channel.risk == charm_risk:
                    if ubuntu_version is None or c.ubuntu_version == ubuntu_version:
                        return c

        # Fall back to ubuntu_version match.
        if ubuntu_version is not None:
            for c in candidates:
                if c.ubuntu_version == ubuntu_version:
                    return c

        # Fall back to first registered charm with that name.
        return candidates[0]

    def find_charms(
        self,
        provides: str | None = None,
        requires: str | None = None,
        platform: str | None = None,
    ) -> set[str]:
        result: set[str] = set()
        for charms in self._by_name.values():
            charm = charms[0]  # representative; interface set is same across channel variants
            for ep in charm.endpoints.values():
                if provides is not None and ep.type == EndpointType.PROVIDES and ep.interface == provides:
                    result.add(charm.name)
                    break
                if requires is not None and ep.type == EndpointType.REQUIRES and ep.interface == requires:
                    result.add(charm.name)
                    break
        return result

    def get_charm_channels(self, charm_name: str) -> list[CharmChannel]:
        return sorted({charm.channel for charm in self._by_name.get(charm_name, [])})


class StrictChannelCatalog(CharmhubClientStub):
    """Filter a synthetic catalog by channel, revision and base for solver tests."""

    _RISKS = ("stable", "candidate", "beta", "edge")

    def charm_from_store(
        self,
        charm_name: str,
        ubuntu_arch: str,
        juju_version: JujuVersion | None = None,
        platform: str | None = None,
        charm_track: str | None = None,
        charm_risk: str | None = None,
        charm_revision: int | None = None,
        ubuntu_version: str | None = None,
        charm_branch: str | None = None,
        features: frozenset[str] | None = None,
    ) -> Charm:
        matches = [
            c
            for c in self._by_name.get(charm_name, [])
            if (charm_track is None or c.channel.explicit_track == (charm_track or "latest"))
            and (charm_risk is None or c.channel.risk == charm_risk)
            and c.channel.branch == (charm_branch or "")
            and (charm_revision is None or c.revision == charm_revision)
            and (ubuntu_version is None or c.ubuntu_version == ubuntu_version)
        ]
        if not matches:
            raise CharmReleaseNotFoundException(f"No {charm_name} on {charm_track}/{charm_risk} for {ubuntu_version}")
        return min(matches, key=lambda c: self._RISKS.index(c.channel.risk))


def make_charm(
    name: str,
    endpoints: dict[str, CharmEndpoint] | None = None,
    constraint_strs: list[str] | None = None,
    channel: str = "stable",
    proxies: list[CharmEndpointProxy] | None = None,
    priority: float = 1.0,
    revision: int = 1,
    ubuntu_version: str = "22.04",
    subordinate: bool = False,
    configs: dict[str, list[CharmConfigValue]] | None = None,
    config_defaults: dict[str, CharmConfigValue] | None = None,
    resources: dict[str, list[CharmResourceValue]] | None = None,
) -> Charm:
    """Build a minimal Charm suitable for use in logic tests."""
    return Charm(
        name=name,
        channel=CharmChannel.model_validate(channel),
        revision=revision,
        ubuntu_version=ubuntu_version,
        ubuntu_arch="amd64",
        subordinate=subordinate,
        endpoints=endpoints or {},
        constraints=[parse_constraint(c) for c in (constraint_strs or [])],
        proxies=proxies or [],
        priority=priority,
        platforms=["machine", "kubernetes"],
        configs=configs or {},
        config_defaults=config_defaults or {},
        resources=resources or {},
    )


def build_single_model(
    builder: BundleBuilder,
    applications: dict[str, AppSpec],
    integrations: list[IntegrationSpec] | None = None,
    platform: str = "kubernetes",
) -> Bundle:
    """Build a single-model bundle for testing."""
    spec = SpecFile(
        models=[
            ModelSpec(
                name="default",
                applications=applications,
                integrations=integrations or [],
                platform=platform,
                juju=JUJU_VERSION,
                features=frozenset(
                    {"k8s-api" if platform == "kubernetes" else "lxd-api", "arch=amd64", f"juju={JUJU_VERSION}"}
                ),
            )
        ]
    )
    solution = builder.build(spec)
    return solution.bundles[0]


def build_multi_model(
    builder: BundleBuilder,
    models: list[ModelSpec],
) -> Solution:
    """Build a multi-model bundle for testing."""
    spec = SpecFile(
        models=[
            model
            if model.features is not None
            else model.model_copy(
                update={
                    "features": frozenset(
                        {
                            "k8s-api" if model.platform == "kubernetes" else "lxd-api",
                            f"arch={model.arch}",
                            f"juju={model.juju if '/' not in model.juju else JUJU_VERSION}",
                        }
                    )
                }
            )
            for model in models
        ]
    )
    return builder.build(spec)
