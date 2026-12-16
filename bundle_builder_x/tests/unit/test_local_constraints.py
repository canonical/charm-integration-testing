# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from pathlib import Path
from typing import Any, Iterator, cast
from zipfile import ZipFile

import pytest
import yaml

from bundle_builder_x import AppSpec, BundleBuilder, IntegrationSpec, ModelSpec, OverridesClient, SpecFile
from bundle_builder_x.bundle_builder import UncompletableBundleError
from bundle_builder_x.candidate_discovery import CandidateDiscovery, DependencyAlternative, ReleaseRequirements
from bundle_builder_x.charm import Charm
from bundle_builder_x.charmhub import CharmhubClient
from bundle_builder_x.charmhub_http import (
    CharmConfigSchema,
    CharmhubBase,
    CharmhubHttpClient,
    CharmMetadata,
    RefreshAction,
    RefreshResponse,
)
from bundle_builder_x.domain import DomainModel

from .test_charmhub import _refresh_response_with_charm


def _metadata(name: str) -> dict[str, Any]:
    def endpoints(names: list[str], interface: str) -> dict[str, Any]:
        return {name: {"interface": interface, "optional": True} for name in names}

    if name == "mysql-router-k8s":
        provides = endpoints(["metrics-endpoint", "grafana-dashboard"], "observability")
        requires = {"backend-database": {"interface": "mysql_client"}}
    elif name == "mysql-k8s":
        provides = endpoints(
            ["database", "mysql", "mysql-root", "metrics-endpoint", "grafana-dashboard", "replication-offer"],
            "mysql_client",
        )
        requires = endpoints(["replication"], "mysql_async")
    else:
        provides = endpoints(["config-server"], "sharding")
        requires = endpoints(["sharding", "ldap", "ldap-certificate-transfer"], "sharding")
    return {"name": name, "containers": {"workload": {}}, "provides": provides, "requires": requires}


@pytest.mark.parametrize(
    ("name", "channel", "peer_channel", "revision", "passes"),
    [
        ("mysql-router-k8s", "8.4/stable", "8.4/stable", 0, True),
        ("mysql-router-k8s", "8.4/stable", "8.0/stable", 0, False),
        ("mysql-router-k8s", "8.4/stable", "8.4/edge", 0, False),
        ("mongodb-k8s", "8/stable", "8/stable", 0, False),
        ("mongodb-k8s", "8/stable", "8/stable", 289, True),
    ],
)
def test_local_target_with_published_peer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    channel: str,
    peer_channel: str,
    revision: int,
    passes: bool,
) -> None:
    """Exercise real repository overrides and solver with offline store responses."""
    mongo = name == "mongodb-k8s"
    peer = "mongodb-k8s" if mongo else "mysql-k8s"
    peer_revision = 289 if mongo else 470
    base = CharmhubBase(channel="24.04", architecture="amd64")
    config = {"options": {"role": {"type": "string", "default": "replication"}}} if mongo else {}
    artifact = tmp_path / "target.charm"
    with ZipFile(artifact, "w") as archive:
        archive.writestr("metadata.yaml", yaml.safe_dump(_metadata(name)))
        archive.writestr("config.yaml", yaml.safe_dump(config))
        archive.writestr(
            "manifest.yaml",
            yaml.safe_dump({"bases": [{"name": "ubuntu", "channel": "24.04", "architectures": ["amd64"]}]}),
        )
    calls: list[RefreshAction] = []
    discover = CandidateDiscovery.candidates

    def candidates(
        self: CandidateDiscovery,
        alternative: DependencyAlternative,
        model: DomainModel,
        current: Charm,
        required: ReleaseRequirements,
        pins: list[ReleaseRequirements],
        *,
        widen: bool = True,
    ) -> Iterator[Charm]:
        assert current.source_path is None, "Local artifacts must not enter store replacement discovery"
        return discover(self, alternative, model, current, required, pins, widen=widen)

    monkeypatch.setattr(CandidateDiscovery, "candidates", candidates)

    class Store:
        def refresh(self, action: RefreshAction) -> RefreshResponse:
            calls.append(action)
            assert action.charm_name == peer
            assert action.charm_revision in (None, peer_revision)
            result = _refresh_response_with_charm(
                peer, peer_revision, CharmMetadata.model_validate(_metadata(peer)), [base]
            )
            assert result.charm is not None
            return result.model_copy(
                update={
                    "effective_channel": peer_channel,
                    "charm": result.charm.model_copy(update={"config": CharmConfigSchema.model_validate(config)}),
                }
            )

    client = CharmhubClient(
        http_client=cast(CharmhubHttpClient, Store()),
        overrides_client=OverridesClient(overrides=Path(__file__).resolve().parents[3] / "static/charm-overrides"),
    )
    spec = SpecFile(
        models=[
            ModelSpec(
                name="test",
                platform="kubernetes",
                arch="amd64",
                juju="3.6.30",
                applications={
                    "target": AppSpec(charm=name, local_charm=artifact, channel=channel, revision=revision),
                    "peer": AppSpec(charm=peer, channel=peer_channel, revision=peer_revision, base="24.04"),
                },
                integrations=[
                    IntegrationSpec(
                        application="target",
                        endpoint="sharding" if mongo else "backend-database",
                        remote_application="peer",
                        remote_endpoint="config-server" if mongo else "database",
                    )
                ],
            )
        ]
    )
    if passes:
        bundle = BundleBuilder(client).build(spec).bundles[0]
        assert bundle.applications["target"].charm.source_path == artifact
        assert bundle.applications["peer"].charm.source_path is None
        assert bundle.applications["peer"].charm.revision == peer_revision
    else:
        with pytest.raises(UncompletableBundleError):
            BundleBuilder(client).build(spec)
    # Only the pinned peer was fetched: no store replacement for the local target.
    assert calls
    assert all(call.charm_name == peer for call in calls)
