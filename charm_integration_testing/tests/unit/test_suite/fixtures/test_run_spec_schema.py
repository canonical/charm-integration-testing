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


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"target": {"charm": "a", "platform": "k8s"}}, id="legacy-platform"),
        pytest.param({"target": {"charm": "a", "features": ["k8s-api"]}}, id="legacy-features"),
        pytest.param({"target": {"charm": "a", "k8s-api": False}}, id="false-capability"),
        pytest.param({"target": {"charm": "a", "k8s-api": True, "lxd-api": True}}, id="multiple-substrates"),
        pytest.param({"target": {"charm": "a", "role": "provider"}}, id="role-without-endpoint"),
        pytest.param(
            {"target": {"charm": "a", "endpoint": "db"}, "neighbor": {"charm": "b"}},
            id="unpaired-endpoint",
        ),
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
        pytest.param({"target": {"charm": "a"}, "suite_commit": "abcdef1"}, id="plan-field"),
    ],
)
def test_invalid_specs_are_rejected(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        RunSpec.model_validate(data)
