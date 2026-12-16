# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Convert a run spec and selected environment to a bundle builder spec."""

from bundle_builder_x import AppSpec, IntegrationSpec, ModelSpec, SpecFile
from test_suite.fixtures.run_spec.locked import capabilities
from test_suite.fixtures.run_spec.schema import RunSpec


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
    target_assumes = capabilities(target)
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
                    features=target_features,
                    assumes=sorted(target_assumes),
                    applications=applications,
                )
            ]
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
            models=[
                ModelSpec(
                    name="target",
                    arch=target_arch,
                    juju=target_juju,
                    features=target_features,
                    assumes=sorted(target_assumes | capabilities(neighbor)),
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
                features=target_features,
                assumes=sorted(target_assumes),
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
                features=neighbor_features,
                assumes=sorted(capabilities(neighbor)),
                applications={neighbor_name: neighbor_app},
            ),
        ]
    )
