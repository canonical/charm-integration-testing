# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Compose suite requirements and provisioner offers into an authoritative plan."""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

import yaml

from bundle_builder_x import (
    AppSpec,
    Bundle,
    Charm,
    CharmChannel,
    EndpointType,
    IntegrationSpec,
    JujuVersion,
    ModelSpec,
    Solution,
    SpecFile,
)
from environment_provisioner.models import EnvironmentRecipe, JujuSettings, Provisioning

from .plan import Participant, Plan
from .spec import Capability, CharmSpec, ModelRole, Spec

_CAPABILITIES: tuple[Capability, ...] = ("k8s", "lxd", "openstack", "s3")
_DEFAULT_JUJU_CHANNEL = "3/stable"
_JUJU_CHANNEL_RE = r"[^/\s]+/(?:stable|candidate|beta|edge)(?:/[^/\s]+)?"


class CompositionRejectedError(ValueError):
    """The offered recipe or selected inputs cannot satisfy the suite request."""


class BundleSolver(Protocol):
    def build(self, spec: SpecFile) -> Solution: ...


@dataclass(frozen=True)
class Composition:
    plan: Plan
    provisioning: Provisioning
    builder_spec: SpecFile


@dataclass(frozen=True)
class _SelectedApplication:
    charm: str
    channel: str | None
    revision: int | None
    base: str | None


def _capabilities(recipe: EnvironmentRecipe) -> set[Capability]:
    return {name for name in _CAPABILITIES if getattr(recipe, name) is not None}


def _required(
    spec: Spec,
    role: ModelRole,
    prerequisites: Mapping[ModelRole, Collection[Capability]],
) -> set[Capability]:
    charm = getattr(spec, role)
    required = set(charm.requires) if charm is not None else set()
    required.update(prerequisites.get(role, ()))
    if role == "target" and spec.topology == "single-model" and spec.neighbor is not None:
        required.update(spec.neighbor.requires)
        required.update(prerequisites.get("neighbor", ()))
    return required


def _capability_decisions(
    role: ModelRole,
    recipe: EnvironmentRecipe,
    required: set[Capability],
) -> dict[str, str | None]:
    offered = _capabilities(recipe)
    if missing := sorted(required - offered):
        raise CompositionRejectedError(f"{role} requires capabilities not offered by its recipe: {', '.join(missing)}")
    return {
        capability: "required" if capability in required else "optional" if capability in offered else None
        for capability in _CAPABILITIES
    }


def _needs_integration(spec: Spec) -> bool:
    return spec.neighbor is not None and (
        spec.topology != "single-model" or spec.target.endpoint is not None or spec.neighbor.endpoint is not None
    )


def _validate_juju_selector(value: str, role: ModelRole) -> str:
    if "/" in value:
        if not re.fullmatch(_JUJU_CHANNEL_RE, value):
            raise CompositionRejectedError(f"{role} Juju channel is invalid: {value!r}")
        return value
    try:
        JujuVersion.parse_concrete(value)
    except ValueError as exc:
        raise CompositionRejectedError(f"{role} Juju version must be concrete: {value!r}") from exc
    return value


def _effective_juju(selectors: list[str | None], resolved: str | None, role: ModelRole) -> str:
    requested = [_validate_juju_selector(value, role) for value in selectors if value is not None]
    channels = {value for value in requested if "/" in value}
    versions = {value for value in requested if "/" not in value}
    if len(channels) > 1:
        raise CompositionRejectedError(f"{role} Juju channel selectors conflict")
    if len(versions) > 1:
        raise CompositionRejectedError(f"{role} concrete Juju version selectors conflict")
    if resolved is not None:
        try:
            JujuVersion.parse_concrete(resolved)
        except ValueError as exc:
            raise CompositionRejectedError(f"{role} resolved Juju version is not concrete: {resolved!r}") from exc
        if versions and resolved not in versions:
            raise CompositionRejectedError(f"{role} resolved Juju version conflicts with the requested version")
        return resolved
    return next(iter(channels or versions), _DEFAULT_JUJU_CHANNEL)


def _juju_selectors(spec: Spec, offered: Provisioning, role: ModelRole) -> list[str | None]:
    participant = getattr(spec, role)
    recipe = getattr(offered, role)
    selectors = [participant.juju, getattr(recipe.juju, "version", None) if recipe.juju is not None else None]
    if role == "target" and spec.topology == "single-model" and spec.neighbor is not None:
        selectors.append(spec.neighbor.juju)
    return selectors


def _role_juju_selectors(
    spec: Spec, offered: Provisioning, role: ModelRole, juju_versions: Mapping[ModelRole, str]
) -> list[str | None]:
    return [*_juju_selectors(spec, offered, role), juju_versions.get(role)]


def _validate_bundle_versions(
    spec: Spec,
    offered: Provisioning,
    bundles: Mapping[ModelRole, Bundle],
    juju_versions: Mapping[ModelRole, str],
) -> None:
    for role, bundle in bundles.items():
        version = str(bundle.juju_version)
        try:
            JujuVersion.parse_concrete(version)
        except ValueError as exc:
            raise CompositionRejectedError(f"bundle solver returned a non-concrete {role} Juju version") from exc
        for selector in _role_juju_selectors(spec, offered, role, juju_versions):
            if selector is not None and "/" not in selector and selector != version:
                raise CompositionRejectedError(f"{role} bundle Juju version conflicts with its explicit selection")


def _base_version(value: str | None) -> str | None:
    if value is None:
        return None
    return value.removeprefix("ubuntu@")


def _documents(text: str, role: ModelRole) -> list[dict[str, object]]:
    try:
        parsed = [document for document in yaml.safe_load_all(text) if document is not None]
    except yaml.YAMLError as exc:
        raise CompositionRejectedError(f"{role} selected bundle is not valid YAML") from exc
    if not parsed or not isinstance(parsed[0], dict) or not isinstance(parsed[0].get("applications"), dict):
        raise CompositionRejectedError(f"{role} selected bundle must contain an applications mapping")
    if any(not isinstance(document, dict) for document in parsed[1:]):
        raise CompositionRejectedError(f"{role} selected bundle overlays must be mappings")
    return parsed


def _selected_application(
    text: str, role: ModelRole, application: str
) -> tuple[_SelectedApplication, list[dict[str, object]]]:
    documents = _documents(text, role)
    applications = documents[0]["applications"]
    assert isinstance(applications, dict)
    selected = applications.get(application)
    if not isinstance(selected, dict):
        raise CompositionRejectedError(f"{role} selected bundle has no application {application!r}")
    merged = dict(selected)
    for overlay in documents[1:]:
        overlay_apps = overlay.get("applications", {})
        if not isinstance(overlay_apps, dict):
            raise CompositionRejectedError(f"{role} overlay applications must be a mapping")
        changes = overlay_apps.get(application, {})
        if not isinstance(changes, dict):
            raise CompositionRejectedError(f"{role} overlay for {application!r} must be a mapping")
        resources = merged.get("resources", {})
        overlay_resources = changes.get("resources", {})
        if not isinstance(resources, dict) or not isinstance(overlay_resources, dict):
            raise CompositionRejectedError(f"{role} bundle resources must be mappings")
        merged.update(changes)
        if resources or overlay_resources:
            merged["resources"] = {**resources, **overlay_resources}

    charm = merged.get("charm")
    if not isinstance(charm, str) or not charm or Path(charm).is_absolute() or charm.endswith(".charm"):
        raise CompositionRejectedError(f"{role} selected local charm artifacts cannot be verified")
    channel_value = merged.get("channel")
    channel = str(channel_value) if channel_value is not None else None
    revision_value = merged.get("revision")
    if revision_value is not None and (type(revision_value) is not int or revision_value < 1):
        raise CompositionRejectedError(f"{role} selected bundle revision must be a positive integer")
    base_value = merged.get("base")
    base = str(base_value) if base_value is not None else None
    return _SelectedApplication(charm, channel, revision_value, base), documents


def _same_channel(left: str, right: str) -> bool:
    try:
        return CharmChannel.model_validate(left).model_dump() == CharmChannel.model_validate(right).model_dump()
    except ValueError:
        return left == right


def _app_spec(
    role: ModelRole,
    spec: CharmSpec,
    application: str,
    selected: _SelectedApplication | None,
) -> AppSpec:
    charm = spec.charm
    channel = spec.channel
    revision = spec.revision
    base = spec.base
    if spec.local_charm is not None or spec.local_resources:
        raise CompositionRejectedError(f"{role} local charm references need staging before planning")
    if selected is not None:
        if selected.charm != charm:
            raise CompositionRejectedError(f"{role} selected bundle charm conflicts with the suite request")
        if channel is not None and selected.channel is not None and not _same_channel(channel, selected.channel):
            raise CompositionRejectedError(f"{role} selected bundle channel conflicts with the suite request")
        if revision is not None and selected.revision is not None and revision != selected.revision:
            raise CompositionRejectedError(f"{role} selected bundle revision conflicts with the suite request")
        if base is not None and selected.base is not None and _base_version(base) != _base_version(selected.base):
            raise CompositionRejectedError(f"{role} selected bundle base conflicts with the suite request")
        channel = channel or selected.channel
        revision = revision or selected.revision
        base = base or selected.base
    return AppSpec(
        charm=charm,
        channel=channel,
        revision=revision,
        base=_base_version(base),
    )


def _model(
    *,
    role: ModelRole,
    name: str,
    controller: str | None,
    recipe: EnvironmentRecipe,
    app_specs: dict[str, AppSpec],
    required: set[Capability],
    juju: str,
    integration: IntegrationSpec | None = None,
    integration_mode: Literal["automatic", "none"] = "automatic",
) -> ModelSpec:
    return ModelSpec(
        name=name,
        controller=controller,
        arch=recipe.arch,
        juju=juju,
        **_capability_decisions(role, recipe, required),
        applications=app_specs,
        integrations=[integration] if integration is not None else [],
        integration_mode=integration_mode,
    )


def _builder_spec(
    spec: Spec,
    offered: Provisioning,
    juju_versions: Mapping[ModelRole, str],
    prerequisites: Mapping[ModelRole, Collection[Capability]],
    selected_bundles: Mapping[ModelRole, tuple[_SelectedApplication, list[dict[str, object]]]],
) -> SpecFile:
    target_juju = _effective_juju(_role_juju_selectors(spec, offered, "target", juju_versions), None, "target")
    target_arch = offered.target.arch
    if spec.target.arch is not None and spec.target.arch != target_arch:
        raise CompositionRejectedError("target architecture conflicts with the offered recipe")

    target_application = spec.target.application or spec.target.charm
    target_selected = selected_bundles.get("target")
    target_app = _app_spec("target", spec.target, target_application, target_selected[0] if target_selected else None)
    target_apps = {target_application: target_app}

    integration = None
    if spec.neighbor is None:
        return SpecFile(
            version=2,
            models=[
                _model(
                    role="target",
                    name="target",
                    controller=None,
                    recipe=offered.target,
                    app_specs=target_apps,
                    required=_required(spec, "target", prerequisites),
                    juju=target_juju,
                    integration_mode="automatic" if _needs_integration(spec) else "none",
                )
            ],
        )

    neighbor_application = spec.neighbor.application or spec.neighbor.charm
    if neighbor_application == target_application:
        raise CompositionRejectedError("target and neighbor must use distinct application names")
    neighbor_selected = selected_bundles.get("neighbor")
    neighbor_app = _app_spec(
        "neighbor", spec.neighbor, neighbor_application, neighbor_selected[0] if neighbor_selected else None
    )
    if spec.topology == "single-model":
        if spec.target.endpoint is not None and spec.neighbor.endpoint is not None:
            integration = IntegrationSpec(
                application=target_application,
                endpoint=spec.target.endpoint,
                remote_application=neighbor_application,
                remote_endpoint=spec.neighbor.endpoint,
            )
        if spec.neighbor.arch is not None and spec.neighbor.arch != target_arch:
            raise CompositionRejectedError("single-model target and neighbor architectures must match")
        target_apps[neighbor_application] = neighbor_app
        return SpecFile(
            version=2,
            models=[
                _model(
                    role="target",
                    name="target",
                    controller=None,
                    recipe=offered.target,
                    app_specs=target_apps,
                    required=_required(spec, "target", prerequisites),
                    juju=target_juju,
                    integration=integration,
                    integration_mode="automatic" if _needs_integration(spec) else "none",
                )
            ],
        )

    if offered.neighbor is None:
        raise CompositionRejectedError(f"{spec.topology} requires a neighbor provisioning recipe")
    if spec.neighbor.arch is not None and spec.neighbor.arch != offered.neighbor.arch:
        raise CompositionRejectedError("neighbor architecture conflicts with the offered recipe")
    neighbor_juju = _effective_juju(_role_juju_selectors(spec, offered, "neighbor", juju_versions), None, "neighbor")
    target_controller, neighbor_controller = (
        ("controller", "controller") if spec.topology == "cross-model" else ("target-controller", "neighbor-controller")
    )
    if spec.target.endpoint is not None and spec.neighbor.endpoint is not None:
        integration = IntegrationSpec(
            application=target_application,
            endpoint=spec.target.endpoint,
            remote_application=neighbor_application,
            remote_endpoint=spec.neighbor.endpoint,
            remote_model="neighbor",
            remote_controller=neighbor_controller,
        )
    return SpecFile(
        version=2,
        models=[
            _model(
                role="target",
                name="target",
                controller=target_controller,
                recipe=offered.target,
                app_specs=target_apps,
                required=_required(spec, "target", prerequisites),
                juju=target_juju,
                integration=integration,
            ),
            _model(
                role="neighbor",
                name="neighbor",
                controller=neighbor_controller,
                recipe=offered.neighbor,
                app_specs={neighbor_application: neighbor_app},
                required=_required(spec, "neighbor", prerequisites),
                juju=neighbor_juju,
            ),
        ],
    )


def _selected_documents(
    spec: Spec, selections: Mapping[ModelRole, str] | None
) -> tuple[dict[ModelRole, str], dict[ModelRole, tuple[_SelectedApplication, list[dict[str, object]]]]]:
    supplied = dict(selections or {})
    if set(supplied) != set(spec.bundles):
        raise CompositionRejectedError("selected bundle contents must match the spec bundle references")
    resolved: dict[ModelRole, tuple[_SelectedApplication, list[dict[str, object]]]] = {}
    for role, content in supplied.items():
        participant = getattr(spec, role)
        if participant is None:
            raise CompositionRejectedError(f"{role} bundle is not valid for this topology")
        application = participant.application or participant.charm
        resolved[role] = _selected_application(content, role, application)
    return supplied, resolved


def _bundle_for(solution: Solution, role: ModelRole) -> Bundle:
    for bundle in solution.bundles:
        if bundle.model is not None and bundle.model.rsplit("/", 1)[-1] == role:
            return bundle
    if role == "target" and len(solution.bundles) == 1:
        return solution.bundles[0]
    raise CompositionRejectedError(f"bundle solver returned no bundle for the {role} model")


def _validate_selected_documents(selected: Mapping[ModelRole, str], bundles: Mapping[ModelRole, Bundle]) -> None:
    for role, content in selected.items():
        if _documents(content, role) != _documents(bundles[role].export(), role):
            raise CompositionRejectedError(f"cannot verify selected {role} bundle against the complete solver output")


def _selected_recipe(recipe: EnvironmentRecipe, bundle: Bundle) -> EnvironmentRecipe:
    juju_settings = (recipe.juju or JujuSettings()).model_copy(update={"version": str(bundle.juju_version)})
    return recipe.model_copy(
        update={
            **{name: getattr(recipe, name) if getattr(bundle, name) is True else None for name in _CAPABILITIES},
            "juju": juju_settings,
        }
    )


def _participant_charms(solution: Solution, spec: Spec) -> tuple[Charm, Charm]:
    if spec.neighbor is None:
        raise CompositionRejectedError("endpoint resolution requires a neighbor")
    target_bundle = _bundle_for(solution, "target")
    neighbor_bundle = target_bundle if spec.topology == "single-model" else _bundle_for(solution, "neighbor")
    target_name = spec.target.application or spec.target.charm
    neighbor_name = spec.neighbor.application or spec.neighbor.charm
    try:
        return (
            target_bundle.applications[target_name].charm,
            neighbor_bundle.applications[neighbor_name].charm,
        )
    except KeyError as exc:
        raise CompositionRejectedError(f"bundle solver omitted participant application {exc.args[0]!r}") from exc


def _resolve_endpoints(spec: Spec, target_charm: Charm, neighbor_charm: Charm) -> tuple[str, str]:
    if spec.neighbor is None:
        raise CompositionRejectedError("endpoint resolution requires a neighbor")
    candidates: list[tuple[str, str]] = []
    for target_name, target_endpoint in target_charm.endpoints.items():
        if spec.target.endpoint is not None and spec.target.endpoint != target_name:
            continue
        if target_endpoint.type not in (EndpointType.REQUIRES, EndpointType.PROVIDES):
            continue
        for neighbor_name, neighbor_endpoint in neighbor_charm.endpoints.items():
            if spec.neighbor.endpoint is not None and spec.neighbor.endpoint != neighbor_name:
                continue
            if target_endpoint.interface != neighbor_endpoint.interface:
                continue
            if (target_endpoint.type, neighbor_endpoint.type) not in (
                (EndpointType.REQUIRES, EndpointType.PROVIDES),
                (EndpointType.PROVIDES, EndpointType.REQUIRES),
            ):
                continue
            candidates.append((target_name, neighbor_name))
    if len(candidates) != 1:
        raise CompositionRejectedError(f"cannot uniquely resolve endpoints: {len(candidates)} matching pairs")
    return candidates[0]


def _with_endpoints(spec: Spec, endpoints: tuple[str, str]) -> Spec:
    if spec.neighbor is None:
        raise CompositionRejectedError("endpoint resolution requires a neighbor")
    target_endpoint, neighbor_endpoint = endpoints
    return spec.model_copy(
        update={
            "target": spec.target.model_copy(update={"endpoint": target_endpoint}),
            "neighbor": spec.neighbor.model_copy(update={"endpoint": neighbor_endpoint}),
        }
    )


def compose(
    spec: Spec,
    offered: Provisioning,
    bundle_solver: BundleSolver,
    *,
    juju_versions: Mapping[ModelRole, str] | None = None,
    prerequisites: Mapping[ModelRole, Collection[Capability]] | None = None,
    selected_bundles: Mapping[ModelRole, str] | None = None,
) -> Composition:
    """Compose the suite request and an offered recipe without provisioning or running tests."""
    allowed_juju_roles = {"target"} if spec.topology == "single-model" else {"target", "neighbor"}
    if juju_versions is not None and not set(juju_versions) <= allowed_juju_roles:
        raise CompositionRejectedError("explicit Juju versions must map to provisioned model roles")
    for reference_role in spec.bundles:
        if reference_role == "neighbor" and spec.topology == "single-model":
            raise CompositionRejectedError("single-model specs cannot select a neighbor bundle")
    resolved_bundles, selectors = _selected_documents(spec, selected_bundles)
    resolved_spec = spec
    builder_spec = _builder_spec(resolved_spec, offered, juju_versions or {}, prerequisites or {}, selectors)
    solution = bundle_solver.build(builder_spec)
    if _needs_integration(spec):
        target_charm, neighbor_charm = _participant_charms(solution, spec)
        endpoints = _resolve_endpoints(spec, target_charm, neighbor_charm)
        if (spec.target.endpoint, spec.neighbor.endpoint if spec.neighbor else None) != endpoints:
            resolved_spec = _with_endpoints(spec, endpoints)
            resolved_juju_versions: dict[ModelRole, str] = {"target": str(_bundle_for(solution, "target").juju_version)}
            if spec.topology != "single-model":
                resolved_juju_versions["neighbor"] = str(_bundle_for(solution, "neighbor").juju_version)
            builder_spec = _builder_spec(resolved_spec, offered, resolved_juju_versions, prerequisites or {}, selectors)
            solution = bundle_solver.build(builder_spec)
        target_charm, neighbor_charm = _participant_charms(solution, resolved_spec)
        if _resolve_endpoints(resolved_spec, target_charm, neighbor_charm) != (
            resolved_spec.target.endpoint,
            resolved_spec.neighbor.endpoint if resolved_spec.neighbor else None,
        ):
            raise CompositionRejectedError("resolved endpoints changed during bundle solving")

    target_bundle = _bundle_for(solution, "target")
    bundle_roles: dict[ModelRole, Bundle] = {"target": target_bundle}
    if spec.topology != "single-model":
        bundle_roles["neighbor"] = _bundle_for(solution, "neighbor")
    _validate_bundle_versions(spec, offered, bundle_roles, juju_versions or {})
    if resolved_bundles:
        _validate_selected_documents(resolved_bundles, bundle_roles)

    plan_bundles = {
        role: resolved_bundles[role] if role in resolved_bundles else bundle.export()
        for role, bundle in bundle_roles.items()
    }
    neighbor = (
        Participant(
            application=resolved_spec.neighbor.application or resolved_spec.neighbor.charm,
            endpoint=resolved_spec.neighbor.endpoint,
            downgrade_revision=resolved_spec.neighbor.downgrade_revision,
        )
        if resolved_spec.neighbor is not None
        else None
    )
    plan = Plan(
        topology=spec.topology,
        tests=spec.tests,
        target=Participant(
            application=resolved_spec.target.application or resolved_spec.target.charm,
            endpoint=resolved_spec.target.endpoint,
            downgrade_revision=resolved_spec.target.downgrade_revision,
        ),
        neighbor=neighbor,
        bundles=plan_bundles,
    )
    selected_provisioning = offered.model_copy(
        update={
            "target": _selected_recipe(offered.target, target_bundle),
            "neighbor": (
                _selected_recipe(offered.neighbor, bundle_roles["neighbor"])
                if offered.neighbor is not None and "neighbor" in bundle_roles
                else None
            ),
        }
    )
    return Composition(plan, selected_provisioning, builder_spec)
