# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest
from pydantic import ValidationError
from test_suite.fixtures.run_spec.schema import RunSpec


def test_default_application_names() -> None:
    spec = RunSpec.model_validate({"target": {"charm": "a"}, "neighbor": {"charm": "a"}})

    assert (spec.target_application, spec.neighbor_application) == ("a", "a-neighbor")


def test_cross_model_spec_with_capabilities() -> None:
    spec = RunSpec.model_validate(
        {
            "topology": "cross-model",
            "target": {"charm": "a", "endpoint": "db", "k8s-api": True, "s3-api": True},
            "neighbor": {"charm": "b", "endpoint": "db", "lxd-api": True},
        }
    )

    assert spec.model_dump(by_alias=True, exclude_none=True)["target"]["k8s-api"] is True
    assert spec.neighbor is not None
    assert spec.neighbor.lxd_api is True


def test_selected_versions_and_deployments_are_valid_input() -> None:
    data = {
        "topology": "cross-model",
        "suite_commit": "abcdef1",
        "host": {"arch": "amd64", "juju_version": "3.6.1", "juju_revision": 7},
        "target": {"charm": "a", "revision": 3, "endpoint": "db", "deployment": {"applications": {"a": {}}}},
        "neighbor": {
            "charm": "b",
            "revision": 4,
            "endpoint": "db",
            "base": "ubuntu@22.04",
            "deployment": {"applications": {"b": {}}},
        },
    }

    spec = RunSpec.model_validate(data)

    assert spec.model_dump(exclude_unset=True) == data


def test_partially_selected_endpoints_are_valid_input() -> None:
    spec = RunSpec.model_validate(
        {
            "topology": "cross-model",
            "target": {"charm": "a", "endpoint": "db", "role": "provider"},
            "neighbor": {"charm": "b"},
        }
    )

    assert spec.target.role == "provider"
    assert spec.neighbor is not None and spec.neighbor.endpoint is None


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"target": {"charm": "a", "platform": "k8s"}}, id="legacy-platform"),
        pytest.param({"target": {"charm": "a", "features": ["k8s-api"]}}, id="legacy-features"),
        pytest.param({"target": {"charm": "a", "k8s-api": False}}, id="false-capability"),
        pytest.param({"target": {"charm": "a", "k8s-api": True, "lxd-api": True}}, id="multiple-substrates"),
        pytest.param(
            {"topology": "cross-model", "target": {"charm": "a"}},
            id="cross-model-without-neighbor",
        ),
        pytest.param(
            {"target": {"charm": "a"}, "neighbor": {"charm": "b", "lxd-api": True}},
            id="single-model-neighbor-capability",
        ),
        pytest.param({"target": {"charm": "a"}, "tests": ["test_deploy", "test_deploy"]}, id="duplicate-tests"),
        pytest.param({"target": {"charm": "a", "revision": 0}}, id="invalid-revision"),
        pytest.param({"target": {"charm": "a", "deployment": {"nested": {1: "not-json"}}}}, id="non-json-key"),
        pytest.param({"target": {"charm": "a", "deployment": {"value": float("nan")}}}, id="non-finite-value"),
        pytest.param({"target": {"charm": "a"}, "suite_commit": "main"}, id="invalid-suite-commit"),
        pytest.param(
            {"target": {"charm": "a"}, "origin": {"target": {"charm": "a"}, "origin": {"target": {"charm": "a"}}}},
            id="nested-origin",
        ),
    ],
)
def test_invalid_specs_are_rejected(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RunSpec.model_validate(data)
