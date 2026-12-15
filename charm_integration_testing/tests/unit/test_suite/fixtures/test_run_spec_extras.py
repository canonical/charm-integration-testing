# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest
from test_suite.fixtures.run_spec.extras import from_extras, to_extras
from test_suite.fixtures.run_spec.schema import RunSpec


def test_round_trip_full_spec() -> None:
    spec = RunSpec.model_validate(
        {
            "topology": "cross-model",
            "target": {
                "charm": "postgresql-k8s",
                "channel": "14/stable",
                "revision": 468,
                "endpoint": "database",
                "k8s-api": True,
            },
            "neighbor": {"charm": "data-integrator", "endpoint": "postgresql", "lxd-api": True},
            "tests": ["test_backup", "test_deploy"],
        }
    )

    extras = to_extras(spec)

    assert extras["charm_qa:spec:target.k8s-api"] == ["true"]
    assert extras["charm_qa:spec:target.revision"] == ["468"]
    assert from_extras(extras) == spec


def test_round_trip_tolerates_duplicate_values_and_unrelated_properties() -> None:
    spec = RunSpec.model_validate({"target": {"charm": "a"}})
    extras = to_extras(spec)
    extras["charm_qa:spec:target.charm"] = ["a", "a"]
    extras["charm_qa:failure:status"] = ["blocked"]

    assert from_extras(extras) == spec


def test_round_trip_selected_deployments_and_explicit_null() -> None:
    data = {
        "target": {"charm": "a", "revision": 3, "downgrade_revision": None, "deployment": {"applications": {"a": {}}}},
        "origin": {"target": {"charm": "a", "revision": 3}},
    }
    spec = RunSpec.model_validate(data)

    extras = to_extras(spec)
    restored = from_extras(extras)

    assert restored == spec
    assert "downgrade_revision" in restored.target.model_fields_set
    assert extras["charm_qa:spec:target.deployment"] == ['{"applications":{"a":{}}}']
    assert extras["charm_qa:spec:target.downgrade_revision"] == ["null"]


@pytest.mark.parametrize(
    ("name", "values"),
    [
        pytest.param("charm_qa:spec:target.features", ["k8s-api"], id="legacy-features"),
        pytest.param("charm_qa:spec:target.k8s-api", ["false"], id="false-capability"),
        pytest.param("charm_qa:spec:target.revision", ["0"], id="invalid-revision"),
        pytest.param("charm_qa:spec:target.charm", ["a", "b"], id="conflicting-values"),
        pytest.param("charm_qa:spec:target.deployment", ["not-json"], id="invalid-deployment"),
    ],
)
def test_invalid_extras_are_rejected(name: str, values: list[str]) -> None:
    extras = to_extras(RunSpec.model_validate({"target": {"charm": "a"}}))
    extras[name] = values

    with pytest.raises(ValueError):
        from_extras(extras)
