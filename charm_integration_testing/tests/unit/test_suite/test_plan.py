# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest
import yaml
from pydantic import ValidationError
from test_suite.plan import Plan


def test_plan_round_trip_preserves_bundle_documents() -> None:
    bundle = "applications:\n  target:\n    charm: target\n    revision: 42\n---\napplications:\n  neighbor:\n    charm: neighbor\n"
    data = {
        "version": 1,
        "topology": "single-model",
        "target": {"application": "target", "endpoint": "db"},
        "neighbor": {"application": "neighbor", "endpoint": "db"},
        "bundles": {"target": bundle},
    }

    plan = Plan.model_validate(data)
    restored = Plan.model_validate(yaml.safe_load(yaml.safe_dump(plan.model_dump(exclude_none=True))))

    assert restored == plan
    assert restored.bundles["target"] == bundle


@pytest.mark.parametrize(
    "data",
    [
        {"version": True, "topology": "single-model", "target": {"application": "app"}, "bundles": {}},
        {
            "topology": "single-model",
            "tests": ["test_deploy", "test_deploy"],
            "target": {"application": "app"},
            "bundles": {"target": "applications: {app: {}}"},
        },
        {"topology": "single-model", "target": {"application": "app"}, "bundles": {"target": "invalid: ["}},
        {"topology": "single-model", "target": {"application": "app"}, "bundles": {"target": "applications: []"}},
        {"topology": "single-model", "target": {"application": "app"}, "bundles": {}},
        {"topology": "single-model", "target": {"application": "app"}, "bundles": {"target": "applications: {}"}},
        {
            "topology": "single-model",
            "target": {"application": "app"},
            "bundles": {"target": "applications: {}", "neighbor": "applications: {}"},
        },
        {"topology": "cross-model", "target": {"application": "app"}, "bundles": {"target": "applications: {}"}},
        {
            "topology": "cross-controller",
            "target": {"application": "app"},
            "neighbor": {"application": "other"},
            "bundles": {"target": "applications: {}"},
        },
    ],
)
def test_invalid_plans_are_rejected(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Plan.model_validate(data)


def test_cross_model_plan_has_separate_bundles() -> None:
    plan = Plan.model_validate(
        {
            "topology": "cross-model",
            "target": {"application": "app"},
            "neighbor": {"application": "db"},
            "bundles": {
                "target": "applications:\n  app:\n    charm: app\n",
                "neighbor": "applications:\n  db:\n    charm: db\n",
            },
        }
    )

    assert set(plan.bundles) == {"target", "neighbor"}


def test_plan_preserves_test_selection_and_both_downgrade_revisions() -> None:
    plan = Plan.model_validate(
        {
            "topology": "single-model",
            "tests": ["test_deploy"],
            "target": {"application": "app", "downgrade_revision": 42},
            "neighbor": {"application": "db", "downgrade_revision": 18},
            "bundles": {"target": "applications:\n  app: {}\n  db: {}\n"},
        }
    )

    assert plan.tests == ["test_deploy"]
    assert plan.target.downgrade_revision == 42
    assert plan.neighbor is not None
    assert plan.neighbor.downgrade_revision == 18


def test_plan_accepts_neighbor_application_in_an_overlay() -> None:
    plan = Plan(
        topology="cross-model",
        target={"application": "application"},
        neighbor={"application": "database"},
        bundles={
            "target": "applications: {application: {charm: application}}",
            "neighbor": "applications: {}\n---\napplications: {database: {charm: database}}",
        },
    )

    assert plan.neighbor is not None
    assert plan.neighbor.application == "database"
