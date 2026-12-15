# Copyright 2025-2026 Canonical Ltd.
# See LICENSE file for licensing details.

from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from juju import JujuClient, JujuModelHandle

from bundle_builder_x import Charm

from .scheduler.states import State


def _create_bundle_with_revision_override(
    bundle_path: Path,
    destination_bundle: Path,
    target_application: str,
    target_revision: int,
    target_charm_context: Charm | None = None,
    target_resources: dict[str, int] | None = None,
) -> None:
    with bundle_path.open("r", encoding="utf-8") as file:
        bundle_data = next(yaml.safe_load_all(file))

    if not isinstance(bundle_data, dict):
        raise ValueError(f"Invalid bundle file: {bundle_path}")

    applications = bundle_data.get("applications")
    if not isinstance(applications, dict) or target_application not in applications:
        raise ValueError(f"Application '{target_application}' not found in bundle: {bundle_path}")

    target_application_data = applications[target_application]
    if not isinstance(target_application_data, dict):
        raise ValueError(f"Invalid application definition for '{target_application}' in {bundle_path}")

    target_application_data["revision"] = target_revision
    if target_charm_context is not None and target_charm_context.source_path is not None:
        target_application_data["charm"] = target_charm_context.name
        target_application_data["channel"] = str(target_charm_context.channel)
    if target_resources is not None:
        target_application_data.pop("resources", None)
        if target_resources:
            target_application_data["resources"] = target_resources

    with destination_bundle.open("w", encoding="utf-8") as file:
        yaml.safe_dump(bundle_data, file, sort_keys=False)


@pytest.mark.state(requires=State.NEIGHBOR_ONLY, provides=State.DEPLOYED_WITH_OLD_REVISION)
def test_deploy_target_old_revision(
    juju_client: JujuClient,
    target_downgrade_revision: int | None,
    target_downgrade_resources: dict[str, int] | None,
    target_model_ref: JujuModelHandle,
    neighbor_model_ref: JujuModelHandle | None,
    target_application: str,
    target_charm: str,
    tmp_path: Path,
    target_bundle: Path,
    target_resolved_charm_for_refresh: Charm | None,
) -> None:
    if target_downgrade_revision is None:
        pytest.skip("A compatible downgrade revision is required for this test.")

    juju_client.logger.info(
        f"Selected historical revision {target_downgrade_revision} for {target_application} ({target_charm})"
    )

    # Create a temporary bundle file with target revision overridden
    overridden_bundle = tmp_path / f"bundle-{target_application}-rev-{target_downgrade_revision}.yaml"
    _create_bundle_with_revision_override(
        bundle_path=target_bundle,
        destination_bundle=overridden_bundle,
        target_application=target_application,
        target_revision=target_downgrade_revision,
        target_charm_context=target_resolved_charm_for_refresh,
        target_resources=target_downgrade_resources,
    )

    # Deploy the original bundle with only the target app revision overridden
    juju_client.deploy_bundle_file(str(overridden_bundle), model=target_model_ref)

    models_to_validate = [m for m in (target_model_ref, neighbor_model_ref) if m is not None]

    # Wait for return to idle
    juju_client.multi_model_idle_for_period(models_to_validate, timeout=timedelta(minutes=15))

    # Verify the application is deployed at the target revision and the model is healthy
    deployed_revision = juju_client.application_revision(application=target_application, model=target_model_ref)
    if deployed_revision != target_downgrade_revision:
        pytest.fail(
            f"Expected '{target_application}' to be deployed at revision {target_downgrade_revision}, "
            f"got {deployed_revision}."
        )

    # Validate all applications and relations, seeding canary data for later persistence checks.
    # For a CMR the persistence validator lives on the neighbor's requirer units, so validate there too.
    for model_ref in models_to_validate:
        juju_client.validate_model(model=model_ref, level="simple")
