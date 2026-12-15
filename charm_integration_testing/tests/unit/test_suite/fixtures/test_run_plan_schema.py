# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from typing import cast

import pytest
from test_suite.fixtures.run_spec.locked import validate_resolved
from test_suite.fixtures.run_spec.schema import RunSpec


def _plan() -> dict[str, object]:
    return {
        "suite_commit": "abcdef1",
        "origin": {"target": {"charm": "postgresql-k8s", "revision": 468, "k8s-api": True}},
        "juju": {"channel": "3/stable"},
        "host": {"arch": "amd64", "juju_version": "3.6.1", "juju_revision": 7},
        "target": {
            "charm": "postgresql-k8s",
            "application": "postgresql-k8s",
            "channel": "14/stable",
            "revision": 468,
            "downgrade_revision": None,
            "arch": "amd64",
            "juju": "3/stable",
            "juju_version": "3.6.2",
            "base": "ubuntu@22.04",
            "k8s-api": True,
            "deployment": {"applications": {}},
        },
    }


def test_same_model_accepts_input_and_validates_resolved_plan() -> None:
    unresolved = RunSpec.model_validate({"target": {"charm": "postgresql-k8s"}})
    with pytest.raises(ValueError, match="suite_commit"):
        validate_resolved(unresolved)

    validate_resolved(RunSpec.model_validate(_plan()))


def test_fully_selected_spec_does_not_require_origin() -> None:
    data = _plan()
    del data["origin"]

    validate_resolved(RunSpec.model_validate(data))


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        pytest.param("revision", 469, "revision differs", id="pinned-revision"),
        pytest.param("juju_version", "4.0.1", "same major.minor", id="juju-version"),
        pytest.param("arch", "arm64", "architectures must match", id="architecture"),
        pytest.param("k8s-api", None, "k8s_api differs", id="missing-capability"),
        pytest.param("deployment", None, "target.deployment is required", id="missing-deployment"),
    ],
)
def test_resolved_plan_rejects_unsatisfied_requirements(field: str, value: object, message: str) -> None:
    data = _plan()
    cast(dict[str, object], data["target"])[field] = value
    with pytest.raises(ValueError, match=message):
        validate_resolved(RunSpec.model_validate(data))


def test_resolved_plan_requires_explicit_null_downgrade_revision() -> None:
    data = _plan()
    del cast(dict[str, object], data["target"])["downgrade_revision"]
    with pytest.raises(ValueError, match="downgrade_revision"):
        validate_resolved(RunSpec.model_validate(data))


def test_resolved_plan_preserves_selected_bundle() -> None:
    data = _plan()
    origin = cast(dict[str, object], data["origin"])
    cast(dict[str, object], origin["target"])["deployment"] = {"applications": {"a": {}}}
    with pytest.raises(ValueError, match="target.deployment differs"):
        validate_resolved(RunSpec.model_validate(data))


def test_resolved_plan_cannot_narrow_full_suite() -> None:
    data = _plan()
    data["tests"] = ["test_deploy"]
    with pytest.raises(ValueError, match="tests differ"):
        validate_resolved(RunSpec.model_validate(data))
