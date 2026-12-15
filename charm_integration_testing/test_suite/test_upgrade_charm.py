# Copyright 2025-2026 Canonical Ltd.
# See LICENSE file for licensing details.

from datetime import timedelta
from pathlib import Path

import pytest
from juju import JujuClient, JujuModelHandle

from bundle_builder_x import Charm

from .fixtures.bundle import read_target_charm_selectors
from .scheduler.states import State


@pytest.mark.state(requires=State.DEPLOYED_WITH_OLD_REVISION, provides=State.DEPLOYED)
def test_upgrade_charm(
    juju_client: JujuClient,
    target_downgrade_revision: int | None,
    target_model_ref: JujuModelHandle,
    neighbor_model_ref: JujuModelHandle | None,
    target_application: str,
    target_resolved_charm_for_refresh: Charm | None,
    target_bundle: Path,
) -> None:
    if target_downgrade_revision is None or target_resolved_charm_for_refresh is None:
        pytest.skip("A resolvable target and compatible downgrade revision are required for the refresh cycle.")

    target_revision = target_resolved_charm_for_refresh.revision
    resolved_target_channel = str(target_resolved_charm_for_refresh.channel)

    local_path = target_resolved_charm_for_refresh.source_path
    if local_path is not None:
        app = read_target_charm_selectors(target_bundle, target_application)
        juju_client.refresh_application(
            application=target_application,
            model=target_model_ref,
            path=local_path,
            resources={
                name: str((target_bundle.parent / Path(value).expanduser()).resolve())
                if target_resolved_charm_for_refresh.resource_types.get(name) == "file"
                and isinstance(value, str)
                and not value.isdecimal()
                else str(value)
                for name, value in app.resources.items()
            },
        )
        juju_client.wait_for_application_revision(
            application=target_application,
            expected_revision=None,
            is_local=True,
            model=target_model_ref,
            timeout=timedelta(minutes=5),
        )
    else:
        juju_client.refresh_application(
            application=target_application,
            revision=target_revision,
            channel=resolved_target_channel,
            model=target_model_ref,
        )
        juju_client.wait_for_application_revision(
            application=target_application,
            expected_revision=target_revision,
            model=target_model_ref,
            timeout=timedelta(minutes=5),
        )
    models_to_validate = [m for m in (target_model_ref, neighbor_model_ref) if m is not None]

    # Wait for return to idle
    juju_client.multi_model_idle_for_period(models_to_validate, timeout=timedelta(minutes=15))

    # Verify the application is upgraded to the target revision and the model is healthy
    if local_path is not None:
        observed = juju_client.list_applications(model=target_model_ref)[target_application]
        if not observed.is_local or observed.charm != target_resolved_charm_for_refresh.name:
            pytest.fail(f"Expected '{target_application}' to be restored to the local charm.")
        juju_client.logger.info(f"Restored local charm with Juju-assigned revision {observed.revision}.")
    else:
        upgraded_revision = juju_client.application_revision(application=target_application, model=target_model_ref)
        if upgraded_revision != target_revision:
            pytest.fail(
                f"Expected '{target_application}' to be on upgraded revision "
                f"{target_revision}, got {upgraded_revision}."
            )
    # For a CMR the persistence validator lives on the neighbor's requirer units, so validate there too.
    for model_ref in models_to_validate:
        juju_client.validate_model(model=model_ref, level="simple")
