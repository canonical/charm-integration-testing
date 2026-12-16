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
  assumes: [k8s-api]
neighbor:
  charm: neighbor
  assumes:
    - any-of: [s3-api, lxd-api]
""",
        encoding="utf-8",
    )

    spec = Spec.from_file(path)

    assert spec.topology == "single-model"
    assert spec.target.assumes == ["k8s-api"]
    assert spec.neighbor is not None
    assert spec.neighbor.assumes == [{"any-of": ["s3-api", "lxd-api"]}]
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
        {"target": {"charm": "target", "assumes": [{"any-of": []}]}},
        {"target": {"charm": "target", "assumes": [False]}},
        {"target": {"charm": "target", "revision": 0}},
        {"target": {"charm": "target", "local_resources": {"resource": "image"}}},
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
