# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest
import yaml
from pydantic import ValidationError
from test_suite.environment import Environment


def test_connection_references_round_trip() -> None:
    data = {
        "version": 1,
        "juju_data": "file:/private/juju",
        "target": {"controller": "controller", "model": "target", "cloud": "cloud", "kubeconfig": "env:KUBECONFIG"},
        "neighbor": {"controller": "controller", "model": "neighbor", "cloud": "cloud"},
    }

    environment = Environment.model_validate(yaml.safe_load(yaml.safe_dump(data)))

    assert environment.model_dump(exclude_none=True) == data


@pytest.mark.parametrize(
    "data",
    [
        {"version": True, "target": {"controller": "c", "model": "m"}},
        {"version": 2, "target": {"controller": "c", "model": "m"}},
        {"target": {"controller": "c", "model": "m", "password": "secret"}},
        {"target": {"controller": "c", "model": "m", "kubeconfig": "secret"}},
        {"target": {"controller": "c", "model": "m", "kubeconfig": "env:"}},
        {"target": {"controller": "", "model": "m"}},
    ],
)
def test_invalid_connection_data_is_rejected(data: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        Environment.model_validate(data)
