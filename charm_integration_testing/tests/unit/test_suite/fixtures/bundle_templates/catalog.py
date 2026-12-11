# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest
from juju import JujuVersion

from bundle_builder_x import (
    BundleBuilder,
    Charm,
    CharmChannel,
    CharmEndpoint,
    CharmhubClient,
    CharmReleaseNotFoundException,
    EndpointType,
    PlatformMismatchError,
    ReleaseRequest,
    ReleaseUnavailableError,
    ReleaseUnavailableKind,
    Solution,
    SpecFile,
    UnexpectedStoreResponseError,
)
from bundle_builder_x import (
    JujuVersion as BundleJujuVersion,
)
from bundle_builder_x.charm import EndpointScope
from bundle_builder_x.features import substrate_platform

__all__ = ["CharmChannel", "UnexpectedStoreResponseError"]


class Catalog(CharmhubClient):
    def __init__(self, cmr: bool) -> None:
        super().__init__()
        endpoint = CharmEndpoint(
            type=EndpointType.REQUIRES,
            interface="juju-info",
            optional=False,
            scope=EndpointScope.GLOBAL if cmr else EndpointScope.CONTAINER,
        )
        self.charms = [
            Charm(
                name="nrpe",
                channel="2/stable",
                revision=100,
                ubuntu_arch="amd64",
                ubuntu_version="24.04",
                subordinate=not cmr,
                endpoints={"general-info": endpoint},
                platforms=["machine"],
            ),
            Charm(
                name="nrpe",
                channel="1/stable",
                revision=200,
                ubuntu_arch="amd64",
                ubuntu_version="22.04",
                subordinate=not cmr,
                endpoints={"general-info": endpoint},
                platforms=["machine"],
            ),
            Charm(
                name="nrpe",
                channel="1/stable",
                revision=50,
                ubuntu_arch="amd64",
                ubuntu_version="22.04",
                subordinate=not cmr,
                endpoints={"general-info": endpoint},
                platforms=["machine"],
            ),
            Charm(
                name="nrpe",
                channel="1/stable",
                revision=60,
                ubuntu_arch="amd64",
                ubuntu_version="22.04",
                subordinate=not cmr,
                endpoints={"general-info": endpoint},
                platforms=["kubernetes"],
            ),
            Charm(
                name="ubuntu",
                channel="latest/stable",
                revision=300,
                ubuntu_arch="amd64",
                ubuntu_version="22.04",
                platforms=["machine"],
                endpoints={
                    "juju-info": CharmEndpoint(
                        type=EndpointType.PROVIDES,
                        interface="juju-info",
                    )
                },
            ),
        ]

    def charm_from_store(
        self,
        charm_name: str,
        ubuntu_arch: str,
        juju_version: BundleJujuVersion | None = None,
        features: frozenset[str] | None = None,
        charm_track: str | None = None,
        charm_risk: str | None = None,
        charm_revision: int | None = None,
        ubuntu_version: str | None = None,
        charm_branch: str | None = None,
    ) -> Charm:
        platform = substrate_platform(features) if features is not None else None
        self.last_platform = platform
        self.last_juju_version = juju_version
        self.last_features = features
        self.last_revision = charm_revision
        self.last_track = charm_track
        self.last_risk = charm_risk
        if charm_revision == 70:
            raise ReleaseUnavailableError(
                kind=ReleaseUnavailableKind.REVISION_NOT_FOUND,
                request=ReleaseRequest(
                    charm_name=charm_name,
                    architecture=ubuntu_arch,
                    platform=platform,
                    juju_version=str(juju_version) if juju_version is not None else None,
                    base=ubuntu_version,
                    revision=charm_revision,
                ),
                detail="Synthetic unavailable historical revision",
            )
        for charm in self.charms:
            if (
                charm.name == charm_name
                and (charm_track is None or charm.channel.explicit_track == (charm_track or "latest"))
                and (charm_risk is None or charm.channel.risk == charm_risk)
                and (charm_revision is None or charm.revision == charm_revision)
                and (ubuntu_version is None or charm.ubuntu_version == ubuntu_version)
            ):
                if platform is not None and platform not in charm.platforms:
                    raise PlatformMismatchError(
                        request=ReleaseRequest(
                            charm_name=charm_name,
                            architecture=ubuntu_arch,
                            platform=platform,
                            juju_version=str(juju_version) if juju_version is not None else None,
                            base=ubuntu_version,
                            channel=str(charm.channel),
                            revision=charm.revision,
                        ),
                        requested_platform=platform,
                        supported_platforms=tuple(charm.platforms),
                    )
                return charm
        raise CharmReleaseNotFoundException("No matching synthetic release")

    def charm_metadata_from_store(
        self,
        charm_name: str,
        ubuntu_arch: str,
        charm_track: str | None = None,
        charm_risk: str | None = None,
        charm_revision: int | None = None,
        ubuntu_version: str | None = None,
        charm_branch: str | None = None,
    ) -> Charm:
        return self.charm_from_store(
            charm_name=charm_name,
            ubuntu_arch=ubuntu_arch,
            charm_track=charm_track,
            charm_risk=charm_risk,
            charm_revision=charm_revision,
            ubuntu_version=ubuntu_version,
            charm_branch=charm_branch,
        )

    def get_charm_channels(self, charm_name: str) -> list[CharmChannel]:
        return sorted({c.channel for c in self.charms if c.name == charm_name})

    def find_charms(
        self, provides: str | None = None, requires: str | None = None, features: frozenset[str] | None = None
    ) -> set[str]:
        return set()


class CountingBuilder(BundleBuilder):
    def __init__(self, charmhub_client: CharmhubClient) -> None:
        super().__init__(charmhub_client=charmhub_client)
        self.builds = 0
        self.spec: SpecFile | None = None

    def build(self, spec: SpecFile) -> Solution:
        self.builds += 1
        self.spec = spec
        return super().build(spec)


@pytest.fixture(scope="session")
def juju_cli_version() -> JujuVersion:
    return JujuVersion(3, 6, 29)


@pytest.fixture(scope="session")
def charmhub_client(is_cmr_test: bool) -> Catalog:
    return Catalog(is_cmr_test)


@pytest.fixture(scope="session")
def bundle_builder(charmhub_client: CharmhubClient) -> CountingBuilder:
    return CountingBuilder(charmhub_client=charmhub_client)
