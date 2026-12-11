# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from pathlib import Path

import pytest
import yaml

from bundle_builder_x.domain_builder import (
    DomainBuilder,
    applications_from_spec,
    classify_integrations,
)
from bundle_builder_x.snapstore import SnapstoreClient
from bundle_builder_x.spec import (
    AppSpec,
    IntegrationSpec,
    ModelSpec,
    SpecFile,
)


class TestAppSpec:
    def test_minimal(self) -> None:
        # GIVEN a spec with only charm
        spec = AppSpec(charm="my-charm")
        # THEN defaults are None
        assert spec.charm == "my-charm"
        assert spec.channel is None
        assert spec.revision is None
        assert spec.base is None

    def test_full(self) -> None:
        # GIVEN a fully-specified app
        spec = AppSpec(charm="my-charm", channel="1/stable", revision=42, base="ubuntu@22.04")
        assert spec.channel == "1/stable"
        assert spec.revision == 42
        assert spec.base == "ubuntu@22.04"


class TestIntegrationSpec:
    def test_local_integration(self) -> None:
        # GIVEN a local integration (no remote_model)
        spec = IntegrationSpec(
            application="my-app",
            endpoint="database",
            remote_application="db-proxy",
            remote_endpoint="backend-database",
        )
        # THEN it is not cross-model
        assert not spec.is_cross_model
        assert spec.remote_model is None

    def test_cross_model_integration(self) -> None:
        # GIVEN a cross-model integration
        spec = IntegrationSpec(
            application="db-proxy",
            endpoint="database",
            remote_model="model-b",
            remote_controller="lxd",
            remote_application="postgresql",
            remote_endpoint="database",
            offer_name="postgresql-offer",
        )
        # THEN it is cross-model
        assert spec.is_cross_model
        assert spec.offer_name == "postgresql-offer"

    def test_resolved_offer_name_explicit(self) -> None:
        # GIVEN an integration with an explicit offer_name
        spec = IntegrationSpec(
            application="a",
            endpoint="e",
            remote_model="m",
            remote_controller="ctrl",
            remote_application="b",
            remote_endpoint="e",
            offer_name="custom-offer",
        )
        # THEN resolved_offer_name returns the explicit name
        assert spec.resolved_offer_name() == "custom-offer"

    def test_resolved_offer_name_default(self) -> None:
        # GIVEN an integration without offer_name
        spec = IntegrationSpec(
            application="a",
            endpoint="e",
            remote_model="m",
            remote_controller="ctrl",
            remote_application="postgresql",
            remote_endpoint="database",
        )
        # THEN resolved_offer_name defaults to <remote_application>-offer
        assert spec.resolved_offer_name() == "postgresql-offer"

    def test_remote_model_and_controller_are_stored(self) -> None:
        # GIVEN a cross-model integration with both fields set
        spec = IntegrationSpec(
            application="a",
            endpoint="e",
            remote_application="b",
            remote_endpoint="e",
            remote_model="my-model",
            remote_controller="my-controller",
        )
        # THEN both fields are kept as provided
        assert spec.remote_model == "my-model"
        assert spec.remote_controller == "my-controller"

    def test_remote_model_alone_is_valid(self) -> None:
        # GIVEN remote_model without remote_controller
        # THEN validation succeeds; the controller is resolved later via model lookup or url
        spec = IntegrationSpec(
            application="a",
            endpoint="e",
            remote_application="b",
            remote_endpoint="e",
            remote_model="my-model",
        )
        assert spec.remote_model == "my-model"
        assert spec.remote_controller is None

    def test_remote_controller_requires_remote_model(self) -> None:
        # GIVEN remote_controller without remote_model
        # THEN validation fails
        with pytest.raises(ValueError, match="remote_controller requires remote_model"):
            IntegrationSpec(
                application="a",
                endpoint="e",
                remote_application="b",
                remote_endpoint="e",
                remote_controller="my-controller",
            )

    def test_remote_model_rejects_empty_name(self) -> None:
        # GIVEN remote_model with an empty name
        # THEN validation fails
        with pytest.raises(ValueError, match="non-empty name"):
            IntegrationSpec(
                application="a",
                endpoint="e",
                remote_application="b",
                remote_endpoint="e",
                remote_model="",
                remote_controller="my-controller",
            )

    def test_remote_model_key_includes_controller(self) -> None:
        # GIVEN a cross-model integration with both fields set
        spec = IntegrationSpec(
            application="a",
            endpoint="e",
            remote_application="b",
            remote_endpoint="e",
            remote_model="my-model",
            remote_controller="my-controller",
        )
        # THEN remote_model_key is controller/name
        assert spec.remote_model_key == "my-controller/my-model"


class TestModelSpec:
    def test_capability_flags_round_trip_with_yaml_aliases(self) -> None:
        spec = ModelSpec.model_validate({"applications": {"app": {"charm": "c"}}, "k8s-api": True, "s3-api": True})

        assert spec.effective_platform == "kubernetes"
        assert spec.offered_features == frozenset({"k8s-api", "s3-api"})
        assert ModelSpec.model_validate(spec.model_dump(by_alias=True)) == spec
        assert ModelSpec.model_validate_json(spec.model_dump_json(by_alias=True)) == spec

    @pytest.mark.parametrize(
        "flags",
        [
            {"k8s-api": False},
            {"k8s-api": True, "lxd-api": True},
            {"k8s-api": "true"},
            {"k8s-api": True, "platform": "kubernetes"},
            {"k8s-api": True, "features": ["k8s-api"]},
            {"k8s-api": True, "unknown-api": True},
        ],
    )
    def test_invalid_capability_flags_are_rejected(self, flags: dict[str, object]) -> None:
        with pytest.raises(ValueError):
            ModelSpec.model_validate({"applications": {"app": {"charm": "c"}}, **flags})

    def test_platform_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="Extra inputs are not permitted"):
            ModelSpec.model_validate(
                {
                    "applications": {"app": {"charm": "c"}},
                    "features": {"k8s-api"},
                    "platform": "kubernetes",
                }
            )

    def test_features_are_required(self) -> None:
        with pytest.raises(ValueError, match="features"):
            ModelSpec.model_validate({"applications": {"app": {"charm": "c"}}})

    def test_features_serialization_round_trip(self) -> None:
        spec = ModelSpec(applications={"app": AppSpec(charm="c")}, features=frozenset({"k8s-api"}))
        assert "platform" not in spec.model_dump()
        assert ModelSpec.model_validate(spec.model_dump()) == spec
        assert ModelSpec.model_validate_json(spec.model_dump_json()) == spec

    def test_nested_model_serialization_round_trip(self) -> None:
        spec = SpecFile(
            models=[ModelSpec(name="model", applications={"app": AppSpec(charm="c")}, features=frozenset({"k8s-api"}))]
        )
        assert SpecFile.model_validate(spec.model_dump()) == spec
        assert SpecFile.model_validate_json(spec.model_dump_json()) == spec

    def test_channel_must_resolve_to_concrete_version(self) -> None:
        class SnapstoreStub(SnapstoreClient):
            def resolve_snap_version(self, snap: str, channel: str) -> str:
                return "not-a-version"

        spec = SpecFile(
            models=[
                ModelSpec(
                    name="model",
                    features=frozenset({"k8s-api"}),
                    juju="3/stable",
                    applications={"app": AppSpec(charm="c")},
                )
            ]
        )
        with pytest.raises(ValueError, match="Cannot parse Juju version"):
            DomainBuilder(SnapstoreStub()).build(spec)

    @pytest.mark.parametrize(("juju", "expected_calls"), [("3/stable", ["3/stable"]), ("3.6.4", [])])
    def test_domain_resolves_channels_only(self, juju: str, expected_calls: list[str]) -> None:
        class SnapstoreStub(SnapstoreClient):
            def __init__(self) -> None:
                self.calls: list[str] = []

            def resolve_snap_version(self, snap: str, channel: str) -> str:
                assert snap == "juju"
                self.calls.append(channel)
                return "3.6.4"

        client = SnapstoreStub()
        spec = SpecFile(
            models=[
                ModelSpec(
                    name="model",
                    features=frozenset({"k8s-api"}),
                    juju=juju,
                    applications={"app": AppSpec(charm="c")},
                )
            ]
        )
        model = next(iter(DomainBuilder(client).build(spec).models.values()))
        assert client.calls == expected_calls
        assert str(model.juju_version) == "3.6.4"
        assert model.offered_features == {"k8s-api"}

    @pytest.mark.parametrize(
        "features",
        [
            set(),
            {"k8s-api", "lxd-api"},
            {"k8s-api", "arch=amd64"},
            {"k8s-api", "juju=3.6.4"},
            {"k8s-api", "juju"},
            {"k8s-api", ""},
            {"k8s-api", "  "},
            {"k8s-api", " s3-api"},
            {"k8s-api", "s3-api "},
        ],
    )
    def test_invalid_features(self, features: set[str]) -> None:
        with pytest.raises(ValueError):
            ModelSpec(applications={"app": AppSpec(charm="c")}, features=frozenset(features))

    def test_defaults(self) -> None:
        # GIVEN a model spec with only applications
        spec = ModelSpec(features=frozenset({"k8s-api"}), applications={"my-app": AppSpec(charm="my-charm")})
        # THEN defaults are applied
        assert spec.name is None
        assert spec.arch == "amd64"
        assert spec.juju == "3/stable"
        assert spec.controller is None
        assert spec.admin == "admin"
        assert spec.integrations == []
        assert spec.integration_mode == "automatic"

    def test_none_integration_mode_rejects_declared_integrations(self) -> None:
        with pytest.raises(ValueError, match="integrations must be empty"):
            ModelSpec(
                features=frozenset({"k8s-api"}),
                applications={"app": AppSpec(charm="c")},
                integrations=[
                    IntegrationSpec(
                        application="app",
                        endpoint="db",
                        remote_application="database",
                        remote_endpoint="database",
                    )
                ],
                integration_mode="none",
            )

    def test_key_without_controller(self) -> None:
        # GIVEN a model with a name but no controller
        spec = ModelSpec(features=frozenset({"k8s-api"}), name="prod", applications={"app": AppSpec(charm="c")})
        # THEN the key is just the name
        assert spec.key == "prod"

    def test_key_with_controller(self) -> None:
        # GIVEN a model with both name and controller
        spec = ModelSpec(
            features=frozenset({"k8s-api"}), name="prod", controller="lxd", applications={"app": AppSpec(charm="c")}
        )
        # THEN the key is controller/name
        assert spec.key == "lxd/prod"


class TestSpecFile:
    def test_duplicate_model_names_raises(self) -> None:
        # GIVEN two models with the same name and no controllers
        with pytest.raises(ValueError, match="Duplicate model name"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}), name="model-a", applications={"app": AppSpec(charm="c")}
                    ),
                    ModelSpec(
                        features=frozenset({"k8s-api"}), name="model-a", applications={"app": AppSpec(charm="c")}
                    ),
                ]
            )

    def test_duplicate_model_names_same_controller_raises(self) -> None:
        # GIVEN two models with the same name on the same controller
        with pytest.raises(ValueError, match="Duplicate model name 'prod' on controller 'lxd'"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="prod",
                        controller="lxd",
                        applications={"app": AppSpec(charm="c")},
                    ),
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="prod",
                        controller="lxd",
                        applications={"app": AppSpec(charm="c")},
                    ),
                ]
            )

    def test_duplicate_model_names_different_controllers_allowed(self) -> None:
        # GIVEN two models with the same name on different controllers
        spec = SpecFile(
            models=[
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="prod",
                    controller="lxd",
                    applications={"app": AppSpec(charm="c")},
                ),
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="prod",
                    controller="k8s",
                    applications={"app": AppSpec(charm="c")},
                ),
            ]
        )
        # THEN validation passes and models_by_name keys are controller/name
        assert "lxd/prod" in spec.models_by_name
        assert "k8s/prod" in spec.models_by_name
        assert len(spec.models_by_name) == 2

    def test_models_by_name_uses_key(self) -> None:
        # GIVEN a spec with one model that has a controller
        spec = SpecFile(
            models=[
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="my-model",
                    controller="my-ctrl",
                    applications={"app": AppSpec(charm="c")},
                ),
            ]
        )
        # THEN models_by_name includes both the full key and the plain-name alias
        # (unambiguous name gets both entries for backward compatibility)
        assert "my-ctrl/my-model" in spec.models_by_name
        assert "my-model" in spec.models_by_name

    def test_models_by_name_no_controller_uses_plain_name(self) -> None:
        # GIVEN a spec with one model that has no controller
        spec = SpecFile(
            models=[
                ModelSpec(features=frozenset({"k8s-api"}), name="my-model", applications={"app": AppSpec(charm="c")}),
            ]
        )
        # THEN models_by_name uses the plain name as key
        assert "my-model" in spec.models_by_name

    def test_models_by_name_ambiguous_name_no_plain_alias(self) -> None:
        # GIVEN two models with the same name on different controllers
        spec = SpecFile(
            models=[
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="prod",
                    controller="lxd",
                    applications={"app": AppSpec(charm="c")},
                ),
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="prod",
                    controller="k8s",
                    applications={"app": AppSpec(charm="c")},
                ),
            ]
        )
        # THEN plain name is NOT in models_by_name (ambiguous); only full keys are
        assert "prod" not in spec.models_by_name
        assert "lxd/prod" in spec.models_by_name
        assert "k8s/prod" in spec.models_by_name

    def test_model_missing_name_raises(self) -> None:
        # GIVEN a model list entry without a name
        with pytest.raises(ValueError, match="missing a 'name' field"):
            SpecFile(
                models=[
                    ModelSpec(features=frozenset({"k8s-api"}), applications={"app": AppSpec(charm="c")}),
                ]
            )

    def test_valid_single_model(self) -> None:
        # GIVEN a valid single-model spec
        spec = SpecFile(
            models=[
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="model-a",
                    applications={
                        "my-app": AppSpec(charm="my-charm"),
                        "db": AppSpec(charm="postgresql-k8s"),
                    },
                    integrations=[
                        IntegrationSpec(
                            application="my-app",
                            endpoint="database",
                            remote_application="db",
                            remote_endpoint="database",
                        ),
                    ],
                ),
            ]
        )
        # THEN validation passes
        assert len(spec.models) == 1

    def test_valid_cross_model(self) -> None:
        # GIVEN a valid two-model spec with in-spec CMR
        spec = SpecFile(
            models=[
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="model-a",
                    controller="lxd",
                    applications={"db-proxy": AppSpec(charm="pgbouncer-k8s")},
                    integrations=[
                        IntegrationSpec(
                            application="db-proxy",
                            endpoint="database",
                            remote_model="model-b",
                            remote_application="postgresql",
                            remote_endpoint="database",
                            offer_name="postgresql-offer",
                        ),
                    ],
                ),
                ModelSpec(
                    name="model-b",
                    controller="lxd",
                    features=frozenset({"lxd-api"}),
                    applications={"postgresql": AppSpec(charm="postgresql")},
                    integrations=[
                        IntegrationSpec(
                            application="postgresql",
                            endpoint="database",
                            remote_model="model-a",
                            remote_application="db-proxy",
                            remote_endpoint="database",
                            offer_name="postgresql-offer",
                        ),
                    ],
                ),
            ]
        )
        assert len(spec.models) == 2

    def test_external_cmr_requires_url(self) -> None:
        # GIVEN a spec with an external CMR missing url
        # WHEN validation runs
        # THEN it raises
        with pytest.raises(ValueError, match="requires a 'url' field"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="model-a",
                        applications={"my-app": AppSpec(charm="my-charm")},
                        integrations=[
                            IntegrationSpec(
                                application="my-app",
                                endpoint="metrics",
                                remote_model="monitoring",
                                remote_application="prometheus",
                                remote_endpoint="scrape",
                            ),
                        ],
                    ),
                ]
            )

    def test_in_spec_cmr_requires_controller_on_remote(self) -> None:
        # GIVEN a spec where the remote model has no controller
        with pytest.raises(ValueError, match="has no 'controller' set"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="model-a",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e",
                                remote_model="model-b",
                                remote_application="rapp",
                                remote_endpoint="re",
                            ),
                        ],
                    ),
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="model-b",
                        applications={"rapp": AppSpec(charm="rc")},
                    ),
                ]
            )

    def test_in_spec_cmr_remote_app_must_exist(self) -> None:
        # GIVEN a spec referencing a remote app that doesn't exist in the remote model
        with pytest.raises(ValueError, match="not defined there"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="model-a",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e",
                                remote_model="model-b",
                                remote_application="nonexistent",
                                remote_endpoint="re",
                            ),
                        ],
                    ),
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="model-b",
                        controller="lxd",
                        applications={"rapp": AppSpec(charm="rc")},
                    ),
                ]
            )

    def test_local_integration_app_must_exist(self) -> None:
        # GIVEN a local integration referencing a nonexistent app
        with pytest.raises(ValueError, match="not defined in this model's applications"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="model-a",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e",
                                remote_application="nonexistent",
                                remote_endpoint="re",
                            ),
                        ],
                    ),
                ]
            )

    def test_local_integration_local_app_must_exist(self) -> None:
        # GIVEN a local integration where the local app doesn't exist
        with pytest.raises(ValueError, match="not defined in this model's applications"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="model-a",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="nonexistent",
                                endpoint="e",
                                remote_application="app",
                                remote_endpoint="re",
                            ),
                        ],
                    ),
                ]
            )

    def test_load_from_yaml(self, tmp_path: Path) -> None:
        # GIVEN a valid YAML file on disk
        spec_data = {
            "models": [
                {
                    "name": "model-a",
                    "features": ["k8s-api"],
                    "controller": "lxd",
                    "applications": {
                        "my-app": {"charm": "my-charm", "channel": "1/stable"},
                        "db": {"charm": "postgresql-k8s"},
                    },
                    "integrations": [
                        {
                            "application": "my-app",
                            "endpoint": "database",
                            "remote_application": "db",
                            "remote_endpoint": "database",
                        },
                    ],
                },
            ]
        }
        spec_path = tmp_path / "spec.yaml"
        spec_path.write_text(yaml.dump(spec_data), encoding="utf-8")

        # WHEN loading
        spec = SpecFile.load(spec_path)

        # THEN the spec is valid
        assert "model-a" in spec.models_by_name
        assert spec.models_by_name["model-a"].applications["my-app"].channel == "1/stable"
        assert len(spec.models_by_name["model-a"].integrations) == 1

    def test_load_from_string_path(self, tmp_path: Path) -> None:
        # GIVEN a valid spec YAML file path as a string
        spec_data = {
            "models": [
                {
                    "name": "model-a",
                    "features": ["k8s-api"],
                    "applications": {
                        "my-app": {"charm": "my-charm"},
                    },
                },
            ]
        }
        spec_path = tmp_path / "spec.yaml"
        spec_path.write_text(yaml.dump(spec_data), encoding="utf-8")

        # WHEN loading via a string path
        spec = SpecFile.load(str(spec_path))

        # THEN the spec is valid
        assert "model-a" in spec.models_by_name

    def test_cross_model_local_app_must_exist(self) -> None:
        # GIVEN a CMR where the local app doesn't exist
        with pytest.raises(ValueError, match="not defined in this model's applications"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="model-a",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="nonexistent",
                                endpoint="e",
                                remote_model="model-b",
                                remote_application="rapp",
                                remote_endpoint="re",
                            ),
                        ],
                    ),
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="model-b",
                        controller="lxd",
                        applications={"rapp": AppSpec(charm="rc")},
                    ),
                ]
            )

    def test_valid_external_cmr_with_url(self) -> None:
        # GIVEN an external CMR with url provided
        spec = SpecFile(
            models=[
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="model-a",
                    applications={"my-app": AppSpec(charm="my-charm")},
                    integrations=[
                        IntegrationSpec(
                            application="my-app",
                            endpoint="metrics",
                            remote_model="monitoring",
                            remote_application="prometheus",
                            remote_endpoint="scrape",
                            url="lxd:admin/monitoring.prometheus-scrape-offer",
                        ),
                    ],
                ),
            ]
        )
        # THEN it is valid
        assert spec.models_by_name["model-a"].integrations[0].url is not None


class TestClassifyIntegrations:
    def test_local_integration(self) -> None:
        # GIVEN a model with a local integration
        model_spec = ModelSpec(
            features=frozenset({"k8s-api"}),
            applications={
                "app-a": AppSpec(charm="ca"),
                "app-b": AppSpec(charm="cb"),
            },
            integrations=[
                IntegrationSpec(
                    application="app-a",
                    endpoint="ep-a",
                    remote_application="app-b",
                    remote_endpoint="ep-b",
                ),
            ],
        )

        # WHEN classifying
        local = classify_integrations(model_spec, {"model-a": model_spec})

        # THEN one integration constraint, zero cross-model
        assert len(local) == 1
        ic = next(iter(local))
        assert ic.endpoint_1.application == "app-a"
        assert ic.endpoint_1.endpoint == "ep-a"

    def test_in_spec_cmr_url_not_synthesized(self) -> None:
        # GIVEN two models in spec with a CMR between them
        model_a = ModelSpec(
            features=frozenset({"k8s-api"}),
            controller="lxd",
            applications={"proxy": AppSpec(charm="pgbouncer-k8s")},
            integrations=[
                IntegrationSpec(
                    application="proxy",
                    endpoint="database",
                    remote_model="model-b",
                    remote_application="postgresql",
                    remote_endpoint="database",
                    offer_name="postgresql-offer",
                ),
            ],
        )
        model_b = ModelSpec(
            controller="lxd",
            features=frozenset({"lxd-api"}),
            applications={"postgresql": AppSpec(charm="postgresql")},
        )
        all_models = {"model-a": model_a, "model-b": model_b}

        # WHEN classifying
        local = classify_integrations(model_a, all_models)

        # THEN one integration constraint (CMR-derived) with offer_name and url
        assert len(local) == 1
        cmr_int = next(iter(local))
        assert cmr_int.offer_name == "postgresql-offer"
        assert cmr_int.url is None  # URL synthesis happens in extract.py once endpoint role is known

    def test_external_cmr_uses_provided_url(self) -> None:
        # GIVEN a model with an external CMR
        model_spec = ModelSpec(
            features=frozenset({"k8s-api"}),
            applications={"my-app": AppSpec(charm="my-charm")},
            integrations=[
                IntegrationSpec(
                    application="my-app",
                    endpoint="metrics",
                    remote_model="monitoring",
                    remote_application="prometheus",
                    remote_endpoint="scrape",
                    url="lxd:admin/monitoring.prometheus-scrape-offer",
                ),
            ],
        )

        # WHEN classifying
        local = classify_integrations(model_spec, {"model-a": model_spec})

        # THEN one cross-model integration with the provided url
        cmr_ints = [i for i in local if i.url is not None]
        assert len(cmr_ints) == 1
        assert cmr_ints[0].url == "lxd:admin/monitoring.prometheus-scrape-offer"

    def test_default_offer_name_is_left_unresolved(self) -> None:
        # GIVEN a CMR without an explicit offer_name
        model_spec = ModelSpec(
            features=frozenset({"k8s-api"}),
            applications={"my-app": AppSpec(charm="my-charm")},
            integrations=[
                IntegrationSpec(
                    application="my-app",
                    endpoint="metrics",
                    remote_model="monitoring",
                    remote_application="prometheus",
                    remote_endpoint="scrape",
                    url="lxd:admin/monitoring.prometheus-offer",
                ),
            ],
        )

        # WHEN classifying
        result = classify_integrations(model_spec, {"model-a": model_spec})

        # THEN offer_name stays None (not defaulted) so domain.py can distinguish a
        # user-declared offer_name from an absent one; extract.py applies the default later.
        assert len(result) == 1
        assert result[0].offer_name is None


class TestApplicationsFromSpec:
    def test_converts_app_specs_to_constraints(self) -> None:
        # GIVEN a model spec with applications
        model_spec = ModelSpec(
            features=frozenset({"k8s-api"}),
            applications={
                "my-app": AppSpec(charm="my-charm", channel="1/stable", revision=42, base="ubuntu@22.04"),
                "db": AppSpec(charm="postgresql-k8s"),
            },
        )

        # WHEN converting
        constraints = applications_from_spec(model_spec)

        # THEN all apps are converted with correct fields
        assert len(constraints) == 2
        assert constraints["my-app"].charm == "my-charm"
        assert str(constraints["my-app"].channel) == "1/stable"
        assert constraints["my-app"].revision == 42
        assert constraints["my-app"].base == "ubuntu@22.04"
        assert constraints["db"].charm == "postgresql-k8s"
        assert constraints["db"].channel is None
        assert constraints["db"].revision is None


class TestSpecFileEdgeCases:
    """Probe unusual / invalid inputs to ensure validation catches them early."""

    def test_empty_models_list_raises(self) -> None:
        with pytest.raises(ValueError, match="at least one model"):
            SpecFile(models=[])

    def test_self_integration_same_endpoint_raises(self) -> None:
        # GIVEN an app that tries to integrate with itself on the same endpoint
        with pytest.raises(ValueError, match="cannot integrate with itself"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e",
                                remote_application="app",
                                remote_endpoint="e",
                            ),
                        ],
                    )
                ]
            )

    def test_self_integration_different_endpoints_allowed(self) -> None:
        # GIVEN an app integrating with itself on different endpoints (e.g. peer)
        # THEN this is allowed - Juju supports peer relations
        spec = SpecFile(
            models=[
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="m",
                    applications={"app": AppSpec(charm="c")},
                    integrations=[
                        IntegrationSpec(
                            application="app",
                            endpoint="provides-ep",
                            remote_application="app",
                            remote_endpoint="requires-ep",
                        ),
                    ],
                )
            ]
        )
        assert len(spec.models) == 1

    def test_cmr_to_own_model_raises(self) -> None:
        # GIVEN a CMR whose remote_model is the same as the declaring model
        with pytest.raises(ValueError, match="use a local integration instead"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m",
                        controller="lxd",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e",
                                remote_model="m",
                                remote_application="app",
                                remote_endpoint="e",
                            ),
                        ],
                    )
                ]
            )

    def test_duplicate_cmr_raises(self) -> None:
        # GIVEN the same cross-model integration listed twice
        with pytest.raises(ValueError, match="duplicate cross-model integration"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e",
                                remote_model="ext",
                                remote_application="rapp",
                                remote_endpoint="re",
                                url="ctrl:admin/ext.rapp-offer",
                            ),
                            IntegrationSpec(
                                application="app",
                                endpoint="e",
                                remote_model="ext",
                                remote_application="rapp",
                                remote_endpoint="re",
                                url="ctrl:admin/ext.rapp-offer",
                            ),
                        ],
                    )
                ]
            )

    def test_duplicate_local_integration_rejected(self) -> None:
        # GIVEN the same local integration listed twice
        # THEN spec parsing raises a validation error
        with pytest.raises(ValueError, match="duplicate local integration"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m",
                        applications={"a": AppSpec(charm="ca"), "b": AppSpec(charm="cb")},
                        integrations=[
                            IntegrationSpec(application="a", endpoint="e", remote_application="b", remote_endpoint="f"),
                            IntegrationSpec(application="a", endpoint="e", remote_application="b", remote_endpoint="f"),
                        ],
                    )
                ]
            )

    def test_in_spec_cmr_explicit_url_does_not_require_controller(self) -> None:
        # GIVEN an in-spec CMR where the remote model has no controller but url and a matching
        # offer_name are provided
        # THEN it is valid - the explicit url supersedes auto-generation
        spec = SpecFile(
            models=[
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="m-a",
                    applications={"app": AppSpec(charm="c")},
                    integrations=[
                        IntegrationSpec(
                            application="app",
                            endpoint="e",
                            remote_model="m-b",
                            remote_application="rapp",
                            remote_endpoint="re",
                            offer_name="rapp-offer",
                            url="my-ctrl:admin/m-b.rapp-offer",
                        ),
                    ],
                ),
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="m-b",
                    applications={"rapp": AppSpec(charm="rc")},
                    # no controller - but url is explicit so this should be fine
                ),
            ]
        )
        # THEN the explicit URL is preserved as-is (no controller needed for in-spec CMRs with explicit URL)
        assert spec.models_by_name["m-a"].integrations[0].url == "my-ctrl:admin/m-b.rapp-offer"

    def test_in_spec_cmr_explicit_url_without_offer_name_rejected(self) -> None:
        # GIVEN an in-spec CMR with an explicit url but no offer_name
        # THEN it is rejected: an unpinned offer_name could diverge from the offer embedded in url.
        with pytest.raises(ValueError, match="provides an explicit 'url' but no 'offer_name'"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-a",
                        controller="lxd",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e",
                                remote_model="m-b",
                                remote_application="rapp",
                                remote_endpoint="re",
                                url="my-ctrl:admin/m-b.rapp-offer",
                            ),
                        ],
                    ),
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-b",
                        controller="lxd",
                        applications={"rapp": AppSpec(charm="rc")},
                    ),
                ]
            )

    def test_in_spec_cmr_offer_name_disagreeing_with_url_rejected(self) -> None:
        # GIVEN an in-spec CMR whose offer_name doesn't match the offer embedded in its url
        # THEN it is rejected: extraction preserves both values verbatim.
        with pytest.raises(ValueError, match="does not match the offer name embedded in 'url'"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-a",
                        controller="lxd",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e",
                                remote_model="m-b",
                                remote_application="rapp",
                                remote_endpoint="re",
                                offer_name="offer-one",
                                url="my-ctrl:admin/m-b.offer-two",
                            ),
                        ],
                    ),
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-b",
                        controller="lxd",
                        applications={"rapp": AppSpec(charm="rc")},
                    ),
                ]
            )

    def test_external_cmrs_to_same_application_with_distinct_offers_accepted(self) -> None:
        # GIVEN two external CMRs to the same remote application, but each consuming a
        # distinct offer (different, internally-consistent url/offer_name pairs)
        # THEN it is accepted: one remote application can expose multiple distinct offers.
        spec = SpecFile(
            models=[
                ModelSpec(
                    features=frozenset({"k8s-api"}),
                    name="m-a",
                    controller="lxd",
                    applications={"app": AppSpec(charm="c")},
                    integrations=[
                        IntegrationSpec(
                            application="app",
                            endpoint="e1",
                            remote_model="ext",
                            remote_application="rapp",
                            remote_endpoint="re1",
                            offer_name="offer-one",
                            url="ctrl:admin/ext.offer-one",
                        ),
                        IntegrationSpec(
                            application="app",
                            endpoint="e2",
                            remote_model="ext",
                            remote_application="rapp",
                            remote_endpoint="re2",
                            offer_name="offer-two",
                            url="ctrl:admin/ext.offer-two",
                        ),
                    ],
                ),
            ]
        )
        assert len(spec.models_by_name["m-a"].integrations) == 2

    def test_external_cmrs_sharing_a_url_with_disagreeing_offer_name_rejected(self) -> None:
        # GIVEN two external CMRs with the same url but different offer_name values
        # THEN it is rejected: SAAS entries are keyed by offer_name, so the same offer would
        # be emitted twice under two different names.
        with pytest.raises(ValueError, match="disagreeing offer_name"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-a",
                        controller="lxd",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e1",
                                remote_model="ext",
                                remote_application="rapp",
                                remote_endpoint="re1",
                                offer_name="offer-one",
                                url="ctrl:admin/ext.shared-offer",
                            ),
                            IntegrationSpec(
                                application="app",
                                endpoint="e2",
                                remote_model="ext",
                                remote_application="rapp",
                                remote_endpoint="re2",
                                offer_name="offer-two",
                                url="ctrl:admin/ext.shared-offer",
                            ),
                        ],
                    ),
                ]
            )

    def test_external_cmrs_sharing_an_offer_name_with_disagreeing_url_rejected(self) -> None:
        # GIVEN two external CMRs that resolve to the same offer_name, but declare different urls
        # THEN it is rejected: SAAS entries are keyed by offer_name alone, so the two urls
        # would silently collide.
        with pytest.raises(ValueError, match="disagreeing url"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-a",
                        controller="lxd",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e1",
                                remote_model="ext",
                                remote_application="rapp",
                                remote_endpoint="re1",
                                offer_name="shared-name",
                                url="ctrl:admin/ext-a.shared-name",
                            ),
                            IntegrationSpec(
                                application="app",
                                endpoint="e2",
                                remote_model="ext2",
                                remote_application="rapp2",
                                remote_endpoint="re2",
                                offer_name="shared-name",
                                url="ctrl:admin/ext-b.shared-name",
                            ),
                        ],
                    ),
                ]
            )

    def test_external_cmrs_to_same_application_with_offer_name_omitted_on_one_side_rejected(self) -> None:
        # GIVEN two external CMRs sharing a url, where one has an explicit offer_name and the
        # other omits it
        # THEN it is rejected: the omitted one defaults per extract.py, which disagrees here.
        with pytest.raises(ValueError, match="disagreeing offer_name"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-a",
                        controller="lxd",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e1",
                                remote_model="ext",
                                remote_application="rapp",
                                remote_endpoint="re1",
                                offer_name="custom-offer",
                                url="ctrl:admin/ext.custom-offer",
                            ),
                            IntegrationSpec(
                                application="app",
                                endpoint="e2",
                                remote_model="ext",
                                remote_application="rapp",
                                remote_endpoint="re2",
                                url="ctrl:admin/ext.custom-offer",
                            ),
                        ],
                    ),
                ]
            )

    def test_in_spec_and_external_cmr_sharing_offer_name_with_disagreeing_url_rejected(self) -> None:
        # GIVEN an in-spec CMR and an external CMR resolving to the same offer_name but
        # declaring different urls
        # THEN it is rejected: the collision applies regardless of in-spec vs. external.
        with pytest.raises(ValueError, match="disagreeing url"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-a",
                        controller="lxd",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e1",
                                remote_model="m-b",
                                remote_application="rapp",
                                remote_endpoint="re1",
                                offer_name="shared-name",
                                url="lxd:admin/m-b.shared-name",
                            ),
                            IntegrationSpec(
                                application="app",
                                endpoint="e2",
                                remote_model="ext",
                                remote_application="rapp2",
                                remote_endpoint="re2",
                                offer_name="shared-name",
                                url="ctrl:admin/ext.shared-name",
                            ),
                        ],
                    ),
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-b",
                        controller="lxd",
                        applications={"rapp": AppSpec(charm="rc")},
                    ),
                ]
            )

    def test_two_in_spec_cmrs_sharing_offer_name_with_disagreeing_url_rejected(self) -> None:
        # GIVEN two in-spec CMRs to different remote models that share an offer_name but
        # declare different urls
        # THEN it is rejected for the same reason as the external case.
        with pytest.raises(ValueError, match="disagreeing url"):
            SpecFile(
                models=[
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-a",
                        controller="lxd",
                        applications={"app": AppSpec(charm="c")},
                        integrations=[
                            IntegrationSpec(
                                application="app",
                                endpoint="e1",
                                remote_model="m-b",
                                remote_application="rapp-b",
                                remote_endpoint="re1",
                                offer_name="shared-name",
                                url="lxd:admin/m-b.shared-name",
                            ),
                            IntegrationSpec(
                                application="app",
                                endpoint="e2",
                                remote_model="m-c",
                                remote_application="rapp-c",
                                remote_endpoint="re2",
                                offer_name="shared-name",
                                url="lxd:admin/m-c.shared-name",
                            ),
                        ],
                    ),
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-b",
                        controller="lxd",
                        applications={"rapp-b": AppSpec(charm="rc")},
                    ),
                    ModelSpec(
                        features=frozenset({"k8s-api"}),
                        name="m-c",
                        controller="lxd",
                        applications={"rapp-c": AppSpec(charm="rc")},
                    ),
                ]
            )

    def test_in_spec_cmr_explicit_url_preserved(self) -> None:
        # GIVEN an in-spec CMR with an explicit url and offer_name provided alongside a
        # resolvable remote model
        model_a = ModelSpec(
            features=frozenset({"k8s-api"}),
            controller="lxd",
            applications={"app": AppSpec(charm="c")},
            integrations=[
                IntegrationSpec(
                    application="app",
                    endpoint="e",
                    remote_model="m-b",
                    remote_application="rapp",
                    remote_endpoint="re",
                    offer_name="EXPLICIT_OFFER",
                    url="EXPLICIT_URL",
                ),
            ],
        )
        model_b = ModelSpec(
            features=frozenset({"k8s-api"}), controller="other-ctrl", applications={"rapp": AppSpec(charm="rc")}
        )
        result = classify_integrations(model_a, {"m-a": model_a, "m-b": model_b})
        # THEN the explicit url is used unchanged
        cmr_ints = [i for i in result if i.url is not None]
        assert len(cmr_ints) == 1
        assert cmr_ints[0].url == "EXPLICIT_URL"

    def test_empty_applications_rejected(self) -> None:
        # GIVEN a model with no applications
        # THEN spec parsing raises a validation error
        with pytest.raises(ValueError, match="at least one application"):
            SpecFile(models=[ModelSpec(features=frozenset({"k8s-api"}), name="m", applications={})])

    def test_converts_app_specs_to_constraints(self) -> None:
        # GIVEN a model spec with applications
        model_spec = ModelSpec(
            features=frozenset({"k8s-api"}),
            applications={
                "my-app": AppSpec(charm="my-charm", channel="1/stable", revision=42, base="ubuntu@22.04"),
                "db": AppSpec(charm="postgresql-k8s"),
            },
        )

        # WHEN converting
        constraints = applications_from_spec(model_spec)

        # THEN all apps are converted with correct fields
        assert len(constraints) == 2
        assert constraints["my-app"].charm == "my-charm"
        assert str(constraints["my-app"].channel) == "1/stable"
        assert constraints["my-app"].revision == 42
        assert constraints["my-app"].base == "ubuntu@22.04"
        assert constraints["db"].charm == "postgresql-k8s"
        assert constraints["db"].channel is None
        assert constraints["db"].revision is None
