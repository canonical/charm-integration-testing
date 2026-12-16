# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Runtime connection references supplied to the suite."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Token = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"^\S+$")]
Reference = Annotated[str, StringConstraints(strict=True, pattern=r"^(?:env:[A-Za-z_][A-Za-z0-9_]*|file:.+)$")]
Version = Annotated[int, Field(strict=True, ge=1, le=1)]


class ModelConnection(BaseModel):
    """Names and optional private configuration reference for one model."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    controller: Token
    model: Token
    cloud: Token | None = None
    kubeconfig: Reference | None = None


class Environment(BaseModel):
    """Concrete suite access, separate from suite intent and provisioning."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Version = 1
    juju_data: Reference | None = None
    target: ModelConnection
    neighbor: ModelConnection | None = None
