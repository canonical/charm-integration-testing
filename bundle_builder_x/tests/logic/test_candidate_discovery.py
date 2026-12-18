# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from dataclasses import replace

import pytest

from bundle_builder_x.bundle_builder import BundleBuilder, UncompletableBundleError, UnsatisfiableBundleError
from bundle_builder_x.candidate_discovery import CandidateDiscovery, DependencyAlternative, ReleaseRequirements
from bundle_builder_x.charm import Charm, CharmAssumesEntry, CharmChannel, CharmEndpoint, EndpointScope, EndpointType
from bundle_builder_x.domain import DomainModel, ModelRef
from bundle_builder_x.juju_version import JujuVersion
from bundle_builder_x.snapstore import SnapstoreClient
from bundle_builder_x.spec import AppSpec, IntegrationSpec, ModelSpec, SpecFile

from .conftest import JUJU_VERSION, CharmhubClientStub, StrictChannelCatalog, build_single_model, make_charm


def test_incompatible_dependency_is_skipped_for_compatible_candidate() -> None:
    class AssumptionCatalog(CharmhubClientStub):
        def charm_from_store(
            self,
            charm_name: str,
            ubuntu_arch: str,
            juju_version: JujuVersion | None = None,
            platform: str | None = None,
            charm_track: str | None = None,
            charm_risk: str | None = None,
            charm_revision: int | None = None,
            ubuntu_version: str | None = None,
            charm_branch: str | None = None,
            features: frozenset[str] | None = None,
        ) -> Charm:
            charm = super().charm_from_store(
                charm_name,
                ubuntu_arch,
                juju_version,
                platform,
                charm_track,
                charm_risk,
                charm_revision,
                ubuntu_version,
                charm_branch,
                features,
            )
            return self._ensure_compatibility(charm, juju_version, platform, features)

    worker = make_charm(
        "worker", endpoints={"storage": CharmEndpoint(type=EndpointType.REQUIRES, interface="s3", optional=False)}
    )
    incompatible = make_charm(
        "incompatible", endpoints={"storage": CharmEndpoint(type=EndpointType.PROVIDES, interface="s3")}
    ).model_copy(update={"assumes": CharmAssumesEntry(feature="k8s-api")})
    compatible = make_charm(
        "compatible", endpoints={"storage": CharmEndpoint(type=EndpointType.PROVIDES, interface="s3")}
    )

    bundle = build_single_model(
        BundleBuilder(AssumptionCatalog(worker, incompatible, compatible)),
        {"worker": AppSpec(charm="worker")},
        platform="machine",
    )

    assert {app.charm.name for app in bundle.applications.values()} == {"worker", "compatible"}


class CapabilityCatalog(StrictChannelCatalog):
    def __init__(self, *charms: Charm) -> None:
        super().__init__(*charms)
        self.offers: dict[str, tuple[str, JujuVersion | None, frozenset[str] | None]] = {}

    def charm_from_store(
        self,
        charm_name: str,
        ubuntu_arch: str,
        juju_version: JujuVersion | None = None,
        platform: str | None = None,
        charm_track: str | None = None,
        charm_risk: str | None = None,
        charm_revision: int | None = None,
        ubuntu_version: str | None = None,
        charm_branch: str | None = None,
        features: frozenset[str] | None = None,
    ) -> Charm:
        self.offers[charm_name] = (ubuntu_arch, juju_version, features)
        charm = super().charm_from_store(
            charm_name,
            ubuntu_arch,
            juju_version,
            platform,
            charm_track,
            charm_risk,
            charm_revision,
            ubuntu_version,
            charm_branch,
            features,
        )
        return self._ensure_compatibility(charm, juju_version, platform, features)


class MachineOnlyLookupCatalog(CapabilityCatalog):
    def _ensure_compatibility(
        self,
        charm: Charm,
        juju_version: JujuVersion | None,
        platform: str | None = None,
        features: frozenset[str] | None = None,
    ) -> Charm:
        if platform == "kubernetes":
            raise AssertionError("A successful machine solution must not trigger another lookup")
        return super()._ensure_compatibility(charm, juju_version, platform, features)


def test_single_model_reports_combined_charm_assumptions() -> None:
    either = CharmAssumesEntry(
        any_of=frozenset({CharmAssumesEntry(feature="k8s-api"), CharmAssumesEntry(feature="s3-api")})
    )
    target = make_charm("target").model_copy(update={"assumes": either})
    neighbor = make_charm("neighbor").model_copy(update={"assumes": CharmAssumesEntry(feature="s3-api")})
    spec = SpecFile(
        models=[
            ModelSpec(
                name="target",
                juju=JUJU_VERSION,
                applications={"target": AppSpec(charm="target"), "neighbor": AppSpec(charm="neighbor")},
                features=frozenset({"k8s-api", "s3-api"}),
            )
        ]
    )

    bundle = BundleBuilder(charmhub_client=CapabilityCatalog(target, neighbor)).build(spec).bundles[0]

    assert bundle.features == frozenset({"k8s-api", "s3-api"})
    assert "s3-api" not in bundle.export()


def test_cross_model_reports_each_models_assumptions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "")
    target = make_charm(
        "target", endpoints={"db": CharmEndpoint(type=EndpointType.REQUIRES, interface="db")}
    ).model_copy(update={"assumes": CharmAssumesEntry(feature="k8s-api")})
    neighbor = make_charm(
        "neighbor", endpoints={"db": CharmEndpoint(type=EndpointType.PROVIDES, interface="db")}
    ).model_copy(update={"assumes": CharmAssumesEntry(feature="s3-api")})
    spec = SpecFile(
        models=[
            ModelSpec(
                name="target",
                controller="controller",
                juju=JUJU_VERSION,
                arch="amd64",
                features=frozenset({"k8s-api", "s3-api"}),
                applications={"target": AppSpec(charm="target")},
                integrations=[
                    IntegrationSpec(
                        application="target",
                        endpoint="db",
                        remote_application="neighbor",
                        remote_endpoint="db",
                        remote_model="neighbor",
                        remote_controller="controller",
                    )
                ],
            ),
            ModelSpec(
                name="neighbor",
                controller="controller",
                platform="machine",
                juju="3.5.0",
                arch="arm64",
                features=frozenset({"lxd-api", "s3-api"}),
                applications={"neighbor": AppSpec(charm="neighbor")},
            ),
        ]
    )

    catalog = CapabilityCatalog(target, neighbor)
    bundles = {bundle.model: bundle for bundle in BundleBuilder(charmhub_client=catalog).build(spec).bundles}

    assert bundles["controller/target"].features == frozenset({"k8s-api"})
    assert bundles["controller/neighbor"].features == frozenset({"s3-api"})
    assert bundles["controller/neighbor"].arch == "arm64"
    assert str(bundles["controller/neighbor"].juju_version) == "3.5.0"
    assert catalog.offers["target"] == (
        "amd64",
        JujuVersion.parse("3.6.0"),
        frozenset({"juju", "k8s-api", "s3-api"}),
    )
    assert catalog.offers["neighbor"] == (
        "arm64",
        JujuVersion.parse("3.5.0"),
        frozenset({"juju", "lxd-api", "s3-api"}),
    )


def test_satisfied_juju_alternative_needs_no_api_capability() -> None:
    assumes = CharmAssumesEntry(
        any_of=frozenset(
            {
                CharmAssumesEntry(feature="k8s-api"),
                CharmAssumesEntry(op=">=", required_version=JujuVersion(major=3, minor=5, patch=0)),
            }
        )
    )
    charm = make_charm("worker").model_copy(update={"assumes": assumes})
    spec = SpecFile(
        models=[
            ModelSpec(
                name="model",
                juju=JUJU_VERSION,
                applications={"worker": AppSpec(charm="worker")},
                features=frozenset({"lxd-api"}),
            )
        ]
    )

    bundle = BundleBuilder(charmhub_client=CapabilityCatalog(charm)).build(spec).bundles[0]

    assert bundle.features == frozenset()
    assert "num_units: 1" in bundle.export()
    assert "bundle: kubernetes" not in bundle.export()


def test_missing_capability_rejects_charm() -> None:
    charm = make_charm("worker").model_copy(update={"assumes": CharmAssumesEntry(feature="s3-api")})
    spec = SpecFile(
        models=[
            ModelSpec(
                name="model",
                juju=JUJU_VERSION,
                applications={"worker": AppSpec(charm="worker")},
                features=frozenset({"k8s-api"}),
            )
        ]
    )

    with pytest.raises(UncompletableBundleError):
        BundleBuilder(charmhub_client=CapabilityCatalog(charm)).build(spec)


def test_empty_features_do_not_fall_back_to_platform_capabilities() -> None:
    charm = make_charm("worker").model_copy(update={"assumes": CharmAssumesEntry(feature="k8s-api")})
    spec = SpecFile(
        models=[
            ModelSpec(
                name="model", juju=JUJU_VERSION, applications={"worker": AppSpec(charm="worker")}, features=frozenset()
            )
        ]
    )

    with pytest.raises(UncompletableBundleError):
        BundleBuilder(charmhub_client=CapabilityCatalog(charm)).build(spec)


def test_openstack_feature_satisfies_o7k_assumptions() -> None:
    charm = make_charm("worker").model_copy(update={"assumes": CharmAssumesEntry(feature="o7k-api")})
    spec = SpecFile(
        models=[
            ModelSpec(
                name="model",
                platform="machine",
                juju=JUJU_VERSION,
                applications={"worker": AppSpec(charm="worker")},
                features=frozenset({"o7k-api"}),
            )
        ]
    )

    catalog = CapabilityCatalog(charm)
    bundle = BundleBuilder(charmhub_client=catalog).build(spec).bundles[0]

    assert bundle.features == frozenset({"o7k-api"})
    assert catalog.offers["worker"][2] == frozenset({"juju", "o7k-api"})


def test_named_capabilities_keep_requirements_and_drop_unused_offers() -> None:
    charm = make_charm("worker")
    spec = SpecFile(
        version=2,
        models=[
            ModelSpec(
                name="target",
                juju=JUJU_VERSION,
                k8s="required",
                s3="required",
                lxd="optional",
                applications={"worker": AppSpec(charm="worker")},
            )
        ],
    )

    bundle = BundleBuilder(charmhub_client=CapabilityCatalog(charm)).build(spec).bundles[0]

    assert (bundle.k8s, bundle.s3, bundle.lxd, bundle.openstack) == (True, True, False, False)
    assert "bundle: kubernetes" in bundle.export()


def test_optional_k8s_is_selected_when_charm_requires_it() -> None:
    charm = make_charm("worker").model_copy(update={"assumes": CharmAssumesEntry(feature="k8s-api")})
    spec = SpecFile(
        version=2,
        models=[
            ModelSpec(
                name="target", juju=JUJU_VERSION, k8s="optional", applications={"worker": AppSpec(charm="worker")}
            )
        ],
    )

    bundle = BundleBuilder(charmhub_client=CapabilityCatalog(charm)).build(spec).bundles[0]

    assert bundle.k8s is True
    assert "bundle: kubernetes" in bundle.export()


def test_optional_k8s_alternatives_use_one_juju_resolution() -> None:
    class Snapstore(SnapstoreClient):
        def __init__(self) -> None:
            self.calls = 0

        def resolve_snap_version(self, snap: str, channel: str, architecture: str | None = None) -> str:
            self.calls += 1
            return f"3.6.{self.calls}"

    snapstore = Snapstore()
    charm = make_charm("worker").model_copy(
        update={"platforms": ["kubernetes"], "assumes": CharmAssumesEntry(feature="k8s-api")}
    )
    builder = BundleBuilder(CapabilityCatalog(charm), snapstore)
    spec = SpecFile(
        version=2,
        models=[
            ModelSpec(name="target", juju="3/stable", k8s="optional", applications={"worker": AppSpec(charm="worker")})
        ],
    )

    bundle = builder.build(spec).bundles[0]

    assert bundle.k8s is True
    assert str(bundle.juju_version) == "3.6.1"
    assert snapstore.calls == 1


def test_optional_k8s_is_not_probed_after_a_valid_machine_solution() -> None:
    charm = make_charm("worker").model_copy(update={"assumes": CharmAssumesEntry(feature="s3-api")})
    spec = SpecFile(
        version=2,
        models=[
            ModelSpec(
                name="target",
                juju=JUJU_VERSION,
                k8s="optional",
                s3="optional",
                applications={"worker": AppSpec(charm="worker")},
            )
        ],
    )

    bundle = BundleBuilder(charmhub_client=MachineOnlyLookupCatalog(charm)).build(spec).bundles[0]

    assert bundle.k8s is False
    assert bundle.s3 is True


def test_version_two_omissions_do_not_inherit_legacy_kubernetes() -> None:
    charm = make_charm("worker")
    model = ModelSpec(name="target", juju=JUJU_VERSION, applications={"worker": AppSpec(charm="worker")})
    builder = BundleBuilder(charmhub_client=CapabilityCatalog(charm))

    named = builder.build(SpecFile(version=2, models=[model])).bundles[0]
    legacy = builder.build(SpecFile(models=[model])).bundles[0]

    assert named.k8s is False
    assert "num_units: 1" in named.export()
    assert legacy.features == frozenset({"k8s-api"})
    assert "bundle: kubernetes" in legacy.export()


def test_named_optional_capability_is_selected_when_charm_needs_it() -> None:
    charm = make_charm("worker").model_copy(update={"assumes": CharmAssumesEntry(feature="o7k-api")})
    spec = SpecFile(
        version=2,
        models=[
            ModelSpec(
                name="target",
                juju=JUJU_VERSION,
                openstack="optional",
                applications={"worker": AppSpec(charm="worker")},
            )
        ],
    )

    bundle = BundleBuilder(charmhub_client=CapabilityCatalog(charm)).build(spec).bundles[0]

    assert bundle.openstack is True
    assert bundle.k8s is False


def test_named_capabilities_are_selected_per_model() -> None:
    target = make_charm(
        "target", endpoints={"db": CharmEndpoint(type=EndpointType.REQUIRES, interface="db")}
    ).model_copy(update={"assumes": CharmAssumesEntry(feature="k8s-api")})
    neighbor = make_charm(
        "neighbor", endpoints={"db": CharmEndpoint(type=EndpointType.PROVIDES, interface="db")}
    ).model_copy(update={"assumes": CharmAssumesEntry(feature="s3-api")})
    spec = SpecFile(
        version=2,
        models=[
            ModelSpec(
                name="target",
                controller="controller",
                juju=JUJU_VERSION,
                k8s="required",
                s3="optional",
                applications={"target": AppSpec(charm="target")},
                integrations=[
                    IntegrationSpec(
                        application="target",
                        endpoint="db",
                        remote_application="neighbor",
                        remote_endpoint="db",
                        remote_model="neighbor",
                        remote_controller="controller",
                    )
                ],
            ),
            ModelSpec(
                name="neighbor",
                controller="controller",
                juju=JUJU_VERSION,
                s3="optional",
                applications={"neighbor": AppSpec(charm="neighbor")},
            ),
        ],
    )

    bundles = {
        bundle.model: bundle
        for bundle in BundleBuilder(charmhub_client=CapabilityCatalog(target, neighbor)).build(spec).bundles
    }

    assert (bundles["controller/target"].k8s, bundles["controller/target"].s3) == (True, False)
    assert (bundles["controller/neighbor"].k8s, bundles["controller/neighbor"].s3) == (False, True)


def test_unoffered_named_capability_rejects_charm() -> None:
    charm = make_charm("worker").model_copy(update={"assumes": CharmAssumesEntry(feature="s3-api")})
    spec = SpecFile(
        version=2,
        models=[ModelSpec(name="target", juju=JUJU_VERSION, applications={"worker": AppSpec(charm="worker")})],
    )

    with pytest.raises(UnsatisfiableBundleError):
        BundleBuilder(charmhub_client=CapabilityCatalog(charm)).build(spec)


def test_model_assumptions_are_selected_and_respected() -> None:
    charm = make_charm("worker")
    spec = SpecFile(
        models=[
            ModelSpec(
                name="model",
                juju=JUJU_VERSION,
                applications={"worker": AppSpec(charm="worker")},
                features=frozenset({"k8s-api", "s3-api", "lxd-api"}),
                assumes=[{"any-of": ["s3-api", "lxd-api"]}, "juju >= 3.5"],
            )
        ]
    )

    bundle = BundleBuilder(charmhub_client=CapabilityCatalog(charm)).build(spec).bundles[0]

    assert bundle.features == frozenset({"k8s-api", "lxd-api"})
    assert "bundle: kubernetes" in bundle.export()


def test_unavailable_model_assumption_fails_before_discovery() -> None:
    spec = SpecFile(
        models=[
            ModelSpec(
                name="model",
                juju=JUJU_VERSION,
                applications={"worker": AppSpec(charm="worker")},
                features=frozenset({"k8s-api"}),
                assumes=["s3-api"],
            )
        ]
    )
    with pytest.raises(UnsatisfiableBundleError, match="unsatisfied assumptions.*s3-api"):
        BundleBuilder(charmhub_client=CapabilityCatalog()).build(spec)


@pytest.mark.parametrize("channel", [None, "1/stable/testing"], ids=["unpinned", "explicit-branch"])
def test_solver_only_discovers_branch_releases_when_requested(channel: str | None) -> None:
    # GIVEN a compatible branch on the initial track and a regular release on another track
    worker = make_charm(
        "worker",
        ubuntu_version="20.04",
        endpoints={"host": CharmEndpoint(type=EndpointType.PROVIDES, interface="host", optional=False)},
    )
    initial = make_charm(
        "cni",
        channel="1/stable",
        ubuntu_version="24.04",
        subordinate=True,
        endpoints={"host": CharmEndpoint(type=EndpointType.REQUIRES, interface="host", scope=EndpointScope.CONTAINER)},
    )
    branch = make_charm(
        "cni",
        channel="1/stable/testing",
        ubuntu_version="20.04",
        revision=2,
        subordinate=True,
        endpoints=initial.endpoints,
    )
    regular = make_charm(
        "cni",
        channel="2/stable",
        ubuntu_version="20.04",
        revision=3,
        subordinate=True,
        endpoints=initial.endpoints,
    )

    # WHEN the real solver builds with either no channel pin or an explicit branch
    bundle = build_single_model(
        BundleBuilder(charmhub_client=StrictChannelCatalog(worker, initial, branch, regular)),
        applications={"worker": AppSpec(charm="worker", base="20.04"), "cni": AppSpec(charm="cni", channel=channel)},
        platform="machine",
    )

    # THEN only the explicit selector permits choosing the branch
    assert set(bundle.applications) == {"worker", "cni"}
    assert bundle.applications["cni"].charm == (branch if channel else regular)
    assert len(bundle.integrations) == 1


def test_solver_tries_preferred_releases_before_enumerating_other_channels() -> None:
    # GIVEN many alternative channels, but a stable release already satisfies the constraints
    class PreferredCatalog(StrictChannelCatalog):
        def get_charm_channels(self, charm_name: str) -> list[CharmChannel]:
            raise AssertionError("Preferred releases suffice; channel enumeration is unnecessary")

    worker = make_charm(
        "worker",
        channel="2/stable",
        ubuntu_version="20.04",
        endpoints={"cni": CharmEndpoint(type=EndpointType.PROVIDES, interface="cni", optional=False)},
        constraint_strs=["tracks(charms(endpoint[cni])) <= tracks({self})"],
    )
    initial = make_charm(
        "cni",
        channel="2/stable",
        ubuntu_version="24.04",
        subordinate=True,
        endpoints={"host": CharmEndpoint(type=EndpointType.REQUIRES, interface="cni", scope=EndpointScope.CONTAINER)},
    )
    releases = [
        make_charm(
            "cni",
            channel=f"{track}/{risk}",
            ubuntu_version="20.04",
            revision=track,
            subordinate=True,
            endpoints=initial.endpoints,
        )
        for track in range(2, 12)
        for risk in ("stable", "beta", "edge")
    ]

    # WHEN track and base mismatches are resolved by the real solver
    bundle = build_single_model(
        BundleBuilder(charmhub_client=PreferredCatalog(worker, initial, *releases)),
        applications={"worker": AppSpec(charm="worker", channel="2/stable", base="20.04"), "cni": AppSpec(charm="cni")},
        platform="machine",
    )

    # THEN the preferred stable release is kept, without adding unnecessary applications
    assert set(bundle.applications) == {"worker", "cni"}
    assert bundle.applications["cni"].charm == releases[0]
    assert len(bundle.integrations) == 1


def test_requirements_accumulate_between_discovery_iterations() -> None:
    # GIVEN releases that each satisfy another discovery requirement
    initial = make_charm("cni", channel="1/stable", ubuntu_version="24.04")
    risk_match = make_charm("cni", channel="1/edge", ubuntu_version="24.04", revision=2)
    track_match = make_charm("cni", channel="2/edge", ubuntu_version="24.04", revision=3)
    full_match = make_charm("cni", channel="2/edge", ubuntu_version="20.04", revision=4)
    discovery = CandidateDiscovery(StrictChannelCatalog(initial, risk_match, track_match, full_match))
    alternative = DependencyAlternative(ModelRef(name="model"), 0, "cni", 1)
    model = DomainModel(arch="amd64", platform="machine", juju_version=JujuVersion(major=3, minor=6, patch=0))

    # WHEN requirements arrive separately, THEN each search retains the earlier requirements
    current = initial
    for requirement, expected in [
        (ReleaseRequirements(risk="edge"), risk_match),
        (ReleaseRequirements(track="2"), track_match),
        (ReleaseRequirements(base="20.04"), full_match),
    ]:
        current = next(discovery.candidates(alternative, model, current, requirement, [ReleaseRequirements()]))
        assert current == expected


def test_different_dependency_alternatives_do_not_share_requirements() -> None:
    # GIVEN two anchors that need different releases of the same dependency
    initial = make_charm("cni", channel="1/stable", ubuntu_version="24.04")
    other = make_charm("cni", channel="2/stable", ubuntu_version="20.04", revision=2)
    discovery = CandidateDiscovery(StrictChannelCatalog(initial, other))
    first = DependencyAlternative(ModelRef(name="model"), 0, "cni", 1)
    second = replace(first, anchor_id=2)
    model = DomainModel(arch="amd64", platform="machine", juju_version=JujuVersion(major=3, minor=6, patch=0))

    # WHEN each alternative is searched, THEN its own compatible release is found
    assert (
        next(discovery.candidates(first, model, initial, ReleaseRequirements(track="1"), [ReleaseRequirements()]))
        == initial
    )
    assert (
        next(discovery.candidates(second, model, initial, ReleaseRequirements(base="20.04"), [ReleaseRequirements()]))
        == other
    )


def test_conflicting_hints_remain_alternatives_but_pins_are_hard_restrictions() -> None:
    # GIVEN an earlier hint for a different track
    initial = make_charm("cni", channel="1/stable", ubuntu_version="24.04")
    other = make_charm("cni", channel="2/stable", ubuntu_version="20.04", revision=2)
    discovery = CandidateDiscovery(StrictChannelCatalog(initial, other))
    alternative = DependencyAlternative(ModelRef(name="model"), 0, "cni", 1)
    model = DomainModel(arch="amd64", platform="machine", juju_version=JujuVersion(major=3, minor=6, patch=0))
    list(discovery.candidates(alternative, model, initial, ReleaseRequirements(track="1"), [ReleaseRequirements()]))

    # WHEN another track is requested, THEN both alternatives remain available
    candidates = list(
        discovery.candidates(alternative, model, initial, ReleaseRequirements(track="2"), [ReleaseRequirements()])
    )
    assert initial in candidates and other in candidates
    # A user pin still excludes releases from the other track.
    pinned = list(
        discovery.candidates(
            alternative, model, initial, ReleaseRequirements(track="2"), [ReleaseRequirements(track="1")]
        )
    )
    assert pinned and all(charm.channel.explicit_track == "1" for charm in pinned)


def test_solver_discovers_candidate_matching_track_risk_and_base() -> None:
    # GIVEN partial matches and one release satisfying all three constraints
    worker = make_charm(
        "worker",
        channel="2/edge",
        ubuntu_version="20.04",
        endpoints={"cni": CharmEndpoint(type=EndpointType.PROVIDES, interface="cni", optional=False)},
        constraint_strs=[
            "tracks(charms(endpoint[cni])) <= tracks({self})",
            "risks(charms(endpoint[cni])) <= risks({self})",
        ],
    )
    releases = [
        make_charm(
            "cni",
            channel=channel,
            ubuntu_version=base,
            revision=revision,
            subordinate=True,
            endpoints={
                "host": CharmEndpoint(type=EndpointType.REQUIRES, interface="cni", scope=EndpointScope.CONTAINER)
            },
        )
        for revision, (channel, base) in enumerate(
            [
                ("1/stable", "24.04"),
                ("1/edge", "24.04"),
                ("2/stable", "24.04"),
                ("2/edge", "24.04"),
                ("2/edge", "20.04"),
            ],
            start=1,
        )
    ]
    # WHEN the solver expands the initially incompatible dependency
    bundle = build_single_model(
        BundleBuilder(charmhub_client=StrictChannelCatalog(worker, *releases)),
        applications={"worker": AppSpec(charm="worker", channel="2/edge", base="20.04"), "cni": AppSpec(charm="cni")},
        platform="machine",
    )

    # THEN it selects the complete match without adding a duplicate application
    assert set(bundle.applications) == {"worker", "cni"}
    assert bundle.applications["cni"].charm == releases[-1]
    assert [tuple(map(str, integration.endpoints)) for integration in bundle.integrations] == [
        ("cni:host", "worker:cni")
    ]


@pytest.mark.parametrize("match_risk", [True, False], ids=["risk-and-revision", "revision-only"])
def test_solver_preserves_revision_constraints_without_inventing_a_risk(match_risk: bool) -> None:
    # GIVEN partial matches for risk and revision, plus an optional complete match
    constraints = ["revisions(charms(endpoint[cni])) <= revisions({self})"]
    if match_risk:
        constraints.append("risks(charms(endpoint[cni])) <= risks({self})")
    owner = make_charm(
        "owner",
        channel="2/edge",
        revision=7,
        endpoints={"cni": CharmEndpoint(type=EndpointType.PROVIDES, interface="cni", optional=False)},
        constraint_strs=constraints,
    )
    initial = make_charm(
        "peer",
        channel="2/edge",
        revision=8,
        endpoints={"host": CharmEndpoint(type=EndpointType.REQUIRES, interface="cni")},
    )
    revision_match = make_charm("peer", channel="2/stable", revision=7, endpoints=initial.endpoints)
    complete_match = make_charm("peer", channel="2/edge", revision=7, endpoints=initial.endpoints)
    releases = [owner, initial, revision_match]
    if match_risk:
        releases.append(complete_match)

    # WHEN the real solver resolves an unpinned peer
    bundle = build_single_model(
        BundleBuilder(charmhub_client=StrictChannelCatalog(*releases)),
        applications={"owner": AppSpec(charm="owner", channel="2/edge", revision=7), "peer": AppSpec(charm="peer")},
    )

    # THEN only the requested dimensions restrict the selected release
    assert set(bundle.applications) == {"owner", "peer"}
    assert bundle.applications["peer"].charm == (complete_match if match_risk else revision_match)
    assert len(bundle.integrations) == 1


@pytest.mark.parametrize("channel", ["stable", "latest/stable", "stable/testing"])
def test_subordinate_expansion_preserves_revision_and_channel_pins(channel: str) -> None:
    # GIVEN the pinned revision on both bases and a newer revision on the required base
    worker = make_charm(
        "worker",
        ubuntu_version="20.04",
        endpoints={"host": CharmEndpoint(type=EndpointType.PROVIDES, interface="host", optional=False)},
    )
    initial = make_charm(
        "subordinate",
        channel=channel,
        revision=7,
        ubuntu_version="24.04",
        subordinate=True,
        endpoints={"host": CharmEndpoint(type=EndpointType.REQUIRES, interface="host", scope=EndpointScope.CONTAINER)},
    )
    compatible = initial.model_copy(update={"ubuntu_version": "20.04"})
    newer = compatible.model_copy(update={"revision": 8})

    # WHEN the subordinate must move to the principal's base
    bundle = build_single_model(
        BundleBuilder(charmhub_client=StrictChannelCatalog(worker, initial, newer, compatible)),
        applications={
            "worker": AppSpec(charm="worker", base="20.04"),
            "subordinate": AppSpec(charm="subordinate", channel=channel, revision=7),
        },
        platform="machine",
    )

    # THEN the older revision and channel (including its branch) remain pinned
    assert set(bundle.applications) == {"worker", "subordinate"}
    assert bundle.applications["subordinate"].charm == compatible
    assert len(bundle.integrations) == 1
