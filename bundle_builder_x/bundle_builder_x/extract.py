# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging
from pathlib import Path

import z3  # type: ignore[import-untyped]

from .bundle import Application, ApplicationEndpoint, Bundle, CrossModelIntegration, Integration, Solution
from .charm import _PLATFORM_FEATURES, ASSUMES_OPS, CharmAssumesEntry, EndpointType
from .domain import Domain, DomainApplicationIntegration, DomainCharmIntegration, ModelRef
from .juju_version import JujuVersion
from .spec import CAPABILITY_FEATURES


def _assumed_features(entry: CharmAssumesEntry) -> set[str]:
    result = {entry.feature} if entry.feature is not None else set()
    for child in (entry.all_of or frozenset()) | (entry.any_of or frozenset()):
        result.update(_assumed_features(child))
    return result


def _required_capabilities(
    applications: dict[str, Application],
    features: frozenset[str],
    juju_version: JujuVersion,
    assumes: CharmAssumesEntry,
    platform: str,
    required_features: frozenset[str] = frozenset(),
) -> set[str]:
    fixed = set(required_features)
    if platform == "kubernetes" and "k8s-api" in features:
        fixed.add("k8s-api")
    facts = {feature for feature in features if feature.startswith(("arch=", "juju="))} | {"juju"}
    needed = _assumed_features(assumes)
    for app in applications.values():
        needed.update(_assumed_features(app.charm.assumes))
    offered = sorted((features & needed) - facts - fixed)
    variables = {name: z3.Bool(f"capability_{i}") for i, name in enumerate(offered)}

    def constraint(entry: CharmAssumesEntry) -> z3.BoolRef:
        terms = []
        if entry.all_of is not None:
            terms.append(z3.And(*(constraint(child) for child in entry.all_of)))
        if entry.any_of is not None:
            terms.append(z3.Or(*(constraint(child) for child in entry.any_of)))
        if entry.op is not None and entry.required_version is not None:
            terms.append(z3.BoolVal(ASSUMES_OPS[entry.op](juju_version, entry.required_version)))
        if entry.feature is not None:
            if entry.feature in facts or entry.feature in fixed:
                terms.append(z3.BoolVal(True))
            else:
                terms.append(variables.get(entry.feature, z3.BoolVal(False)))
        return z3.And(*terms)

    optimizer = z3.Optimize()
    optimizer.add(constraint(assumes))
    for app in applications.values():
        optimizer.add(constraint(app.charm.assumes))
    optimizer.minimize(z3.Sum([z3.IntVal(0), *(z3.If(variable, 1, 0) for variable in variables.values())]))
    for variable in variables.values():
        optimizer.maximize(z3.If(variable, 1, 0))
    result = optimizer.check()
    if result == z3.unsat:
        raise ValueError("Selected charms have unsatisfied model assumptions")
    if result != z3.sat:
        raise RuntimeError(f"Unable to select model capabilities: {optimizer.reason_unknown()}")
    model = optimizer.model()
    return fixed | {name for name, variable in variables.items() if z3.is_true(model.eval(variable))}


def _active_charm_integration_for_app_int(
    app_int: DomainApplicationIntegration, domain: Domain, model: z3.ModelRef
) -> DomainCharmIntegration | None:
    """Return the ``DomainCharmIntegration`` currently backing ``app_int``, if any.

    ``None`` for external CMRs, or if none of its candidates are active in this solution.
    """
    for idx, mapping_var in app_int.charm_integration_ids.items():
        if model.evaluate(mapping_var, model_completion=True):
            return domain.charm_integrations[idx]
    return None


def _extract_single_model(
    model: z3.ModelRef,
    domain: Domain,
    model_ref: ModelRef,
    logger: logging.Logger,
) -> tuple[Bundle, dict[int, str]]:
    """Extract a Bundle for a single model from the global Z3 solution.

    Returns the Bundle and a mapping of charm_id -> application name for
    cross-referencing discovered CMRs.
    """
    mc = domain.models[model_ref]

    # Find existing charms in this model
    existing_charm_ids = [
        cid
        for cid in range(len(domain.charms))
        if domain.charms[cid].model == model_ref and model.evaluate(domain.charms[cid].exists, model_completion=True)
    ]

    charm_id_to_app_name: dict[int, str] = {}
    used_names: set[str] = set()

    for charm_id in existing_charm_ids:
        for app_name, domain_app in mc.applications.items():
            mapping_var = domain_app.charm_ids.get(charm_id)
            if mapping_var is not None and model.evaluate(mapping_var, model_completion=True):
                charm_id_to_app_name[charm_id] = app_name
                used_names.add(app_name)
                logger.info(
                    f"[{model_ref.key}] Application {app_name} mapped to charm "
                    f"{domain.charms[charm_id].spec.name} (id={charm_id})"
                )
                break

    for charm_id in existing_charm_ids:
        if charm_id in charm_id_to_app_name:
            continue
        base_name = domain.charms[charm_id].spec.name
        app_name = base_name
        suffix_idx = 0
        while app_name in used_names:
            # Generate suffixes: a-z, then aa, ab, ..., az, ba, ...
            chars = []
            n = suffix_idx
            while True:
                chars.append(chr(ord("a") + n % 26))
                n = n // 26 - 1
                if n < 0:
                    break
            app_name = f"{base_name}-{''.join(reversed(chars))}"
            suffix_idx += 1
        charm_id_to_app_name[charm_id] = app_name
        used_names.add(app_name)

    applications = {}
    for charm_id, app_name in charm_id_to_app_name.items():
        charm = domain.charms[charm_id]
        config: dict[str, object] = {}
        for key, cfg in charm.config.items():
            if cfg.fixed_value:
                config[key] = cfg.default
                continue
            if cfg.var is None:
                continue
            if cfg.isset_var is not None:
                is_set = model.evaluate(cfg.isset_var, model_completion=True)
                if not is_set:
                    continue
            raw = model.evaluate(cfg.var, model_completion=True)
            if cfg.bool_as_int and z3.is_int_value(raw):
                # See DomainCharmConfig.bool_as_int. Exact match against the 1
                # encoding (not a truthy int coercion), so an unexpected value
                # can't be silently read as True.
                val: object = raw.as_long() == 1
            elif z3.is_string_value(raw):
                val = raw.as_string()
            elif z3.is_int_value(raw):
                val = raw.as_long()
            elif z3.is_bool(raw):
                val = bool(raw)
            elif z3.is_rational_value(raw):
                val = float(raw.as_decimal(10).rstrip("?"))
            else:
                continue
            if cfg.default == val:
                continue
            config[key] = val

        resources: dict[str, str] = {}
        for key, res in charm.resources.items():
            if res.fixed_value:
                if res.default is not None:
                    resources[key] = res.default
                continue
            if res.var is None:
                continue
            if res.isset_var is not None:
                is_set = model.evaluate(res.isset_var, model_completion=True)
                if not is_set:
                    continue
            raw = model.evaluate(res.var, model_completion=True)
            if z3.is_string_value(raw):
                resources[key] = raw.as_string()

        # Freeze local file paths while building, before callers can change directory.
        if charm.spec.source_path is not None:
            resources = {
                name: str(Path(value).expanduser().resolve())
                if charm.spec.resource_types.get(name) == "file"
                else value
                for name, value in resources.items()
            }

        raw_units = model.evaluate(charm.num_units, model_completion=True)
        num_units = int(raw_units.as_long()) if z3.is_int_value(raw_units) else 1

        applications[app_name] = Application(charm=charm.spec, num_units=num_units, config=config, resources=resources)

    integrations = set()
    for integration in domain.charm_integrations:
        if domain.is_cross_model(integration):
            continue
        if not model.evaluate(integration.exists, model_completion=True):
            continue

        charm_id_1 = integration.requires_charm_id
        endpoint_1 = integration.requires_endpoint
        charm_id_2 = integration.provides_charm_id
        endpoint_2 = integration.provides_endpoint

        # Only include if both charms belong to this model
        if charm_id_1 not in charm_id_to_app_name or charm_id_2 not in charm_id_to_app_name:
            continue

        app_name_1 = charm_id_to_app_name[charm_id_1]
        app_name_2 = charm_id_to_app_name[charm_id_2]

        integrations.add(
            Integration.create(
                ApplicationEndpoint(application=app_name_1, endpoint=endpoint_1),
                ApplicationEndpoint(application=app_name_2, endpoint=endpoint_2),
            )
        )

    # Build cross-model integrations from integration constraints with a non-None model
    cross_model_integrations: list[CrossModelIntegration] = []
    for app_int in mc.application_integrations:
        if app_int.endpoint_1.model == app_int.endpoint_2.model:
            continue  # local integration
        local_ep = app_int.endpoint_1 if app_int.endpoint_1.model == ModelRef() else app_int.endpoint_2
        remote_ep = app_int.endpoint_2 if app_int.endpoint_1.model == ModelRef() else app_int.endpoint_1
        app = applications.get(local_ep.application)
        if app is None:
            continue
        charm_ep = app.charm.endpoints.get(local_ep.endpoint)
        if charm_ep is None:
            logger.warning(
                f"Cross-model integration local endpoint '{local_ep.endpoint}' "
                f"not found on charm '{app.charm.name}' for application '{local_ep.application}'"
            )
            continue
        remote_model_ref = remote_ep.model
        if remote_model_ref is None:
            continue  # shouldn't happen, but defensive

        # Resolve offer name/URL via the shared-offer resolver when backed by a
        # DomainCharmIntegration; otherwise fall back to the external-CMR default.
        backing_integration = _active_charm_integration_for_app_int(app_int, domain, model)
        resolved_offer_name: str
        if backing_integration is not None:
            resolved_offer_name = domain.integration_offer_name(backing_integration, model)
            resolved_url = domain.integration_offer_url(backing_integration, model)
        else:
            resolved_offer_name = app_int.offer_name or f"{remote_ep.application}-offer"
            resolved_url = app_int.url

        # For REQUIRES: synthesize the saas url unless one was already resolved/user-declared.
        url: str | None
        if charm_ep.type == EndpointType.REQUIRES:
            if resolved_url is not None:
                url = resolved_url
            else:
                remote_mc = domain.models.get(remote_model_ref)
                url = (
                    f"{remote_mc.ref.controller}:{remote_mc.admin}/{remote_model_ref.name}.{resolved_offer_name}"
                    if remote_mc is not None
                    and remote_mc.ref.controller is not None
                    and remote_model_ref.name is not None
                    else None
                )
        else:
            url = resolved_url
        cross_model_integrations.append(
            CrossModelIntegration(
                local=ApplicationEndpoint(
                    application=local_ep.application,
                    endpoint=local_ep.endpoint,
                ),
                local_role=charm_ep.type,
                remote_model=remote_model_ref.key,
                remote_application=remote_ep.application,
                remote_endpoint=remote_ep.endpoint,
                offer_name=resolved_offer_name,
                url=url,
            )
        )

    features = mc.features
    if features is None:
        features = _PLATFORM_FEATURES.get(mc.platform, frozenset({"juju"}))
    selected = _required_capabilities(
        applications, features, mc.juju_version, mc.assumes, mc.platform, mc.required_features
    )
    bundle = Bundle(
        model=model_ref.key,
        controller=mc.ref.controller,
        admin=mc.admin,
        applications=applications,
        integrations=integrations,
        cross_model_integrations=cross_model_integrations,
        platform=mc.platform,
        arch=mc.arch,
        juju_version=mc.juju_version,
        features=None if mc.named_capabilities else frozenset(selected),
        k8s=CAPABILITY_FEATURES["k8s"] in selected if mc.named_capabilities else None,
        lxd=CAPABILITY_FEATURES["lxd"] in selected if mc.named_capabilities else None,
        openstack=CAPABILITY_FEATURES["openstack"] in selected if mc.named_capabilities else None,
        s3=CAPABILITY_FEATURES["s3"] in selected if mc.named_capabilities else None,
    )

    return bundle, charm_id_to_app_name


def _mirror_cmr_entries(
    bundles: dict[ModelRef, Bundle],
    bundles_by_key: dict[str, Bundle],
    from_role: EndpointType,
    to_role: EndpointType,
) -> None:
    """Add mirrored CMR entries to the remote bundle for all CMRs with ``from_role``.

    For PROVIDES→REQUIRES mirrors: reuses the source (PROVIDES-side) entry's resolved URL
    if one was preserved (e.g. a user-declared URL), otherwise synthesizes the saas URL from
    the source bundle's controller/admin/model.
    For REQUIRES→PROVIDES mirrors: URL is always None (PROVIDES entries are never exported).
    """
    for model_ref, bundle in list(bundles.items()):
        model_name = model_ref.key
        for cmr in bundle.cross_model_integrations:
            if cmr.local_role != from_role:
                continue
            if cmr.remote_model not in bundles_by_key:
                continue
            remote_bundle = bundles_by_key[cmr.remote_model]
            already_present = any(
                c.local_role == to_role
                and c.local.application == cmr.remote_application
                and c.local.endpoint == cmr.remote_endpoint
                and c.remote_model == model_name
                and c.remote_application == cmr.local.application
                and c.remote_endpoint == cmr.local.endpoint
                and c.offer_name == cmr.offer_name
                for c in remote_bundle.cross_model_integrations
            )
            if already_present:
                continue
            if remote_bundle.applications.get(cmr.remote_application) is None:
                continue
            if to_role == EndpointType.REQUIRES:
                url = cmr.url or (
                    f"{bundle.controller}:{bundle.admin}/{model_ref.name}.{cmr.offer_name}"
                    if bundle.controller is not None and model_ref.name is not None
                    else None
                )
            else:
                url = None
            remote_bundle.cross_model_integrations.append(
                CrossModelIntegration(
                    local=ApplicationEndpoint(
                        application=cmr.remote_application,
                        endpoint=cmr.remote_endpoint,
                    ),
                    local_role=to_role,
                    remote_model=model_name,
                    remote_application=cmr.local.application,
                    remote_endpoint=cmr.local.endpoint,
                    offer_name=cmr.offer_name,
                    url=url,
                )
            )


def extract_solution(
    z3_model: z3.ModelRef,
    domain: Domain,
    logger: logging.Logger,
) -> Solution:
    """Extract a Solution from the global Z3 model.

    Includes both user-specified CMRs and solver-discovered cross-model integrations.
    For discovered CMRs, URLs are synthesized from the domain's controller info
    where available.
    """
    bundles: dict[ModelRef, Bundle] = {}
    all_charm_maps: dict[ModelRef, dict[int, str]] = {}

    for model_ref in domain.models:
        bundle, charm_map = _extract_single_model(z3_model, domain, model_ref, logger)
        bundles[model_ref] = bundle
        all_charm_maps[model_ref] = charm_map

    # Add solver-discovered cross-model integrations to the relevant bundles.
    # Skip any integration that was forced active by a user-specified CMR: those
    # are already present in the bundle via _extract_single_model (which preserves
    # the user-specified URL and offer name).
    user_covered_idxs: set[int] = set()
    for mc in domain.models.values():
        for app_int in mc.application_integrations:
            is_cmr = app_int.endpoint_1.model != app_int.endpoint_2.model
            if not is_cmr:
                continue
            for i_idx, mapping_var in app_int.charm_integration_ids.items():
                if z3_model.evaluate(mapping_var, model_completion=True):
                    user_covered_idxs.add(i_idx)

    for i_idx, integration in enumerate(domain.charm_integrations):
        if not domain.is_cross_model(integration):
            continue
        if not z3_model.evaluate(integration.exists, model_completion=True):
            continue
        if i_idx in user_covered_idxs:
            continue  # user CMR already covers this; skip to avoid duplicate entries

        req_model_ref = domain.charms[integration.requires_charm_id].model
        prov_model_ref = domain.charms[integration.provides_charm_id].model
        req_app = all_charm_maps.get(req_model_ref, {}).get(integration.requires_charm_id)
        prov_app = all_charm_maps.get(prov_model_ref, {}).get(integration.provides_charm_id)

        if req_app is None or prov_app is None:
            logger.warning(
                f"Discovered CMR between {prov_model_ref.key}:{integration.provides_charm_id} and "
                f"{req_model_ref.key}:{integration.requires_charm_id} but application names could not be resolved"
            )
            continue

        interface = domain.integration_interface(integration)
        offer_name = domain.integration_offer_name(integration, z3_model)

        logger.info(
            f"Discovered CMR: {prov_model_ref.key}.{prov_app}:{integration.provides_endpoint} "
            f"-> {req_model_ref.key}.{req_app}:{integration.requires_endpoint} "
            f"(interface: {interface})"
        )

        # Reuse a user-declared CMR's URL sharing this offer, if any; otherwise synthesize one.
        url = domain.integration_offer_url(integration, z3_model)
        if url is None:
            prov_mc = domain.models.get(prov_model_ref)
            if prov_mc is not None and prov_mc.ref.controller is not None:
                url = f"{prov_mc.ref.controller}:{prov_mc.admin}/{prov_mc.ref.name}.{offer_name}"

        # Add REQUIRES side to the requiring model's bundle
        if req_model_ref in bundles:
            bundles[req_model_ref].cross_model_integrations.append(
                CrossModelIntegration(
                    local=ApplicationEndpoint(application=req_app, endpoint=integration.requires_endpoint),
                    local_role=EndpointType.REQUIRES,
                    remote_model=prov_model_ref.key,
                    remote_application=prov_app,
                    remote_endpoint=integration.provides_endpoint,
                    offer_name=offer_name,
                    url=url,
                )
            )

        # Add PROVIDES side to the providing model's bundle (no URL; never exported)
        if prov_model_ref in bundles:
            bundles[prov_model_ref].cross_model_integrations.append(
                CrossModelIntegration(
                    local=ApplicationEndpoint(application=prov_app, endpoint=integration.provides_endpoint),
                    local_role=EndpointType.PROVIDES,
                    remote_model=req_model_ref.key,
                    remote_application=req_app,
                    remote_endpoint=integration.requires_endpoint,
                    offer_name=offer_name,
                    url=None,
                )
            )

    # Mirror user-specified CMRs so both models in a pair always have a CMR entry:
    #   REQUIRES-side bundles gain a mirrored PROVIDES entry (for export_mermaid edges).
    #   PROVIDES-side bundles gain a mirrored REQUIRES entry (for the saas section).
    # Only applies to in-spec CMRs where the remote model is also in this solution.
    bundles_by_key: dict[str, Bundle] = {ref.key: b for ref, b in bundles.items()}
    _mirror_cmr_entries(bundles, bundles_by_key, from_role=EndpointType.REQUIRES, to_role=EndpointType.PROVIDES)
    _mirror_cmr_entries(bundles, bundles_by_key, from_role=EndpointType.PROVIDES, to_role=EndpointType.REQUIRES)

    _validate_resolved_cmr_offer_consistency(bundles)

    return Solution(bundles=list(bundles.values()))


def _validate_resolved_cmr_offer_consistency(bundles: dict[ModelRef, Bundle]) -> None:
    """Reject any two resolved CMRs whose url/offer_name disagree, or whose offer_name
    collides across two distinct provider applications.

    ``spec.py``'s check runs pre-solve and can't see offer names synthesized later by
    ``domain.integration_offer_name()``, which can collide across different provider
    instances sharing the same charm/endpoint/interface. Re-check post-solve, once every
    CMR has a concrete resolved offer_name/url.
    """
    for model_ref, bundle in bundles.items():
        seen_urls: dict[str, str] = {}
        seen_offer_names: dict[str, str] = {}
        seen_offer_owners: dict[str, str] = {}
        for cmr in bundle.cross_model_integrations:
            if cmr.local_role == EndpointType.PROVIDES:
                # Two different provider applications synthesizing the same offer_name is a
                # collision distinct from the url/offer_name-disagreement case below: same
                # model, same offer_name, same (derived) url -- everything "agrees" from the
                # requirer's point of view, yet Juju can't have two offers share a name in one
                # model, and this provides side would silently keep only one.
                prior_owner = seen_offer_owners.get(cmr.offer_name)
                if prior_owner is not None and prior_owner != cmr.local.application:
                    raise ValueError(
                        f"Model '{model_ref.key}': applications {prior_owner!r} and "
                        f"{cmr.local.application!r} both synthesize offer_name "
                        f"{cmr.offer_name!r}; distinct provider applications cannot share a "
                        "Juju offer name"
                    )
                seen_offer_owners[cmr.offer_name] = cmr.local.application
            if cmr.local_role != EndpointType.REQUIRES or cmr.url is None:
                continue
            prior_offer_name = seen_urls.get(cmr.url)
            if prior_offer_name is not None and prior_offer_name != cmr.offer_name:
                raise ValueError(
                    f"Model '{model_ref.key}': resolved cross-model integrations to url "
                    f"{cmr.url!r} disagreeing offer_name ({prior_offer_name!r} vs. "
                    f"{cmr.offer_name!r})"
                )
            prior_url = seen_offer_names.get(cmr.offer_name)
            if prior_url is not None and prior_url != cmr.url:
                raise ValueError(
                    f"Model '{model_ref.key}': resolved cross-model integrations named "
                    f"offer_name {cmr.offer_name!r} disagreeing url ({prior_url!r} vs. "
                    f"{cmr.url!r})"
                )
            seen_urls[cmr.url] = cmr.offer_name
            seen_offer_names[cmr.offer_name] = cmr.url
