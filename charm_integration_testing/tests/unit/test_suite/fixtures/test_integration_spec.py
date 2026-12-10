# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from inspect import unwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from juju import JujuApplicationInfo, JujuModelHandle
from juju.models import CharmChannel
from test_suite.fixtures.integration_spec import _resolve_deployed_charm, target_deployed_charm

from bundle_builder_x import Charm


def test_resumed_local_deployment_uses_saved_target_without_cli_file_option() -> None:
    request, client, store = MagicMock(), MagicMock(), MagicMock()
    request.config.getoption.return_value = None
    target = Charm(
        name="my-charm",
        source_path=Path("/tmp/local.charm"),
        channel="8/stable",
        revision=42,
        ubuntu_arch="amd64",
        ubuntu_version="24.04",
        endpoints={},
        platforms=["kubernetes"],
    )
    request.getfixturevalue.return_value = target
    client.list_applications.return_value = {
        "target": JujuApplicationInfo(charm="my-charm", revision=1, is_local=True, channel=None)
    }
    result = unwrap(target_deployed_charm)(
        request,
        store,
        client,
        JujuModelHandle(model="test", controller="ctrl"),
        "target",
        "amd64",
        {},
    )
    assert result is target
    request.getfixturevalue.assert_called_once_with("target_resolved_charm")
    client.list_applications.assert_called_once()
    store.charm_from_store.assert_not_called()


@pytest.mark.parametrize("origin", ["local", "charmhub"])
def test_deployed_origin_selects_local_metadata_or_store(origin: str) -> None:
    from jubilant.statustypes import AppStatus
    from juju_jubilant.backend import JubilantBackend

    status = AppStatus(
        charm="local:my-charm-4" if origin == "local" else "my-charm",
        charm_name="my-charm",
        charm_origin=origin,
        charm_rev=4,
        exposed=False,
        charm_channel="" if origin == "local" else "8/stable",
    )
    info = JubilantBackend._application_info_from_status(status)
    assert info.revision == 4
    local = Charm(
        name="my-charm",
        source_path=Path("/tmp/local.charm"),
        channel="8/stable",
        revision=0,
        ubuntu_arch="amd64",
        ubuntu_version="24.04",
        endpoints={},
        platforms=["kubernetes"],
    )
    juju_client, store = MagicMock(), MagicMock()
    juju_client.list_applications.return_value = {"target": info}
    result = _resolve_deployed_charm(
        store,
        juju_client,
        JujuModelHandle(model="test", controller="ctrl"),
        "target",
        {},
        "amd64",
        local_target=local,
    )
    if origin == "local":
        assert result is local
        assert result.revision == 0
        store.charm_from_store.assert_not_called()
    else:
        assert result is store.charm_from_store.return_value
        assert store.charm_from_store.call_args.kwargs["charm_revision"] == 4


def test_unknown_local_deployment_never_queries_store() -> None:
    juju_client, store = MagicMock(), MagicMock()
    juju_client.list_applications.return_value = {
        "target": JujuApplicationInfo(
            charm="other", revision=3, is_local=True, channel=CharmChannel(track="8", risk="stable", branch="")
        )
    }
    assert (
        _resolve_deployed_charm(
            store, juju_client, JujuModelHandle(model="test", controller="ctrl"), "target", {}, "amd64"
        )
        is None
    )
    store.charm_from_store.assert_not_called()


class TestResolveDeployedCharmBase:
    """``_resolve_deployed_charm`` must pass the deployed application's Ubuntu base through to
    ``CharmhubClient.charm_from_store`` so base-scoped overrides resolve for the actual deployed
    base, rather than ``CharmhubClient`` silently picking the first base a revision supports.
    """

    def _application_info(self, base: str | None, branch: str = "") -> JujuApplicationInfo:
        return JujuApplicationInfo(
            charm="my-charm",
            revision=1,
            channel=CharmChannel(track="1.0", risk="stable", branch=branch),
            base=base,
        )

    def test_passes_deployed_base_to_charm_from_store(self) -> None:
        # GIVEN an application deployed on a known Ubuntu base
        model_ref = JujuModelHandle(model="my-model", controller="my-controller")
        juju_client = MagicMock()
        juju_client.list_applications.return_value = {"my-app": self._application_info(base="22.04")}
        charmhub_client = MagicMock()

        # WHEN resolving the deployed charm for that application
        _resolve_deployed_charm(charmhub_client, juju_client, model_ref, "my-app", cache={}, arch="amd64")

        # THEN the resolved base is threaded through as ubuntu_version
        charmhub_client.charm_from_store.assert_called_once()
        assert charmhub_client.charm_from_store.call_args.kwargs["ubuntu_version"] == "22.04"
        assert charmhub_client.charm_from_store.call_args.kwargs["ubuntu_arch"] == "amd64"

    def test_passes_deployed_channel_branch_to_charm_from_store(self) -> None:
        # GIVEN an application deployed from a channel branch
        model_ref = JujuModelHandle(model="my-model", controller="my-controller")
        juju_client = MagicMock()
        juju_client.list_applications.return_value = {"my-app": self._application_info(base="22.04", branch="feature")}
        charmhub_client = MagicMock()

        # WHEN resolving the deployed charm for that application
        _resolve_deployed_charm(charmhub_client, juju_client, model_ref, "my-app", cache={}, arch="amd64")

        # THEN Charmhub receives the branch along with the other channel selectors
        assert charmhub_client.charm_from_store.call_args.kwargs["charm_branch"] == "feature"

    def test_passes_none_when_base_is_unknown(self) -> None:
        # GIVEN an application with no resolvable base
        model_ref = JujuModelHandle(model="my-model", controller="my-controller")
        juju_client = MagicMock()
        juju_client.list_applications.return_value = {"my-app": self._application_info(base=None)}
        charmhub_client = MagicMock()

        # WHEN resolving the deployed charm for that application
        _resolve_deployed_charm(charmhub_client, juju_client, model_ref, "my-app", cache={}, arch="arm64")

        # THEN ubuntu_version is explicitly None rather than omitted
        charmhub_client.charm_from_store.assert_called_once()
        assert charmhub_client.charm_from_store.call_args.kwargs["ubuntu_version"] is None
        assert charmhub_client.charm_from_store.call_args.kwargs["ubuntu_arch"] == "arm64"
