# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.


from typing import Any


def test_downgrade_revision(target_downgrade_revision: int, charmhub_client: Any) -> None:
    from bundle_builder_x import JujuVersion

    assert target_downgrade_revision == 50
    assert charmhub_client.last_platform == "machine"
    assert charmhub_client.last_juju_version == JujuVersion.parse("3.6.29")
    assert charmhub_client.last_features == {"lxd-api", "arch=amd64", "juju=3.6.29", "juju", "s3-api"}
