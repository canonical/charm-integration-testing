# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import hashlib
from pathlib import Path

import pytest
import yaml
from juju import JujuVersion
from pydantic import BaseModel, Field

from bundle_builder_x import (
    AppSpec,
    BundleBuilder,
    BundleBuildFailureDiagnostic,
    Charm,
    CharmChannel,
    CharmhubClient,
    CharmReleaseNotFoundException,
    IntegrationSpec,
    ModelSpec,
    Solution,
    SpecFile,
    UnsatisfiableBundleError,
)
from bundle_builder_x import (
    JujuVersion as BundleJujuVersion,
)
from test_suite.fixtures.run_spec import RunSpec
from test_suite.fixtures.run_spec.legacy import legacy_offered_features

from ..scheduler.states import State


def _capability_flags(features: frozenset[str]) -> dict[str, bool]:
    return {name.replace("-", "_"): name in features for name in ("k8s-api", "lxd-api", "o7k-api", "s3-api")}


@pytest.fixture(scope="session")
def target_charm_file(request: pytest.FixtureRequest) -> Path | None:
    value = request.config.getoption("--target-charm-file")
    if value is None:
        return None
    return Path(value)


@pytest.fixture(scope="session")
def target_local_resources(request: pytest.FixtureRequest, target_charm_file: Path | None) -> dict[str, str]:
    values = request.config.getoption("--target-resource")
    if values and target_charm_file is None:
        pytest.fail("--target-resource requires --target-charm-file")
    resources: dict[str, str] = {}
    for item in values:
        name, separator, value = item.partition("=")
        if not separator or not name or not value or name in resources:
            pytest.fail("--target-resource requires a unique NAME and nonempty VALUE in NAME=VALUE format")
        resources[name] = value
    return resources


@pytest.fixture(scope="session")
def bundle_solution(
    bundle_builder: BundleBuilder,
    run_spec: RunSpec,
    juju_cli_version: JujuVersion,
    target_application: str,
    target_channel: str | None,
    target_charm: str,
    target_charm_file: Path | None,
    target_local_resources: dict[str, str],
    target_controller: str,
    target_endpoint: str,
    model: str,
    target_platform: str,
    target_arch: str,
    target_revision: int | None,
    target_series: str | None,
    neighbor_application: str,
    neighbor_charm: str,
    neighbor_controller: str | None,
    neighbor_endpoint: str,
    neighbor_model: str | None,
    neighbor_platform: str,
    neighbor_arch: str,
    is_cmr_test: bool,
) -> Solution:
    """Synthesize the immutable test plan once, including all integration constraints."""
    target_app_spec = AppSpec(
        charm=target_charm,
        channel=target_channel,
        revision=target_revision,
        base=target_series,
        local_charm=target_charm_file,
        local_resources=target_local_resources,
    )
    neighbor_app_spec = AppSpec(
        charm=neighbor_charm,
        channel=run_spec.neighbor.channel if run_spec.neighbor else None,
        revision=run_spec.neighbor.revision if run_spec.neighbor else None,
    )
    if not is_cmr_test:
        spec = SpecFile(
            models=[
                ModelSpec(
                    name=model,
                    arch=target_arch,
                    juju=str(juju_cli_version),
                    **_capability_flags(
                        legacy_offered_features(target_platform, target_arch, juju_cli_version, run_spec.target)
                    ),
                    controller=target_controller,
                    applications={
                        target_application: target_app_spec,
                        neighbor_application: neighbor_app_spec,
                    },
                    integrations=[
                        IntegrationSpec(
                            application=target_application,
                            endpoint=target_endpoint,
                            remote_application=neighbor_application,
                            remote_endpoint=neighbor_endpoint,
                        ),
                    ],
                ),
            ]
        )
    else:
        assert neighbor_controller is not None
        assert neighbor_model is not None
        spec = SpecFile(
            models=[
                ModelSpec(
                    name=model,
                    arch=target_arch,
                    juju=str(juju_cli_version),
                    **_capability_flags(
                        legacy_offered_features(target_platform, target_arch, juju_cli_version, run_spec.target)
                    ),
                    controller=target_controller,
                    applications={target_application: target_app_spec},
                    integrations=[
                        IntegrationSpec(
                            application=target_application,
                            endpoint=target_endpoint,
                            remote_application=neighbor_application,
                            remote_endpoint=neighbor_endpoint,
                            remote_model=neighbor_model,
                            remote_controller=neighbor_controller,
                        ),
                    ],
                ),
                ModelSpec(
                    name=neighbor_model,
                    arch=neighbor_arch,
                    juju=str(juju_cli_version),
                    **_capability_flags(
                        legacy_offered_features(neighbor_platform, neighbor_arch, juju_cli_version, run_spec.neighbor)
                    ),
                    controller=neighbor_controller,
                    applications={neighbor_application: neighbor_app_spec},
                ),
            ]
        )
    return bundle_builder.build(spec)


class _TargetCharmSelectors(BaseModel):
    charm: str
    channel: CharmChannel | None = None
    revision: int | None = Field(default=None, strict=True, ge=1)
    base: str | None = Field(default=None, pattern=r"^ubuntu@\d+\.\d+$")
    resources: dict[str, str | int] = Field(default_factory=dict)

    @property
    def is_local(self) -> bool:
        return Path(self.charm).is_absolute() or self.charm.endswith(".charm")


class LocalCharmContext(BaseModel):
    """Compatibility inputs saved alongside a deployment bundle, not Juju metadata."""

    path: Path
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    name: str
    channel: CharmChannel
    revision: int = Field(strict=True, ge=0)
    architecture: str
    base: str


def _artifact_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class _BundleDocument(BaseModel):
    applications: dict[str, object]


@pytest.fixture(scope="session")
def target_bundle_charm_selectors(target_bundle: Path, target_application: str) -> _TargetCharmSelectors:
    """Read target selectors without validating unrelated applications."""
    return read_target_charm_selectors(target_bundle, target_application)


def read_target_charm_selectors(target_bundle: Path, target_application: str) -> _TargetCharmSelectors:
    """Read the target's selectors and resources after applying bundle overlays."""
    documents = yaml.safe_load_all(target_bundle.read_text(encoding="utf-8"))
    bundle = _BundleDocument.model_validate(next(documents, None))
    application = _TargetCharmSelectors.model_validate(bundle.applications[target_application]).model_dump()
    for document in documents:
        overlay = (document or {}).get("applications", {}).get(target_application, {})
        resources = application["resources"] | (overlay.get("resources") or {})
        application.update(overlay)
        application["resources"] = resources
    return _TargetCharmSelectors.model_validate(application)


@pytest.fixture(scope="session")
def target_resolved_charm(
    request: pytest.FixtureRequest,
    target_application: str,
    target_controller: str,
    model: str,
) -> Charm | None:
    """Resolve the target, returning None when expected release constraints cannot be met."""
    try:
        if State(request.config.getoption("--current-state")) == State.NO_BUNDLE:
            solution: Solution = request.getfixturevalue("bundle_solution")
            model_key = f"{target_controller}/{model}"
            for bundle in solution.bundles:
                if bundle.model == model_key:
                    return bundle.applications[target_application].charm
            pytest.fail(f"Generated solution has no bundle for model {model_key!r}.")

        application: _TargetCharmSelectors = request.getfixturevalue("target_bundle_charm_selectors")
        channel = application.channel
        client: CharmhubClient = request.getfixturevalue("charmhub_client")
        arch: str = request.getfixturevalue("target_arch")
        platform: str = request.getfixturevalue("target_platform")
        juju_cli_version: JujuVersion = request.getfixturevalue("juju_cli_version")
        if application.is_local:
            bundle_path: Path = request.getfixturevalue("target_bundle")
            context_path = bundle_path.with_suffix(".local-charm.json")
            if not context_path.is_file():
                pytest.fail(f"Local bundle resume requires saved compatibility context: {context_path}")
            context = LocalCharmContext.model_validate_json(context_path.read_text(encoding="utf-8"))
            artifact = Path(application.charm)
            if not artifact.is_absolute():
                artifact = bundle_path.parent / artifact
            if (
                artifact.resolve() != context.path
                or arch != context.architecture
                or application.base != f"ubuntu@{context.base}"
            ):
                pytest.fail("Saved local charm context does not match the bundle path, base or target architecture")
            if _artifact_sha256(artifact) != context.sha256:
                pytest.fail(f"Local charm SHA-256 does not match saved context: {artifact}")
            features = None
            if request.config.getoption("--spec", default=None) is not None:
                run_spec: RunSpec = request.getfixturevalue("run_spec")
                features = legacy_offered_features(platform, arch, juju_cli_version, run_spec.target)
            return client.charm_from_local(
                charm_path=artifact,
                charm_name=context.name,
                ubuntu_arch=arch,
                ubuntu_version=context.base,
                channel=context.channel,
                revision=context.revision,
                resources={name: str(value) for name, value in application.resources.items()},
                platform=platform,
                juju_version=BundleJujuVersion.parse(str(juju_cli_version)),
                features=features,
            )
        run_spec = request.getfixturevalue("run_spec")
        return client.charm_from_store(
            charm_name=application.charm,
            ubuntu_arch=arch,
            platform=platform,
            juju_version=BundleJujuVersion.parse(str(juju_cli_version)),
            features=legacy_offered_features(platform, arch, juju_cli_version, run_spec.target),
            charm_track=(channel.track or None) if channel is not None else None,
            charm_risk=(channel.risk or None) if channel is not None else None,
            charm_branch=(channel.branch or None) if channel is not None else None,
            charm_revision=application.revision,
            ubuntu_version=application.base.removeprefix("ubuntu@") if application.base is not None else None,
        )
    except UnsatisfiableBundleError as exc:
        if any(isinstance(diagnostic, BundleBuildFailureDiagnostic) for diagnostic in exc.diagnostics):
            raise
        return None
    except CharmReleaseNotFoundException:
        return None


@pytest.fixture(scope="session")
def target_resolved_charm_for_refresh(request: pytest.FixtureRequest) -> Charm | None:
    """Resolve the target for a refresh cycle, or return None when it cannot be restored."""
    if State(request.config.getoption("--current-state")) != State.NO_BUNDLE:
        application: _TargetCharmSelectors = request.getfixturevalue("target_bundle_charm_selectors")
        if application.revision is None and not application.is_local:
            return None
    target: Charm | None = request.getfixturevalue("target_resolved_charm")
    return target
