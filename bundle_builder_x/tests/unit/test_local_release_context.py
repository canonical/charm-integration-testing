# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from pathlib import Path
from typing import cast

import pytest
from requests import HTTPError, Response

from bundle_builder_x.charm import CharmChannel
from bundle_builder_x.charmhub import CharmhubClient
from bundle_builder_x.charmhub_http import CharmhubHttpClient, RefreshAction, RefreshResponse

from .test_charmhub import _METADATA_REQUIRES, _error_response, _refresh_response_with_charm, _StubOverridesClient
from .test_local_artifact import _artifact


def test_default_channel_validates_overrides_against_local_config(tmp_path: Path) -> None:
    class Store:
        def refresh(self, action: RefreshAction) -> RefreshResponse:
            return _refresh_response_with_charm("local-test", 99, _METADATA_REQUIRES).model_copy(
                update={"effective_channel": "8/stable"}
            )

    client = CharmhubClient(
        http_client=cast(CharmhubHttpClient, Store()),
        overrides_client=_StubOverridesClient({"overrides": [{"configs": {"greeting": ["new"]}}]}),
    )
    local = client.charm_from_local(
        charm_path=_artifact(tmp_path / "local.charm"),
        charm_name="local-test",
        ubuntu_arch="amd64",
        ubuntu_version="24.04",
    )
    assert str(local.channel) == "8/stable"
    assert local.configs["greeting"] == ["new"]
    assert local.source_path == tmp_path / "local.charm"


@pytest.mark.parametrize(("revision", "expected"), [(None, 0), (0, 0), (42, 42)])
def test_explicit_channel_never_queries_store(revision: int | None, expected: int) -> None:
    client = CharmhubClient(http_client=cast(CharmhubHttpClient, object()))
    channel = CharmChannel.model_validate("8.4/edge")
    assert client.resolve_local_release_context("local", "amd64", "24.04", channel, revision) == (channel, expected)


def test_negative_local_revision_fails_before_store_lookup() -> None:
    client = CharmhubClient(http_client=cast(CharmhubHttpClient, object()))
    with pytest.raises(ValueError, match="nonnegative"):
        client.resolve_local_release_context("local", "amd64", "24.04", revision=-1)


@pytest.mark.parametrize("override", [None, "8.4/stable"])
def test_default_channel_reuses_store_resolution(override: str | None) -> None:
    captured: list[RefreshAction] = []
    response = _refresh_response_with_charm("example", 99, _METADATA_REQUIRES).model_copy(
        update={"effective_channel": "8.0/stable"}
    )

    class Store:
        def refresh(self, action: RefreshAction) -> RefreshResponse:
            captured.append(action)
            return response

    client = CharmhubClient(
        http_client=cast(CharmhubHttpClient, Store()),
        overrides_client=_StubOverridesClient({"default_channel": override}),
    )
    channel, resolved_revision = client.resolve_local_release_context("example", "amd64", "24.04", revision=42)
    assert str(channel) == (override or "8.0/stable")
    assert resolved_revision == 42
    if override is not None:
        assert captured == []
        return
    assert len(captured) == 1
    assert captured[0].charm_revision is None
    assert captured[0].charm_channel == override
    assert captured[0].base is not None
    assert captured[0].base.architecture == "amd64"
    assert captured[0].base.channel == "24.04"


@pytest.mark.parametrize("revision", [None, 42])
def test_unknown_charm_name_defaults_to_latest_stable(tmp_path: Path, revision: int | None) -> None:
    class Store:
        def refresh(self, action: RefreshAction) -> RefreshResponse:
            return _error_response("local-test", "name-not-found", "Name not found in the Store")

    client = CharmhubClient(http_client=cast(CharmhubHttpClient, Store()), overrides_client=_StubOverridesClient({}))
    artifact = _artifact(tmp_path / "local.charm")
    local = client.charm_from_local(artifact, "local-test", "amd64", revision=revision)
    assert str(local.channel) == "latest/stable"
    assert local.revision == (revision if revision is not None else 0)
    assert local.source_path == artifact


@pytest.mark.parametrize("code", ["charm-not-found", "access-denied", "internal-server-error", "revision-not-found"])
def test_other_store_errors_do_not_use_fallback(code: str) -> None:
    class Store:
        def refresh(self, action: RefreshAction) -> RefreshResponse:
            return _error_response(
                "example",
                code,
                "Cannot resolve release",
                extra=RefreshResponse.Error.Extra(releases=[]) if code == "revision-not-found" else None,
            )

    client = CharmhubClient(http_client=cast(CharmhubHttpClient, Store()), overrides_client=_StubOverridesClient({}))
    with pytest.raises(ValueError, match="specify --target-channel"):
        client.resolve_local_release_context("example", "arm64", "24.04")


@pytest.mark.parametrize("status", [404, 403, 503])
def test_http_errors_are_not_all_reported_as_missing_channel(status: int) -> None:
    class Store:
        def refresh(self, action: RefreshAction) -> RefreshResponse:
            response = Response()
            response.status_code = status
            raise HTTPError(response=response)

    client = CharmhubClient(http_client=cast(CharmhubHttpClient, Store()), overrides_client=_StubOverridesClient({}))
    if status == 404:
        with pytest.raises(ValueError, match="specify --target-channel"):
            client.resolve_local_release_context("unpublished", "amd64", "24.04")
    else:
        with pytest.raises(HTTPError):
            client.resolve_local_release_context("example", "amd64", "24.04")
