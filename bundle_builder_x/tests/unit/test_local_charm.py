# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import stat
from pathlib import Path
from typing import cast
from zipfile import ZipFile, ZipInfo

import pytest
import yaml

from bundle_builder_x import (
    AppSpec,
    BundleBuilder,
    CharmChannel,
    ModelSpec,
    OverridesClient,
    SpecFile,
    unpack_charm_artifact,
)
from bundle_builder_x.charmhub import CharmhubClient
from bundle_builder_x.charmhub_http import CharmhubHttpClient, InfoResponse


def _write_charm(path: Path) -> Path:
    path.mkdir()
    (path / "metadata.yaml").write_text(
        yaml.safe_dump(
            {
                "name": "local-test",
            }
        ),
        encoding="utf-8",
    )
    (path / "manifest.yaml").write_text(
        yaml.safe_dump(
            {
                "bases": [
                    {
                        "name": "ubuntu",
                        "channel": "26.04",
                        "architectures": ["amd64"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    (path / "config.yaml").write_text("options: {}\n", encoding="utf-8")
    return path


class TestLocalCharm:
    def test_bundle_builder_uses_local_metadata_and_artifact_path(self, tmp_path: Path) -> None:
        charm_path = _write_charm(tmp_path / "local-test")
        spec = SpecFile(
            models=[
                ModelSpec(
                    name="local-model",
                    platform="machine",
                    juju="4.0.0",
                    applications={
                        "local-test": AppSpec(
                            charm="local-test",
                            local_charm=charm_path,
                            channel="2/edge",
                            revision=42,
                        )
                    },
                )
            ]
        )

        solution = BundleBuilder(CharmhubClient()).build(spec)

        bundle_app = solution.bundles[0].applications["local-test"]
        assert bundle_app.charm.source_path == charm_path.resolve()
        assert bundle_app.charm.channel == CharmChannel.model_validate("2/edge")
        assert bundle_app.charm.revision == 42
        assert bundle_app.charm.ubuntu_version == "26.04"
        exported = yaml.safe_load(solution.bundles[0].export())
        assert exported["applications"]["local-test"]["charm"] == str(charm_path.resolve())
        assert exported["applications"]["local-test"]["base"] == "ubuntu@26.04"
        assert "channel" not in exported["applications"]["local-test"]
        assert "revision" not in exported["applications"]["local-test"]

    def test_local_charm_rejects_unavailable_base(self, tmp_path: Path) -> None:
        charm_path = _write_charm(tmp_path / "local-test")

        with pytest.raises(ValueError, match="does not support requested base"):
            CharmhubClient().charm_from_local(
                charm_path=charm_path,
                charm_name="local-test",
                ubuntu_arch="amd64",
                platform="machine",
                ubuntu_version="24.04",
            )

    def test_local_charm_uses_runtime_bases_from_nested_manifest(self, tmp_path: Path) -> None:
        charm_path = _write_charm(tmp_path / "local-test")
        (charm_path / "manifest.yaml").write_text(
            yaml.safe_dump(
                {
                    "bases": [
                        {
                            "build-on": [{"name": "ubuntu", "channel": "24.04", "architectures": ["amd64"]}],
                            "run-on": [{"name": "ubuntu", "channel": "26.04", "architectures": ["amd64"]}],
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )

        charm = CharmhubClient().charm_from_local(
            charm_path=charm_path,
            charm_name="local-test",
            ubuntu_arch="amd64",
            platform="machine",
            ubuntu_version="26.04",
            channel=CharmChannel.model_validate("latest/stable"),
            revision=1,
        )

        assert charm.ubuntu_version == "26.04"

    def test_local_charm_uses_test_channel_for_policy_overrides(self, tmp_path: Path) -> None:
        charm_path = _write_charm(tmp_path / "local-test")
        overrides_path = tmp_path / "overrides"
        overrides_path.mkdir()
        (overrides_path / "local-test.yaml").write_text(
            "default_channel: '3.0/stable'\n"
            "default_revision: 9\n"
            "overrides:\n"
            "  - criteria:\n"
            "      - track: '1'\n"
            "    ha_units: 4\n"
            "  - criteria:\n"
            "      - track: '2'\n"
            "    ha_units: 5\n",
            encoding="utf-8",
        )
        client = CharmhubClient(overrides_client=OverridesClient(overrides=overrides_path))

        charm = client.charm_from_local(
            charm_path=charm_path,
            charm_name="local-test",
            ubuntu_arch="amd64",
            channel=CharmChannel.model_validate("2/edge"),
            revision=42,
            platform="machine",
        )

        assert charm.channel == CharmChannel.model_validate("2/edge")
        assert charm.revision == 42
        assert charm.ha_units == 5

    @pytest.mark.parametrize(
        ("requested", "published", "expected_channel", "expected_revision"),
        [
            (None, [("2/stable", 9), ("1/edge", 12)], "1/edge", 13),
            ("2/stable", [("2/stable", 9), ("1/edge", 12)], "2/stable", 10),
            (None, [("2/stable", 12), ("1/edge", 12)], "1/edge", 13),
            (None, [], "latest/stable", 1),
            ("3/edge", [], "3/edge", 1),
        ],
    )
    def test_local_release_context(
        self,
        tmp_path: Path,
        requested: str | None,
        published: list[tuple[str, int]],
        expected_channel: str,
        expected_revision: int,
    ) -> None:
        class Store:
            def info(self, charm: str, include_channel_map: bool = False) -> InfoResponse:
                assert charm == "local-test" and include_channel_map
                return InfoResponse.model_validate(
                    {
                        "channel-map": [
                            {
                                "channel": {
                                    "name": name,
                                    "track": name.split("/")[0],
                                    "risk": name.split("/")[1],
                                    "base": {"name": "ubuntu", "channel": "26.04", "architecture": "amd64"},
                                },
                                "revision": {"revision": revision},
                            }
                            for name, revision in published
                        ]
                    }
                )

        charm = CharmhubClient(http_client=cast(CharmhubHttpClient, Store())).charm_from_local(
            charm_path=_write_charm(tmp_path / "local-test"),
            charm_name="local-test",
            ubuntu_arch="amd64",
            channel=CharmChannel.model_validate(requested) if requested else None,
        )
        assert str(charm.channel) == expected_channel
        assert charm.revision == expected_revision

    def test_local_charm_rejects_malformed_manifest(self, tmp_path: Path) -> None:
        charm_path = _write_charm(tmp_path / "local-test")
        (charm_path / "manifest.yaml").write_text("bases: invalid\n", encoding="utf-8")

        with pytest.raises(ValueError, match="manifest must contain a list of bases"):
            CharmhubClient().charm_from_local(
                charm_path=charm_path,
                charm_name="local-test",
                ubuntu_arch="amd64",
                platform="machine",
            )

    def test_unpack_rejects_archive_path_traversal(self, tmp_path: Path) -> None:
        artifact = tmp_path / "unsafe.charm"
        with ZipFile(artifact, "w") as archive:
            archive.writestr("../metadata.yaml", "name: unsafe\n")

        with pytest.raises(ValueError, match="unsafe path"):
            unpack_charm_artifact(artifact, tmp_path / "unpacked")

    def test_unpack_rejects_symbolic_links(self, tmp_path: Path) -> None:
        artifact = tmp_path / "symlink.charm"
        symlink = ZipInfo("dispatch")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        with ZipFile(artifact, "w") as archive:
            archive.writestr(symlink, "target")

        with pytest.raises(ValueError, match="symbolic link"):
            unpack_charm_artifact(artifact, tmp_path / "unpacked")

    def test_unpack_charmcraft_artifact(self, tmp_path: Path) -> None:
        source = _write_charm(tmp_path / "source")
        executable = source / "dispatch"
        executable.write_text("#!/bin/sh\n", encoding="utf-8")
        executable.chmod(0o755)
        artifact = tmp_path / "local-test.charm"
        with ZipFile(artifact, "w") as archive:
            for file_path in source.iterdir():
                archive.write(file_path, file_path.name)

        unpacked = unpack_charm_artifact(artifact, tmp_path / "unpacked")

        assert (unpacked / "metadata.yaml").is_file()
        assert (unpacked / "dispatch").stat().st_mode & 0o111

    def test_unpack_rejects_invalid_archive(self, tmp_path: Path) -> None:
        artifact = tmp_path / "invalid.charm"
        artifact.write_text("not a zip file", encoding="utf-8")

        with pytest.raises(ValueError, match="Invalid charm artifact archive"):
            unpack_charm_artifact(artifact, tmp_path / "unpacked")


@pytest.mark.parametrize("status", [404, 403, 503])
def test_local_context_only_falls_back_for_missing_charm(tmp_path: Path, status: int) -> None:
    from requests import HTTPError, Response

    class Store:
        def info(self, charm: str, include_channel_map: bool = False) -> InfoResponse:
            response = Response()
            response.status_code = status
            raise HTTPError(response=response)

    client = CharmhubClient(http_client=cast(CharmhubHttpClient, Store()))
    path = _write_charm(tmp_path / "local-test")
    if status == 404:
        charm = client.charm_from_local(path, "local-test", "amd64")
        assert (str(charm.channel), charm.revision) == ("latest/stable", 1)
    else:
        with pytest.raises(HTTPError):
            client.charm_from_local(path, "local-test", "amd64")


def test_local_resources_are_exported_and_required(tmp_path: Path) -> None:
    path = _write_charm(tmp_path / "local-test")
    (path / "metadata.yaml").write_text(
        "name: local-test\ncontainers:\n  api:\n    resource: api-image\n"
        "resources:\n  api-image:\n    type: oci-image\n"
    )
    client = CharmhubClient()
    with pytest.raises(ValueError, match="explicit values: api-image"):
        client.charm_from_local(path, "local-test", "amd64", channel=CharmChannel.model_validate("2/edge"), revision=5)
    spec = SpecFile(
        models=[
            ModelSpec(
                name="test",
                platform="kubernetes",
                juju="3.6.29",
                applications={
                    "target": AppSpec(
                        charm="local-test",
                        local_charm=path,
                        channel="2/edge",
                        revision=5,
                        local_resources={"api-image": "registry.example:5000/test:local"},
                    )
                },
            )
        ]
    )
    solution = BundleBuilder(client).build(spec)
    exported = yaml.safe_load(solution.bundles[0].export())["applications"]["target"]
    assert exported["resources"] == {"api-image": "registry.example:5000/test:local"}
    assert exported["charm"] == str(path)
    assert "revision" not in exported
    with pytest.raises(ValueError, match="Unknown local charm resource"):
        client.charm_from_local(
            path,
            "local-test",
            "amd64",
            channel=CharmChannel.model_validate("2/edge"),
            revision=5,
            resources={"typo": "registry.example/image"},
        )
