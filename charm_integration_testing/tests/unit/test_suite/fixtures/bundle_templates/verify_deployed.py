# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from typing import Any
from unittest.mock import MagicMock

import pytest
from juju import JujuApplicationInfo, JujuModelHandle
from juju.models import CharmChannel
from test_suite.fixtures.integration_spec import _resolve_deployed_charm


def test_deployed_charm(charmhub_client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    juju_client = MagicMock()
    juju_client.list_applications.return_value = {
        "target": JujuApplicationInfo(
            charm="nrpe",
            revision=60,
            channel=CharmChannel(track="1", risk="stable", branch=""),
            base="22.04",
        )
    }

    def unexpected_store_lookup(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Synthetic catalog must not query Charmhub")

    monkeypatch.setattr(charmhub_client, "_charm_from_store", unexpected_store_lookup)
    charm = _resolve_deployed_charm(
        charmhub_client, juju_client, JujuModelHandle(model="test", controller="test"), "target", cache={}, arch="amd64"
    )
    assert charm is not None
    assert charm.revision == 60
