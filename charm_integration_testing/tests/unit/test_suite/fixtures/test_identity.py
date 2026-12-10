# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import test_suite
import yaml
from pydantic import ValidationError
from test_suite.fixtures.identity import CharmTestIdentity

_SUITE_PARENT = Path(test_suite.__file__).parent.parent
_CROSS_CONTROLLER_EXTRA = {
    "topology": ["cross-controller"],
    "target.juju": ["3/stable"],
    "target.base": ["ubuntu@24.04"],
    "target.endpoint": ["s3-parameters"],
    "target.role": ["requirer"],
    "target.interface": ["s3"],
    "target.features": ["s3-api", "k8s-api"],
    "neighbor.charm": ["s3-integrator"],
    "neighbor.endpoint": ["s3-credentials"],
    "neighbor.features": ["lxd-api"],
}


def _identity(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "charm": "postgresql-k8s",
        "channel": "16/stable",
        "revision": 495,
        "version": "16.1",
        "extra": _CROSS_CONTROLLER_EXTRA,
    }
    return {**data, **overrides}


def test_extra_is_normalized() -> None:
    identity = CharmTestIdentity.model_validate(
        _identity(test_suite="other", extra={"b": ["y", "x", "x"], "a": [], "c": ["z"]})
    )

    assert identity.extra == {"b": ["x", "y"], "c": ["z"]}


def test_cit_projection_to_test_observer() -> None:
    identity = CharmTestIdentity.model_validate(_identity())

    assert (
        identity.to_test_observer_test_plan()
        == "integration/s3-integrator:s3-credentials/s3/postgresql-k8s:s3-parameters"
    )
    assert identity.to_test_observer_environment_name() == "juju:3/stable ubuntu:24.04 ccr/kubernetes/lxd"
    assert identity.to_test_observer_environment_name("external").startswith("source:external juju:3/stable ")


def test_other_suite_projection_to_test_observer() -> None:
    identity = CharmTestIdentity.model_validate(_identity(test_suite="smoke", extra={"k": ["v"]}))

    assert identity.to_test_observer_test_plan() == "smoke"
    assert identity.to_test_observer_environment_name() == "k:v"
    assert identity.to_test_observer_environment_name("external") == "source:external k:v"
    assert (
        CharmTestIdentity.model_validate(_identity(test_suite="smoke", extra={})).to_test_observer_environment_name()
        == "default"
    )


def test_junit_properties_round_trip() -> None:
    identity = CharmTestIdentity.model_validate(_identity())

    properties = identity.to_junit_properties()

    assert properties[:3] == [
        ("charm_qa:identity:charm", "postgresql-k8s"),
        ("charm_qa:identity:channel", "16/stable"),
        ("charm_qa:identity:revision", "495"),
    ]
    assert CharmTestIdentity.from_junit_properties([("other", "x"), *properties, *properties]) == identity


@pytest.mark.parametrize(
    "properties",
    [
        pytest.param([("charm_qa:identity:unknown", "x")], id="unknown-key"),
        pytest.param([("charm_qa:identity:revision", "1"), ("charm_qa:identity:revision", "2")], id="conflict"),
        pytest.param([("charm_qa:identity:revision", "1.5")], id="non-integer-revision"),
    ],
)
def test_invalid_junit_properties_are_rejected(properties: list[tuple[str, str]]) -> None:
    with pytest.raises(ValueError):
        CharmTestIdentity.from_junit_properties(properties)


def test_yaml_round_trip(tmp_path: Path) -> None:
    identity = CharmTestIdentity.model_validate(_identity(version=None, test_suite="smoke", extra={}))
    path = tmp_path / "identity.yaml"
    path.write_text(yaml.safe_dump(identity.to_yaml_dict()), encoding="utf-8")

    assert "extra" not in identity.to_yaml_dict()
    assert CharmTestIdentity.from_yaml_file(path) == identity


def _without(key: str) -> dict[str, list[str]]:
    return {name: values for name, values in _CROSS_CONTROLLER_EXTRA.items() if name != key}


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(_identity(channel="stable"), id="channel-without-track"),
        pytest.param(_identity(channel="stable/branch"), id="channel-with-risk-first"),
        pytest.param(_identity(revision=True), id="boolean-revision"),
        pytest.param(_identity(revision=0), id="zero-revision"),
        pytest.param(_identity(charm="a b"), id="whitespace-charm"),
        pytest.param(_identity(arch="x86"), id="unknown-cit-arch"),
        pytest.param(_identity(version=" 1"), id="padded-version"),
        pytest.param(_identity(test_suite="integration/a"), id="reserved-test-plan"),
        pytest.param(_identity(test_suite="s", extra={"a:b": ["v"]}), id="colon-in-key"),
        pytest.param(_identity(test_suite="s", extra={"a b": ["v"]}), id="whitespace-in-key"),
        pytest.param(_identity(test_suite="s", extra={"a": ["v w"]}), id="whitespace-in-value"),
        pytest.param(_identity(test_suite="s", extra={"a" * 177: ["v"]}), id="long-key"),
        pytest.param(_identity(test_suite="s", extra={"a": ["v" * 200]}, charm="c"), id="long-environment"),
        pytest.param(_identity(extra=_without("topology")), id="missing-topology"),
        pytest.param(_identity(extra=_without("neighbor.features")), id="missing-neighbor-features"),
        pytest.param(_identity(extra={**_CROSS_CONTROLLER_EXTRA, "target.features": ["s3-api"]}), id="no-substrate"),
        pytest.param(
            _identity(extra={**_CROSS_CONTROLLER_EXTRA, "target.features": ["k8s-api", "lxd-api"]}), id="two-substrates"
        ),
        pytest.param(_identity(extra={**_CROSS_CONTROLLER_EXTRA, "target.role": ["both"]}), id="unknown-role"),
        pytest.param(_identity(extra={**_CROSS_CONTROLLER_EXTRA, "target.base": ["24.04"]}), id="base-without-os"),
        pytest.param(
            _identity(extra={**_CROSS_CONTROLLER_EXTRA, "neighbor.revision": ["0"]}), id="zero-neighbor-revision"
        ),
        pytest.param(_identity(extra={**_CROSS_CONTROLLER_EXTRA, "unknown": ["x"]}), id="unknown-cit-key"),
        pytest.param(
            _identity(extra={**_CROSS_CONTROLLER_EXTRA, "topology": ["single-model"]}),
            id="single-model-neighbor-features",
        ),
        pytest.param(_identity(charm="c" * 190), id="long-test-plan"),
    ],
)
def test_invalid_identity_is_rejected(data: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        CharmTestIdentity.model_validate(data)


_SPEC = """
target:
  charm: postgresql-k8s
  channel: 14/stable
  revision: 468
  arch: amd64
  juju: 3/stable
  base: ubuntu@22.04
  features: [k8s-api]
  endpoint: database
  role: provider
  interface: postgresql_client
neighbor:
  charm: data-integrator
  endpoint: postgresql
"""


def _convert(stdin: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "test_suite.fixtures.identity"],
        cwd=_SUITE_PARENT,
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def test_module_converts_run_specs_to_identities() -> None:
    result = _convert(f"---{_SPEC}---{_SPEC}")

    assert result.returncode == 0, result.stderr
    documents = list(yaml.safe_load_all(result.stdout))
    assert [document["charm"] for document in documents] == ["postgresql-k8s"] * 2
    assert documents[0]["extra"]["topology"] == ["single-model"]


@pytest.mark.parametrize("stdin", ["target: {charm: a}\n", "target: [\n"], ids=["partial-spec", "invalid-yaml"])
def test_module_rejects_invalid_input(stdin: str) -> None:
    result = _convert(stdin)

    assert result.returncode == 2
    assert "Invalid run spec" in result.stderr
