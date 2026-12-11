# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Logic tests for subordinate charm support.

Covers:
  1. juju-info implicit endpoint injection: only principal (non-subordinate) charms
     implicitly provide juju-info with scope=global. Subordinate charms explicitly
     require it; they do not get the implicit provides injection.
  2. Platform gating: juju-info integrations are only created on machine models
     (subordinates are a machine-only concept in Juju).
  3. Cross-model blocking: juju-info integrations never span models, since
     subordinates must be co-located with their principal.
  4. Base matching: container-scoped integrations require matching ubuntu_version
     between the subordinate and its principal.
  5. Base mismatch expansion: when bases differ, the solver attempts to fetch
     an alternative version of the subordinate (or principal) to resolve it.
  6. Multiple container-scoped endpoints: a subordinate with more than one
     container-scoped endpoint must not cause Z3 tag collisions (each
     integration gets a unique assertion tag keyed by endpoint name).
"""

import pytest

from bundle_builder_x.bundle import Bundle
from bundle_builder_x.bundle_builder import BundleBuilder, UncompletableBundleError
from bundle_builder_x.charm import Charm, CharmEndpoint, EndpointScope, EndpointType
from bundle_builder_x.spec import AppSpec, ModelSpec

from .conftest import (
    JUJU_VERSION,
    CharmhubClientStub,
    StrictChannelCatalog,
    build_multi_model,
    build_single_model,
    make_charm,
)


class TestSubordinateOnMachine:
    """Subordinate charms integrate via juju-info on machine models."""

    def test_subordinate_integrates_with_principal_on_machine(self) -> None:
        # GIVEN a principal charm and a subordinate charm (requires juju-info with container scope)
        principal = make_charm(
            "ubuntu",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
        )
        subordinate = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=False, scope=EndpointScope.CONTAINER
                ),
                "monitors": CharmEndpoint(type=EndpointType.PROVIDES, interface="monitors", optional=True),
            },
            subordinate=True,
        )
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(principal, subordinate))

        # WHEN both are pinned in a machine model
        bundle = build_single_model(
            builder,
            applications={
                "ubuntu": AppSpec(charm="ubuntu"),
                "nrpe": AppSpec(charm="nrpe"),
            },
            platform="machine",
        )

        # THEN both are present and integrated
        assert "ubuntu" in bundle.applications
        assert "nrpe" in bundle.applications
        integrations_interfaces = [{ep.endpoint for ep in integration} for integration in bundle.integrations]
        assert any("general-info" in eps and "juju-info" in eps for eps in integrations_interfaces)

    def test_subordinate_auto_discovered_for_principal(self) -> None:
        # GIVEN a principal with a non-optional requires endpoint on "monitors" interface
        # AND a subordinate that provides "monitors" (and requires juju-info)
        principal = make_charm(
            "ubuntu",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
                "monitors": CharmEndpoint(type=EndpointType.REQUIRES, interface="monitors", optional=False),
            },
        )
        subordinate = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=True, scope=EndpointScope.CONTAINER
                ),
                "monitors": CharmEndpoint(type=EndpointType.PROVIDES, interface="monitors", optional=True),
            },
            subordinate=True,
        )
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(principal, subordinate))

        # WHEN building with only the principal
        bundle = build_single_model(
            builder,
            applications={"ubuntu": AppSpec(charm="ubuntu")},
            platform="machine",
        )

        # THEN the solver discovers and adds the subordinate
        charm_names = {a.charm.name for a in bundle.applications.values()}
        assert "nrpe" in charm_names


class TestSubordinateBlockedOnKubernetes:
    """juju-info integrations do not form on Kubernetes models."""

    def test_juju_info_not_integrated_on_k8s(self) -> None:
        # GIVEN a principal and subordinate both in the registry
        principal = make_charm(
            "app",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
        )
        subordinate = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=False, scope=EndpointScope.CONTAINER
                ),
            },
            subordinate=True,
        )
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(principal, subordinate))

        # WHEN both are pinned on a kubernetes model
        # THEN it fails: the subordinate's non-optional juju-info endpoint cannot be
        # fulfilled because juju-info integrations are blocked on k8s
        with pytest.raises(UncompletableBundleError):
            build_single_model(
                builder,
                applications={
                    "app": AppSpec(charm="app"),
                    "nrpe": AppSpec(charm="nrpe"),
                },
                platform="kubernetes",
            )

    def test_juju_info_optional_subordinate_allowed_but_unintegrated_on_k8s(self) -> None:
        # GIVEN a subordinate with optional juju-info requirement
        principal = make_charm(
            "app",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
        )
        subordinate = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=True, scope=EndpointScope.CONTAINER
                ),
            },
            subordinate=True,
        )
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(principal, subordinate))

        # WHEN both pinned on k8s
        bundle = build_single_model(
            builder,
            applications={
                "app": AppSpec(charm="app"),
                "nrpe": AppSpec(charm="nrpe"),
            },
            platform="kubernetes",
        )

        # THEN both exist but there is no juju-info integration
        assert "app" in bundle.applications
        assert "nrpe" in bundle.applications
        # No integrations should reference juju-info
        for integration in bundle.integrations:
            for ep in integration:
                assert ep.endpoint != "general-info"


class TestSubordinateCrossModelBlocked:
    """juju-info integrations never span models (subordinates must be co-located)."""

    def test_cross_model_juju_info_not_created(self) -> None:
        # GIVEN two machine models with a principal in one and a subordinate in the other
        principal = make_charm(
            "ubuntu",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
        )
        subordinate = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=True, scope=EndpointScope.CONTAINER
                ),
            },
            subordinate=True,
        )
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(principal, subordinate))

        # WHEN principal in model-a, subordinate in model-b
        solution = build_multi_model(
            builder,
            models=[
                ModelSpec(
                    name="model-a",
                    features=frozenset({"lxd-api"}),
                    juju=JUJU_VERSION,
                    applications={"ubuntu": AppSpec(charm="ubuntu")},
                ),
                ModelSpec(
                    name="model-b",
                    features=frozenset({"lxd-api"}),
                    juju=JUJU_VERSION,
                    applications={"nrpe": AppSpec(charm="nrpe")},
                ),
            ],
        )

        # THEN no cross-model integrations exist at all between the two models
        # (juju-info is blocked cross-model, and since the endpoint is optional the
        # build still succeeds - but no CMR is formed)
        assert all(not bundle.cross_model_integrations for bundle in solution.bundles)


class TestSubordinateBaseMatching:
    """Container-scoped integrations require matching bases (ubuntu_version)."""

    def test_same_base_subordinate_integrates(self) -> None:
        # GIVEN principal and subordinate on the same base (22.04)
        principal = make_charm(
            "ubuntu",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
            ubuntu_version="22.04",
        )
        subordinate = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=False, scope=EndpointScope.CONTAINER
                ),
            },
            ubuntu_version="22.04",
            subordinate=True,
        )
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(principal, subordinate))

        # WHEN building on machine
        bundle = build_single_model(
            builder,
            applications={
                "ubuntu": AppSpec(charm="ubuntu"),
                "nrpe": AppSpec(charm="nrpe"),
            },
            platform="machine",
        )

        # THEN the integration is formed (same base)
        assert "ubuntu" in bundle.applications
        assert "nrpe" in bundle.applications
        assert len(bundle.integrations) >= 1

    def test_different_base_resolved_by_expansion(self) -> None:
        # GIVEN principal on 22.04 and subordinate initially only on 24.04
        # BUT a 22.04 variant of the subordinate is also available
        principal = make_charm(
            "ubuntu",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
            ubuntu_version="22.04",
        )
        nrpe_2404 = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=False, scope=EndpointScope.CONTAINER
                ),
            },
            ubuntu_version="24.04",
            subordinate=True,
        )
        # The 22.04 variant that the solver should discover during expansion
        nrpe_2204 = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=False, scope=EndpointScope.CONTAINER
                ),
            },
            ubuntu_version="22.04",
            subordinate=True,
        )
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(principal, nrpe_2404, nrpe_2204))

        # WHEN building (solver hits base mismatch, expands to find the 22.04 variant)
        bundle = build_single_model(
            builder,
            applications={
                "ubuntu": AppSpec(charm="ubuntu"),
                "nrpe": AppSpec(charm="nrpe"),
            },
            platform="machine",
        )

        # THEN both are present and the nrpe charm in the bundle is on 22.04
        assert "ubuntu" in bundle.applications
        assert "nrpe" in bundle.applications
        nrpe_app = bundle.applications["nrpe"]
        assert nrpe_app.charm.ubuntu_version == "22.04"

    def test_different_base_no_variant_raises(self) -> None:
        # GIVEN principal on 22.04 and subordinate only available on 24.04
        principal = make_charm(
            "ubuntu",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
            ubuntu_version="22.04",
        )
        nrpe_2404 = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=False, scope=EndpointScope.CONTAINER
                ),
            },
            ubuntu_version="24.04",
            subordinate=True,
        )
        # No 22.04 variant available
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(principal, nrpe_2404))

        # WHEN building
        # THEN it fails: base mismatch cannot be resolved
        with pytest.raises(UncompletableBundleError):
            build_single_model(
                builder,
                applications={
                    "ubuntu": AppSpec(charm="ubuntu"),
                    "nrpe": AppSpec(charm="nrpe"),
                },
                platform="machine",
            )

    def test_global_scope_allows_different_bases(self) -> None:
        # GIVEN two charms with a global-scope integration but different bases
        app = make_charm(
            "app",
            endpoints={
                "database": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="pgsql", optional=False, scope=EndpointScope.GLOBAL
                ),
            },
            ubuntu_version="22.04",
        )
        db = make_charm(
            "database",
            endpoints={
                "database": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="pgsql", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
            ubuntu_version="24.04",
        )
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(app, db))

        # WHEN building on machine
        bundle = build_single_model(
            builder,
            applications={"app": AppSpec(charm="app")},
            platform="machine",
        )

        # THEN the integration forms regardless of base mismatch (global scope has no constraint)
        charm_names = {a.charm.name for a in bundle.applications.values()}
        assert "database" in charm_names
        assert len(bundle.integrations) >= 1


class TestSubordinateMultipleContainerEndpoints:
    """A subordinate with multiple container-scoped endpoints must not cause Z3 tag collisions."""

    def test_multiple_container_endpoints_same_base(self) -> None:
        # GIVEN a subordinate with two container-scoped endpoints (juju-info + juju-monitoring),
        # both connecting to the same principal. Previously this triggered a Z3
        # "named assertion defined twice" error because both integrations produced
        # the same SubordinateBaseMismatchTag (tag was not keyed per-endpoint).
        principal = make_charm(
            "ubuntu",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
                "juju-monitoring": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-monitoring", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
            ubuntu_version="22.04",
        )
        subordinate = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=False, scope=EndpointScope.CONTAINER
                ),
                "juju-monitoring": CharmEndpoint(
                    type=EndpointType.REQUIRES,
                    interface="juju-monitoring",
                    optional=True,
                    scope=EndpointScope.CONTAINER,
                ),
            },
            ubuntu_version="22.04",
            subordinate=True,
        )
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(principal, subordinate))

        # WHEN building - both container-scoped endpoints are considered; no Z3 crash
        bundle = build_single_model(
            builder,
            applications={
                "ubuntu": AppSpec(charm="ubuntu"),
                "nrpe": AppSpec(charm="nrpe"),
            },
            platform="machine",
        )

        assert "ubuntu" in bundle.applications
        assert "nrpe" in bundle.applications

    def test_multiple_container_endpoints_base_mismatch_resolved(self) -> None:
        # GIVEN a subordinate with two container-scoped endpoints and a base mismatch.
        # Each mismatched integration gets its own unique SubordinateBaseMismatchTag
        # (keyed by endpoint name), so assert_and_track does not collide.
        principal = make_charm(
            "ubuntu",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
                "juju-monitoring": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-monitoring", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
            ubuntu_version="22.04",
        )
        nrpe_2404 = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=False, scope=EndpointScope.CONTAINER
                ),
                "juju-monitoring": CharmEndpoint(
                    type=EndpointType.REQUIRES,
                    interface="juju-monitoring",
                    optional=True,
                    scope=EndpointScope.CONTAINER,
                ),
            },
            ubuntu_version="24.04",
            subordinate=True,
        )
        nrpe_2204 = make_charm(
            "nrpe",
            endpoints={
                "general-info": CharmEndpoint(
                    type=EndpointType.REQUIRES, interface="juju-info", optional=False, scope=EndpointScope.CONTAINER
                ),
                "juju-monitoring": CharmEndpoint(
                    type=EndpointType.REQUIRES,
                    interface="juju-monitoring",
                    optional=True,
                    scope=EndpointScope.CONTAINER,
                ),
            },
            ubuntu_version="22.04",
            subordinate=True,
        )
        builder = BundleBuilder(charmhub_client=CharmhubClientStub(principal, nrpe_2404, nrpe_2204))

        # WHEN building - expansion resolves the mismatch without a Z3 tag collision
        bundle = build_single_model(
            builder,
            applications={
                "ubuntu": AppSpec(charm="ubuntu"),
                "nrpe": AppSpec(charm="nrpe"),
            },
            platform="machine",
        )

        assert "nrpe" in bundle.applications
        assert bundle.applications["nrpe"].charm.ubuntu_version == "22.04"


class TestSubordinateRiskFallbackOnRequiredBase:
    """The retry must pick a build that exists on the principal's base, without overriding pins.

    The synthetic catalog simplifies the observed Calico base mismatch: stable has only
    22.04/24.04 builds, while edge has a 20.04 build. It is not a historical catalog snapshot.
    """

    @staticmethod
    def _catalog(worker_constraints: list[str] | None = None, worker_channel: str = "1.33/edge") -> CharmhubClientStub:
        worker = make_charm(
            "worker",
            constraint_strs=worker_constraints,
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
            channel=worker_channel,
            ubuntu_version="20.04",
        )

        def cni(channel: str, base: str, revision: int) -> Charm:
            return make_charm(
                "calico",
                endpoints={
                    "general-info": CharmEndpoint(
                        type=EndpointType.REQUIRES,
                        interface="juju-info",
                        optional=False,
                        scope=EndpointScope.CONTAINER,
                    ),
                },
                channel=channel,
                ubuntu_version=base,
                revision=revision,
                subordinate=True,
            )

        return StrictChannelCatalog(
            worker,
            cni("1.33/stable", "22.04", 120),
            cni("1.33/stable", "24.04", 121),
            cni("1.33/edge", "20.04", 127),
        )

    def _build(self, calico: AppSpec) -> Charm:
        bundle = build_single_model(
            BundleBuilder(charmhub_client=self._catalog()),
            applications={"worker": AppSpec(charm="worker", channel="1.33/edge", base="20.04"), "calico": calico},
            platform="machine",
        )
        return bundle.applications["calico"].charm

    def test_unpinned_subordinate_falls_back_to_edge_build_on_required_base(self) -> None:
        charm = self._build(AppSpec(charm="calico"))

        assert (str(charm.channel), charm.ubuntu_version, charm.revision) == ("1.33/edge", "20.04", 127)

    @pytest.mark.parametrize(
        "pin",
        [
            AppSpec(charm="calico", channel="1.33/stable"),
            AppSpec(charm="calico", revision=120),
            AppSpec(charm="calico", base="22.04"),
        ],
        ids=["channel", "revision", "base"],
    )
    def test_explicitly_pinned_subordinate_is_not_moved_to_edge(self, pin: AppSpec) -> None:
        with pytest.raises(UncompletableBundleError):
            self._build(pin)

    def test_explicit_risk_constraint_is_not_relaxed_by_the_fallback(self) -> None:
        # An override can require equal risks (as OpenStack overrides do); the retried edge build must not satisfy it
        builder = BundleBuilder(
            charmhub_client=self._catalog(
                worker_constraints=["risks(charms(endpoint[juju-info])) == risks({self})"], worker_channel="1.33/stable"
            )
        )

        with pytest.raises(UncompletableBundleError):
            build_single_model(
                builder,
                applications={
                    "worker": AppSpec(charm="worker", channel="1.33/stable", base="20.04"),
                    "calico": AppSpec(charm="calico"),
                },
                platform="machine",
            )


class TestSubordinateCrossTrackDiscovery:
    """An unpinned subordinate must be found on another track when only that track matches the principal's base.

    The synthetic catalog models the SQT-1157 review counterexample: no constraint couples the tracks, and both
    subordinate releases expose the required container-scoped endpoint.
    """

    @staticmethod
    def _catalog() -> CharmhubClientStub:
        worker = make_charm(
            "worker",
            endpoints={
                "juju-info": CharmEndpoint(
                    type=EndpointType.PROVIDES, interface="juju-info", optional=True, scope=EndpointScope.GLOBAL
                ),
            },
            channel="latest/stable",
            ubuntu_version="20.04",
        )

        def cni(channel: str, base: str, revision: int) -> Charm:
            return make_charm(
                "calico",
                endpoints={
                    "general-info": CharmEndpoint(
                        type=EndpointType.REQUIRES,
                        interface="juju-info",
                        optional=False,
                        scope=EndpointScope.CONTAINER,
                    ),
                },
                channel=channel,
                ubuntu_version=base,
                revision=revision,
                subordinate=True,
            )

        return StrictChannelCatalog(worker, cni("1/stable", "24.04", 1), cni("2/stable", "20.04", 2))

    def _build(self, calico: AppSpec) -> Bundle:
        return build_single_model(
            BundleBuilder(charmhub_client=self._catalog()),
            applications={"worker": AppSpec(charm="worker", channel="latest/stable", base="20.04"), "calico": calico},
            platform="machine",
        )

    @staticmethod
    def _assert_compatible(bundle: Bundle) -> None:
        worker, calico = bundle.applications["worker"].charm, bundle.applications["calico"].charm
        assert (str(calico.channel), calico.ubuntu_version, calico.revision) == ("2/stable", "20.04", 2)
        assert worker.ubuntu_version == "20.04"
        assert [tuple(map(str, i.endpoints)) for i in bundle.integrations] == [
            ("calico:general-info", "worker:juju-info")
        ]

    def test_explicit_track_selects_the_compatible_release(self) -> None:
        self._assert_compatible(self._build(AppSpec(charm="calico", channel="2/stable")))

    def test_unpinned_subordinate_is_discovered_on_another_track(self) -> None:
        self._assert_compatible(self._build(AppSpec(charm="calico")))

    def test_build_does_not_reuse_candidates_from_a_previous_build(self) -> None:
        catalog = self._catalog()
        builder = BundleBuilder(charmhub_client=catalog)
        applications = {
            "worker": AppSpec(charm="worker", channel="latest/stable", base="20.04"),
            "calico": AppSpec(charm="calico"),
        }
        self._assert_compatible(build_single_model(builder, applications=applications, platform="machine"))

        # The next build has no compatible release. A cached candidate from the
        # earlier catalog must not make it succeed.
        builder.charmhub_client = StrictChannelCatalog(
            catalog.charm_from_store("worker", features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"})),
            catalog.charm_from_store(
                "calico", features=frozenset({"lxd-api", "arch=amd64", "juju=3.6.0"}), charm_track="1"
            ),
        )
        with pytest.raises(UncompletableBundleError):
            build_single_model(builder, applications=applications, platform="machine")
