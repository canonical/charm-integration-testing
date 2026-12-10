# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from inspect import unwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from chaos_client import MetaChaosClient
from chaos_client.meta_client import ChaosResourceConstraintsError
from juju import CharmChannel, JujuApplicationInfo, JujuModelHandle
from test_suite.fixtures.integration_spec import local_charm_contexts
from test_suite.fixtures.resource_tracking import _resolve_resource_tracking_skips

from bundle_builder_x import Charm

MODEL = JujuModelHandle(controller="controller", model="model")


@pytest.mark.parametrize("case", ["local", "published", "unknown", "other-model", "other-name"])
def test_constraints_and_tracking_use_only_matching_local_context(case: str) -> None:
    local = Charm(
        name="postgresql-k8s",
        source_path=Path("/tmp/local.charm"),
        channel="14/stable",
        revision=0,
        ubuntu_version="22.04",
        ubuntu_arch="amd64",
        endpoints={},
        platforms=["kubernetes"],
    )
    info = JujuApplicationInfo(
        charm="postgresql-k8s",
        revision=1,
        base="22.04",
        is_local=case != "published",
        channel=CharmChannel.parse("16/edge") if case == "published" else None,
    )
    if case == "other-name":
        local.name = "other"
    handle = JujuModelHandle(controller="other", model="model") if case == "other-model" else MODEL
    contexts = {(handle, "target"): local} if case != "unknown" else {}
    backend, constraints, overrides = MagicMock(), MagicMock(), MagicMock()
    backend.list_applications.return_value = {"target": info}
    overrides.get_charm_resource_tracking_skips.return_value = frozenset({"pvc"})
    client = MetaChaosClient([], backend, constraints, local_charms=contexts)
    skips = _resolve_resource_tracking_skips(overrides, backend, [MODEL], contexts)
    if case in {"local", "published"}:
        client._resolve_constraints(MODEL, "target/0")
        args = constraints.get_charm_resource_constraints.call_args.args
        assert (args[0], str(args[1]), args[2]) == (
            "postgresql-k8s",
            "14/stable" if case == "local" else "16/edge",
            "22.04",
        )
        overrides.get_charm_resource_tracking_skips.assert_called_once_with(*args)
        assert skips == {("controller", "model", "target"): frozenset({"pvc"})}
    else:
        with pytest.raises(ChaosResourceConstraintsError):
            client._resolve_constraints(MODEL, "target/0")
        assert skips == {}
        constraints.get_charm_resource_constraints.assert_not_called()
    if case != "published":
        assert info.channel is None


@pytest.mark.parametrize("state", ["absent-model", "absent-app", "published", "local"])
def test_context_fixture_is_lazy_until_local_target_exists(state: str) -> None:
    request, registry, backend = MagicMock(), MagicMock(), MagicMock()
    registry.registered_handles.return_value = [] if state == "absent-model" else [MODEL]
    backend.list_applications.return_value = (
        {}
        if state == "absent-app"
        else {"target": JujuApplicationInfo(charm="test", revision=1, is_local=state == "local")}
    )
    result = unwrap(local_charm_contexts)(request, registry, backend, MODEL, "target")
    if state == "local":
        assert result == {(MODEL, "target"): request.getfixturevalue.return_value}
        request.getfixturevalue.assert_called_once_with("target_resolved_charm")
    else:
        assert result == {}
        request.getfixturevalue.assert_not_called()
    if state == "absent-model":
        backend.list_applications.assert_not_called()
