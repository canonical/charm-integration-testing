# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from pathlib import Path
from typing import Any

import yaml


def test_export_matches_target(
    target_resolved_charm: Any, target_bundle: Path, bundle_builder: Any, bundle_solution: Any
) -> None:
    app = next(yaml.safe_load_all(target_bundle.read_text()))["applications"]["target"]
    assert app["revision"] == target_resolved_charm.revision == 200
    assert app["channel"] == str(target_resolved_charm.channel)
    assert app["base"] == "ubuntu@" + target_resolved_charm.ubuntu_version
    assert bundle_builder.builds == 1
    features = [model.features for model in bundle_builder.spec.models]
    assert features[0] == {"lxd-api", "s3-api"}
    assert bundle_builder.spec.models[0].arch == "amd64"
    assert bundle_builder.spec.models[0].juju == "3.6.29"
    if len(features) == 2:
        assert features[1] == {"lxd-api", "s3-api"}
        assert bundle_builder.spec.models[1].arch == "arm64"
