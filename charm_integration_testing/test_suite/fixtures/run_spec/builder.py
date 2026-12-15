# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Convert a run spec and selected environment to a bundle builder spec."""

from collections.abc import Collection

from bundle_builder_x import AppSpec, IntegrationSpec, ModelSpec, SpecFile
from test_suite.fixtures.environment import CAPABILITIES
from test_suite.fixtures.run_spec.schema import RunSpec


def capability_flags(features: Collection[str]) -> dict[str, bool]:
    return {capability.replace("-", "_"): capability in features for capability in CAPABILITIES}


def to_builder_spec(
    spec: RunSpec,
    target_features: frozenset[str],
    neighbor_features: frozenset[str] | None,
    target_arch: str,
    target_juju: str,
    neighbor_arch: str | None,
    neighbor_juju: str | None,
) -> SpecFile:
    target, neighbor = spec.target, spec.neighbor
    target_name = spec.target_application
    base = target.base.split("@", 1)[1] if target.base else None
    applications = {
        target_name: AppSpec(charm=target.charm, channel=target.channel, revision=target.revision, base=base)
    }
    if neighbor is None:
        return SpecFile(
            models=[
                ModelSpec(
                    name="target",
                    arch=target_arch,
                    juju=target_juju,
                    **capability_flags(target_features),
                    applications=applications,
                )
            ]
        )

    neighbor_name = spec.neighbor_application or neighbor.charm
    neighbor_base = neighbor.base.split("@", 1)[1] if neighbor.base else None
    neighbor_app = AppSpec(
        charm=neighbor.charm, channel=neighbor.channel, revision=neighbor.revision, base=neighbor_base
    )
    integration = {
        "application": target_name,
        "endpoint": target.endpoint,
        "remote_application": neighbor_name,
        "remote_endpoint": neighbor.endpoint,
    }
    has_integration = target.endpoint is not None and neighbor.endpoint is not None
    if spec.topology == "single-model":
        return SpecFile(
            models=[
                ModelSpec(
                    name="target",
                    arch=target_arch,
                    juju=target_juju,
                    **capability_flags(target_features),
                    applications={**applications, neighbor_name: neighbor_app},
                    integrations=[IntegrationSpec(**integration)] if has_integration else [],
                    integration_mode="none" if not has_integration else "automatic",
                )
            ]
        )

    assert neighbor_features is not None
    assert neighbor_arch is not None and neighbor_juju is not None
    target_controller, neighbor_controller = (
        ("controller", "controller") if spec.topology == "cross-model" else ("target-controller", "neighbor-controller")
    )
    return SpecFile(
        models=[
            ModelSpec(
                name="target",
                controller=target_controller,
                arch=target_arch,
                juju=target_juju,
                **capability_flags(target_features),
                applications=applications,
                integrations=(
                    [IntegrationSpec(**integration, remote_model="neighbor", remote_controller=neighbor_controller)]
                    if has_integration
                    else []
                ),
                integration_mode="automatic" if has_integration else "none",
            ),
            ModelSpec(
                name="neighbor",
                controller=neighbor_controller,
                arch=neighbor_arch,
                juju=neighbor_juju,
                **capability_flags(neighbor_features),
                applications={neighbor_name: neighbor_app},
                integration_mode="automatic" if has_integration else "none",
            ),
        ]
    )
