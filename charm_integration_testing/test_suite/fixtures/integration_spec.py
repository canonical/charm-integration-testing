# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from pathlib import Path
from typing import Literal

import pytest
import yaml
from juju import JujuApplicationInfo, JujuBackend, JujuClient, JujuIntegrationApplication, JujuModelHandle
from resource_registry import ResourceRegistry

from bundle_builder_x import Charm, CharmChannel, CharmhubClient


def _find_saas_alias(bundle_path: Path, local_app: str, local_ep: str, remote_ep: str) -> str | None:
    """Return the SAAS alias for a cross-model relation in the bundle, or ``None``.

    Looks for a relation where ``local_app:local_ep`` is one side and the other side is a ``saas``
    entry whose endpoint is ``remote_ep``.

    Bundle YAML relations may be a flat list of strings (``["app:ep", "app2:ep2"]``) or a nested
    list of single-item lists (``[["app:ep"], ["app2:ep2"]]``); both forms are normalised here.

    Bundles can be multi-document YAML (base bundle + offers overlay), so we use safe_load_all()
    and read only the first document (where SAAS entries always reside).
    """
    try:
        data = next(yaml.safe_load_all(bundle_path.read_text(encoding="utf-8")))
    except StopIteration:
        # Empty file
        return None
    if not isinstance(data, dict):
        # Invalid or non-dict YAML document
        return None
    saas_names = set(data.get("saas", {}).keys())
    if not saas_names:
        return None
    for relation in data.get("relations", []):
        # Normalise nested-list form: [["app:ep"], ["app2:ep2"]] → ["app:ep", "app2:ep2"]
        endpoints = [side[0] if isinstance(side, list) else side for side in relation]
        parts = [ep.split(":", 1) for ep in endpoints]
        for i, (app, ep) in enumerate(parts):
            if app == local_app and ep == local_ep:
                other_parts = parts[1 - i]
                other_app: str = other_parts[0]
                other_ep = other_parts[1]
                if other_app in saas_names and other_ep == remote_ep:
                    return other_app
    return None


@pytest.fixture
def _integration_consuming_side(
    target_bundle: Path,
    neighbor_bundle: Path | None,
    target_application: str,
    target_endpoint: str,
    neighbor_application: str,
    neighbor_endpoint: str,
    neighbor_controller: str | None,
    neighbor_model: str | None,
) -> Literal["target", "neighbor", "same"]:
    """Which model holds the consuming side of the integration.

    Returns ``"target"`` when the target bundle has a ``saas`` section for the neighbor offer,
    ``"neighbor"`` when the neighbor bundle has a ``saas`` section for the target offer, and
    ``"same"`` for non-CMR (same-model) integrations.
    """
    if _find_saas_alias(target_bundle, target_application, target_endpoint, neighbor_endpoint) is not None:
        return "target"
    if neighbor_bundle is not None and neighbor_controller is not None and neighbor_model is not None:
        if _find_saas_alias(neighbor_bundle, neighbor_application, neighbor_endpoint, target_endpoint) is not None:
            return "neighbor"
    return "same"


@pytest.fixture
def is_cmr_integration(_integration_consuming_side: Literal["target", "neighbor", "same"]) -> bool:
    """Whether the integration crosses models (cross-model relation) rather than being same-model."""
    return _integration_consuming_side != "same"


@pytest.fixture
def consumed_offer_alias(
    _integration_consuming_side: Literal["target", "neighbor", "same"],
    integration_endpoint_1: JujuIntegrationApplication,
    integration_endpoint_2: JujuIntegrationApplication,
) -> str | None:
    """The SAAS alias for this integration's consuming side in ``integration_model_ref``, or ``None``.

    ``None`` for same-model integrations, which have no SAAS proxy to remove.
    """
    if _integration_consuming_side == "neighbor":
        return integration_endpoint_1.application
    if _integration_consuming_side == "target":
        return integration_endpoint_2.application
    return None


@pytest.fixture
def integration_controller(
    _integration_consuming_side: Literal["target", "neighbor", "same"],
    target_controller: str,
    neighbor_controller: str | None,
) -> str:
    """Controller that owns the integration (target or neighbor, depending on which side consumes)."""
    if _integration_consuming_side == "neighbor":
        assert neighbor_controller is not None
        return neighbor_controller
    return target_controller


@pytest.fixture
def integration_model(
    _integration_consuming_side: Literal["target", "neighbor", "same"],
    model: str,
    neighbor_model: str | None,
) -> str:
    """Model name that owns the integration (target or neighbor, depending on which side consumes)."""
    if _integration_consuming_side == "neighbor":
        assert neighbor_model is not None
        return neighbor_model
    return model


@pytest.fixture
def integration_model_ref(integration_controller: str, integration_model: str) -> JujuModelHandle:
    """Explicit controller+model reference for the model that owns the integration."""
    return JujuModelHandle(controller=integration_controller, model=integration_model)


@pytest.fixture
def integration_endpoint_1(
    _integration_consuming_side: Literal["target", "neighbor", "same"],
    neighbor_bundle: Path | None,
    target_application: str,
    target_endpoint: str,
    neighbor_application: str,
    neighbor_endpoint: str,
) -> JujuIntegrationApplication:
    """First endpoint of the integration, resolved for CMR.

    For same-model or target-as-consumer integrations this is ``(target_application, target_endpoint)``.
    When the neighbor model is the consuming side, this is the SAAS alias the neighbor created for
    the target offer, paired with ``target_endpoint``.
    """
    if _integration_consuming_side == "neighbor":
        assert neighbor_bundle is not None
        saas_alias = _find_saas_alias(neighbor_bundle, neighbor_application, neighbor_endpoint, target_endpoint)
        assert saas_alias is not None
        return JujuIntegrationApplication(saas_alias, target_endpoint)
    return JujuIntegrationApplication(target_application, target_endpoint)


@pytest.fixture
def integration_endpoint_2(
    _integration_consuming_side: Literal["target", "neighbor", "same"],
    target_bundle: Path,
    target_application: str,
    target_endpoint: str,
    neighbor_application: str,
    neighbor_endpoint: str,
) -> JujuIntegrationApplication:
    """Second endpoint of the integration, resolved for CMR.

    For same-model or neighbor-as-consumer integrations this is ``(neighbor_application, neighbor_endpoint)``.
    When the target model is the consuming side, this is the SAAS alias the target created for
    the neighbor offer, paired with ``neighbor_endpoint``.
    """
    if _integration_consuming_side == "target":
        saas_alias = _find_saas_alias(target_bundle, target_application, target_endpoint, neighbor_endpoint)
        assert saas_alias is not None
        return JujuIntegrationApplication(saas_alias, neighbor_endpoint)
    return JujuIntegrationApplication(neighbor_application, neighbor_endpoint)


@pytest.fixture
def _applications_cache() -> dict[JujuModelHandle, dict[str, JujuApplicationInfo]]:
    """Per-test cache of ``list_applications`` results, keyed by model.

    Shared by ``target_deployed_charm`` and ``neighbor_deployed_charm`` so a non-CMR test
    (where both resolve to the same model) only queries that model once.
    """
    return {}


def _resolve_deployed_charm(
    charmhub_client: CharmhubClient,
    juju_client: JujuClient,
    model_ref: JujuModelHandle,
    application: str,
    cache: dict[JujuModelHandle, dict[str, JujuApplicationInfo]],
    arch: str,
    local_target: Charm | None = None,
) -> Charm | None:
    if model_ref not in cache:
        cache[model_ref] = juju_client.list_applications(model=model_ref)
    info = cache[model_ref].get(application)
    if info is None:
        return None
    if info.is_local:
        if (
            local_target is not None
            and local_target.source_path is not None
            and local_target.name == info.charm
            and local_target.ubuntu_arch == arch
            and (info.base is None or local_target.ubuntu_version == info.base)
        ):
            # Keep the compatibility revision; Juju's observed revision is in info.
            return local_target
        return None
    if info.channel is None:
        return None
    channel = CharmChannel.model_validate(str(info.channel))
    return charmhub_client.charm_from_store(
        info.charm,
        ubuntu_arch=arch,
        charm_track=channel.track or None,
        charm_risk=channel.risk or None,
        charm_branch=channel.branch or None,
        charm_revision=info.revision,
        ubuntu_version=info.base,
    )


@pytest.fixture
def local_charm_contexts(
    request: pytest.FixtureRequest,
    session_resource_registry: ResourceRegistry,
    juju_backend: JujuBackend,
    target_model_ref: JujuModelHandle,
    target_application: str,
) -> dict[tuple[JujuModelHandle, str], Charm]:
    """Supply saved compatibility inputs only for the known, currently local target."""
    if target_model_ref not in session_resource_registry.registered_handles():
        return {}
    info = juju_backend.list_applications(target_model_ref).get(target_application)
    if info is None or not info.is_local:
        return {}
    target: Charm | None = request.getfixturevalue("target_resolved_charm")
    return {(target_model_ref, target_application): target} if target is not None else {}


@pytest.fixture
def target_deployed_charm(
    request: pytest.FixtureRequest,
    charmhub_client: CharmhubClient,
    juju_client: JujuClient,
    target_model_ref: JujuModelHandle,
    target_application: str,
    target_arch: str,
    _applications_cache: dict[JujuModelHandle, dict[str, JujuApplicationInfo]],
) -> Charm | None:
    """Canonical charm metadata (with overrides merged) for whatever is actually deployed as the
    target application. Local targets reuse the supplied artifact's metadata.
    """
    if target_model_ref not in _applications_cache:
        _applications_cache[target_model_ref] = juju_client.list_applications(model=target_model_ref)
    info = _applications_cache[target_model_ref].get(target_application)
    local_target = request.getfixturevalue("target_resolved_charm") if info is not None and info.is_local else None
    return _resolve_deployed_charm(
        charmhub_client,
        juju_client,
        target_model_ref,
        target_application,
        _applications_cache,
        target_arch,
        local_target=local_target,
    )


def require_principal_charm(charm: Charm | None) -> Charm:
    """Fail or skip test cases that require independently scalable principal charms."""
    if charm is None:
        pytest.fail("Unable to resolve the deployed target charm metadata needed for HA tests.")
    if charm.subordinate:
        pytest.skip(f"{charm.name} is subordinate and cannot be scaled independently.")
    return charm


@pytest.fixture
def neighbor_deployed_charm(
    charmhub_client: CharmhubClient,
    juju_client: JujuClient,
    target_model_ref: JujuModelHandle,
    neighbor_model_ref: JujuModelHandle | None,
    neighbor_application: str,
    neighbor_arch: str,
    _applications_cache: dict[JujuModelHandle, dict[str, JujuApplicationInfo]],
) -> Charm | None:
    """Canonical charm metadata for whatever is actually deployed as the neighbor application, or
    ``None`` if the application isn't found or has no resolvable channel.

    Non-CMR tests have no neighbor model; the neighbor application lives in target_model_ref.
    """
    model_ref = neighbor_model_ref or target_model_ref
    return _resolve_deployed_charm(
        charmhub_client, juju_client, model_ref, neighbor_application, _applications_cache, neighbor_arch
    )


@pytest.fixture
def integration_endpoints_removable(
    target_deployed_charm: Charm | None,
    target_endpoint: str,
    neighbor_deployed_charm: Charm | None,
    neighbor_endpoint: str,
) -> bool:
    """Whether both sides of the tested integration allow remove-and-restore testing."""
    for charm, endpoint in (
        (target_deployed_charm, target_endpoint),
        (neighbor_deployed_charm, neighbor_endpoint),
    ):
        if charm is None:
            continue
        endpoint_info = charm.endpoints.get(endpoint)
        if endpoint_info is not None and not endpoint_info.removable:
            return False
    return True
