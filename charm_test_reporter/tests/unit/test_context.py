# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Public reporting context and legacy projections."""

import pytest
import yaml
from pydantic import ValidationError

from charm_test_reporter import ReportContext, decode_environment, decode_test_plan


@pytest.fixture
def identity() -> dict[str, str]:
    return {
        "schema_version": "1",
        "charm": "postgresql-k8s",
        "revision": "495",
        "channel": "16/edge",
        "architecture": "amd64",
        "suite": "charm-qa",
        "origin": "my-ci",
        "juju": "3/stable",
        "base": "ubuntu@24.04",
        "topology": "cmr/kubernetes/lxd",
        "provider.charm": "postgresql-k8s",
        "provider.endpoint": "database",
        "requirer.charm": "data-integrator",
        "requirer.endpoint": "postgresql",
        "interface": "postgresql_client",
    }


def test_context_round_trip_and_legacy_projection(identity: dict[str, str]) -> None:
    context = ReportContext.from_yaml(yaml.safe_dump(identity))
    assert context.model_dump(by_alias=True, exclude_none=True) == identity
    plan = "integration/postgresql-k8s:database/postgresql_client/data-integrator:postgresql"
    assert context.test_plan == plan
    assert decode_test_plan(plan) == {
        key: identity[key]
        for key in ("suite", "provider.charm", "provider.endpoint", "requirer.charm", "requirer.endpoint", "interface")
    }
    assert context.environment_name(is_sqa=True) == "juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd"
    assert context.environment_name(is_sqa=False) == "source:my-ci juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd"
    assert decode_environment(context.environment_name(is_sqa=False)) == {
        key: identity[key] for key in ("origin", "juju", "base", "topology")
    }
    assert "origin" not in decode_environment(context.environment_name(is_sqa=True))


def test_other_suite_and_missing_origin(identity: dict[str, str]) -> None:
    for key in ("provider.charm", "provider.endpoint", "requirer.charm", "requirer.endpoint", "interface", "origin"):
        del identity[key]
    identity["suite"] = "unit"
    context = ReportContext.model_validate(identity)
    assert context.test_plan == "unit"
    assert decode_test_plan("unit") == {"suite": "unit"}
    assert context.environment_name(is_sqa=True) == "juju:3/stable ubuntu:24.04 cmr/kubernetes/lxd"
    with pytest.raises(ValueError, match="origin is required"):
        context.environment_name(is_sqa=False)


@pytest.mark.parametrize(
    "changes",
    [
        {"schema_version": 1},
        {"revision": 495},
        {"revision": "-1"},
        {"revision": "01"},
        {"origin": None},
        {"schema_version": "2"},
        {"unexpected": "value"},
        {"metadata": {"anything": "value"}},
        {"channel": "edge"},
        {"base": "juju@3"},
        {"topology": "k8s source:ci"},
        {"provider.endpoint": "bad:injected"},
        {"suite": "unit"},
        {"provider.charm": ""},
    ],
)
def test_invalid_context(identity: dict[str, str], changes: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        ReportContext.model_validate(identity | changes)


def test_unknown_key_explains_current_limitation(identity: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="does not support saving arbitrary report context"):
        ReportContext.model_validate(identity | {"spec.target.charm": "postgresql-k8s"})


@pytest.mark.parametrize("plan", ["integration/x", "integration/a:b/i/c", "integration/a:b/i/c:d/extra"])
def test_invalid_legacy_test_plan(plan: str) -> None:
    with pytest.raises(ValueError):
        decode_test_plan(plan)


@pytest.mark.parametrize("environment", ["source:a source:b", "ubuntu:24.04 debian:12", "k8s lxd"])
def test_ambiguous_environment(environment: str) -> None:
    with pytest.raises(ValueError):
        decode_environment(environment)


def test_duplicate_and_unsafe_yaml(identity: dict[str, str]) -> None:
    with pytest.raises(yaml.constructor.ConstructorError):
        ReportContext.from_yaml(yaml.safe_dump(identity) + "suite: unit\n")
    with pytest.raises(yaml.constructor.ConstructorError):
        ReportContext.from_yaml("!!python/object:builtins.object {}")
