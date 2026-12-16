# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from inspect import unwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from chaos_client import MetaChaosClient
from chaos_client.meta_client import ChaosResourceConstraintsError
from juju import CharmChannel, JujuApplicationInfo, JujuModelHandle
from test_suite.fixtures.integration_spec import local_charm_context
from test_suite.fixtures.resource_tracking import _resolve_resource_tracking_skips

from bundle_builder_x import Charm

MODEL = JujuModelHandle(controller="controller", model="model")


@pytest.mark.parametrize(
    "case",
    [
        "local",
        "unset-base",
        "other-name",
        "other-base",
        "other-arch",
        "other-model",
        "other-app",
        "published",
        "missing",
    ],
)
def test_constraints_and_tracking_use_only_matching_local_context(case: str) -> None:
    local = Charm(
        name="other" if case == "other-name" else "postgresql-k8s",
        source_path=Path("/tmp/local.charm"),
        channel="14/stable",
        revision=0,
        ubuntu_version="22.04",
        ubuntu_arch="arm64" if case == "other-arch" else "amd64",
        endpoints={},
        platforms=["kubernetes"],
    )
    info = JujuApplicationInfo(
        charm="postgresql-k8s",
        revision=1,
        base={"unset-base": None, "other-base": "24.04"}.get(case, "22.04"),
        is_local=case != "published",
        channel=CharmChannel.parse("16/edge") if case == "published" else None,
    )
    request = MagicMock()
    request.getfixturevalue.return_value = local
    target_model = JujuModelHandle(controller="other", model="model") if case == "other-model" else MODEL
    target_application = "other" if case == "other-app" else "target"
    resolver = unwrap(local_charm_context)(request, target_model, target_application, "amd64")
    backend, constraints, overrides = MagicMock(), MagicMock(), MagicMock()
    backend.list_applications.return_value = {} if case == "missing" else {"target": info}
    overrides.get_charm_resource_tracking_skips.return_value = frozenset({"pvc"})
    client = MetaChaosClient([], backend, constraints, local_charm=resolver)
    skips = _resolve_resource_tracking_skips(overrides, backend, [MODEL], resolver)
    if case in {"local", "unset-base", "published"}:
        client._resolve_constraints(MODEL, "target/0")
        args = constraints.get_charm_resource_constraints.call_args.args
        assert (args[0], str(args[1]), args[2]) == (
            "postgresql-k8s",
            "16/edge" if case == "published" else "14/stable",
            "22.04",
        )
        overrides.get_charm_resource_tracking_skips.assert_called_once_with(*args)
        assert skips == {("controller", "model", "target"): frozenset({"pvc"})}
    else:
        with pytest.raises(ChaosResourceConstraintsError):
            client._resolve_constraints(MODEL, "target/0")
        assert skips == {}
        constraints.get_charm_resource_constraints.assert_not_called()
    # Saved inputs are loaded only for the live local target.
    if case in {"published", "missing", "other-model", "other-app"}:
        request.getfixturevalue.assert_not_called()
    else:
        request.getfixturevalue.assert_called_with("target_resolved_charm")
    if case != "published":
        assert info.channel is None
