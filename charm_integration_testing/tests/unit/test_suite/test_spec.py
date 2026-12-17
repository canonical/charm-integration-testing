# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError
from test_suite.spec import Spec


def test_single_model_keeps_neighbor_capability_requests(tmp_path: Path) -> None:
    path = tmp_path / "spec.yaml"
    path.write_text(
        """\
version: 1
target:
  charm: target
  requires: [k8s]
neighbor:
  charm: neighbor
  requires: [s3, lxd]
""",
        encoding="utf-8",
    )

    spec = Spec.from_file(path)

    assert spec.topology == "single-model"
    assert spec.target.requires == ["k8s"]
    assert spec.neighbor is not None
    assert spec.neighbor.requires == ["s3", "lxd"]
    path.write_text(yaml.safe_dump(spec.model_dump(mode="json", by_alias=True)), encoding="utf-8")
    assert Spec.from_file(path) == spec


@pytest.mark.parametrize("topology", ["cross-model", "cross-controller"])
def test_cross_model_requires_neighbor(topology: str) -> None:
    with pytest.raises(ValidationError, match="requires a neighbor"):
        Spec.model_validate({"target": {"charm": "target"}, "topology": topology})


@pytest.mark.parametrize(
    "spec",
    [
        {"version": 2, "target": {"charm": "target"}},
        {"version": True, "target": {"charm": "target"}},
        {"target": {"charm": "target", "s3-api": "true"}},
        {"target": {"charm": "target", "assumes": ["s3-api"]}},
        {"target": {"charm": "target", "requires": ["s3-api"]}},
        {"target": {"charm": "target", "requires": [{"any-of": ["s3", "lxd"]}]}},
        {"target": {"charm": "target", "requires": [False]}},
        {"target": {"charm": "target", "requires": {"s3": "optional"}}},
        {"target": {"charm": "target", "revision": 0}},
        {"target": {"charm": "target", "local_resources": {"resource": "image"}}},
        {"target": {"charm": "target"}, "tests": ["test_deploy", "test_deploy"]},
        {"target": {"charm": "target"}, "bundles": {"neighbor": "neighbor.yaml"}},
        {"target": {"charm": "target"}, "provisioning": {}},
    ],
)
def test_invalid_specs_are_rejected(spec: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Spec.model_validate(spec)


def test_local_charm_and_resources_are_references() -> None:
    spec = Spec.model_validate(
        {
            "target": {
                "charm": "target",
                "local_charm": "artifacts/target.charm",
                "local_resources": {"image": "artifacts/local image.tar"},
            },
            "bundles": {"target": "artifacts/user bundle.yaml"},
        }
    )

    assert spec.target.local_charm == "artifacts/target.charm"
    assert spec.target.local_resources == {"image": "artifacts/local image.tar"}
    assert spec.bundles == {"target": "artifacts/user bundle.yaml"}


def test_test_selection_and_both_downgrade_revisions_round_trip() -> None:
    spec = Spec.model_validate(
        {
            "tests": ["test_deploy", "test_upgrade"],
            "target": {"charm": "target", "downgrade_revision": 42},
            "neighbor": {"charm": "neighbor", "downgrade_revision": 18},
        }
    )

    assert spec.tests == ["test_deploy", "test_upgrade"]
    assert spec.target.downgrade_revision == 42
    assert spec.neighbor is not None
    assert spec.neighbor.downgrade_revision == 18
    assert Spec.model_validate_json(spec.model_dump_json()) == spec


@pytest.mark.parametrize("topology", ["cross-model", "cross-controller"])
def test_multi_model_keeps_distinct_capability_requirements(topology: str) -> None:
    spec = Spec.model_validate(
        {
            "topology": topology,
            "target": {"charm": "target", "requires": ["k8s", "s3"]},
            "neighbor": {"charm": "neighbor", "requires": ["openstack", "lxd"]},
        }
    )

    assert spec.target.requires == ["k8s", "s3"]
    assert spec.neighbor is not None
    assert spec.neighbor.requires == ["openstack", "lxd"]
    assert Spec.model_validate_json(spec.model_dump_json()) == spec
