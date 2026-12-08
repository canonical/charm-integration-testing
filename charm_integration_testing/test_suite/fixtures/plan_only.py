# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import json
import logging
from collections import defaultdict
from pathlib import Path
from typing import Protocol

import pytest
import yaml
from utils import normalize_string
from utils.git import GitClient

from bundle_builder_x import (
    AppSpec,
    Bundle,
    BundleBuilder,
    BundleBuildFailureDiagnostic,
    CharmhubClient,
    IntegrationSpec,
    ModelSpec,
    OverridesClient,
    SpecFile,
    UncompletableBundleError,
)
from bundle_builder_x.features import feature_value, validate_model_features
from test_suite.fixtures.run_spec import RunSpec

PLAN_REJECTED_EXIT_CODE = 6
PLAN_ERROR_EXIT_CODE = 7
REGISTERED_FEATURES = frozenset({"k8s-api", "lxd-api", "o7k-api", "s3-api"})
SUPPORTED_ARCHITECTURES = frozenset({"amd64", "arm64", "armhf", "i386", "ppc64el", "riscv64", "s390x"})


class PlanConfig(Protocol):
    @property
    def rootpath(self) -> Path: ...

    def getoption(self, name: str) -> str | None: ...


class PlanRejectedError(Exception):
    def __init__(self, message: str, metadata: list[tuple[str, str]]) -> None:
        super().__init__(message)
        self.metadata = metadata


def parse_offered_features(value: str | None, role: str) -> frozenset[str]:
    """Parse and validate one role's comma-separated feature set."""
    if value is None or not value.strip():
        raise ValueError(f"--{role}-offered-features is required for --plan-only.")

    features = [feature.strip() for feature in value.split(",")]
    if any(not feature for feature in features):
        raise ValueError(f"--{role}-offered-features must not contain empty features.")
    if len(set(features)) != len(features):
        raise ValueError(f"--{role}-offered-features must not contain duplicate features.")

    feature_set = frozenset(features)
    for feature in feature_set:
        key, separator, _ = feature.partition("=")
        if separator:
            if key not in {"arch", "juju"}:
                raise ValueError(f"Unregistered offered feature: {feature!r}.")
        elif feature not in REGISTERED_FEATURES:
            raise ValueError(f"Unregistered offered feature: {feature!r}.")

    try:
        validate_model_features(feature_set)
        architecture = feature_value(feature_set, "arch")
    except ValueError as exc:
        raise ValueError(f"Invalid --{role}-offered-features: {exc}") from exc
    if architecture not in SUPPORTED_ARCHITECTURES:
        raise ValueError(f"Unsupported architecture in --{role}-offered-features: {architecture!r}.")
    return feature_set


def parse_role_features(config: PlanConfig, topology: str) -> dict[str, frozenset[str]]:
    target = parse_offered_features(config.getoption("--target-offered-features"), "target")
    offered = {"target": target}
    if topology != "single-model":
        neighbor = parse_offered_features(config.getoption("--neighbor-offered-features"), "neighbor")
        target_juju = feature_value(target, "juju")
        neighbor_juju = feature_value(neighbor, "juju")
        if target_juju != neighbor_juju:
            raise ValueError(f"Roles offer different juju= versions: target={target_juju}, neighbor={neighbor_juju}.")
        offered["neighbor"] = neighbor
    elif config.getoption("--neighbor-offered-features") is not None:
        raise ValueError("--neighbor-offered-features is only valid for a cross-model run.")
    return offered


def _bundle_spec(
    run_spec: RunSpec,
    offered: dict[str, frozenset[str]],
) -> SpecFile:
    target = run_spec.target
    target_app = AppSpec(
        charm=target.charm,
        channel=target.channel,
        revision=target.revision,
        base=target.series,
    )
    target_apps = {target.application: target_app}
    models: list[ModelSpec] = []
    topology = run_spec.model_topology
    target_controller = None
    neighbor_controller = None
    if topology == "cross-model":
        target_controller = neighbor_controller = "controller"
    elif topology == "cross-controller":
        target_controller, neighbor_controller = "target-controller", "neighbor-controller"

    if topology == "single-model":
        integrations: list[IntegrationSpec] = []
        if run_spec.neighbor is not None:
            neighbor = run_spec.neighbor
            target_apps[neighbor.application] = AppSpec(charm=neighbor.charm)
            integrations.append(
                IntegrationSpec(
                    application=target.application,
                    endpoint=target.endpoint or "",
                    remote_application=neighbor.application,
                    remote_endpoint=neighbor.endpoint or "",
                )
            )
        models.append(
            ModelSpec(
                name="target",
                features=offered["target"],
                applications=target_apps,
                integrations=integrations,
            )
        )
    else:
        cmr_neighbor = run_spec.neighbor
        if cmr_neighbor is None:
            raise ValueError(f"model_topology {topology!r} requires a neighbor.")
        models.extend(
            [
                ModelSpec(
                    name="target",
                    controller=target_controller,
                    features=offered["target"],
                    applications=target_apps,
                    integrations=[
                        IntegrationSpec(
                            application=target.application,
                            endpoint=target.endpoint or "",
                            remote_application=cmr_neighbor.application,
                            remote_endpoint=cmr_neighbor.endpoint or "",
                            remote_model="neighbor",
                            remote_controller=neighbor_controller,
                        )
                    ],
                ),
                ModelSpec(
                    name="neighbor",
                    controller=neighbor_controller,
                    features=offered["neighbor"],
                    applications={cmr_neighbor.application: AppSpec(charm=cmr_neighbor.charm)},
                ),
            ]
        )
    return SpecFile(models=models)


def _bundle_role(bundle: Bundle) -> str:
    if bundle.model is None:
        raise ValueError("Built bundle is missing its model role.")
    role = bundle.model.rsplit("/", 1)[-1]
    if role not in {"target", "neighbor"}:
        raise ValueError(f"Unexpected built bundle model {bundle.model!r}.")
    return role


def _build_bundle_builder(config: PlanConfig) -> BundleBuilder:
    logger = logging.getLogger("test_suite.plan_only")
    overrides_option = config.getoption("--charm-overrides")
    if overrides_option is None:
        raise ValueError("--charm-overrides must be set to build a run plan.")
    overrides_path = Path(overrides_option).resolve()
    overrides_client = OverridesClient(overrides=overrides_path, logger=logger)
    charmhub_client = CharmhubClient(logger=logger, overrides_client=overrides_client)
    return BundleBuilder(charmhub_client=charmhub_client, logger=logger)


def _bundle_failure_metadata(error: UncompletableBundleError) -> list[tuple[str, str]]:
    from test_suite.conftest import _bundle_diagnostic_metadata

    metadata: list[tuple[str, str]] = []
    for diagnostic in error.diagnostics:
        metadata.extend(_bundle_diagnostic_metadata(diagnostic))
    return metadata


def _run_plan(config: PlanConfig, items: list[pytest.Item], run_spec: RunSpec) -> Path:
    offered = parse_role_features(config, run_spec.model_topology)

    collected_tests = {getattr(item, "originalname", item.name) for item in items}
    if run_spec.tests is not None:
        unknown = set(run_spec.tests) - collected_tests
        if unknown:
            raise ValueError(f"Run spec selects unknown tests: {', '.join(sorted(unknown))}.")
        tests = run_spec.tests
    else:
        tests = sorted(collected_tests)

    try:
        solution = _build_bundle_builder(config).build(_bundle_spec(run_spec, offered))
    except UncompletableBundleError as exc:
        metadata = _bundle_failure_metadata(exc)
        if any(isinstance(diagnostic, BundleBuildFailureDiagnostic) for diagnostic in exc.diagnostics):
            raise RuntimeError(str(exc)) from exc
        raise PlanRejectedError(str(exc), metadata) from exc

    roles: dict[str, dict[str, object]] = {}
    for bundle in solution.bundles:
        role = _bundle_role(bundle)
        role_spec = run_spec.target if role == "target" else run_spec.neighbor
        if role_spec is None:
            raise ValueError(f"Built bundle contains unexpected {role!r} role.")
        role_data: dict[str, object] = {
            "required_features": sorted(bundle.required_features),
            "application": role_spec.application,
            "deployment": {"format": "juju-bundle", "bundle": bundle.to_dict()},
        }
        if role_spec.endpoint is not None:
            role_data["endpoint"] = role_spec.endpoint
        roles[role] = role_data

    expected_roles = {"target"} if run_spec.model_topology == "single-model" else {"target", "neighbor"}
    if set(roles) != expected_roles:
        raise ValueError(f"Builder returned roles {sorted(roles)}, expected {sorted(expected_roles)}.")

    source_features = {role: sorted(features) for role, features in offered.items()}
    plan = {
        "version": 1,
        "source": {
            "suite_commit": GitClient().run("-C", str(config.rootpath), "rev-parse", "HEAD").stdout.strip(),
            "run_spec": run_spec.model_dump(mode="json", exclude_none=True),
            "offered_features": source_features,
        },
        "juju": {"channel": config.getoption("--juju-channel")},
        "roles": {role: roles[role] for role in ("target", "neighbor") if role in roles},
        "tests": tests,
    }

    output_option = config.getoption("--plan-output")
    if output_option is None:
        raise ValueError("--plan-output must be set to write a run plan.")
    output = Path(output_option)
    if not output.is_absolute():
        output = Path(config.rootpath) / output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(yaml.safe_dump(plan, sort_keys=False), encoding="utf-8")
    return output


def add_failure_properties(
    config: pytest.Config,
    message: str,
    metadata: list[tuple[str, str]] | None = None,
) -> None:
    """Write planning failures as JUnit testsuite properties before collection exits."""
    from _pytest import junitxml

    reporter = config.stash.get(junitxml.xml_key, None)
    if reporter is None:
        raise RuntimeError("The pytest junitxml plugin is unavailable.")

    values: dict[str, set[str]] = defaultdict(set)
    values["failure:message"].add(normalize_string(message))
    for category, value in metadata or []:
        if category.startswith("failure:"):
            values[category].add(value)
    for category, category_values in values.items():
        reporter.add_global_property(
            f"charm_qa:planning:{category}",
            json.dumps(sorted(category_values)),
        )


def clear_collected_items(config: pytest.Config, items: list[pytest.Item]) -> None:
    if items:
        config.hook.pytest_deselected(items=items)
        items.clear()
