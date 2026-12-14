# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Read build metadata without extracting or modifying a packed charm."""

from pathlib import Path
from zipfile import BadZipFile, ZipFile

import yaml
from pydantic import BaseModel

from .charmhub_http import CharmConfigSchema, CharmMetadata


class LocalBaseNotFoundError(ValueError):
    """The artifact has no runtime base for the requested architecture and base."""


class _Base(BaseModel):
    name: str
    channel: str
    architectures: list[str]


def read_local_charm(
    path: Path, charm_name: str, architecture: str, base: str | None
) -> tuple[CharmMetadata, CharmConfigSchema, str]:
    """Return metadata, configuration, and a supported Ubuntu runtime base."""
    try:
        with ZipFile(path) as archive:
            metadata = yaml.safe_load(archive.read("metadata.yaml"))
            manifest = yaml.safe_load(archive.read("manifest.yaml"))
            config = yaml.safe_load(archive.read("config.yaml")) if "config.yaml" in archive.namelist() else {}
    except (BadZipFile, KeyError) as exc:
        raise ValueError(f"Invalid local charm artifact {path}: {exc}") from exc
    if not isinstance(metadata, dict) or metadata.get("name") != charm_name:
        raise ValueError(f"Local charm metadata name must match {charm_name!r}: {path}")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("bases"), list):
        raise ValueError(f"Local charm manifest must contain a bases list: {path}")
    runtime_bases: list[_Base] = []
    for entry in manifest["bases"]:
        if not isinstance(entry, dict):
            raise ValueError(f"Invalid local charm base: {entry!r}")
        entries = entry.get("run-on", [entry])
        if not isinstance(entries, list):
            raise ValueError("Local charm run-on must be a list")
        runtime_bases.extend(_Base.model_validate(item) for item in entries)
    requested = base.removeprefix("ubuntu@") if base else None
    selected = next(
        (
            item.channel
            for item in runtime_bases
            if item.name == "ubuntu"
            and architecture in item.architectures
            and (requested is None or item.channel == requested)
        ),
        None,
    )
    if selected is None:
        raise LocalBaseNotFoundError(f"Local charm {path} has no runtime base matching {architecture}, {base!r}")
    return (
        CharmMetadata.model_validate(metadata),
        CharmConfigSchema.model_validate(config if config is not None else {}),
        selected,
    )
