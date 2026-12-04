# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from pathlib import Path
from typing import cast

import pytest
from pydantic.dataclasses import dataclass

from bundle_builder_x import CharmReleaseNotFoundException, UnexpectedStoreResponseError
from bundle_builder_x.bundle_builder import BundleBuilder, UncompletableBundleError
from bundle_builder_x.bundle_diagnostics import ApplicationReleaseDiagnostic
from bundle_builder_x.candidate_discovery import CandidateDiscovery, ReleaseRequirements
from bundle_builder_x.charm import CharmChannel, EndpointScope, EndpointType
from bundle_builder_x.charmhub import CharmhubClient
from bundle_builder_x.charmhub_http import (
    CharmConfigSchema,
    CharmhubBase,
    CharmhubHttpClient,
    CharmMetadata,
    FindResponse,
    IncompleteCharmInfoException,
    InfoResponse,
    RefreshAction,
    RefreshResponse,
    UnparsableCharmException,
)
from bundle_builder_x.constraints_dsl import parse_constraint
from bundle_builder_x.domain import Domain, DomainApplication, DomainModel, ModelRef, add_charm_to_domain
from bundle_builder_x.dsl_lowering import LoweringContext, lower
from bundle_builder_x.juju_version import JujuVersion
from bundle_builder_x.overrides import CharmGlobalOverrides, OverridesClient
from bundle_builder_x.release_errors import AssumesMismatchError
from bundle_builder_x.spec import AppSpec, ModelSpec, SpecFile

# ---------------------------------------------------------------------------
# Stubs
# ---------------------------------------------------------------------------


class _NullHttpClient:
    """Base stub that raises NotImplementedError for all HTTP methods."""

    def refresh(self, action: RefreshAction) -> RefreshResponse:
        raise NotImplementedError

    def find(self, provides: str | None = None, requires: str | None = None) -> list[FindResponse]:
        raise NotImplementedError

    def info(self, charm: str) -> InfoResponse:
        raise NotImplementedError


def _make_client(http: _NullHttpClient) -> CharmhubClient:
    """Wrap a stub in a CharmhubClient without triggering mypy override errors."""
    return CharmhubClient(http_client=cast(CharmhubHttpClient, http))


class _StubOverridesClient(OverridesClient):
    """OverridesClient that returns a fixed CharmGlobalOverrides for any charm."""

    def __init__(self, raw: dict[str, object]) -> None:
        super().__init__()
        self._overrides = CharmGlobalOverrides(**raw)

    def _get_charm_global_overrides(self, charm: str) -> CharmGlobalOverrides:  # type: ignore[override]
        return self._overrides


def _client(raw: dict[str, object]) -> CharmhubClient:
    return CharmhubClient(overrides_client=_StubOverridesClient(raw))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ok_response(name: str = "ceph-mon") -> RefreshResponse:
    return RefreshResponse(name=name)


def _error_response(
    name: str,
    code: str,
    message: str,
    extra: RefreshResponse.Error.Extra | None = None,
) -> RefreshResponse:
    return RefreshResponse(
        name=name,
        error=RefreshResponse.Error(code=code, message=message, extra=extra),
    )


def _info_response_with_channels(*track_risk_pairs: tuple[str, str]) -> InfoResponse:
    """Build an InfoResponse whose channel_map contains the given (track, risk) pairs."""
    entries = [
        InfoResponse.ChannelMapEntry(
            channel=InfoResponse.ChannelMapEntry.Channel(
                name=f"{t}/{r}",
                track=t,
                risk=r,
                base=CharmhubBase(name="ubuntu", channel="22.04", architecture="amd64"),
            )
        )
        for t, r in track_risk_pairs
    ]
    return InfoResponse(channel_map=entries)


class _StubHttpClient(CharmhubHttpClient):
    def __init__(self, info_response: InfoResponse) -> None:
        self._response = info_response

    def info(self, charm: str, include_channel_map: bool = False) -> InfoResponse:  # type: ignore[override]
        return self._response


_CHANNEL = CharmChannel(track="latest", risk="stable", branch="")
_UBUNTU_VERSION = "22.04"
_METADATA_REQUIRES = CharmMetadata(requires={"db": CharmMetadata.Endpoint(interface="pgsql")})
_METADATA_PROVIDES = CharmMetadata(provides={"web": CharmMetadata.Endpoint(interface="http")})
_METADATA_WITH_CONTAINERS = CharmMetadata(containers={"app": {"resource": "app-image"}})
_METADATA_WITH_LEGACY_KUBERNETES_SERIES = CharmMetadata(series=["kubernetes"])
_METADATA_WITH_K8S_API_ASSUMES = CharmMetadata(assumes=["k8s-api"])
_METADATA_WITH_K8S_API_IN_ANY_OF_ASSUMES = CharmMetadata(assumes=[{"any-of": ["k8s-api", "juju >= 3.0"]}])
_METADATA_WITH_K8S_API_REQUIRED_BY_ANY_OF = CharmMetadata(
    assumes=[{"any-of": ["k8s-api", {"all-of": ["k8s-api", "juju >= 3.0"]}]}]
)
_EMPTY_CONFIG = CharmConfigSchema()


def _refresh_response_with_charm(
    name: str, revision: int, metadata: CharmMetadata, bases: list[CharmhubBase] | None = None
) -> RefreshResponse:
    """Build a successful RefreshResponse carrying charm metadata.

    Bypasses the metadata-yaml/config-yaml string parsing (used to decode the real
    Charmhub API response) via model_construct, since the fields here are already the
    typed values that parsing would produce.
    """
    charm = RefreshResponse.Charm.model_construct(
        bases=bases, revision=revision, metadata=metadata, config=_EMPTY_CONFIG
    )
    return RefreshResponse.model_construct(name=name, charm=charm, effective_channel=None, error=None)


def _aodh_client_with_raw_overrides(raw_overrides: dict[str, object]) -> CharmhubClient:
    """Build a CharmhubClient stubbed to refresh a fixed "aodh" charm with the given overrides."""
    response = _refresh_response_with_charm("aodh", revision=5, metadata=_METADATA_REQUIRES)

    class _StubClient(_NullHttpClient):
        def refresh(self, action: RefreshAction) -> RefreshResponse:
            return response

    return CharmhubClient(
        http_client=cast(CharmhubHttpClient, _StubClient()),
        overrides_client=_StubOverridesClient(raw_overrides),
    )


class TestCharmhubClient:
    class TestBuildCharmHa:
        def test_build_charm_uses_ha_defaults(self) -> None:
            client = _client({})

            charm = client._build_charm(
                charm_name="ceph-mon",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version=_UBUNTU_VERSION,
                ubuntu_arch="amd64",
                metadata=_METADATA_REQUIRES,
                config_schema=_EMPTY_CONFIG,
            )

            assert charm.ha_units == 3
            assert charm.scale_down is True

        def test_build_charm_populates_release_specific_ha_overrides(self) -> None:
            client = _client(
                {
                    "overrides": [
                        {
                            "criteria": [{"track": "latest", "ubuntu_version": _UBUNTU_VERSION}],
                            "ha_units": 5,
                            "scale_down": False,
                        }
                    ]
                }
            )

            charm = client._build_charm(
                charm_name="ceph-mon",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version=_UBUNTU_VERSION,
                ubuntu_arch="amd64",
                metadata=_METADATA_REQUIRES,
                config_schema=_EMPTY_CONFIG,
            )

            assert charm.ha_units == 5
            assert charm.scale_down is False

    # ---------------------------------------------------------------------------
    # TestBuildCharmPlatforms
    # ---------------------------------------------------------------------------

    class TestBuildCharmPlatforms:
        """Charm.platforms is sourced from overrides at build time when present, and
        otherwise falls back to the charm's own metadata (mirrors _get_charm_assumes),
        rather than each call site re-querying the overrides client.
        """

        def test_build_charm_populates_platforms_from_overrides(self) -> None:
            # GIVEN an overrides client that restricts a charm to specific platforms
            client = _client({"platforms": ["kubernetes"]})

            # WHEN building a Charm from store metadata
            charm = client._build_charm(
                charm_name="ceph-mon",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=_METADATA_REQUIRES,
                config_schema=_EMPTY_CONFIG,
            )

            # THEN the charm carries the overridden platforms, not the metadata-derived ones
            assert charm.platforms == ["kubernetes"]

        @pytest.mark.parametrize("substrate", ["k8s-api", "lxd-api", "o7k-api"])
        def test_override_and_explicit_assumptions_are_reported(self, substrate: str) -> None:
            client = _client({"platforms": ["machine", "kubernetes"], "overrides": [{"assumes": ["s3-api"]}]})
            charm = client._build_charm(
                charm_name="storage",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=_METADATA_REQUIRES,
                config_schema=_EMPTY_CONFIG,
            )
            features = frozenset({substrate, "s3-api"})

            assert charm.assumes.required_features(JujuVersion.parse("3.6.0"), features) == features
            assert not charm.assumes.satisfied_by(JujuVersion.parse("3.6.0"), frozenset({substrate}))

        def test_build_charm_falls_back_to_machine_without_overrides_or_containers(self) -> None:
            # GIVEN an overrides client with no platform override for the charm, and metadata
            # with no `containers` block (a machine charm)
            client = _client({})

            # WHEN building a Charm from store metadata
            charm = client._build_charm(
                charm_name="ceph-mon",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=_METADATA_REQUIRES,
                config_schema=_EMPTY_CONFIG,
            )

            # THEN the charm falls back to the machine platform
            assert charm.platforms == ["machine"]

        def test_build_charm_falls_back_to_kubernetes_when_metadata_has_containers(self) -> None:
            # GIVEN an overrides client with no platform override for the charm, and metadata
            # with a `containers` block (a Kubernetes sidecar charm)
            client = _client({})

            # WHEN building a Charm from store metadata
            charm = client._build_charm(
                charm_name="ceph-mon",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=_METADATA_WITH_CONTAINERS,
                config_schema=_EMPTY_CONFIG,
            )

            # THEN the charm falls back to the kubernetes platform
            assert charm.platforms == ["kubernetes"]

        def test_build_charm_falls_back_to_kubernetes_for_unconditional_k8s_api_assumes(self) -> None:
            # GIVEN an overrides client with no platform override for the charm, and metadata
            # with no `containers` block but an unconditional `assumes: [k8s-api]` (e.g.
            # nginx-ingress-integrator, which only talks to the Kubernetes API and hosts no
            # workload container of its own)
            client = _client({})

            # WHEN building a Charm from store metadata
            charm = client._build_charm(
                charm_name="nginx-ingress-integrator",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=_METADATA_WITH_K8S_API_ASSUMES,
                config_schema=_EMPTY_CONFIG,
            )

            # THEN the charm falls back to the kubernetes platform
            assert charm.platforms == ["kubernetes"]

        def test_build_charm_uses_assumes_overrides_for_platform_inference(self) -> None:
            # GIVEN metadata with no kubernetes hints, plus a channel-scoped override that
            # requires k8s-api unconditionally
            client = _client(
                {"overrides": [{"criteria": [{"track": "latest", "risk": "stable"}], "assumes": ["k8s-api"]}]}
            )

            # WHEN building a Charm from store metadata
            charm = client._build_charm(
                charm_name="nginx-ingress-integrator",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=_METADATA_REQUIRES,
                config_schema=_EMPTY_CONFIG,
            )

            # THEN the override-aware assumes also drive the inferred platform
            assert charm.platforms == ["kubernetes"]

        def test_build_charm_ignores_k8s_api_named_only_in_an_any_of_assumes_branch(self) -> None:
            # GIVEN metadata whose assumes only mentions k8s-api as one alternative inside an
            # any-of branch (so it is not unconditionally required)
            client = _client({})

            # WHEN building a Charm from store metadata
            charm = client._build_charm(
                charm_name="ceph-mon",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=_METADATA_WITH_K8S_API_IN_ANY_OF_ASSUMES,
                config_schema=_EMPTY_CONFIG,
            )

            # THEN the charm falls back to the machine platform
            assert charm.platforms == ["machine"]

        def test_build_charm_treats_any_of_as_unconditional_when_every_branch_requires_k8s_api(self) -> None:
            # GIVEN metadata whose any-of alternatives all still require k8s-api
            client = _client({})

            # WHEN building a Charm from store metadata
            charm = client._build_charm(
                charm_name="nginx-ingress-integrator",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=_METADATA_WITH_K8S_API_REQUIRED_BY_ANY_OF,
                config_schema=_EMPTY_CONFIG,
            )

            # THEN the charm falls back to the kubernetes platform
            assert charm.platforms == ["kubernetes"]

        def test_build_charm_falls_back_to_kubernetes_for_legacy_series_metadata(self) -> None:
            # GIVEN an overrides client with no platform override for the charm, and metadata
            # from a legacy (pre-Charmcraft) charm that predates the `containers` block and
            # instead marks itself as Kubernetes via `series: [kubernetes]`
            client = _client({})

            # WHEN building a Charm from store metadata
            charm = client._build_charm(
                charm_name="minio",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=_METADATA_WITH_LEGACY_KUBERNETES_SERIES,
                config_schema=_EMPTY_CONFIG,
            )

            # THEN the charm falls back to the kubernetes platform
            assert charm.platforms == ["kubernetes"]

    # ---------------------------------------------------------------------------
    # TestEnsureCompatibility
    # ---------------------------------------------------------------------------

    class TestEnsureCompatibility:
        """Check implicit substrate assumptions against the role's features."""

        @pytest.mark.parametrize(
            ("metadata", "substrate", "compatible"),
            [
                (_METADATA_WITH_CONTAINERS, "k8s-api", True),
                (_METADATA_WITH_CONTAINERS, "lxd-api", False),
                (_METADATA_WITH_LEGACY_KUBERNETES_SERIES, "o7k-api", False),
                (_METADATA_REQUIRES, "k8s-api", False),
                (_METADATA_REQUIRES, "lxd-api", True),
                (_METADATA_REQUIRES, "o7k-api", True),
            ],
        )
        def test_metadata_substrate_requirements(
            self, metadata: CharmMetadata, substrate: str, compatible: bool
        ) -> None:
            client = _client({})
            charm = client._build_charm(
                charm_name="ceph-mon",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=metadata,
                config_schema=_EMPTY_CONFIG,
            )
            features = frozenset({substrate, "juju"})
            if compatible:
                assert client._ensure_compatibility(charm, juju_version=None, features=features) is charm
            else:
                with pytest.raises(AssumesMismatchError):
                    client._ensure_compatibility(charm, juju_version=None, features=features)

        @pytest.mark.parametrize("features", [None, frozenset()])
        def test_rejects_missing_environment_features(self, features: frozenset[str] | None) -> None:
            client = _client({})
            charm = client._build_charm(
                charm_name="ceph-mon",
                channel=_CHANNEL,
                revision=1,
                ubuntu_version="22.04",
                ubuntu_arch="amd64",
                metadata=_METADATA_REQUIRES,
                config_schema=_EMPTY_CONFIG,
            )

            with pytest.raises(ValueError, match="non-empty features"):
                client._ensure_compatibility(charm, juju_version=JujuVersion.parse("3.6.0"), features=features)

    # ---------------------------------------------------------------------------
    # TestCharmFromStoreDefaultChannelOverride
    # ---------------------------------------------------------------------------

    class TestCharmFromStoreDefaultChannelOverride:
        def test_uses_default_channel_when_no_channel_is_requested(self) -> None:
            # GIVEN a default channel override and a stub that captures refresh actions
            captured: list[RefreshAction] = []
            response = _refresh_response_with_charm("istio-ingress-k8s", revision=5, metadata=_METADATA_REQUIRES)

            class _StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    captured.append(action)
                    return response

            client = CharmhubClient(
                http_client=cast(CharmhubHttpClient, _StubClient()),
                overrides_client=_StubOverridesClient({"default_channel": "2.5/stable"}),
            )

            # WHEN fetching without an explicit track, risk, or revision
            charm = client.charm_metadata_from_store(
                charm_name="istio-ingress-k8s",
                ubuntu_arch="amd64",
                ubuntu_version="24.04",
            )

            # THEN Charmhub is queried using and returns the configured default channel
            assert len(captured) == 1
            assert captured[0].charm_channel == "2.5/stable"
            assert charm.channel == CharmChannel(track="2.5", risk="stable", branch="")

        def test_explicit_channel_takes_precedence_over_default_channel(self) -> None:
            # GIVEN a charm with a 2.5/stable default-channel override
            captured: list[RefreshAction] = []
            response = _refresh_response_with_charm("istio-ingress-k8s", revision=5, metadata=_METADATA_REQUIRES)

            class _StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    captured.append(action)
                    return response

            client = CharmhubClient(
                http_client=cast(CharmhubHttpClient, _StubClient()),
                overrides_client=_StubOverridesClient({"default_channel": "2.5/stable"}),
            )

            # WHEN fetching the charm with an explicit channel
            charm = client.charm_metadata_from_store(
                charm_name="istio-ingress-k8s",
                ubuntu_arch="amd64",
                ubuntu_version="24.04",
                charm_track="2.16",
                charm_risk="stable",
            )

            # THEN the explicitly requested channel is used
            assert len(captured) == 1
            assert captured[0].charm_channel == "2.16/stable"
            assert charm.channel == CharmChannel(track="2.16", risk="stable", branch="")

    # ---------------------------------------------------------------------------
    # TestCharmFromStorePlatformOverrides
    # ---------------------------------------------------------------------------

    class TestCharmFromStorePlatformOverrides:
        """Platform-override enforcement in _ensure_compatibility() is exercised through
        charm_from_store() end-to-end, not just by calling _ensure_compatibility directly
        with a hand-built Charm (see TestEnsureCompatibility above).
        """

        def _client_and_stub(
            self, raw_overrides: dict[str, object], bases: list[CharmhubBase] | None = None
        ) -> CharmhubClient:
            response = _refresh_response_with_charm("ceph-mon", revision=5, metadata=_METADATA_REQUIRES, bases=bases)

            class _StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    return response

            return CharmhubClient(
                http_client=cast(CharmhubHttpClient, _StubClient()),
                overrides_client=_StubOverridesClient(raw_overrides),
            )

        def test_raises_when_overrides_disallow_the_requested_platform(self) -> None:
            # GIVEN an overrides client restricting the charm to kubernetes only
            client = self._client_and_stub({"platforms": ["kubernetes"]})

            # WHEN fetching the charm for the machine platform, which the overrides disallow
            # THEN CharmReleaseNotFoundException is raised
            with pytest.raises(CharmReleaseNotFoundException):
                client.charm_from_store(
                    charm_name="ceph-mon",
                    ubuntu_version="22.04",
                    charm_track="latest",
                    charm_risk="stable",
                    features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
                )

        def test_metadata_lookup_does_not_apply_environment_compatibility(self) -> None:
            client = self._client_and_stub(
                {"platforms": ["kubernetes"], "overrides": [{"assumes": ["unsupported-test"]}]},
                bases=[CharmhubBase(channel="22.04", architecture="amd64")],
            )
            charm = client.charm_metadata_from_store(
                "ceph-mon",
                "amd64",
                charm_track="latest",
                charm_risk="stable",
                charm_revision=5,
                ubuntu_version="22.04",
            )
            assert charm.revision == 5
            with pytest.raises(AssumesMismatchError):
                client.charm_from_store(
                    "ceph-mon",
                    frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
                    charm_track="latest",
                    charm_risk="stable",
                    charm_revision=5,
                    ubuntu_version="22.04",
                )

        def test_passes_when_overrides_allow_the_requested_platform(self) -> None:
            # GIVEN an overrides client that allows the machine platform
            client = self._client_and_stub({"platforms": ["machine"]})

            # WHEN fetching the charm for the machine platform
            charm = client.charm_from_store(
                charm_name="ceph-mon",
                ubuntu_version="22.04",
                charm_track="latest",
                charm_risk="stable",
                features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
            )

            # THEN it succeeds and carries the overridden platform
            assert charm.platforms == ["machine"]

        def test_preserves_release_selectors(self) -> None:
            # GIVEN a client called with release selectors
            client = self._client_and_stub(
                {"platforms": ["machine"]},
                bases=[CharmhubBase(channel="22.04", architecture="amd64")],
            )

            # WHEN resolving a charm with positional revision and base arguments
            charm = client.charm_from_store(
                "ceph-mon",
                frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
                "latest",
                "stable",
                5,
                "22.04",
            )

            # THEN those arguments still select the requested revision and base
            assert charm.revision == 5
            assert charm.ubuntu_version == "22.04"

        def test_passes_when_no_platform_overrides_exist(self) -> None:
            # GIVEN an overrides client with no platform override, and metadata for a
            # machine charm (no `containers` block)
            client = self._client_and_stub({})

            # WHEN fetching the charm for the machine platform, which the metadata-derived
            # platform satisfies
            charm = client.charm_from_store(
                charm_name="ceph-mon",
                ubuntu_version="22.04",
                charm_track="latest",
                charm_risk="stable",
                features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
            )

            # THEN it succeeds
            assert charm.platforms == ["machine"]

        def test_preserves_requested_channel_branch(self) -> None:
            # GIVEN a charm requested from a channel branch
            client = self._client_and_stub({"platforms": ["machine"]})

            # WHEN fetching the charm with the branch included
            charm = client.charm_from_store(
                charm_name="ceph-mon",
                ubuntu_version="22.04",
                charm_track="latest",
                charm_risk="stable",
                charm_branch="candidate-build",
                features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
            )

            # THEN the resolved charm retains that branch
            assert charm.channel.branch == "candidate-build"

        def test_preserves_branch_on_trackless_channel(self) -> None:
            # GIVEN a charm requested from a trackless channel branch
            client = self._client_and_stub({"platforms": ["machine"]})

            # WHEN fetching the charm with only risk and branch
            charm = client.charm_from_store(
                charm_name="ceph-mon",
                ubuntu_version="22.04",
                charm_risk="stable",
                charm_branch="feature",
                features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
            )

            # THEN the resolved charm retains the trackless channel branch
            assert str(charm.channel) == "stable/feature"

        def test_preserves_trackless_channel_during_revision_compatibility_lookup(self) -> None:
            # GIVEN a revision pinned to a trackless channel branch
            client = self._client_and_stub(
                {"platforms": ["machine"]},
                bases=[CharmhubBase(channel="22.04", architecture="amd64")],
            )

            # WHEN validating the revision against that exact channel and base
            charm = client.charm_from_store(
                charm_name="ceph-mon",
                charm_track=None,
                charm_risk="stable",
                charm_branch="feature",
                charm_revision=5,
                ubuntu_version="22.04",
                features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
            )

            # THEN the trackless channel remains unqualified by a synthetic latest track
            assert charm.channel.track == ""
            assert str(charm.channel) == "stable/feature"

    # ---------------------------------------------------------------------------
    # TestBundleBuilderPlatformMismatch
    # ---------------------------------------------------------------------------

    class TestBundleBuilderPlatformMismatch:
        """End-to-end check that ``BundleBuilder.build()`` reports a charm/model platform
        mismatch (see TestCharmFromStorePlatformOverrides above) through the canonical bundle
        error with its typed release rejection.
        """

        def test_bundle_builder_reports_platform_mismatch_as_application_release_diagnostic(self) -> None:
            # GIVEN a charm restricted to Kubernetes placed on a machine model
            charmhub_client = _aodh_client_with_raw_overrides({"platforms": ["kubernetes"]})
            builder = BundleBuilder(charmhub_client=charmhub_client)
            spec = SpecFile(
                models=[
                    ModelSpec(
                        name="m",
                        features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
                        applications={"neighbor": AppSpec(charm="aodh", base="22.04", channel="latest/stable")},
                    )
                ]
            )

            # WHEN building the bundle
            # THEN the canonical bundle error retains the precise release rejection
            with pytest.raises(UncompletableBundleError, match="feature=k8s-api") as exc_info:
                builder.build(spec)
            assert len(exc_info.value.diagnostics) == 1
            failure = exc_info.value.diagnostics[0]
            assert isinstance(failure, ApplicationReleaseDiagnostic)
            assert failure.application == "neighbor"
            assert isinstance(failure.error, AssumesMismatchError)
            assert "any-of(feature=k8s-api)" in failure.error.unmet_requirements

    # ---------------------------------------------------------------------------
    # TestAssumesUnsupportedFeatureOverride
    # ---------------------------------------------------------------------------

    class TestAssumesUnsupportedFeatureOverride:
        """A charm can be marked as unsupported by our testing infrastructure by adding an
        ``unsupported-*`` sentinel feature (e.g. ``unsupported-openstack``,
        ``unsupported-obsolete``) to its ``assumes`` override. Since
        environments do not offer such sentinel features, the charm cannot satisfy that entry and
        ``charm_from_store()`` always raises ``CharmReleaseNotFoundException`` for it -
        immediately and clearly when it's requested directly, and silently (caught by
        callers such as ``BundleBuilder._get_charms_for_endpoint``) when only considered as
        a candidate neighbor. This replaces ad hoc delisting-filter exemptions (see #813).
        Every charm untestable by our infrastructure declares such a sentinel in each of
        its criteria blocks, whether or not it is also delisted (``listed: false``).
        """

        def _client_with_assumes_override(self, feature: str) -> CharmhubClient:
            return _aodh_client_with_raw_overrides(
                {"listed": False, "platforms": ["machine", "kubernetes"], "overrides": [{"assumes": [feature]}]}
            )

        @pytest.mark.parametrize("risk", ["stable", None], ids=["channel", "track"])
        def test_explicit_features_are_used_for_assumes(self, risk: str | None) -> None:
            client = self._client_with_assumes_override("s3-api")

            with pytest.raises(CharmReleaseNotFoundException):
                client.charm_from_store(
                    charm_name="aodh",
                    ubuntu_version="22.04",
                    charm_track="latest",
                    charm_risk=risk,
                    features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
                )

            charm = client.charm_from_store(
                charm_name="aodh",
                ubuntu_version="22.04",
                charm_track="latest",
                charm_risk=risk,
                features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0", "s3-api"}),
            )
            assert charm.name == "aodh"

        def test_juju_version_is_read_from_features(self) -> None:
            client = self._client_with_assumes_override("juju >= 4.0")
            with pytest.raises(AssumesMismatchError):
                client.charm_from_store(
                    "aodh",
                    frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
                    charm_track="latest",
                    charm_risk="stable",
                    ubuntu_version="22.04",
                )
            charm = client.charm_from_store(
                "aodh",
                frozenset({"lxd-api", "arch=amd64", "juju=4.0.0"}),
                charm_track="latest",
                charm_risk="stable",
                ubuntu_version="22.04",
            )
            assert charm.name == "aodh"

        @pytest.mark.parametrize("platform", ["machine", "kubernetes"])
        def test_charm_from_store_raises_for_sentinel_unsupported_feature(self, platform: str) -> None:
            # GIVEN a charm whose assumes override declares a sentinel feature (e.g.
            # unsupported-openstack, unsupported-obsolete) that is never provided by our
            # testing infrastructure
            client = self._client_with_assumes_override("unsupported-openstack")

            # WHEN fetching the charm directly (as a bundle-builder spec would for its own
            # test target), for either platform
            # THEN CharmReleaseNotFoundException is raised with a message identifying the
            # unmet assumes constraint, rather than the charm silently building and later
            # failing deep inside relation resolution
            with pytest.raises(AssumesMismatchError, match="assumes constraints") as exc_info:
                client.charm_from_store(
                    charm_name="aodh",
                    ubuntu_version="22.04",
                    charm_track="latest",
                    charm_risk="stable",
                    features=frozenset(
                        {"k8s-api" if platform == "kubernetes" else "lxd-api", "arch=amd64", "juju=3.6.0"}
                    ),
                )
            assert exc_info.value.unmet_requirements == ("feature=unsupported-openstack",)

        def test_charm_from_store_succeeds_without_the_sentinel_feature(self) -> None:
            # GIVEN a charm with no assumes override at all
            client = _aodh_client_with_raw_overrides({})

            # WHEN fetching the charm for the machine platform
            charm = client.charm_from_store(
                charm_name="aodh",
                ubuntu_version="22.04",
                charm_track="latest",
                charm_risk="stable",
                features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
            )

            # THEN it succeeds normally
            assert charm.name == "aodh"

        def test_bundle_builder_fails_for_charm_with_unsupported_sentinel_requested_directly(self) -> None:
            """End-to-end check that ``BundleBuilder.build()`` fails with a clear
            ``UncompletableBundleError`` when a spec directly requests an application
            backed by a charm marked unsupported via a sentinel ``assumes`` feature.

            The application-charm lookup in ``BundleBuilder._get_charm_for_application()``
            can raise ``CharmReleaseNotFoundException`` (e.g. no release satisfies the
            sentinel feature). ``_handle_failed_assertion`` catches that and attaches the
            typed rejection to the canonical ``UncompletableBundleError`` while retaining
            the unresolved application diagnostic.
            """
            # GIVEN a real CharmhubClient (stubbed HTTP/overrides) where "aodh" is marked
            # unsupported via a sentinel feature, wired into a real BundleBuilder
            charmhub_client = self._client_with_assumes_override("unsupported-openstack")
            builder = BundleBuilder(charmhub_client=charmhub_client)

            # AND a spec that requests "aodh" directly as an application
            spec = SpecFile(
                models=[
                    ModelSpec(
                        name="m",
                        features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
                        applications={"aodh": AppSpec(charm="aodh", base="22.04", channel="latest/stable")},
                    )
                ]
            )

            # WHEN building the bundle
            # THEN UncompletableBundleError propagates out of build(), identifying the
            # precise release rejection instead of a raw CharmReleaseNotFoundException
            with pytest.raises(UncompletableBundleError, match="aodh") as exc_info:
                builder.build(spec)
            assert len(exc_info.value.diagnostics) == 1
            diagnostic = exc_info.value.diagnostics[0]
            assert isinstance(diagnostic, ApplicationReleaseDiagnostic)
            assert diagnostic.charm_name == "aodh"
            assert isinstance(diagnostic.error, AssumesMismatchError)

    # ---------------------------------------------------------------------------
    # TestChannelSupportsUbuntuVersion
    # ---------------------------------------------------------------------------

    class TestChannelSupportsUbuntuVersion:
        @dataclass
        class Params:
            label: str
            response: RefreshResponse
            expected: bool

        test_cases = [
            Params(
                label="returns_true_when_no_error",
                response=_ok_response(),
                expected=True,
            ),
            Params(
                label="returns_false_on_revision_not_found",
                response=_error_response("ceph-mon", "revision-not-found", "revision not found"),
                expected=False,
            ),
            Params(
                label="returns_false_on_invalid_charm_base",
                response=_error_response("ceph-mon", "invalid-charm-base", "invalid base"),
                expected=False,
            ),
        ]

        @pytest.mark.parametrize("params", test_cases, ids=[p.label for p in test_cases])
        def test_return_value(self, params: Params) -> None:
            # GIVEN a stub http client returning the configured response
            class _StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    return params.response

            client = _make_client(_StubClient())

            # WHEN checking if the channel supports an ubuntu version
            result = client._channel_supports_ubuntu_version(
                charm_name="ceph-mon",
                ubuntu_arch="amd64",
                ubuntu_version="24.04",
                charm_channel=CharmChannel(track="latest", risk="stable", branch=""),
            )

            # THEN the result matches expected
            assert result == params.expected

        def test_passes_correct_action(self) -> None:
            # GIVEN a stub http client that captures the refresh action
            captured: list[RefreshAction] = []

            class _StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    captured.append(action)
                    return _ok_response()

            client = _make_client(_StubClient())
            channel = CharmChannel(track="tentacle", risk="edge", branch="")

            # WHEN calling _channel_supports_ubuntu_version
            client._channel_supports_ubuntu_version(
                charm_name="ceph-mon",
                ubuntu_arch="amd64",
                ubuntu_version="26.04",
                charm_channel=channel,
            )

            # THEN refresh is called with the channel string and the requested base
            assert len(captured) == 1
            assert captured[0] == RefreshAction(
                charm_name="ceph-mon",
                charm_channel="tentacle/edge",
                base=CharmhubBase(channel="26.04", architecture="amd64"),
            )

    # ---------------------------------------------------------------------------
    # TestGetRevisionRefreshInfo
    # ---------------------------------------------------------------------------

    class TestGetRevisionRefreshInfo:
        def test_returns_response_when_no_error(self) -> None:
            # GIVEN a stub that returns a valid response
            expected = _ok_response()

            class _StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    return expected

            client = _make_client(_StubClient())

            # WHEN getting refresh info for a revision
            result = client._get_revision_refresh_info("ceph-mon", 519)

            # THEN the response is returned unchanged
            assert result == expected

        def test_raises_on_error(self) -> None:
            # GIVEN a stub that returns an error response
            class _StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    return _error_response("ceph-mon", "revision-not-found", "revision 519 not found")

            client = _make_client(_StubClient())

            # WHEN getting refresh info for a revision that does not exist
            # THEN CharmReleaseNotFoundException is raised
            with pytest.raises(CharmReleaseNotFoundException, match="519"):
                client._get_revision_refresh_info("ceph-mon", 519)

        def test_passes_correct_action(self) -> None:
            # GIVEN a stub that captures the refresh action
            captured: list[RefreshAction] = []

            class _StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    captured.append(action)
                    return _ok_response()

            client = _make_client(_StubClient())

            # WHEN getting refresh info for a revision
            client._get_revision_refresh_info("ceph-mon", 519)

            # THEN refresh is called with just the revision and always_include_base=True,
            # and no channel or base filter
            assert len(captured) == 1
            assert captured[0] == RefreshAction(
                charm_name="ceph-mon",
                charm_revision=519,
                always_include_base=True,
            )

    # ---------------------------------------------------------------------------
    # TestGetUbuntuVersionFromBases
    # ---------------------------------------------------------------------------

    class TestGetUbuntuVersionFromBases:
        @dataclass
        class Params:
            label: str
            bases: list[CharmhubBase]
            ubuntu_arch: str
            ubuntu_version: str | None
            expected_version: str | None
            raises: type[Exception] | None = None

        test_cases = [
            Params(
                label="provided_version_matches_base",
                bases=[CharmhubBase(channel="24.04", architecture="amd64")],
                ubuntu_arch="amd64",
                ubuntu_version="24.04",
                expected_version="24.04",
            ),
            Params(
                label="provided_version_not_in_bases_raises",
                bases=[CharmhubBase(channel="24.04", architecture="amd64")],
                ubuntu_arch="amd64",
                ubuntu_version="26.04",
                expected_version=None,
                raises=CharmReleaseNotFoundException,
            ),
            Params(
                label="provided_version_wrong_arch_raises",
                bases=[CharmhubBase(channel="24.04", architecture="arm64")],
                ubuntu_arch="amd64",
                ubuntu_version="24.04",
                expected_version=None,
                raises=CharmReleaseNotFoundException,
            ),
            Params(
                label="no_version_returns_first_matching_arch",
                bases=[
                    CharmhubBase(channel="22.04", architecture="arm64"),
                    CharmhubBase(channel="24.04", architecture="amd64"),
                    CharmhubBase(channel="26.04", architecture="amd64"),
                ],
                ubuntu_arch="amd64",
                ubuntu_version=None,
                expected_version="24.04",
            ),
            Params(
                label="no_version_no_matching_arch_raises",
                bases=[CharmhubBase(channel="24.04", architecture="arm64")],
                ubuntu_arch="amd64",
                ubuntu_version=None,
                expected_version=None,
                raises=CharmReleaseNotFoundException,
            ),
            Params(
                label="no_version_empty_bases_raises",
                bases=[],
                ubuntu_arch="amd64",
                ubuntu_version=None,
                expected_version=None,
                raises=CharmReleaseNotFoundException,
            ),
        ]

        @pytest.mark.parametrize("params", test_cases, ids=[p.label for p in test_cases])
        def test(self, params: Params) -> None:
            client = _make_client(_NullHttpClient())

            # WHEN calling _get_ubuntu_version_from_bases
            if params.raises is not None:
                # THEN the expected exception is raised
                with pytest.raises(params.raises):
                    client._get_ubuntu_version_from_bases(
                        params.bases, params.ubuntu_arch, "ceph-mon", 519, params.ubuntu_version
                    )
            else:
                result = client._get_ubuntu_version_from_bases(
                    params.bases, params.ubuntu_arch, "ceph-mon", 519, params.ubuntu_version
                )
                assert result == params.expected_version

    # ---------------------------------------------------------------------------
    # TestDefaultUbuntuVersion
    # ---------------------------------------------------------------------------

    class TestDefaultUbuntuVersion:
        @pytest.mark.parametrize(
            ("response", "error_code"),
            [
                (_ok_response(), None),
                (_error_response("ceph-mon", "some-other-error", "unexpected"), "some-other-error"),
            ],
            ids=["missing-error", "unexpected-error-code"],
        )
        def test_unexpected_store_response_is_not_a_release_rejection(
            self, response: RefreshResponse, error_code: str | None
        ) -> None:
            class StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    return response

            client = _make_client(StubClient())
            with pytest.raises(UnexpectedStoreResponseError) as caught:
                client.charm_from_store(
                    charm_name="ceph-mon",
                    features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
                    charm_track="latest",
                )

            assert caught.value.error_code == error_code
            assert caught.value.request.charm_name == "ceph-mon"
            assert caught.value.request.channel == "latest/stable"

        @pytest.mark.parametrize("channel", [None, _CHANNEL], ids=["default", "explicit"])
        @pytest.mark.parametrize(
            "response",
            [_ok_response(), _error_response("ceph-mon", "some-other-error", "unexpected")],
            ids=["missing-error", "unexpected-error-code"],
        )
        def test_unexpected_store_response_preserves_channel(
            self, channel: CharmChannel | None, response: RefreshResponse
        ) -> None:
            class StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    return response

            client = _make_client(StubClient())
            with pytest.raises(UnexpectedStoreResponseError) as caught:
                client._default_ubuntu_version("ceph-mon", "amd64", charm_channel=channel)

            assert caught.value.request.channel == (str(channel) if channel is not None else None)

        def test_candidate_discovery_does_not_cache_unexpected_store_response(self) -> None:
            class StubClient(_NullHttpClient):
                calls = 0

                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    self.calls += 1
                    return _error_response("ceph-mon", "some-other-error", "unexpected")

            http = StubClient()
            discovery = CandidateDiscovery(_make_client(http))
            model = DomainModel(
                features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
            )
            for _ in range(2):
                with pytest.raises(UnexpectedStoreResponseError):
                    discovery._fetch_release(
                        "ceph-mon", ModelRef(name="model"), model, ReleaseRequirements(track="latest")
                    )
            assert http.calls == 2

        def test_bundle_build_propagates_unexpected_store_response(self) -> None:
            class StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    return _error_response("ceph-mon", "some-other-error", "unexpected")

            builder = BundleBuilder(charmhub_client=_make_client(StubClient()))
            spec = SpecFile(
                models=[
                    ModelSpec(
                        name="m",
                        features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}),
                        applications={"ceph-mon": AppSpec(charm="ceph-mon", channel="latest")},
                    )
                ]
            )
            with pytest.raises(UnexpectedStoreResponseError, match="some-other-error"):
                builder.build(spec)

        @dataclass
        class Params:
            label: str
            response: RefreshResponse
            ubuntu_arch: str
            expected_version: str | None
            raises: type[Exception] | None = None

        test_cases = [
            Params(
                label="invalid_charm_base_returns_first_matching_version",
                response=_error_response(
                    "ceph-mon",
                    "invalid-charm-base",
                    "invalid base",
                    extra=RefreshResponse.Error.Extra(
                        default_bases=[
                            CharmhubBase(channel="22.04", architecture="arm64"),
                            CharmhubBase(channel="24.04", architecture="amd64"),
                            CharmhubBase(channel="26.04", architecture="amd64"),
                        ]
                    ),
                ),
                ubuntu_arch="amd64",
                expected_version="24.04",
            ),
            Params(
                label="revision_not_found_returns_first_matching_version_from_releases",
                response=_error_response(
                    "ceph-mon",
                    "revision-not-found",
                    "not found",
                    extra=RefreshResponse.Error.Extra(
                        releases=[
                            RefreshResponse.Error.Extra.Release(
                                base=CharmhubBase(channel="22.04", architecture="arm64"),
                                channel="latest/stable",
                            ),
                            RefreshResponse.Error.Extra.Release(
                                base=CharmhubBase(channel="24.04", architecture="amd64"),
                                channel="latest/stable",
                            ),
                        ]
                    ),
                ),
                ubuntu_arch="amd64",
                expected_version="24.04",
            ),
            Params(
                label="no_error_raises",
                response=_ok_response(),
                ubuntu_arch="amd64",
                expected_version=None,
                raises=UnexpectedStoreResponseError,
            ),
            Params(
                label="unexpected_error_code_raises",
                response=_error_response("ceph-mon", "some-other-error", "unexpected"),
                ubuntu_arch="amd64",
                expected_version=None,
                raises=UnexpectedStoreResponseError,
            ),
            Params(
                label="invalid_charm_base_no_matching_arch_raises",
                response=_error_response(
                    "ceph-mon",
                    "invalid-charm-base",
                    "invalid base",
                    extra=RefreshResponse.Error.Extra(
                        default_bases=[CharmhubBase(channel="24.04", architecture="arm64")]
                    ),
                ),
                ubuntu_arch="amd64",
                expected_version=None,
                raises=CharmReleaseNotFoundException,
            ),
            Params(
                label="invalid_charm_base_no_extra_raises",
                response=_error_response("ceph-mon", "invalid-charm-base", "invalid base", extra=None),
                ubuntu_arch="amd64",
                expected_version=None,
                raises=IncompleteCharmInfoException,
            ),
            Params(
                label="revision_not_found_no_extra_raises",
                response=_error_response("ceph-mon", "revision-not-found", "not found", extra=None),
                ubuntu_arch="amd64",
                expected_version=None,
                raises=IncompleteCharmInfoException,
            ),
        ]

        @pytest.mark.parametrize("params", test_cases, ids=[p.label for p in test_cases])
        def test(self, params: Params) -> None:
            # GIVEN a stub http client returning the configured response
            class _StubClient(_NullHttpClient):
                def refresh(self, action: RefreshAction) -> RefreshResponse:
                    return params.response

            client = _make_client(_StubClient())

            # WHEN calling _default_ubuntu_version
            if params.raises is not None:
                # THEN the expected exception is raised
                with pytest.raises(params.raises):
                    client._default_ubuntu_version("ceph-mon", params.ubuntu_arch)
            else:
                result = client._default_ubuntu_version("ceph-mon", params.ubuntu_arch)
                assert result == params.expected_version

    # ---------------------------------------------------------------------------
    # TestGetCharmChannels
    # ---------------------------------------------------------------------------

    class TestGetCharmChannels:
        def test_risk_order_within_track(self) -> None:
            # GIVEN a charm published on latest/edge, latest/beta, latest/candidate, latest/stable
            class _StubClient(_NullHttpClient):
                def info(self, charm: str, *, include_channel_map: bool = False) -> InfoResponse:
                    return _info_response_with_channels(
                        ("latest", "edge"), ("latest", "beta"), ("latest", "candidate"), ("latest", "stable")
                    )

            client = _make_client(_StubClient())
            # WHEN fetching channels
            channels = client.get_charm_channels("mycharm")
            # THEN they are ordered stable first within the track
            assert [c.risk for c in channels] == ["stable", "candidate", "beta", "edge"]

        def test_track_order_is_alphabetical(self) -> None:
            # GIVEN a charm published on tracks "1.0" and "2.0" (both stable)
            class _StubClient(_NullHttpClient):
                def info(self, charm: str, *, include_channel_map: bool = False) -> InfoResponse:
                    return _info_response_with_channels(("2.0", "stable"), ("1.0", "stable"))

            client = _make_client(_StubClient())
            # WHEN fetching channels
            channels = client.get_charm_channels("mycharm")
            # THEN tracks are sorted alphabetically
            assert [c.track for c in channels] == ["1.0", "2.0"]

        def test_deduplicates_channels(self) -> None:
            # GIVEN a channel-map with duplicate entries for the same channel
            class _StubClient(_NullHttpClient):
                def info(self, charm: str, *, include_channel_map: bool = False) -> InfoResponse:
                    return _info_response_with_channels(("latest", "stable"), ("latest", "stable"))

            client = _make_client(_StubClient())
            # WHEN fetching channels
            channels = client.get_charm_channels("mycharm")
            # THEN duplicates are removed
            assert len(channels) == 1

    # ---------------------------------------------------------------------------
    # TestGetCharmEndpoints
    # ---------------------------------------------------------------------------

    class TestGetCharmEndpoints:
        @pytest.mark.parametrize("endpoint_type", ["requires", "provides"])
        @pytest.mark.parametrize("present", [False, True])
        def test_conditional_endpoint_override(self, endpoint_type: str, present: bool) -> None:
            # GIVEN an explicitly conditional endpoint override and its constraint
            constraint = 'bool(endpoint[legacy]) => features(endpoint[legacy]) == {"legacy"}'
            client = _client(
                {
                    "overrides": [
                        {
                            endpoint_type: {
                                "legacy": {
                                    "if_present": True,
                                    "optional": True,
                                    "features": ["legacy"],
                                    "constraints": [constraint],
                                }
                            }
                        }
                    ]
                }
            )
            metadata = CharmMetadata.model_validate(
                {endpoint_type: {"legacy": {"interface": "legacy"}}} if present else {}
            )
            # WHEN building the charm from the revision's metadata
            charm = client._build_charm("mycharm", _CHANNEL, 1, _UBUNTU_VERSION, "amd64", metadata, _EMPTY_CONFIG)
            # THEN both the endpoint settings and constraint apply only when present
            if present:
                assert charm.endpoints["legacy"].optional is True
                assert charm.endpoints["legacy"].features == frozenset({"legacy"})
                assert charm.constraints == [parse_constraint(constraint)]
            else:
                assert "legacy" not in charm.endpoints
                assert charm.constraints == []

        def test_conditional_override_does_not_hide_other_stale_endpoints(self) -> None:
            client = _client(
                {"overrides": [{"requires": {"legacy": {"if_present": True}, "typo": {"optional": True}}}]}
            )
            with pytest.raises(UnparsableCharmException, match="typo"):
                client._get_charm_endpoints("mycharm", _METADATA_REQUIRES, _CHANNEL, _UBUNTU_VERSION)

        def test_conditional_requires_does_not_match_a_provider(self) -> None:
            client = _client(
                {
                    "overrides": [
                        {"requires": {"web": {"if_present": True, "features": ["legacy"], "constraints": ["false"]}}}
                    ]
                }
            )
            charm = client._build_charm(
                "mycharm", _CHANNEL, 1, _UBUNTU_VERSION, "amd64", _METADATA_PROVIDES, _EMPTY_CONFIG
            )
            assert charm.endpoints["web"].features == frozenset()
            assert charm.constraints == []

        def test_stale_requires_key_raises(self) -> None:
            # GIVEN an override declaring a requires endpoint absent from charm metadata
            client = _client({"overrides": [{"requires": {"logging": {"optional": True}}}]})
            # WHEN building endpoints
            # THEN UnparsableCharmException is raised mentioning "requires"
            with pytest.raises(UnparsableCharmException, match="requires"):
                client._get_charm_endpoints("mycharm", _METADATA_REQUIRES, _CHANNEL, _UBUNTU_VERSION)

        def test_valid_requires_key_passes(self) -> None:
            # GIVEN an override for a requires endpoint that exists in metadata
            client = _client({"overrides": [{"requires": {"db": {"optional": True}}}]})
            # WHEN building endpoints
            endpoints = client._get_charm_endpoints("mycharm", _METADATA_REQUIRES, _CHANNEL, _UBUNTU_VERSION)
            # THEN the endpoint is present
            assert "db" in endpoints

        def test_stale_provides_key_raises(self) -> None:
            # GIVEN an override declaring a provides endpoint absent from charm metadata
            client = _client({"overrides": [{"provides": {"grafana-dashboard": {}}}]})
            # WHEN building endpoints
            # THEN UnparsableCharmException is raised mentioning "provides"
            with pytest.raises(UnparsableCharmException, match="provides"):
                client._get_charm_endpoints("mycharm", _METADATA_PROVIDES, _CHANNEL, _UBUNTU_VERSION)

        def test_valid_provides_key_passes(self) -> None:
            # GIVEN an override for a provides endpoint that exists in metadata
            client = _client({"overrides": [{"provides": {"web": {"optional": True}}}]})
            # WHEN building endpoints
            endpoints = client._get_charm_endpoints("mycharm", _METADATA_PROVIDES, _CHANNEL, _UBUNTU_VERSION)
            # THEN the endpoint is present
            assert "web" in endpoints

        def test_no_override_returns_metadata_endpoints(self) -> None:
            # GIVEN no overrides
            client = _client({})
            # WHEN building endpoints
            endpoints = client._get_charm_endpoints("mycharm", _METADATA_REQUIRES, _CHANNEL, _UBUNTU_VERSION)
            # THEN all metadata endpoints are returned
            assert "db" in endpoints

        def test_no_override_defaults_removable_true(self) -> None:
            # GIVEN no overrides
            client = _client({})
            # WHEN building endpoints
            endpoints = client._get_charm_endpoints("mycharm", _METADATA_REQUIRES, _CHANNEL, _UBUNTU_VERSION)
            # THEN removable defaults to True
            assert endpoints["db"].removable is True

        def test_override_removable_false_is_applied(self) -> None:
            # GIVEN an override marking a requires endpoint non-removable
            client = _client({"overrides": [{"requires": {"db": {"removable": False}}}]})
            # WHEN building endpoints
            endpoints = client._get_charm_endpoints("mycharm", _METADATA_REQUIRES, _CHANNEL, _UBUNTU_VERSION)
            # THEN removable reflects the override
            assert endpoints["db"].removable is False

        def test_injects_juju_info_when_absent(self) -> None:
            client = _client({})
            endpoints = client._get_charm_endpoints("myapp", _METADATA_REQUIRES, _CHANNEL, _UBUNTU_VERSION)
            assert "juju-info" in endpoints
            ep = endpoints["juju-info"]
            assert ep.type == EndpointType.PROVIDES
            assert ep.interface == "juju-info"
            assert ep.optional is True
            assert ep.scope == EndpointScope.GLOBAL

        def test_subordinate_does_not_get_implicit_juju_info(self) -> None:
            # Subordinate charms explicitly REQUIRE juju-info; they do not implicitly provide it.
            # Only non-subordinate (principal) charms get the implicit provides injection.
            metadata = CharmMetadata(
                subordinate=True,
                requires={"general-info": CharmMetadata.Endpoint(interface="juju-info", scope="container")},
            )
            client = _client({})
            endpoints = client._get_charm_endpoints("nrpe", metadata, _CHANNEL, _UBUNTU_VERSION)
            assert "juju-info" not in endpoints

        def test_does_not_overwrite_explicit_juju_info(self) -> None:
            metadata = CharmMetadata(provides={"juju-info": CharmMetadata.Endpoint(interface="juju-info", limit=5)})
            client = _client({})
            endpoints = client._get_charm_endpoints("special", metadata, _CHANNEL, _UBUNTU_VERSION)
            # Explicit declaration wins; the injected one would have limit=None
            assert endpoints["juju-info"].limit == 5

        def test_preserves_container_scope_from_metadata(self) -> None:
            metadata = CharmMetadata(
                requires={"general-info": CharmMetadata.Endpoint(interface="juju-info", scope="container")}
            )
            client = _client({})
            endpoints = client._get_charm_endpoints("nrpe", metadata, _CHANNEL, _UBUNTU_VERSION)
            assert endpoints["general-info"].scope == EndpointScope.CONTAINER

        def test_scope_none_when_metadata_has_no_scope(self) -> None:
            client = _client({})
            endpoints = client._get_charm_endpoints("myapp", _METADATA_REQUIRES, _CHANNEL, _UBUNTU_VERSION)
            assert endpoints["db"].scope is None

        def test_ubuntu_version_scoped_block_takes_priority_over_catch_all(self) -> None:
            # GIVEN a base-specific override block (matching ubuntu_version) listed before a
            # catch-all block with no criteria at all, mirroring kubernetes-worker's structure.
            client = _client(
                {
                    "overrides": [
                        {"criteria": [{"ubuntu_version": "16.04"}], "requires": {"db": {"optional": True}}},
                        {"requires": {"db": {}}},
                    ]
                }
            )
            # WHEN the resolved base matches the scoped block
            endpoints = client._get_charm_endpoints("mycharm", _METADATA_REQUIRES, _CHANNEL, "16.04")
            # THEN the scoped block's override (optional=True) wins, not the catch-all (optional defaults False)
            assert endpoints["db"].optional is True

        def test_ubuntu_version_scoped_block_does_not_match_other_bases(self) -> None:
            # GIVEN the same criteria as above
            client = _client(
                {
                    "overrides": [
                        {"criteria": [{"ubuntu_version": "16.04"}], "requires": {"db": {"optional": True}}},
                        {"requires": {"db": {}}},
                    ]
                }
            )
            # WHEN the resolved base does NOT match the scoped block
            endpoints = client._get_charm_endpoints("mycharm", _METADATA_REQUIRES, _CHANNEL, "22.04")
            # THEN the catch-all block is used instead (optional defaults to False)
            assert endpoints["db"].optional is False

    class TestCharmMetadataSubordinateFields:
        """CharmMetadata.subordinate and CharmMetadata.Endpoint.scope fields."""

        def test_subordinate_defaults_false(self) -> None:
            assert CharmMetadata().subordinate is False

        def test_subordinate_set_true(self) -> None:
            assert CharmMetadata(subordinate=True).subordinate is True

        def test_endpoint_scope_defaults_none(self) -> None:
            assert CharmMetadata.Endpoint(interface="juju-info").scope is None

        def test_endpoint_scope_stored(self) -> None:
            ep = CharmMetadata.Endpoint(interface="juju-info", scope="container")
            assert ep.scope == EndpointScope.CONTAINER

    # ---------------------------------------------------------------------------
    # TestGetCharmConfigs
    # ---------------------------------------------------------------------------

    class TestGetCharmConfigs:
        def test_stale_config_key_raises(self) -> None:
            # GIVEN an override declaring a config key absent from the charm's config schema
            client = _client({"overrides": [{"configs": {"gone-option": ["value"]}}]})
            # WHEN building configs
            # THEN UnparsableCharmException is raised mentioning "config"
            with pytest.raises(UnparsableCharmException, match="config"):
                client._get_charm_configs("mycharm", _CHANNEL, _EMPTY_CONFIG, _UBUNTU_VERSION)

        def test_valid_config_key_passes(self) -> None:
            # GIVEN an override for a config key that exists in the schema
            schema = CharmConfigSchema(options={"my-option": CharmConfigSchema.Option(type="string")})
            client = _client({"overrides": [{"configs": {"my-option": ["v1"]}}]})
            # WHEN building configs
            result = client._get_charm_configs("mycharm", _CHANNEL, schema, _UBUNTU_VERSION)
            # THEN the override value is returned
            assert result == {"my-option": ["v1"]}

        def test_no_config_override_returns_empty(self) -> None:
            # GIVEN no config overrides
            client = _client({})
            # WHEN building configs
            # THEN an empty dict is returned
            assert client._get_charm_configs("mycharm", _CHANNEL, _EMPTY_CONFIG, _UBUNTU_VERSION) == {}

    class TestGetCharmResources:
        def test_stale_resource_key_raises(self) -> None:
            # GIVEN an override declaring a resource key absent from the charm's metadata
            client = _client({"overrides": [{"resources": {"gone-image": ["ghcr.io/foo:latest"]}}]})
            # WHEN building resources
            # THEN UnparsableCharmException is raised mentioning "resource"
            with pytest.raises(UnparsableCharmException, match="resource"):
                client._get_charm_resources("mycharm", _CHANNEL, CharmMetadata(), _UBUNTU_VERSION)

        def test_valid_resource_key_passes(self) -> None:
            # GIVEN an override for a resource key that exists in the metadata
            metadata = CharmMetadata(resources={"my-image": CharmMetadata.Resource(type="oci-image")})
            client = _client({"overrides": [{"resources": {"my-image": ["ghcr.io/foo:v1"]}}]})
            # WHEN building resources
            result = client._get_charm_resources("mycharm", _CHANNEL, metadata, _UBUNTU_VERSION)
            # THEN the override value is returned
            assert result == {"my-image": ["ghcr.io/foo:v1"]}

        def test_no_resource_override_returns_empty(self) -> None:
            # GIVEN no resource overrides
            client = _client({})
            # WHEN building resources
            # THEN an empty dict is returned
            assert client._get_charm_resources("mycharm", _CHANNEL, CharmMetadata(), _UBUNTU_VERSION) == {}

    # ---------------------------------------------------------------------------
    # TestFindCharms
    # ---------------------------------------------------------------------------

    class TestFindCharms:
        class _MultiOverridesClient(OverridesClient):
            """OverridesClient with per-charm listed overrides."""

            def __init__(self, listed_by_charm: dict[str, bool | None]) -> None:
                super().__init__()
                self._listed_by_charm = listed_by_charm

            def _get_all_charm_global_overrides(self) -> dict[str, CharmGlobalOverrides]:  # type: ignore[override]
                return {charm: CharmGlobalOverrides(listed=val) for charm, val in self._listed_by_charm.items()}

        def _find_client(
            self, find_names: list[str], listed_by_charm: dict[str, bool | None] | None = None
        ) -> CharmhubClient:
            class _StubFindClient(_NullHttpClient):
                def find(self, provides: str | None = None, requires: str | None = None) -> list[FindResponse]:
                    return [
                        FindResponse(name=name, result=FindResponse.Result(**{"deployable-on": {"machine"}}))
                        for name in find_names
                    ]

                def info(self, charm: str, include_channel_map: bool = False) -> InfoResponse:
                    return InfoResponse(result=InfoResponse.Result(**{"deployable-on": frozenset({"machine"})}))

            overrides = self._MultiOverridesClient(listed_by_charm or {})
            return CharmhubClient(
                http_client=cast(CharmhubHttpClient, _StubFindClient()),
                overrides_client=overrides,
            )

        def test_delisted_charm_excluded_from_api_results(self) -> None:
            # GIVEN the API returns two charms and one has listed: false
            client = self._find_client(
                find_names=["charm-a", "charm-b"],
                listed_by_charm={"charm-b": False},
            )

            # WHEN finding charms
            result = client.find_charms()

            # THEN the delisted charm is excluded
            assert "charm-a" in result
            assert "charm-b" not in result

        def test_delisted_charm_not_added_when_absent_from_api(self) -> None:
            # GIVEN the API returns one charm and a different charm has listed: false
            client = self._find_client(
                find_names=["charm-a"],
                listed_by_charm={"charm-c": False},
            )

            # WHEN finding charms
            result = client.find_charms()

            # THEN charm-a is returned and charm-c is not present
            assert result == {"charm-a"}

        def test_no_delisting_override_returns_all_api_results(self) -> None:
            # GIVEN the API returns two charms with no listing overrides
            client = self._find_client(find_names=["charm-a", "charm-b"])

            # WHEN finding charms
            result = client.find_charms()

            # THEN both charms are returned
            assert result == {"charm-a", "charm-b"}

        @pytest.mark.parametrize(
            ("substrate", "expected"),
            [("lxd-api", {"charm-a"}), ("o7k-api", {"charm-a"}), ("k8s-api", set())],
        )
        def test_listing_substrate_requirements(self, substrate: str, expected: set[str]) -> None:
            client = self._find_client(find_names=["charm-a"])
            features = frozenset({substrate, "arch=amd64", "juju=3.6.0"})

            assert client.find_charms(features=features) == expected

        def test_listed_true_does_not_exclude_charm(self) -> None:
            # GIVEN the API returns a charm that also has listed: true
            client = self._find_client(
                find_names=["charm-a"],
                listed_by_charm={"charm-a": True},
            )

            # WHEN finding charms
            result = client.find_charms()

            # THEN the charm is still present
            assert "charm-a" in result


class TestKfpUiLatestEdgeOverride:
    """Preserve legacy ingress settings without requiring it in newer revisions."""

    _OVERRIDES_DIR = Path(__file__).parents[3] / "static" / "charm-overrides"
    # Endpoints of kfp-ui latest/edge r2988, which has no `ingress` relation.
    _METADATA = CharmMetadata(
        containers={"ml-pipeline-ui": {"resource": "ml-pipeline-ui"}},
        provides={"provide-cmr-mesh": CharmMetadata.Endpoint(interface="cross_model_mesh")},
        requires={
            "dashboard-links": CharmMetadata.Endpoint(interface="kubeflow_dashboard_links"),
            "istio-ingress-route": CharmMetadata.Endpoint(interface="istio_ingress_route"),
            "kfp-api": CharmMetadata.Endpoint(interface="k8s-service"),
            "logging": CharmMetadata.Endpoint(interface="loki_push_api", optional=True),
            "object-storage": CharmMetadata.Endpoint(interface="object-storage", limit=1, optional=True),
            "require-cmr-mesh": CharmMetadata.Endpoint(interface="cross_model_mesh"),
            "s3-credentials": CharmMetadata.Endpoint(interface="s3", limit=1, optional=True),
            "service-mesh": CharmMetadata.Endpoint(interface="service_mesh", limit=1),
        },
    )

    @pytest.mark.parametrize("has_ingress", [True, False], ids=["with-ingress", "without-ingress"])
    def test_repository_override_matches_metadata(self, has_ingress: bool) -> None:
        # GIVEN latest/edge metadata with or without the legacy ingress endpoint
        metadata = self._METADATA.model_copy(deep=True)
        if has_ingress:
            metadata.requires["ingress"] = CharmMetadata.Endpoint(interface="ingress")
        overrides_client = OverridesClient(overrides=self._OVERRIDES_DIR)
        response = _refresh_response_with_charm(
            "kfp-ui",
            revision=1,
            metadata=metadata,
            bases=[CharmhubBase(channel="24.04", architecture="amd64")],
        )

        class _StubClient(_NullHttpClient):
            def refresh(self, action: RefreshAction) -> RefreshResponse:
                return response

        client = CharmhubClient(http_client=cast(CharmhubHttpClient, _StubClient()), overrides_client=overrides_client)

        # WHEN resolving latest/edge using the repository override
        charm = client.charm_metadata_from_store(
            charm_name="kfp-ui",
            ubuntu_arch="amd64",
            charm_track="latest",
            charm_risk="edge",
            ubuntu_version="24.04",
        )

        # THEN legacy SDI ingress is optional when present and omitted otherwise.
        if has_ingress:
            assert charm.endpoints["ingress"].optional is True
            assert charm.endpoints["ingress"].features == frozenset({"sdi-legacy"})
            assert (
                parse_constraint('bool(endpoint[ingress]) => features(endpoint[ingress]) == {"sdi-legacy"}')
                in charm.constraints
            )
        else:
            assert "ingress" not in charm.endpoints
        assert {"kfp-api", "object-storage", "s3-credentials"} <= set(charm.endpoints)
        model_ref = ModelRef(name="default")
        domain = Domain()
        domain.models[model_ref] = DomainModel(
            features=frozenset(
                {
                    ("k8s-api" if charm.platforms[0] == "kubernetes" else "lxd-api"),
                    "arch=amd64",
                    f"juju={JujuVersion(major=3, minor=6, patch=0)}",
                }
            ),
            applications={"kfp-ui": DomainApplication(charm="kfp-ui")},
        )
        charm_id = add_charm_to_domain(charm, domain, model_ref)
        assert charm.constraints
        for expr in charm.constraints:
            lower(expr, LoweringContext(charm_id=charm_id, domain_charm=domain.charms[charm_id], domain=domain))
