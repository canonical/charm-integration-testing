# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Runtime connection references and role bindings supplied to the suite."""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

if TYPE_CHECKING:
    from .plan import Plan
    from .spec import ModelRole

Token = Annotated[str, StringConstraints(strict=True, min_length=1, pattern=r"^\S+$")]
Reference = Annotated[str, StringConstraints(strict=True, pattern=r"^(?:env:[A-Za-z_][A-Za-z0-9_]*|file:.+)$")]
Version = Annotated[int, Field(strict=True, ge=1, le=1)]


class EnvironmentContext(BaseModel):
    """Controller access and optional private configuration references."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    controller: Token
    cloud: Token | None = None
    juju_data: Reference | None = None
    kubeconfig: Reference | None = None


class Environment(BaseModel):
    """Named runtime access contexts, separate from suite work."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    version: Version = 1
    environments: dict[Token, EnvironmentContext] = Field(min_length=1)


def bind_environments(
    plan: Plan,
    environment: Environment,
    *,
    target_environment: str | None,
    neighbor_environment: str | None = None,
) -> dict[ModelRole, EnvironmentContext]:
    """Validate role bindings without resolving controller identity."""
    if not target_environment:
        raise ValueError("target environment binding is required")
    if plan.topology == "single-model":
        if neighbor_environment is not None:
            raise ValueError("single-model plans cannot bind a neighbor environment")
    elif not neighbor_environment:
        raise ValueError(f"{plan.topology} requires a neighbor environment binding")

    bindings: dict[ModelRole, str] = {"target": target_environment}
    if neighbor_environment is not None:
        bindings["neighbor"] = neighbor_environment
    for role, name in bindings.items():
        if name not in environment.environments:
            raise ValueError(f"unknown {role} environment: {name}")
    if plan.topology == "cross-controller" and target_environment == neighbor_environment:
        raise ValueError("cross-controller roles cannot use the same environment context")
    return {role: environment.environments[name] for role, name in bindings.items()}
