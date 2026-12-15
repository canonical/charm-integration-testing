# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import logging
from functools import cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, PositiveInt

from .charm import CharmChannel, CharmConfigValue, CharmEndpointProxy, CharmResourceValue, EndpointType
from .timing import NullTimeline, Timeline


class CharmOverridesCriteria(BaseModel):
    any_of: list["CharmOverridesCriteria"] | None = None
    all_of: list["CharmOverridesCriteria"] | None = None
    none_of: list["CharmOverridesCriteria"] | None = None
    track: str | None = None
    risk: str | None = None
    # Restricts this override block to an exact Ubuntu base (e.g. '22.04').
    ubuntu_version: str | None = None

    def meets(self, channel: CharmChannel, ubuntu_version: str) -> bool:
        return all(
            (
                all(criterion.meets(channel, ubuntu_version) for criterion in self.all_of) if self.all_of else True,
                not any(criterion.meets(channel, ubuntu_version) for criterion in self.none_of)
                if self.none_of
                else True,
                any(criterion.meets(channel, ubuntu_version) for criterion in self.any_of) if self.any_of else True,
                channel.explicit_track == self.track if self.track else True,
                channel.risk == self.risk if self.risk else True,
                ubuntu_version == self.ubuntu_version if self.ubuntu_version else True,
            )
        )


class CharmEndpointOverrides(BaseModel):
    # Opt in only for endpoints known to be absent in some supported revisions.
    if_present: bool = False
    constraints: list[str] = Field(default_factory=list)
    optional: bool | None = None
    limit: int | None = None
    cyclic: bool | None = None
    features: set[str] = Field(default_factory=set)
    # Whether the remove-and-restore test may tear down this endpoint's integration. False when
    # doing so is fundamentally unsupported, not just flaky. None (unset) means removable.
    removable: bool | None = None


class CharmResourceTrackingOverrides(BaseModel):
    # Resource *kinds* (e.g. ``pvc``) that the integration-test resource tracker
    # should not flag as drift for this charm version.  Some charms legitimately
    # leave resources behind across removals or scale events.
    skip: set[str] = Field(default_factory=set)


class CharmOverrides(BaseModel):
    criteria: list[CharmOverridesCriteria] = Field(default_factory=list)
    requires: dict[str, CharmEndpointOverrides] = Field(default_factory=dict)
    provides: dict[str, CharmEndpointOverrides] = Field(default_factory=dict)
    proxies: list[CharmEndpointProxy] = Field(default_factory=list)
    configs: dict[str, list[CharmConfigValue]] = Field(default_factory=dict)
    resources: dict[str, list[CharmResourceValue]] = Field(default_factory=dict)
    constraints: list[str] = Field(default_factory=list)
    assumes: list[str | dict[str, Any]] | None = None
    assumes_add: list[str | dict[str, Any]] = Field(default_factory=list)
    resource_tracking: CharmResourceTrackingOverrides = Field(default_factory=CharmResourceTrackingOverrides)
    ha_units: PositiveInt = 3
    scale_down: bool = True

    def meets(self, channel: CharmChannel, ubuntu_version: str) -> bool:
        return all(criterion.meets(channel, ubuntu_version) for criterion in self.criteria)


class CharmGlobalOverrides(BaseModel):
    priority: float | None = None
    listed: bool | None = None
    default_channel: str | None = None
    default_revision: int | None = None
    overrides: list[CharmOverrides] = Field(default_factory=list)


class OverridesClient:
    logger: logging.Logger
    overrides: Path | None = None
    timeline: Timeline

    def __init__(
        self,
        logger: logging.Logger = logging.getLogger(__name__),
        overrides: Path | None = None,
        timeline: Timeline | None = None,
    ):
        self.logger = logger
        self.overrides = overrides
        self.timeline = (timeline if timeline is not None else NullTimeline()).child("overrides")

    @cache
    def _read_yaml_file(self, path: Path) -> Any:
        if not path.exists():
            return {}
        with path.open("r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}

    @cache
    def _get_charm_global_overrides(self, charm: str) -> CharmGlobalOverrides:
        if self.overrides is None:
            return CharmGlobalOverrides()
        token = self.timeline.on(f"read/{charm}")
        path = self.overrides / f"{charm}.yaml"
        result = CharmGlobalOverrides(**self._read_yaml_file(path))
        self.timeline.off(token)
        return result

    @cache
    def _get_all_charm_global_overrides(self) -> dict[str, CharmGlobalOverrides]:
        if self.overrides is None:
            return {}
        token = self.timeline.on("read_all")
        overrides = {}
        for charm_file in self.overrides.iterdir():
            if not charm_file.is_file() or charm_file.suffix != ".yaml":
                continue
            charm_name = charm_file.stem
            overrides[charm_name] = self._get_charm_global_overrides(charm_name)
        self.timeline.off(token)
        return overrides

    def _get_charm_overrides(self, charm: str, channel: CharmChannel, ubuntu_version: str) -> CharmOverrides:
        for entry in self._get_charm_global_overrides(charm).overrides:
            if entry.meets(channel, ubuntu_version):
                return entry
        return CharmOverrides()

    def get_charm_endpoint_overrides(
        self, charm: str, channel: CharmChannel, ubuntu_version: str
    ) -> dict[EndpointType, dict[str, CharmEndpointOverrides]]:
        overrides = self._get_charm_overrides(charm, channel, ubuntu_version)
        return {
            EndpointType.REQUIRES: overrides.requires,
            EndpointType.PROVIDES: overrides.provides,
        }

    def get_charm_proxy_overrides(
        self, charm: str, channel: CharmChannel, ubuntu_version: str
    ) -> list[CharmEndpointProxy]:
        return self._get_charm_overrides(charm, channel, ubuntu_version).proxies

    def get_charm_config_overrides(
        self, charm: str, channel: CharmChannel, ubuntu_version: str
    ) -> dict[str, list[CharmConfigValue]]:
        return self._get_charm_overrides(charm, channel, ubuntu_version).configs

    def get_charm_resource_overrides(
        self, charm: str, channel: CharmChannel, ubuntu_version: str
    ) -> dict[str, list[CharmResourceValue]]:
        return self._get_charm_overrides(charm, channel, ubuntu_version).resources

    def get_charm_constraints_overrides(self, charm: str, channel: CharmChannel, ubuntu_version: str) -> list[str]:
        return self._get_charm_overrides(charm, channel, ubuntu_version).constraints

    def get_charm_resource_tracking_skips(
        self, charm: str, channel: CharmChannel, ubuntu_version: str
    ) -> frozenset[str]:
        return frozenset(self._get_charm_overrides(charm, channel, ubuntu_version).resource_tracking.skip)

    def get_charm_ha_units(self, charm: str, channel: CharmChannel, ubuntu_version: str) -> int:
        return self._get_charm_overrides(charm, channel, ubuntu_version).ha_units

    def get_charm_scale_down(self, charm: str, channel: CharmChannel, ubuntu_version: str) -> bool:
        return self._get_charm_overrides(charm, channel, ubuntu_version).scale_down

    def get_charm_endpoint_removable(
        self, charm: str, channel: CharmChannel, endpoint: str, ubuntu_version: str
    ) -> bool:
        """Whether ``endpoint`` may be torn down and re-added by the remove-and-restore test."""
        overrides = self._get_charm_overrides(charm, channel, ubuntu_version)
        for endpoint_map in (overrides.requires, overrides.provides):
            endpoint_override = endpoint_map.get(endpoint)
            if endpoint_override is not None and endpoint_override.removable is not None:
                return endpoint_override.removable
        return True

    def get_charm_assumes_overrides(
        self, charm: str, channel: CharmChannel, ubuntu_version: str
    ) -> list[str | dict[str, Any]] | None:
        return self._get_charm_overrides(charm, channel, ubuntu_version).assumes

    def get_charm_assumes_additions(
        self, charm: str, channel: CharmChannel, ubuntu_version: str
    ) -> list[str | dict[str, Any]]:
        return self._get_charm_overrides(charm, channel, ubuntu_version).assumes_add

    def get_charm_listing_overrides(self) -> set[str]:
        return {
            charm for charm, overrides in self._get_all_charm_global_overrides().items() if overrides.listed is True
        }

    def get_charm_delisting_overrides(self) -> set[str]:
        return {
            charm for charm, overrides in self._get_all_charm_global_overrides().items() if overrides.listed is False
        }

    def get_charm_priority(self, charm: str) -> float:
        priority = self._get_charm_global_overrides(charm).priority
        return priority if priority is not None else 1.0

    def get_charm_default_channel(self, charm: str) -> str | None:
        return self._get_charm_global_overrides(charm).default_channel

    def get_charm_default_revision(self, charm: str) -> int | None:
        return self._get_charm_global_overrides(charm).default_revision
