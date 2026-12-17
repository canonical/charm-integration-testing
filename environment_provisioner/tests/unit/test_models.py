# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import pytest
from pydantic import ValidationError

from environment_provisioner.models import EnvironmentRecipe, Provisioning


def test_offered_and_selected_documents_use_the_same_contract() -> None:
    offered = {
        "version": 1,
        "host": {"arch": "amd64"},
        "target": {
            "arch": "amd64",
            "k8s": {"mode": "local"},
            "lxd": {"mode": "local"},
            "s3": {"mode": "local"},
            "juju": {
                "bootstrap-config": {"http-proxy": "http://proxy.example:3128"},
                "bootstrap-constraints": {"mem": "4G"},
                "model-config": {"logging-config": "DEBUG", "enable-os-refresh-update": False},
            },
        },
        "neighbor": {"arch": "arm64", "openstack": {"mode": "remote", "config": "env:NEIGHBOR_OPENSTACK"}},
    }
    offered_model = Provisioning.model_validate(offered)
    selected = offered_model.model_dump(mode="json", by_alias=True, exclude_none=True)
    del selected["target"]["lxd"]
    del selected["target"]["s3"]
    del selected["neighbor"]
    selected_model = Provisioning.model_validate(selected)

    assert selected_model.target.k8s == offered_model.target.k8s
    assert selected_model.target.juju == offered_model.target.juju
    assert selected_model.neighbor is None
    assert offered_model.target.lxd is not None
    assert offered_model.target.s3 is not None
    assert offered_model.neighbor is not None


def test_catalogue_recipe_round_trips_without_runtime_access_fields() -> None:
    recipe = {
        "arch": "amd64",
        "k8s": {"mode": "remote", "kubeconfig": "env:UNSET_KUBECONFIG"},
        "lxd": {"mode": "remote", "config": "file:/not-mounted/lxd.yaml"},
        "s3": {"mode": "remote", "config": "env:UNSET_S3_CONFIG"},
        "juju": {
            "bootstrap-config": "env:PRIVATE_BOOTSTRAP",
            "bootstrap-constraints": {},
            "model-config": "file:/not-mounted/model.yaml",
        },
    }
    model = EnvironmentRecipe.model_validate(recipe)

    assert model.model_dump(mode="json", by_alias=True, exclude_none=True) == recipe
    assert EnvironmentRecipe.model_validate_json(model.model_dump_json()) == model


@pytest.mark.parametrize("version", ["3.6.21", "4.1.0-beta1-c7c73d7", "3.6.21+build.1"])
def test_selected_juju_version_round_trips_without_normalization(version: str) -> None:
    selected = {
        "version": 1,
        "host": {"arch": "amd64"},
        "target": {"arch": "amd64", "juju": {"version": version}},
        "neighbor": {"arch": "arm64", "juju": {"version": "3.6.22"}},
    }

    model = Provisioning.model_validate(selected)
    restored = Provisioning.model_validate_json(model.model_dump_json())

    assert restored.target.juju is not None
    assert restored.target.juju.version == version
    assert restored.neighbor is not None
    assert restored.neighbor.juju is not None
    assert restored.neighbor.juju.version == "3.6.22"


@pytest.mark.parametrize("version", ["3", "3.6", "3/stable", "3.6/stable", "3.6.21-", "", "3.6.21\n", 3])
def test_invalid_juju_version_is_rejected(version: object) -> None:
    with pytest.raises(ValidationError):
        EnvironmentRecipe.model_validate({"arch": "amd64", "juju": {"version": version}})


@pytest.mark.parametrize(
    "recipe",
    [
        {"arch": "amd64", "k8s": {"mode": "remote"}},
        {"arch": "amd64", "k8s": {"mode": "remote", "kubeconfig": "inline-private-document"}},
        {"arch": "amd64", "lxd": {"mode": "local", "config": "env:REMOTE_LXD"}},
        {"arch": "amd64", "openstack": {"mode": "local"}},
        {"arch": "amd64", "s3": {"mode": "remote", "config": "env:INVALID-NAME"}},
        {"arch": "amd64", "s3": {"mode": "remote", "config": "file:"}},
        {"arch": "amd64", "k8s": {"mode": "local", "name": "runtime-cloud"}},
        {"arch": "amd64", "capacity": 10},
        {"arch": "amd64", "slots": ["old-slot"]},
        {"arch": "amd64", "lxd": {"mode": "automatic"}},
        {"arch": "amd64", "juju": {"model-config": {"unsupported-nested-setting": {"value": "x"}}}},
        {"arch": ""},
    ],
)
def test_invalid_recipes_fail_instead_of_dropping_inputs(recipe: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        EnvironmentRecipe.model_validate(recipe)


@pytest.mark.parametrize("version", [None, 0, 2, "1", True])
def test_unsupported_document_versions_are_rejected(version: object) -> None:
    with pytest.raises(ValidationError):
        Provisioning.model_validate({"version": version, "host": {"arch": "amd64"}, "target": {"arch": "amd64"}})
