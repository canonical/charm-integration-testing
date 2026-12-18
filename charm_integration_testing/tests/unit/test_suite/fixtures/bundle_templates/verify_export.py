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
    expected_arches = ["amd64", "arm64"] if len(bundle_builder.spec.models) == 2 else ["amd64"]
    assert bundle_builder.spec.version == 2
    assert [(model.arch, model.juju, model.k8s, model.lxd, model.s3) for model in bundle_builder.spec.models] == [
        (arch, "3.6.29", None, "optional", "optional") for arch in expected_arches
    ]
