# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml
from jubilant.statustypes import AppStatus
from juju import JujuApplicationInfo, JujuClient, JujuModelHandle
from juju_jubilant.backend import JubilantBackend
from test_suite import test_downgrade_charm as downgrade
from test_suite import test_upgrade_charm as upgrade
from test_suite.test_deploy_target_old_revision import _create_bundle_with_revision_override

from bundle_builder_x import Charm


def test_refresh_cycle_restores_file_and_resources_not_revision_zero(tmp_path: Path) -> None:
    artifact = tmp_path / "target.charm"
    artifact.touch()
    target = Charm(
        name="example",
        source_path=artifact,
        revision=0,
        channel="8/stable",
        ubuntu_arch="amd64",
        ubuntu_version="24.04",
        endpoints={},
        platforms=["kubernetes"],
    )
    bundle = tmp_path / "bundle.yaml"
    resources = {"image": "example/image:test"}
    bundle.write_text(yaml.safe_dump({"applications": {"target": {"charm": str(artifact), "resources": resources}}}))
    model = JujuModelHandle(controller="ctrl", model="test")
    client = MagicMock()
    client.application_revision.return_value = 381
    downgrade.test_downgrade_charm(client, 381, model, None, "target", target)
    client.refresh_application.assert_called_once_with(
        application="target", model=model, revision=381, channel="8/stable", switch="example"
    )
    assert client.wait_for_application_revision.call_args.kwargs["is_local"] is False
    client.reset_mock()
    client.list_applications.return_value = {"target": JujuApplicationInfo("example", 4, is_local=True)}
    upgrade.test_upgrade_charm(client, 381, model, None, "target", target, bundle)
    client.refresh_application.assert_called_once_with(
        application="target", model=model, path=artifact, resources=resources
    )
    client.wait_for_application_revision.assert_called_once_with(
        application="target", model=model, expected_revision=None, is_local=True, timeout=timedelta(minutes=5)
    )
    client.application_revision.assert_not_called()
    client.validate_model.assert_called_once_with(model=model, level="simple")

    overridden = tmp_path / "published.yaml"
    _create_bundle_with_revision_override(bundle, overridden, "target", 381, target)
    app = yaml.safe_load(overridden.read_text())["applications"]["target"]
    assert app == {"charm": "example", "channel": "8/stable", "revision": 381, "resources": resources}


def test_refresh_backend_preserves_store_switch_and_local_resources(tmp_path: Path) -> None:
    connection = MagicMock()
    backend = JubilantBackend(connection)
    client = JujuClient(backend, MagicMock(), [])
    model = JujuModelHandle(controller="ctrl", model="test")
    client.refresh_application("target", model, revision=381, channel="8/stable", switch="example")
    connection.model.return_value.cli.assert_called_once_with(
        "refresh", "target", "--switch", "ch:example-381", "--channel", "8/stable"
    )
    artifact = tmp_path / "target.charm"
    artifact.touch()
    client.refresh_application("target", model, path=artifact, resources={"image": "example/image:test"})
    connection.model.return_value.refresh.assert_called_once_with(
        app="target", revision=None, channel=None, path=artifact.resolve(), resources={"image": "example/image:test"}
    )
    with pytest.raises(ValueError, match="Local refresh cannot"):
        client.refresh_application("target", model, revision=0, path=artifact)


def test_revision_wait_distinguishes_origins() -> None:
    backend = JubilantBackend(MagicMock())
    backend.wait = MagicMock()
    client = JujuClient(backend, MagicMock(), [])
    model = JujuModelHandle(controller="ctrl", model="test")
    client.wait_for_application_revision("target", None, timedelta(minutes=5), model, is_local=True)
    predicate = backend.wait.call_args.args[1]
    assert not predicate(SimpleNamespace(apps={}))[0]
    published = AppStatus(charm="example", charm_name="example", charm_origin="charmhub", charm_rev=0, exposed=False)
    local = AppStatus(charm="example", charm_name="example", charm_origin="local", charm_rev=4, exposed=False)
    assert not predicate(SimpleNamespace(apps={"target": published}))[0]
    assert predicate(SimpleNamespace(apps={"target": local}))[0]
