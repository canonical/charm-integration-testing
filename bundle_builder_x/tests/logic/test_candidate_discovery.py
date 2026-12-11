# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

from dataclasses import replace

import pytest

from bundle_builder_x.bundle_builder import BundleBuilder, UncompletableBundleError
from bundle_builder_x.candidate_discovery import CandidateDiscovery, DependencyAlternative, ReleaseRequirements
from bundle_builder_x.charm import Charm, CharmAssumesEntry, CharmChannel, CharmEndpoint, EndpointScope, EndpointType
from bundle_builder_x.domain import DomainModel, ModelRef
from bundle_builder_x.juju_version import JujuVersion
from bundle_builder_x.snapstore import SnapstoreClient
from bundle_builder_x.spec import AppSpec, ModelSpec, SpecFile

from .conftest import CharmhubClientStub, StrictChannelCatalog, build_multi_model, build_single_model, make_charm


class _FeatureCatalog(CharmhubClientStub):
    def charm_from_store(
        self,
        charm_name: str,
        ubuntu_arch: str,
        juju_version: JujuVersion | None = None,
        features: frozenset[str] | None = None,
        charm_track: str | None = None,
        charm_risk: str | None = None,
        charm_revision: int | None = None,
        ubuntu_version: str | None = None,
        charm_branch: str | None = None,
    ) -> Charm:
        charm = super().charm_from_store(
            charm_name,
            ubuntu_arch,
            juju_version,
            features,
            charm_track,
            charm_risk,
            charm_revision,
            ubuntu_version,
            charm_branch,
        )
        assert features is not None
        return self._ensure_compatibility(charm, juju_version, features)


def test_required_features_minimize_across_selected_charms() -> None:
    worker = make_charm("worker").model_copy(update={"assumes": CharmAssumesEntry(feature="s3-api")})
    storage = make_charm("storage").model_copy(
        update={
            "assumes": CharmAssumesEntry(
                any_of=frozenset({CharmAssumesEntry(feature="s3-api"), CharmAssumesEntry(feature="metrics-api")})
            )
        }
    )
    spec = SpecFile(
        models=[
            ModelSpec(
                name="target",
                juju="3.6.4",
                applications={"worker": AppSpec(charm="worker"), "storage": AppSpec(charm="storage")},
                features=frozenset({"k8s-api", "s3-api", "metrics-api"}),
            )
        ]
    )
    bundle = BundleBuilder(_FeatureCatalog(worker, storage)).build(spec).bundles[0]
    assert bundle.required_features == frozenset({"s3-api"})


def test_model_flags_report_only_declared_charm_requirements() -> None:
    worker = make_charm("worker").model_copy(update={"assumes": CharmAssumesEntry(feature="s3-api")})
    spec = SpecFile(
        models=[
            ModelSpec(
                name="target",
                juju="3.6.4",
                applications={"worker": AppSpec(charm="worker")},
                k8s_api=True,
                s3_api=True,
            )
        ]
    )

    bundle = BundleBuilder(_FeatureCatalog(worker)).build(spec).bundles[0]

    assert bundle.s3_api is True
    assert bundle.k8s_api is False
    assert bundle.lxd_api is False
    assert bundle.o7k_api is False
    assert "s3-api" not in bundle.export()


def test_multi_model_helper_preserves_capability_flags() -> None:
    builder = BundleBuilder(_FeatureCatalog(make_charm("worker"), make_charm("neighbor")))
    models = [
        ModelSpec(name="target", juju="3.6.4", k8s_api=True, applications={"worker": AppSpec(charm="worker")}),
        ModelSpec(name="neighbor", juju="3.6.4", lxd_api=True, applications={"neighbor": AppSpec(charm="neighbor")}),
    ]

    solution = build_multi_model(builder, models)

    assert {bundle.model for bundle in solution.bundles} == {"target", "neighbor"}


def test_required_features_reuses_mandatory_model_features() -> None:
    worker = make_charm("worker").model_copy(
        update={
            "assumes": CharmAssumesEntry(
                any_of=frozenset({CharmAssumesEntry(feature="juju"), CharmAssumesEntry(feature="aaa-api")})
            )
        }
    )
    spec = SpecFile(
        models=[
            ModelSpec(
                name="target",
                juju="3.6.4",
                applications={"worker": AppSpec(charm="worker")},
                features=frozenset({"k8s-api", "aaa-api"}),
            )
        ]
    )
    bundle = BundleBuilder(_FeatureCatalog(worker)).build(spec).bundles[0]
    assert bundle.required_features == frozenset()


def test_required_features_exclude_unrelated_offered_features() -> None:
    worker = make_charm("worker")
    spec = SpecFile(
        models=[
            ModelSpec(
                name="target",
                juju="3.6",
                applications={"worker": AppSpec(charm="worker")},
                features=frozenset({"k8s-api", "metrics-api"}),
            )
        ]
    )
    bundle = BundleBuilder(_FeatureCatalog(worker)).build(spec).bundles[0]
    assert bundle.required_features == frozenset()


def test_required_features_exclude_version_resolved_from_channel() -> None:
    class SnapstoreStub(SnapstoreClient):
        def resolve_snap_version(self, snap: str, channel: str) -> str:
            return "3.6.21-genericlinux-amd64"

    spec = SpecFile(
        models=[
            ModelSpec(
                name="target",
                juju="3/stable",
                applications={"worker": AppSpec(charm="worker")},
                features=frozenset({"k8s-api"}),
            )
        ]
    )
    bundle = BundleBuilder(_FeatureCatalog(make_charm("worker")), SnapstoreStub()).build(spec).bundles[0]
    assert bundle.required_features == frozenset()


def test_incompatible_dependency_is_skipped_for_compatible_candidate() -> None:
    worker = make_charm(
        "worker",
        endpoints={"storage": CharmEndpoint(type=EndpointType.REQUIRES, interface="s3", optional=False)},
    )
    incompatible = make_charm(
        "a-incompatible",
        endpoints={"storage": CharmEndpoint(type=EndpointType.PROVIDES, interface="s3")},
    ).model_copy(update={"assumes": CharmAssumesEntry(feature="k8s-api")})
    compatible = make_charm(
        "b-compatible",
        endpoints={"storage": CharmEndpoint(type=EndpointType.PROVIDES, interface="s3")},
    )

    bundle = build_single_model(
        BundleBuilder(_FeatureCatalog(worker, incompatible, compatible)),
        applications={"worker": AppSpec(charm="worker")},
        platform="machine",
    )

    assert {app.charm.name for app in bundle.applications.values()} == {"worker", "b-compatible"}


def test_required_features_include_only_selected_dependencies_in_each_model() -> None:
    worker = make_charm(
        "worker",
        endpoints={"storage": CharmEndpoint(type=EndpointType.REQUIRES, interface="s3", optional=False)},
    )
    storage = make_charm(
        "storage",
        endpoints={"storage": CharmEndpoint(type=EndpointType.PROVIDES, interface="s3")},
    ).model_copy(
        update={
            "assumes": CharmAssumesEntry(
                all_of=frozenset(
                    {
                        CharmAssumesEntry(feature="s3-api"),
                        CharmAssumesEntry(feature="unsupported-example"),
                        CharmAssumesEntry(feature="juju"),
                        CharmAssumesEntry(feature="k8s-api"),
                    }
                )
            )
        }
    )
    neighbor = make_charm("neighbor")
    spec = SpecFile(
        models=[
            ModelSpec(
                name="target",
                juju="3.6.4",
                applications={"worker": AppSpec(charm="worker")},
                features=frozenset({"k8s-api", "s3-api", "unsupported-example"}),
            ),
            ModelSpec(
                name="neighbor",
                juju="3.6.4",
                applications={"neighbor": AppSpec(charm="neighbor")},
                features=frozenset({"lxd-api", "s3-api"}),
            ),
        ]
    )

    solution = BundleBuilder(_FeatureCatalog(worker, storage, neighbor)).build(spec)
    bundles = {bundle.model: bundle for bundle in solution.bundles}

    assert {app.charm.name for app in bundles["target"].applications.values()} == {"worker", "storage"}
    assert bundles["target"].required_features == frozenset({"k8s-api", "s3-api", "unsupported-example"})
    assert bundles["neighbor"].required_features == frozenset()


@pytest.mark.parametrize(
    ("extra_features", "succeeds"),
    [
        (frozenset(), False),
        (frozenset({"s3-api"}), True),
        (frozenset({"s3-api", "metrics-api", "other-api"}), True),
    ],
)
def test_offering_more_services_never_breaks_a_successful_build(extra_features: frozenset[str], succeeds: bool) -> None:
    worker = make_charm(
        "worker",
        endpoints={"storage": CharmEndpoint(type=EndpointType.REQUIRES, interface="s3", optional=False)},
    )
    storage = make_charm(
        "storage",
        endpoints={"storage": CharmEndpoint(type=EndpointType.PROVIDES, interface="s3")},
    ).model_copy(update={"assumes": CharmAssumesEntry(feature="s3-api")})
    builder = BundleBuilder(_FeatureCatalog(worker, storage))
    base = frozenset({"k8s-api"})

    spec = SpecFile(
        models=[
            ModelSpec(
                name="target",
                juju="3.6.4",
                applications={"worker": AppSpec(charm="worker")},
                features=base | extra_features,
            )
        ]
    )
    if not succeeds:
        with pytest.raises(UncompletableBundleError):
            builder.build(spec)
    else:
        assert builder.build(spec).bundles[0].required_features == frozenset({"s3-api"})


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
    model = DomainModel(
        arch="amd64", features=frozenset({"lxd-api"}), juju_version=JujuVersion(major=3, minor=6, patch=0)
    )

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
    model = DomainModel(
        arch="amd64", features=frozenset({"lxd-api"}), juju_version=JujuVersion(major=3, minor=6, patch=0)
    )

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
    model = DomainModel(
        arch="amd64", features=frozenset({"lxd-api"}), juju_version=JujuVersion(major=3, minor=6, patch=0)
    )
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
