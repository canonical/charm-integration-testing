# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from typing import Callable

from juju import JujuApplicationInfo, JujuModelHandle

from bundle_builder_x import Charm, CharmChannel

# Returns saved compatibility inputs that match a live local application, or None.
LocalCharmResolver = Callable[[JujuModelHandle, str, JujuApplicationInfo], Charm | None]


def override_context(
    model: JujuModelHandle,
    application: str,
    info: JujuApplicationInfo,
    local_charm: LocalCharmResolver | None = None,
) -> tuple[CharmChannel, str] | None:
    """Select override inputs without changing Juju's observed application metadata."""
    if info.is_local:
        local = local_charm(model, application, info) if local_charm is not None else None
        return (local.channel, local.ubuntu_version) if local is not None else None
    if info.channel is None or info.base is None:
        return None
    return CharmChannel.model_validate(str(info.channel)), info.base
