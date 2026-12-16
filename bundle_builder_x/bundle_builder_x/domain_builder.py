# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Converts a SpecFile into a Z3 Domain.

This module bridges the spec (user input) and domain (solver) layers,
owning the translation from spec types to domain types, including Juju
version resolution via the Snapstore API.
"""

import logging
from typing import cast

from .domain import (
    Domain,
    DomainApplication,
    DomainApplicationEndpoint,
    DomainApplicationIntegration,
    DomainModel,
    ModelRef,
)
from .juju_version import JujuVersion
from .snapstore import SnapstoreClient
from .spec import ModelSpec, SpecFile


def classify_integrations(
    model_spec: ModelSpec,
    all_models: dict[str, ModelSpec],
) -> list[DomainApplicationIntegration]:
    """Convert a model's integrations into DomainApplicationIntegrations.

    For local integrations, endpoints carry ``model=None``.
    For cross-model integrations, the remote endpoint carries a ``model`` field,
    and the integration carries ``offer_name`` and ``url`` (the latter only when
    the user explicitly provided a URL in the spec; otherwise ``url`` is None and
    extract.py synthesizes the correct URL once the endpoint role is known).
    """
    result: list[DomainApplicationIntegration] = []

    for integration in model_spec.integrations:
        if not integration.is_cross_model:
            endpoints = [
                (integration.application, integration.endpoint),
                (integration.remote_application, integration.remote_endpoint),
            ]
            sorted_eps = sorted(endpoints, key=lambda e: (e[0], e[1]))
            result.append(
                DomainApplicationIntegration(
                    endpoint_1=DomainApplicationEndpoint(application=sorted_eps[0][0], endpoint=sorted_eps[0][1]),
                    endpoint_2=DomainApplicationEndpoint(application=sorted_eps[1][0], endpoint=sorted_eps[1][1]),
                )
            )
            continue

        remote_model_name = integration.remote_model
        if remote_model_name is None:
            raise ValueError("cross-model integration must have a remote_model")
        remote_model = ModelRef(name=remote_model_name, controller=integration.remote_controller)
        remote_model_key = remote_model.key
        # Keep offer_name None if not user-supplied (not resolved_offer_name()'s default),
        # so domain.py can distinguish a user-declared name from a later-synthesized one.
        offer_name = integration.offer_name

        # Keep the user-supplied URL if provided; otherwise leave as None.
        # extract.py synthesizes the correct URL once it knows the endpoint role
        # (PROVIDES vs REQUIRES), which is only available after charm metadata is resolved.
        url = integration.url
        # Resolve the remote ModelRef: the spec may use a plain-name alias, but the
        # domain is keyed by model_spec.key (which may be controller/name).
        # Fall back to remote_model_key when remote_spec.name is None (unit tests that
        # construct ModelSpec directly without going through SpecFile validation).
        remote_ref = remote_model
        if remote_model_key in all_models:
            remote_spec = all_models[remote_model_key]
            if remote_spec.name is not None:
                remote_ref = ModelRef(name=remote_spec.name, controller=remote_spec.controller)

        local_ep = DomainApplicationEndpoint(
            application=integration.application,
            endpoint=integration.endpoint,
        )
        remote_ep = DomainApplicationEndpoint(
            application=integration.remote_application,
            endpoint=integration.remote_endpoint,
            model=remote_ref,
        )
        sorted_ep_list = sorted([local_ep, remote_ep], key=lambda e: (e.model.key, e.application, e.endpoint))
        result.append(
            DomainApplicationIntegration(
                endpoint_1=sorted_ep_list[0],
                endpoint_2=sorted_ep_list[1],
                offer_name=offer_name,
                url=url,
            )
        )

    return result


def applications_from_spec(model_spec: ModelSpec) -> dict[str, DomainApplication]:
    """Convert a ModelSpec's applications into DomainApplications."""
    return {
        name: DomainApplication(
            charm=app.charm,
            channel=app.channel,
            revision=app.revision,
            base=app.base.removeprefix("ubuntu@") if app.local_charm and app.base else app.base,
            local_charm=app.local_charm.expanduser().resolve() if app.local_charm else None,
            local_resources=app.local_resources,
        )
        for name, app in model_spec.applications.items()
    }


def _offered_features(model_spec: ModelSpec) -> frozenset[str] | None:
    flags = {
        "k8s-api": model_spec.k8s,
        "lxd-api": model_spec.lxd,
        "o7k-api": model_spec.openstack,
        "s3-api": model_spec.s3,
    }
    if all(value is None for value in flags.values()):
        return model_spec.features
    return frozenset(name for name, enabled in flags.items() if enabled)


class DomainBuilder:
    """Builds a Z3 Domain from a SpecFile.

    Owns the full spec-to-domain translation, including Juju version resolution
    via the Snapstore API.
    """

    def __init__(
        self,
        snapstore_client: SnapstoreClient,
        logger: logging.Logger = logging.getLogger(__name__),
    ):
        self._snapstore = snapstore_client
        self._logger = logger

    def build(self, spec: SpecFile) -> Domain:
        """Convert a spec file into an initialized Z3 domain."""
        all_models = spec.models_by_name
        domain = Domain()
        for model_spec in spec.models:
            model_ref = ModelRef(name=cast(str, model_spec.name), controller=model_spec.controller)
            applications = applications_from_spec(model_spec)
            integration_constraints = classify_integrations(model_spec, all_models)
            features = _offered_features(model_spec)
            domain.models[model_ref] = DomainModel(
                arch=model_spec.effective_arch,
                platform=model_spec.effective_platform,
                juju_version=self._resolve_juju_version(model_spec.effective_juju),
                features=features | {"juju"} if features is not None else None,
                admin=model_spec.admin,
                ref=model_ref,
                applications=applications,
                application_integrations=integration_constraints,
            )
        return domain

    def _resolve_juju_version(self, juju_str: str) -> JujuVersion:
        if "/" in juju_str:
            resolved = self._snapstore.resolve_snap_version("juju", juju_str)
            self._logger.debug(f"Resolved Juju version {resolved} from channel reference '{juju_str}'")
            return JujuVersion.parse(resolved)
        return JujuVersion.parse(juju_str)
