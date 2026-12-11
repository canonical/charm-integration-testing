# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from pathlib import Path
from typing import Any, cast
from zipfile import ZipFile

import pytest
import yaml

from bundle_builder_x import AppSpec, BundleBuilder, CharmChannel, IntegrationSpec, ModelSpec, OverridesClient, SpecFile
from bundle_builder_x.bundle_builder import UncompletableBundleError
from bundle_builder_x.candidate_discovery import CandidateDiscovery
from bundle_builder_x.charmhub import CharmhubClient
from bundle_builder_x.charmhub_http import CharmhubHttpClient
from bundle_builder_x.domain import DomainApplication


def _artifact(
    path: Path, *, bases: list[dict[str, Any]] | None = None, resources: bool = False, name: str = "local-test"
) -> Path:
    metadata = {"name": name, "provides": {"data": {"interface": "test-data", "optional": True}}}
    if resources:
        metadata["resources"] = {"data-file": {"type": "file"}}
    with ZipFile(path, "w") as archive:
        archive.writestr("metadata.yaml", yaml.safe_dump(metadata))
        archive.writestr("config.yaml", "options:\n  greeting:\n    type: string\n    default: hello\n")
        archive.writestr(
            "manifest.yaml",
            yaml.safe_dump(
                {
                    "bases": bases
                    if bases is not None
                    else [{"name": "ubuntu", "channel": "24.04", "architectures": ["amd64"]}]
                }
            ),
        )
    return path


def _client(tmp_path: Path) -> CharmhubClient:
    overrides = tmp_path / "overrides"
    overrides.mkdir(exist_ok=True)
    return CharmhubClient(
        http_client=cast(CharmhubHttpClient, object()), overrides_client=OverridesClient(overrides=overrides)
    )


def _spec(apps: dict[str, AppSpec], integrations: list[IntegrationSpec] | None = None) -> SpecFile:
    return SpecFile(
        models=[
            ModelSpec(
                name="test",
                platform="machine",
                arch="amd64",
                juju="3.6.30",
                applications=apps,
                integrations=integrations or [],
            )
        ]
    )


def test_local_bundle_uses_artifact_metadata_and_exports_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    artifact = _artifact(Path("local.charm"), resources=True)
    resource = tmp_path / "payload.txt"
    resource.write_text("original resource")
    solution = BundleBuilder(_client(tmp_path)).build(
        _spec(
            {
                "target": AppSpec(
                    charm="local-test",
                    local_charm=artifact,
                    channel="8.4/stable",
                    local_resources={"data-file": "./payload.txt"},
                )
            }
        )
    )
    bundle = solution.bundles[0]
    charm = bundle.applications["target"].charm
    assert charm.revision == 0
    assert charm.config_defaults["greeting"] == "hello"
    assert charm.endpoints["data"].interface == "test-data"
    app = yaml.safe_load(bundle.export())["applications"]["target"]
    assert app["charm"] == str(artifact.resolve())
    assert app["base"] == "ubuntu@24.04"
    assert app["resources"] == {"data-file": str(resource)}
    assert "channel" not in app and "revision" not in app
    # Saved bundles must retain the same file when resumed from another directory.
    resume_dir = tmp_path / "resume"
    resume_dir.mkdir()
    (resume_dir / "payload.txt").write_text("different resource")
    monkeypatch.chdir(resume_dir)
    assert Path(app["resources"]["data-file"]).read_text() == "original resource"
    assert bundle.applications["target"].resources == {"data-file": "./payload.txt"}


def test_resources_do_not_leak_between_local_applications(tmp_path: Path) -> None:
    artifact = _artifact(tmp_path / "local.charm", resources=True)
    bundle = (
        BundleBuilder(_client(tmp_path))
        .build(
            _spec(
                {
                    name: AppSpec(
                        charm="local-test",
                        local_charm=artifact,
                        channel="8.4/stable",
                        local_resources={"data-file": value},
                    )
                    for name, value in [("a", "/tmp/a"), ("b", "/tmp/b")]
                }
            )
        )
        .bundles[0]
    )
    assert bundle.applications["a"].resources == {"data-file": "/tmp/a"}
    assert bundle.applications["b"].resources == {"data-file": "/tmp/b"}


@pytest.mark.parametrize("nested", [False, True])
def test_runtime_base_selection(tmp_path: Path, nested: bool) -> None:
    runtime = {"name": "ubuntu", "channel": "22.04", "architectures": ["amd64"]}
    bases = (
        [{"name": "ubuntu", "channel": "24.04", "architectures": ["arm64"], "run-on": [runtime]}]
        if nested
        else [runtime]
    )
    path = _artifact(tmp_path / "local.charm", bases=bases)
    client = _client(tmp_path)
    charm = client.charm_from_local(path, "local-test", "amd64", channel=CharmChannel.model_validate("8/stable"))
    assert charm.ubuntu_version == "22.04"
    with pytest.raises(ValueError, match="no runtime base"):
        client.charm_from_local(path, "local-test", "amd64", ubuntu_version="24.04")


def test_local_application_rejects_store_candidate(tmp_path: Path) -> None:
    path = _artifact(tmp_path / "local.charm")
    local = _client(tmp_path).charm_from_local(
        path, "local-test", "amd64", channel=CharmChannel.model_validate("8/stable")
    )
    application = DomainApplication(charm="local-test", local_charm=path)
    assert application.matches_charm(local)
    assert not application.matches_charm(local.model_copy(update={"source_path": None}))
    assert not DomainApplication(charm="local-test").matches_charm(local)


def test_incompatible_local_peers_are_not_replaced_from_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def reject_discovery(*args: object, **kwargs: object) -> None:
        pytest.fail("Local artifacts must not enter published candidate discovery")

    monkeypatch.setattr(CandidateDiscovery, "candidates", reject_discovery)
    path = tmp_path / "local.charm"
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "metadata.yaml",
            "name: local-test\nrequires:\n  input:\n    interface: test-data\n    optional: true\nprovides:\n  data:\n    interface: test-data\n    optional: true\n",
        )
        archive.writestr("manifest.yaml", "bases:\n- name: ubuntu\n  channel: '24.04'\n  architectures: [amd64]\n")
    client = _client(tmp_path)
    (tmp_path / "overrides" / "local-test.yaml").write_text(
        yaml.safe_dump({"overrides": [{"constraints": ["tracks(charms(endpoint[input])) <= tracks({self})"]}]})
    )
    spec = _spec(
        {
            name: AppSpec(charm="local-test", local_charm=path, channel=channel)
            for name, channel in [("a", "1/stable"), ("b", "2/stable")]
        },
        [IntegrationSpec(application="a", endpoint="input", remote_application="b", remote_endpoint="data")],
    )
    with pytest.raises(UncompletableBundleError):
        BundleBuilder(client).build(spec)


@pytest.mark.parametrize(
    "resources,match", [({}, "explicit values"), ({"typo": "x"}, "Unknown local"), ({"data-file": ""}, "nonempty")]
)
def test_resource_errors_are_reported_before_build(tmp_path: Path, resources: dict[str, str], match: str) -> None:
    path = _artifact(tmp_path / "local.charm", resources=True)
    with pytest.raises(ValueError, match=match):
        _client(tmp_path).charm_from_local(
            path, "local-test", "amd64", channel=CharmChannel.model_validate("8/stable"), resources=resources
        )


def test_invalid_artifact_and_name(tmp_path: Path) -> None:
    client = _client(tmp_path)
    path = tmp_path / "local.charm"
    path.write_text("not a zip")
    with pytest.raises(ValueError, match="Invalid local charm"):
        client.charm_from_local(path, "local-test", "amd64")
    _artifact(path, name="different")
    with pytest.raises(ValueError, match="metadata name"):
        client.charm_from_local(path, "local-test", "amd64")
