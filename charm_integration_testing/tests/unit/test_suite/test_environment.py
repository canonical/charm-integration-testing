# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest
import yaml
from pydantic import ValidationError
from test_suite.environment import Environment, bind_environments
from test_suite.plan import Plan


@pytest.fixture
def environment() -> Environment:
    return Environment.model_validate(
        {
            "environments": {
                "ps7-lxd": {"controller": "lxd-controller", "juju_data": "file:/private/juju"},
                "ps7-k8s": {"controller": "k8s-controller", "kubeconfig": "env:KUBECONFIG"},
            }
        }
    )


def make_plan(topology: str) -> Plan:
    bundles = {"target": "applications:\n  app: {}\n  db: {}\n"}
    if topology != "single-model":
        bundles["neighbor"] = "applications:\n  db: {}\n"
    return Plan.model_validate(
        {
            "topology": topology,
            "target": {"application": "app"},
            "neighbor": {"application": "db"},
            "bundles": bundles,
        }
    )


def test_connection_references_round_trip() -> None:
    data = {
        "version": 1,
        "environments": {
            "ps7-lxd": {"controller": "lxd", "cloud": "cloud", "juju_data": "file:/private/juju"},
            "ps7-k8s": {"controller": "k8s", "kubeconfig": "env:KUBECONFIG"},
        },
    }

    environment = Environment.model_validate(yaml.safe_load(yaml.safe_dump(data)))

    assert environment.model_dump(exclude_none=True) == data


@pytest.mark.parametrize(
    "data",
    [
        {"version": True, "environments": {"a": {"controller": "c"}}},
        {"version": 2, "environments": {"a": {"controller": "c"}}},
        {"environments": {}},
        {"environments": {"": {"controller": "c"}}},
        {"environments": {"a": {"controller": "c", "model": "m"}}},
        {"environments": {"a": {"controller": "c", "password": "secret"}}},
        {"environments": {"a": {"controller": "c", "kubeconfig": "secret"}}},
        {"environments": {"a": {"controller": "c", "kubeconfig": "env:"}}},
        {"environments": {"a": {"controller": "c", "juju_data": "secret"}}},
        {"environments": {"a": {"controller": ""}}},
        {"target": {"controller": "c", "model": "m"}},
    ],
)
def test_invalid_connection_data_is_rejected(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Environment.model_validate(data)


def test_single_model_neighbor_application_uses_target_context(environment: Environment) -> None:
    bindings = bind_environments(make_plan("single-model"), environment, target_environment="ps7-lxd")

    assert bindings == {"target": environment.environments["ps7-lxd"]}


@pytest.mark.parametrize("topology", ["cross-model", "cross-controller"])
def test_multi_model_roles_can_bind_different_contexts(environment: Environment, topology: str) -> None:
    bindings = bind_environments(
        make_plan(topology), environment, target_environment="ps7-lxd", neighbor_environment="ps7-k8s"
    )

    assert bindings == {"target": environment.environments["ps7-lxd"], "neighbor": environment.environments["ps7-k8s"]}


def test_cross_model_roles_can_share_context(environment: Environment) -> None:
    bindings = bind_environments(
        make_plan("cross-model"), environment, target_environment="ps7-lxd", neighbor_environment="ps7-lxd"
    )

    assert set(bindings) == {"target", "neighbor"}
    assert bindings["target"] == bindings["neighbor"] == environment.environments["ps7-lxd"]


def test_different_context_names_do_not_establish_controller_identity() -> None:
    environment = Environment.model_validate(
        {"environments": {"first": {"controller": "c"}, "second": {"controller": "c"}}}
    )

    bindings = bind_environments(
        make_plan("cross-controller"), environment, target_environment="first", neighbor_environment="second"
    )

    assert bindings["target"] == bindings["neighbor"]


@pytest.mark.parametrize(
    ("topology", "target", "neighbor", "message"),
    [
        ("single-model", None, None, "target environment binding is required"),
        ("single-model", "", None, "target environment binding is required"),
        ("cross-model", "ps7-lxd", None, "requires a neighbor environment binding"),
        ("cross-controller", "ps7-lxd", "", "requires a neighbor environment binding"),
        ("single-model", "ps7-lxd", "ps7-k8s", "cannot bind a neighbor environment"),
        ("single-model", "missing", None, "unknown target environment"),
        ("cross-model", "ps7-lxd", "missing", "unknown neighbor environment"),
        ("cross-controller", "ps7-lxd", "ps7-lxd", "cannot use the same environment context"),
    ],
)
def test_invalid_bindings_are_rejected(
    environment: Environment, topology: str, target: str | None, neighbor: str | None, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        bind_environments(make_plan(topology), environment, target_environment=target, neighbor_environment=neighbor)
