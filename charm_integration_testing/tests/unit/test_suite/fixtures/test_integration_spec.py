# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from inspect import unwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from juju import JujuApplicationInfo, JujuModelHandle
from juju.models import CharmChannel
from test_suite.fixtures.integration_spec import _resolve_deployed_charm, local_charm_context, target_deployed_charm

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
    model = JujuModelHandle(model="test", controller="ctrl")
    resolver = unwrap(local_charm_context)(request, model, "target", "amd64")
    result = unwrap(target_deployed_charm)(store, client, model, "target", "amd64", {}, resolver)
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
        lambda *_: local,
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
            store, juju_client, JujuModelHandle(model="test", controller="ctrl"), "target", {}, "amd64", lambda *_: None
        )
        is None
    )
    store.charm_from_store.assert_not_called()


@pytest.mark.parametrize(
    ("base", "arch", "branch"),
    [("22.04", "amd64", ""), ("22.04", "amd64", "feature"), (None, "arm64", "")],
)
def test_deployed_selectors_reach_charmhub(base: str | None, arch: str, branch: str) -> None:
    model = JujuModelHandle(model="my-model", controller="my-controller")
    client, store = MagicMock(), MagicMock()
    client.list_applications.return_value = {
        "my-app": JujuApplicationInfo(
            charm="my-charm",
            revision=1,
            channel=CharmChannel(track="1.0", risk="stable", branch=branch),
            base=base,
        )
    }

    _resolve_deployed_charm(store, client, model, "my-app", {}, arch, lambda *_: None)

    store.charm_from_store.assert_called_once_with(
        "my-charm",
        charm_revision=1,
        charm_track="1.0",
        charm_risk="stable",
        charm_branch=branch or None,
        ubuntu_arch=arch,
        ubuntu_version=base,
    )
