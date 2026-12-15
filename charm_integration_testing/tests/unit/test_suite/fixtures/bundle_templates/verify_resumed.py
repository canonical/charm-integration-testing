# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import json
import os
from typing import Any

from bundle_builder_x import JujuVersion

expected = json.loads(os.environ["BUNDLE_TEST_EXPECTED"])


def test_selected(target_resolved_charm: Any, charmhub_client: Any) -> None:
    assert target_resolved_charm.revision == expected["revision"]
    assert charmhub_client.last_revision == expected["requested_revision"]
    assert charmhub_client.last_track == expected["track"]
    assert charmhub_client.last_risk == expected["risk"]
    assert charmhub_client.last_platform == "machine"
    assert charmhub_client.last_juju_version == JujuVersion.parse("3.6.29")
    assert charmhub_client.last_features == {"lxd-api", "arch=amd64", "juju=3.6.29", "juju", "s3-api"}


def test_restore(target_resolved_charm_for_refresh: Any) -> None:
    if expected["requested_revision"] is None:
        assert target_resolved_charm_for_refresh is None
    else:
        assert target_resolved_charm_for_refresh.revision == expected["revision"]
