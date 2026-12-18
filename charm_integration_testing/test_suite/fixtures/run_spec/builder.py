# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Adapt legacy run/environment inputs to the versioned bundle-builder contract."""

from bundle_builder_x import AppSpec, IntegrationSpec, ModelSpec, SpecFile
from bundle_builder_x.spec import CAPABILITY_FEATURES
from test_suite.fixtures.run_spec.locked import capabilities
from test_suite.fixtures.run_spec.schema import RunSpec


def _capability_decisions(offered: frozenset[str], required: frozenset[str]) -> dict[str, str | None]:
    """Translate legacy feature names to the builder's named capability decisions."""
    feature_names = {feature: name for name, feature in CAPABILITY_FEATURES.items()}
    unknown = required - feature_names.keys()
    if unknown:
        raise ValueError(f"Unknown required capabilities: {', '.join(sorted(unknown))}")
    if missing := required - offered:
        raise ValueError(f"Required capabilities are not offered: {', '.join(sorted(missing))}")
    return {
        name: "required" if feature in required else "optional" if feature in offered else None
        for name, feature in CAPABILITY_FEATURES.items()
    }


def to_builder_spec(
    spec: RunSpec,
    target_offered_features: frozenset[str],
    neighbor_offered_features: frozenset[str] | None,
    target_required_features: frozenset[str],
    neighbor_required_features: frozenset[str] | None,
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
            version=2,
            models=[
                ModelSpec(
                    name="target",
                    arch=target_arch,
                    juju=target_juju,
                    **_capability_decisions(target_offered_features, target_required_features),
                    applications=applications,
                )
            ],
        )

    neighbor_name = spec.neighbor_application or neighbor.charm
    neighbor_app = AppSpec(charm=neighbor.charm, channel=neighbor.channel, revision=neighbor.revision)
    integration = {
        "application": target_name,
        "endpoint": target.endpoint,
        "remote_application": neighbor_name,
        "remote_endpoint": neighbor.endpoint,
    }
    has_integration = target.endpoint is not None and neighbor.endpoint is not None
    if spec.topology == "single-model":
        return SpecFile(
            version=2,
            models=[
                ModelSpec(
                    name="target",
                    arch=target_arch,
                    juju=target_juju,
                    **_capability_decisions(
                        target_offered_features,
                        target_required_features | capabilities(neighbor),
                    ),
                    applications={**applications, neighbor_name: neighbor_app},
                    integrations=[IntegrationSpec(**integration)] if has_integration else [],
                    integration_mode="none" if not has_integration else "automatic",
                )
            ],
        )

    assert neighbor_offered_features is not None
    assert neighbor_required_features is not None
    assert neighbor_arch is not None and neighbor_juju is not None
    target_controller, neighbor_controller = (
        ("controller", "controller") if spec.topology == "cross-model" else ("target-controller", "neighbor-controller")
    )
    return SpecFile(
        version=2,
        models=[
            ModelSpec(
                name="target",
                controller=target_controller,
                arch=target_arch,
                juju=target_juju,
                **_capability_decisions(target_offered_features, target_required_features),
                applications=applications,
                integrations=[
                    IntegrationSpec(**integration, remote_model="neighbor", remote_controller=neighbor_controller)
                ],
            ),
            ModelSpec(
                name="neighbor",
                controller=neighbor_controller,
                arch=neighbor_arch,
                juju=neighbor_juju,
                **_capability_decisions(neighbor_offered_features, neighbor_required_features),
                applications={neighbor_name: neighbor_app},
            ),
        ],
    )
