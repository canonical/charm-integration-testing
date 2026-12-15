# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from test_suite.fixtures.environment import EnvironmentSpec


def test_load_environment(tmp_path: Path) -> None:
    path = tmp_path / "environment.yaml"
    path.write_text(
        """\
version: 1
host:
  arch: amd64
target:
  arch: amd64
  k8s-api: true
  lxd-api: true
  s3-api: true
neighbor:
  arch: arm64
  o7k-api: true
""",
        encoding="utf-8",
    )

    environment = EnvironmentSpec.from_file(path)

    assert environment.version == 1
    assert environment.host.arch == "amd64"
    assert environment.target.capabilities == {"k8s-api", "lxd-api", "s3-api"}
    assert environment.neighbor is not None
    assert environment.neighbor.arch == "arm64"
    assert environment.neighbor.capabilities == {"o7k-api"}
    assert environment.model_dump(by_alias=True)["target"]["s3-api"] is True


def test_default_version_and_optional_neighbor() -> None:
    environment = EnvironmentSpec.model_validate(
        {"host": {"arch": "amd64"}, "target": {"arch": "amd64", "lxd-api": True}}
    )
    assert environment.version == 1
    assert environment.neighbor is None
    assert environment.target.capabilities == {"lxd-api"}


@pytest.mark.parametrize(
    "change",
    [
        {"version": 2},
        {"version": True},
        {"version": "1"},
        {"unexpected": True},
        {"host": {"arch": "unknown"}},
        {"target": {"arch": "amd64", "s3-api": True}},
        {"target": {"arch": "amd64", "k8s-api": "true"}},
        {"target": {"arch": "amd64", "k8s-api": True, "extra": True}},
        {"neighbor": {"arch": "amd64", "lxd-api": False}},
    ],
)
def test_reject_invalid_environment(change: dict[str, Any]) -> None:
    data: dict[str, Any] = {
        "version": 1,
        "host": {"arch": "amd64"},
        "target": {"arch": "amd64", "k8s-api": True},
    }
    data.update(change)

    with pytest.raises(ValidationError):
        EnvironmentSpec.model_validate(data)
