# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from juju import JujuApplicationInfo

from bundle_builder_x import Charm, CharmChannel


def override_context(info: JujuApplicationInfo, local: Charm | None = None) -> tuple[CharmChannel, str] | None:
    """Select override inputs without changing Juju's observed application metadata."""
    if info.is_local:
        if (
            local is not None
            and local.source_path is not None
            and local.name == info.charm
            and (info.base is None or info.base == local.ubuntu_version)
        ):
            return local.channel, local.ubuntu_version
        return None
    if info.channel is None or info.base is None:
        return None
    return CharmChannel.model_validate(str(info.channel)), info.base
