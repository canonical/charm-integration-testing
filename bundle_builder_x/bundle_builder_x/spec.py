# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Spec file models for multi-model bundle building."""

from __future__ import annotations

import warnings
from pathlib import Path
from typing import Any, cast

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictBool,
    model_serializer,
    model_validator,
)

_SUBSTRATE_PLATFORMS = {"k8s-api": "kubernetes", "lxd-api": "machine", "o7k-api": "machine"}


def _offer_name_from_url(url: str) -> str:
    """Extract the offer name from a Juju offer URL.

    Offer URLs have the form ``[<controller>:][<user>/]<model>.<offer_name>``; the
    offer name is always the final ``.``-delimited segment.
    """
    return url.rsplit(".", 1)[-1]


class AppSpec(BaseModel):
    """Specification for a single application in a model."""

    model_config = ConfigDict(frozen=True)

    charm: str
    channel: str | None = None
    revision: int | None = None
    base: str | None = None


class IntegrationSpec(BaseModel):
    """Specification for a single integration (local or cross-model).

    Local integrations omit ``remote_model``. Cross-model integrations set
    ``remote_model`` to the name of another model in the spec (in-spec CMR)
    or to a model name not present in the spec (external CMR, which requires
    ``url``).
    """

    model_config = ConfigDict(frozen=True)

    application: str
    endpoint: str
    remote_application: str
    remote_endpoint: str
    remote_model: str | None = None
    remote_controller: str | None = None
    offer_name: str | None = None
    url: str | None = None

    @model_validator(mode="after")
    def _validate_remote_model_fields(self) -> IntegrationSpec:
        if self.remote_controller is not None and self.remote_model is None:
            raise ValueError("remote_controller requires remote_model to also be set")
        if self.remote_model is not None and not self.remote_model:
            raise ValueError("remote_model must have a non-empty name")
        return self

    @property
    def is_cross_model(self) -> bool:
        return self.remote_model is not None

    @property
    def remote_model_key(self) -> str | None:
        """Lookup key for the remote model in ``models_by_name``.

        Returns ``controller/name`` when ``remote_controller`` is set, otherwise
        the plain ``remote_model`` value.
        """
        if self.remote_model is None:
            return None
        if self.remote_controller is not None:
            return f"{self.remote_controller}/{self.remote_model}"
        return self.remote_model

    def resolved_offer_name(self) -> str:
        """Return the offer name, falling back to ``<remote_application>-offer``."""
        if self.offer_name is not None:
            return self.offer_name
        return f"{self.remote_application}-offer"


class ModelSpec(BaseModel):
    """Specification for a single Juju model."""

    model_config = ConfigDict(frozen=True, populate_by_name=True, extra="forbid")

    name: str | None = None
    arch: str = "amd64"
    platform: str = "kubernetes"
    juju: str = "3/stable"
    features: frozenset[str] | None = None
    k8s_api: StrictBool | None = Field(default=None, alias="k8s-api")
    lxd_api: StrictBool | None = Field(default=None, alias="lxd-api")
    o7k_api: StrictBool | None = Field(default=None, alias="o7k-api")
    s3_api: StrictBool | None = Field(default=None, alias="s3-api")
    controller: str | None = None
    admin: str = "admin"
    applications: dict[str, AppSpec]
    integrations: list[IntegrationSpec] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_features(self) -> ModelSpec:
        flag_fields = {"k8s_api", "lxd_api", "o7k_api", "s3_api"}
        if self.model_fields_set & flag_fields:
            if self.model_fields_set & {"features", "platform"}:
                raise ValueError("capability flags cannot be combined with features or platform")
            if sum(bool(value) for value in (self.k8s_api, self.lxd_api, self.o7k_api)) != 1:
                raise ValueError("a model must select exactly one substrate")
        if "platform" in self.model_fields_set:
            if "features" in self.model_fields_set:
                raise ValueError("features cannot be combined with platform")
            warnings.warn(
                "ModelSpec platform is deprecated; use the k8s-api, lxd-api, or o7k-api flag instead",
                DeprecationWarning,
                stacklevel=3,
            )
        if self.features is None:
            return self
        if any(
            not feature or feature != feature.strip() or "=" in feature or feature == "juju"
            for feature in self.features
        ):
            raise ValueError(
                "features must contain only non-empty capability names without surrounding whitespace, excluding juju"
            )
        substrates = self.features.intersection(_SUBSTRATE_PLATFORMS)
        if len(substrates) != 1:
            raise ValueError("features must contain exactly one substrate")
        return self

    @property
    def offered_features(self) -> frozenset[str] | None:
        if self.model_fields_set & {"k8s_api", "lxd_api", "o7k_api", "s3_api"}:
            return frozenset(
                name
                for name, enabled in (
                    ("k8s-api", self.k8s_api),
                    ("lxd-api", self.lxd_api),
                    ("o7k-api", self.o7k_api),
                    ("s3-api", self.s3_api),
                )
                if enabled
            )
        return self.features

    @model_serializer(mode="wrap")
    def _serialize_model(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        data = cast(dict[str, Any], handler(self))
        flag_fields = {"k8s_api", "lxd_api", "o7k_api", "s3_api"}
        if self.model_fields_set & flag_fields:
            data.pop("platform", None)
            data.pop("features", None)
        else:
            data.pop("platform" if "features" in self.model_fields_set else "features", None)
            for name in flag_fields:
                data.pop(name, None)
                data.pop(name.replace("_", "-"), None)
        return data

    @property
    def effective_platform(self) -> str:
        if self.offered_features is None:
            return self.platform
        return _SUBSTRATE_PLATFORMS[next(iter(self.offered_features.intersection(_SUBSTRATE_PLATFORMS)))]

    @property
    def key(self) -> str:
        """Unique domain key for this model.

        Returns ``controller/name`` when a controller is set, so that two models
        with the same name on different controllers can coexist in one spec.
        Falls back to plain ``name`` when no controller is set.
        """
        if self.controller is not None:
            return f"{self.controller}/{self.name}"
        return cast(str, self.name)


class SpecFile(BaseModel):
    """Top-level spec file describing one or more models to build."""

    model_config = ConfigDict(frozen=True)

    models: list[ModelSpec]

    @property
    def models_by_name(self) -> dict[str, ModelSpec]:
        """Return a dict mapping model identifiers to ModelSpec.

        Each model is always accessible by its full key (``controller/name`` when a
        controller is set, plain ``name`` otherwise).  When a plain name is
        unambiguous (only one model carries that name), the plain name is also
        included as an alias so that CMR specs do not need to change when models
        gain a controller.

        When two models share the same name on different controllers, only the
        full ``controller/name`` keys resolve to a model; the plain name is
        omitted to avoid ambiguity.
        """
        name_counts: dict[str, int] = {}
        for m in self.models:
            if m.name:
                name_counts[m.name] = name_counts.get(m.name, 0) + 1
        result: dict[str, ModelSpec] = {}
        for m in self.models:
            result[m.key] = m
            # Add plain-name alias only when unambiguous and not already the key
            if m.name and name_counts[m.name] == 1 and m.key != m.name:
                result[m.name] = m
        return result

    @model_validator(mode="after")
    def _validate_models(self) -> SpecFile:
        # A spec with no models is useless and almost certainly a mistake.
        if not self.models:
            raise ValueError("SpecFile must contain at least one model")

        # Validate names are present and unique within each controller
        seen_keys: set[str] = set()
        for i, model_spec in enumerate(self.models):
            if model_spec.name is None:
                raise ValueError(f"Model at index {i} is missing a 'name' field")
            key = model_spec.key
            if key in seen_keys:
                if model_spec.controller is not None:
                    raise ValueError(
                        f"Duplicate model name '{model_spec.name}' on controller '{model_spec.controller}'"
                    )
                else:
                    raise ValueError(
                        f"Duplicate model name: '{model_spec.name}'. "
                        f"Set a 'controller' on each model to allow same-name models on different controllers."
                    )
            seen_keys.add(key)

            if not model_spec.applications:
                raise ValueError(f"Model '{model_spec.name}' must have at least one application")

        all_models = self.models_by_name
        for model_spec in self.models:
            model_name = model_spec.key
            seen_local: set[tuple[str, str, str, str]] = set()
            seen_cmrs: set[tuple[str, str, str, str, str]] = set()
            # Track url<->offer_name across CMRs with an explicit url; Bundle.export() keys
            # SAAS entries by offer_name alone, so they must agree bidirectionally.
            seen_cmr_urls: dict[str, str] = {}
            seen_cmr_offer_names: dict[str, str] = {}
            for integration in model_spec.integrations:
                if not integration.is_cross_model:
                    # Local integration: both apps must be in this model
                    if integration.application not in model_spec.applications:
                        raise ValueError(
                            f"Model '{model_name}': integration references local application "
                            f"'{integration.application}' which is not defined in this model's applications"
                        )
                    if integration.remote_application not in model_spec.applications:
                        raise ValueError(
                            f"Model '{model_name}': integration references local application "
                            f"'{integration.remote_application}' which is not defined in this model's applications"
                        )
                    # Self-integration: an application cannot integrate with itself on the same endpoint
                    if (
                        integration.application == integration.remote_application
                        and integration.endpoint == integration.remote_endpoint
                    ):
                        raise ValueError(
                            f"Model '{model_name}': application '{integration.application}' cannot "
                            f"integrate with itself on endpoint '{integration.endpoint}'"
                        )
                    # Duplicate local integration: canonical key sorts endpoints so order doesn't matter
                    ep_a = (integration.application, integration.endpoint)
                    ep_b = (integration.remote_application, integration.remote_endpoint)
                    local_key = (*min(ep_a, ep_b), *max(ep_a, ep_b))
                    if local_key in seen_local:
                        raise ValueError(
                            f"Model '{model_name}': duplicate local integration "
                            f"'{integration.application}:{integration.endpoint} -- "
                            f"{integration.remote_application}:{integration.remote_endpoint}'"
                        )
                    seen_local.add(local_key)
                    continue

                remote_model_key = cast(str, integration.remote_model_key)  # includes controller if set

                # A CMR whose remote_model resolves to the current model is nonsensical (use a
                # local integration); compare via resolved key so aliases and full keys match.
                resolved_remote = all_models.get(remote_model_key)
                resolved_remote_key = resolved_remote.key if resolved_remote is not None else remote_model_key
                if resolved_remote_key == model_name or remote_model_key == model_name:
                    raise ValueError(
                        f"Model '{model_name}': cross-model integration has remote_model equal to the "
                        f"current model; use a local integration instead"
                    )

                # Duplicate CMR: same (local_app, endpoint, remote_model_key, remote_app, remote_endpoint) twice.
                cmr_key = (
                    integration.application,
                    integration.endpoint,
                    remote_model_key,
                    integration.remote_application,
                    integration.remote_endpoint,
                )
                if cmr_key in seen_cmrs:
                    raise ValueError(
                        f"Model '{model_name}': duplicate cross-model integration "
                        f"'{integration.application}:{integration.endpoint} -> "
                        f"{remote_model_key}/{integration.remote_application}:{integration.remote_endpoint}'"
                    )
                seen_cmrs.add(cmr_key)

                # Cross-model: local app must exist in this model
                if integration.application not in model_spec.applications:
                    raise ValueError(
                        f"Model '{model_name}': cross-model integration references local application "
                        f"'{integration.application}' which is not defined in this model's applications"
                    )

                if remote_model_key in all_models:
                    self._validate_in_spec_cmr(
                        model_name=model_name,
                        remote_model_key=remote_model_key,
                        remote_model_spec=all_models[remote_model_key],
                        integration=integration,
                        seen_cmr_urls=seen_cmr_urls,
                        seen_cmr_offer_names=seen_cmr_offer_names,
                    )
                else:
                    # External CMR: url is required
                    if integration.url is None:
                        raise ValueError(
                            f"Model '{model_name}': cross-model integration to external model "
                            f"'{remote_model_key}' requires a 'url' field"
                        )
                    # A remote application may expose multiple offers, so key by url, not
                    # application. Match extract.py's default offer_name for omitted values.
                    resolved_offer_name = integration.offer_name or f"{integration.remote_application}-offer"
                    self._check_cmr_offer_consistency(
                        model_name=model_name,
                        url=integration.url,
                        resolved_offer_name=resolved_offer_name,
                        seen_cmr_urls=seen_cmr_urls,
                        seen_cmr_offer_names=seen_cmr_offer_names,
                    )
        return self

    @classmethod
    def _validate_in_spec_cmr(
        cls,
        *,
        model_name: str,
        remote_model_key: str,
        remote_model_spec: "ModelSpec",
        integration: "IntegrationSpec",
        seen_cmr_urls: dict[str, str],
        seen_cmr_offer_names: dict[str, str],
    ) -> None:
        """Validate one cross-model integration whose remote model is defined in this spec."""
        if integration.remote_application not in remote_model_spec.applications:
            raise ValueError(
                f"Model '{model_name}': cross-model integration references application "
                f"'{integration.remote_application}' in model '{remote_model_key}', "
                f"but that application is not defined there"
            )
        # Remote model must have controller set (unless url is provided explicitly)
        if integration.url is None and remote_model_spec.controller is None:
            raise ValueError(
                f"Model '{model_name}': cross-model integration references model "
                f"'{remote_model_key}' which has no 'controller' set"
            )
        if integration.url is None:
            return
        # An explicit url requires offer_name since Bundle Builder X synthesizes it.
        if integration.offer_name is None:
            raise ValueError(
                f"Model '{model_name}': cross-model integration to in-spec model "
                f"'{remote_model_key}' provides an explicit 'url' but no 'offer_name'; "
                "the offer name Bundle Builder X assigns this integration must be known "
                "explicitly so the url can be guaranteed to point at it -- set 'offer_name' "
                "to match the offer name embedded in 'url'"
            )
        # offer_name and url must name the same offer.
        url_offer_name = _offer_name_from_url(integration.url)
        if url_offer_name != integration.offer_name:
            raise ValueError(
                f"Model '{model_name}': cross-model integration to in-spec model "
                f"'{remote_model_key}' declares 'offer_name' ({integration.offer_name!r}) "
                f"that does not match the offer name embedded in 'url' "
                f"({url_offer_name!r}); the two must agree"
            )
        # Check against every other CMR (in-spec or external) in this model.
        cls._check_cmr_offer_consistency(
            model_name=model_name,
            url=integration.url,
            resolved_offer_name=integration.offer_name,
            seen_cmr_urls=seen_cmr_urls,
            seen_cmr_offer_names=seen_cmr_offer_names,
        )

    @staticmethod
    def _check_cmr_offer_consistency(
        *,
        model_name: str,
        url: str,
        resolved_offer_name: str,
        seen_cmr_urls: dict[str, str],
        seen_cmr_offer_names: dict[str, str],
    ) -> None:
        """Reject a CMR (in-spec or external) whose url/offer_name conflicts with a prior one.

        Bundle.export() keys SAAS entries by offer_name alone, so url and offer_name must
        agree bidirectionally across every CMR in a model.
        """
        prior_offer_name = seen_cmr_urls.get(url)
        if prior_offer_name is not None and prior_offer_name != resolved_offer_name:
            raise ValueError(
                f"Model '{model_name}': multiple cross-model integrations declare url "
                f"'{url}' with disagreeing offer_name "
                f"({prior_offer_name!r} vs {resolved_offer_name!r}); integrations "
                "consuming the same offer must agree on its offer_name"
            )
        prior_url = seen_cmr_offer_names.get(resolved_offer_name)
        if prior_url is not None and prior_url != url:
            raise ValueError(
                f"Model '{model_name}': multiple cross-model integrations resolve to "
                f"offer_name '{resolved_offer_name}' with disagreeing url "
                f"({prior_url!r} vs {url!r}); integrations sharing an "
                "offer_name must consume the same offer"
            )
        seen_cmr_urls[url] = resolved_offer_name
        seen_cmr_offer_names[resolved_offer_name] = url

    @classmethod
    def load(cls, path: str | Path) -> SpecFile:
        """Load and validate a spec file from a YAML path."""
        spec_path = Path(path)
        raw = yaml.safe_load(spec_path.read_text(encoding="utf-8"))
        return cls.model_validate(raw)
