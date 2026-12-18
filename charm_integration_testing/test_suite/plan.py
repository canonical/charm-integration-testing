# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Resolved suite work, independent of provisioning and pytest."""

from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .spec import ModelRole, Revision, Token, Topology

Version = Annotated[int, Field(strict=True, ge=1, le=1)]
BundleText = Annotated[str, StringConstraints(strict=True, min_length=1)]


class Participant(BaseModel):
    """Application and endpoint selected for a test participant."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    application: Token
    endpoint: Token | None = None
    downgrade_revision: Revision | None = None


class Plan(BaseModel):
    """Resolved suite selectors and authoritative Juju bundle documents."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Version = 1
    topology: Topology
    tests: list[Token] | None = Field(default=None, min_length=1)
    target: Participant
    neighbor: Participant | None = None
    bundles: dict[ModelRole, BundleText]

    @model_validator(mode="after")
    def _check_topology(self) -> "Plan":
        if self.tests is not None and len(set(self.tests)) != len(self.tests):
            raise ValueError("tests must not contain duplicates")
        if "target" not in self.bundles:
            raise ValueError("target bundle is required")
        if self.topology == "single-model":
            if "neighbor" in self.bundles:
                raise ValueError("single-model plans cannot have a neighbor bundle")
        elif self.neighbor is None or "neighbor" not in self.bundles:
            raise ValueError(f"{self.topology} requires a neighbor and its bundle")

        applications: dict[ModelRole, set[str]] = {}
        for role, bundle in self.bundles.items():
            try:
                documents = list(yaml.safe_load_all(bundle))
            except yaml.YAMLError as exc:
                raise ValueError(f"{role} bundle is not valid YAML") from exc
            if (
                not documents
                or not isinstance(documents[0], dict)
                or not isinstance(documents[0].get("applications"), dict)
            ):
                raise ValueError(f"{role} bundle must contain an applications mapping")
            if any(document is not None and not isinstance(document, dict) for document in documents[1:]):
                raise ValueError(f"{role} bundle overlays must be mappings")
            applications[role] = set(documents[0]["applications"])
            for overlay in documents[1:]:
                if overlay is None or "applications" not in overlay:
                    continue
                if not isinstance(overlay["applications"], dict):
                    raise ValueError(f"{role} overlay applications must be a mapping")
                applications[role].update(overlay["applications"])

        if self.target.application not in applications["target"]:
            raise ValueError("target application is not in the target bundle")
        neighbor_role: ModelRole = "target" if self.topology == "single-model" else "neighbor"
        if self.neighbor is not None and self.neighbor.application not in applications[neighbor_role]:
            raise ValueError(f"neighbor application is not in the {neighbor_role} bundle")
        return self
