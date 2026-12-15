# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import json
import sys
from pathlib import Path
from textwrap import dedent
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from juju import JujuVersion
from test_suite.fixtures.run_spec.legacy import legacy_offered_features

pytest_plugins = ["pytester"]
_TEMPLATES = Path(__file__).parent / "bundle_templates"


@pytest.mark.parametrize(
    ("damage", "omit_channel"),
    [
        (None, False),
        ("context", False),
        ("artifact", False),
        ("contents", False),
        ("digest", False),
        ("architecture", False),
        (None, True),
    ],
)
def test_local_bundle_resume_preserves_context(
    pytester: pytest.Pytester, damage: str | None, omit_channel: bool
) -> None:
    conftest = (
        _FIXTURES
        + _CATALOG
        + dedent("""
        from bundle_builder_x.charmhub_http import RefreshResponse
        from unittest.mock import Mock

        @pytest.fixture(scope="session", autouse=True)
        def configure_store(charmhub_client, request):
            charmhub_client.http_client = Mock()
            charmhub_client.http_client.refresh.return_value = RefreshResponse(
                name="nrpe",
                error=RefreshResponse.Error(code="name-not-found", message="Name not found"),
            )
            if request.config.getoption("--current-state") == "deployed":
                blocked = Mock(side_effect=AssertionError("Resume must not query Charmhub"))
                charmhub_client.charm_from_store = blocked
                charmhub_client.http_client.refresh = blocked
    """)
    )
    pytester.makeconftest(conftest)
    artifact = pytester.path / "nrpe.charm"
    with ZipFile(artifact, "w") as archive:
        archive.writestr(
            "metadata.yaml",
            "name: nrpe\nrequires:\n  general-info:\n    interface: juju-info\nresources:\n  test-file:\n    type: file\n",
        )
        archive.writestr("manifest.yaml", "bases:\n- name: ubuntu\n  channel: '22.04'\n  architectures: [amd64]\n")
    test_file = pytester.makepyfile(
        f"""
        from test_suite.test_build_bundle import test_build_bundle
        def test_comparison(target_downgrade_revision):
            assert target_downgrade_revision == {None if omit_channel else 200}
        """
    )
    bundle = pytester.path / "saved.yaml"
    result = pytester.runpytest(
        "--target-charm",
        "nrpe",
        "--target-charm-file",
        str(artifact),
        *([] if omit_channel else ["--target-channel", "1/stable"]),
        "--target-revision",
        "42",
        "--target-resource",
        "test-file=/tmp/test-data",
        "--target-application",
        "target",
        "--target-endpoint",
        "general-info",
        "--neighbor-charm",
        "ubuntu",
        "--neighbor-application",
        "neighbor",
        "--neighbor-endpoint",
        "juju-info",
        "--target-cloud",
        "localhost",
        "--target-platform",
        "machine",
        "--neighbor-platform",
        "machine",
        "--target-bundle",
        str(bundle),
        "--mermaid-output",
        str(pytester.path / "bundle.mmd"),
        "-q",
    )
    result.assert_outcomes(passed=2)
    context = bundle.with_suffix(".local-charm.json")
    bundle.write_text(
        bundle.read_text() + "\n---\napplications:\n  target:\n    resources:\n      test-file: /tmp/overlay-data\n"
    )
    original = bundle.read_text()
    if damage == "context":
        context.unlink()
    elif damage == "artifact":
        artifact.unlink()
    elif damage == "contents":
        with ZipFile(artifact, "a") as archive:
            archive.writestr("changed-payload.txt", "Different bits, same metadata and path")
    elif damage == "digest":
        saved = json.loads(context.read_text())
        saved.pop("sha256", None)
        context.write_text(json.dumps(saved))
    test_file.write_text(
        dedent("""
        def test_resume(target_resolved_charm_for_refresh):
            target = target_resolved_charm_for_refresh
            assert target.source_path.name == "nrpe.charm"
            assert target.revision == 42
            assert str(target.channel) == "1/stable"
            assert target.resources["test-file"] == ["/tmp/overlay-data"]
    """).replace("1/stable", "latest/stable" if omit_channel else "1/stable")
    )
    pytester.makeconftest(
        conftest
        + dedent("""
        @pytest.fixture(scope="session")
        def bundle_solution():
            pytest.fail("Resume must not rebuild the bundle")
    """)
    )
    result = pytester.runpytest(
        "--current-state",
        "deployed",
        "--target-controller",
        "existing",
        "--target-model",
        "existing",
        "--target-application",
        "target",
        "--target-platform",
        "machine",
        "--target-bundle",
        str(bundle),
        "--target-arch",
        "arm64" if damage == "architecture" else "amd64",
        "--target-channel",
        "9/edge",
        "--target-revision",
        "99",
        "-q",
    )
    result.assert_outcomes(**({"passed": 1} if damage is None else {"errors": 1}))
    if damage == "context":
        result.stdout.fnmatch_lines(["*Local bundle resume requires saved compatibility context*"])
    elif damage == "artifact":
        result.stdout.fnmatch_lines(["*FileNotFoundError*"])
    elif damage == "contents":
        result.stdout.fnmatch_lines(["*Local charm SHA-256 does not match saved context*"])
    elif damage == "digest":
        result.stdout.fnmatch_lines(["*sha256*", "*Field required*"])
    elif damage == "architecture":
        result.stdout.fnmatch_lines(["*Saved local charm context does not match*"])
    assert bundle.read_text() == original


@pytest.mark.parametrize("use_spec", [False, True], ids=["legacy", "run-spec"])
def test_local_cli_inputs_build_a_local_target(pytester: pytest.Pytester, use_spec: bool) -> None:
    pytester.makeconftest(_FIXTURES + _CATALOG)
    artifact = pytester.path / "nrpe.charm"
    with ZipFile(artifact, "w") as archive:
        archive.writestr(
            "metadata.yaml",
            "name: nrpe\nrequires:\n  general-info:\n    interface: juju-info\nresources:\n  test-file:\n    type: file\n",
        )
        archive.writestr("manifest.yaml", "bases:\n- name: ubuntu\n  channel: '22.04'\n  architectures: [amd64]\n")
    pytester.makepyfile("""
        import yaml
        def test_local_target(
            bundle_solution, target_resolved_charm, target_downgrade_revision, target_downgrade_resources, charmhub_client
        ):
            target = bundle_solution.bundles[0].applications["target"]
            assert target.charm == target_resolved_charm
            assert target.charm.source_path.name == "nrpe.charm"
            assert target.charm.revision == 0
            assert str(target.charm.channel) == "1/stable"
            exported = yaml.safe_load(bundle_solution.bundles[0].export())["applications"]["target"]
            assert exported["charm"] == str(target.charm.source_path)
            assert exported["resources"] == {"test-file": "/tmp/test-data"}
            assert "channel" not in exported and "revision" not in exported
            assert target_downgrade_revision == 200
            assert charmhub_client.last_revision is None
            assert target_downgrade_resources == {"test-file": 7}
            assert charmhub_client.resource_lookups == [("nrpe", 200)]
    """)
    if use_spec:
        spec = pytester.path / "spec.yaml"
        spec.write_text(
            "target:\n  charm: nrpe\n  application: target\n  channel: 1/stable\n  endpoint: general-info\n"
            "neighbor:\n  charm: ubuntu\n  application: neighbor\n  endpoint: juju-info\n",
            encoding="utf-8",
        )
        inputs = ["--spec", str(spec)]
    else:
        inputs = [
            "--target-charm",
            "nrpe",
            "--target-channel",
            "1/stable",
            "--target-application",
            "target",
            "--target-endpoint",
            "general-info",
            "--neighbor-charm",
            "ubuntu",
            "--neighbor-application",
            "neighbor",
            "--neighbor-endpoint",
            "juju-info",
        ]
    result = pytester.runpytest(
        *inputs,
        "--target-charm-file",
        str(artifact),
        "--target-resource",
        "test-file=/tmp/test-data",
        "--target-cloud",
        "localhost",
        "--target-platform",
        "machine",
        "--neighbor-platform",
        "machine",
        "-q",
    )
    result.assert_outcomes(passed=1)


@pytest.mark.parametrize(
    ("platform", "substrate"),
    [("kubernetes", "k8s-api"), ("machine", "lxd-api")],
)
def test_legacy_offered_features(platform: str, substrate: str) -> None:
    assert legacy_offered_features(platform, "arm64", JujuVersion(3, 6, 29)) == frozenset(
        {substrate, "arch=arm64", "juju=3.6.29", "juju", "s3-api"}
    )


_FIXTURES = (_TEMPLATES / "fixtures.py").read_text() + "\n"

_CATALOG = (_TEMPLATES / "catalog.py").read_text() + "\n"


@pytest.mark.parametrize(
    ("target_substrate", "neighbor_substrate", "target_platform", "neighbor_platform"),
    [
        ("o7k-api", "k8s-api", "machine", "kubernetes"),
        ("k8s-api", "o7k-api", "kubernetes", "machine"),
    ],
)
def test_bundle_preserves_each_requested_substrate(
    pytester: pytest.Pytester,
    target_substrate: str,
    neighbor_substrate: str,
    target_platform: str,
    neighbor_platform: str,
) -> None:
    pytester.makeconftest(_FIXTURES + _CATALOG)
    spec = pytester.path / "spec.yaml"
    spec.write_text(
        f"""
topology: cross-controller
target:
  charm: nrpe
  endpoint: general-info
  {target_substrate}: true
neighbor:
  charm: ubuntu
  endpoint: juju-info
  channel: 1/stable
  revision: 41
  {neighbor_substrate}: true
""",
        encoding="utf-8",
    )
    pytester.makepyfile(
        f"""
        import pytest

        class BuilderProbe:
            def build(self, spec):
                return spec

        @pytest.fixture(scope="session")
        def bundle_builder():
            return BuilderProbe()

        def test_bundle(bundle_solution):
            target, neighbor = bundle_solution.models
            assert target.platform == {target_platform!r}
            assert {target_substrate!r} in target.features
            assert "lxd-api" not in target.features
            assert neighbor.platform == {neighbor_platform!r}
            assert {neighbor_substrate!r} in neighbor.features
            assert "lxd-api" not in neighbor.features
            assert neighbor.applications["ubuntu"].channel == "1/stable"
            assert neighbor.applications["ubuntu"].revision == 41
        """
    )

    result = pytester.runpytest(
        "-q",
        "--spec",
        str(spec),
        "--current-state",
        "no_bundle",
        "--prefix",
        "bundle-test",
        "--neighbor-cloud",
        "localhost",
        "--neighbor-platform",
        "machine",
    )

    result.assert_outcomes(passed=1)


def test_resumed_and_historical_lookups_preserve_openstack_capability(pytester: pytest.Pytester) -> None:
    pytester.makeconftest(
        _FIXTURES
        + _CATALOG
        + """
class HistoricalRevisions:
    def iter_historical_revisions_with_passing_deploy(self, **kwargs):
        return [50]

@pytest.fixture(scope="session")
def test_observer_client():
    return HistoricalRevisions()
"""
    )
    spec = pytester.path / "spec.yaml"
    spec.write_text("target:\n  charm: nrpe\n  application: target\n  o7k-api: true\n", encoding="utf-8")
    bundle = pytester.path / "saved.yaml"
    bundle.write_text(
        "applications:\n  target:\n    charm: nrpe\n    revision: 200\n    channel: 1/stable\n    base: ubuntu@22.04\n"
    )
    pytester.makepyfile(
        """
        def test_resolved(target_resolved_charm, charmhub_client):
            assert target_resolved_charm.revision == 200
            assert "o7k-api" in charmhub_client.last_features
            assert "lxd-api" not in charmhub_client.last_features

        def test_historical(target_downgrade_revision, charmhub_client):
            assert target_downgrade_revision == 50
            assert "o7k-api" in charmhub_client.last_features
            assert "lxd-api" not in charmhub_client.last_features
        """
    )

    result = pytester.runpytest(
        "-q",
        "--spec",
        str(spec),
        "--current-state",
        "deployed",
        "--target-controller",
        "existing",
        "--target-model",
        "existing",
        "--target-bundle",
        str(bundle),
    )

    result.assert_outcomes(passed=2)


def test_local_resume_preserves_run_spec_capabilities(pytester: pytest.Pytester) -> None:
    from test_suite.fixtures.bundle import LocalCharmContext, _artifact_sha256

    from bundle_builder_x import CharmChannel

    pytester.makeconftest(_FIXTURES + _CATALOG)
    artifact = pytester.path / "nrpe.charm"
    with ZipFile(artifact, "w") as archive:
        archive.writestr("metadata.yaml", "name: nrpe\nassumes:\n- o7k-api\n")
        archive.writestr("manifest.yaml", "bases:\n- name: ubuntu\n  channel: '22.04'\n  architectures: [amd64]\n")
    spec = pytester.path / "spec.yaml"
    spec.write_text("target:\n  charm: nrpe\n  application: target\n  o7k-api: true\n", encoding="utf-8")
    bundle = pytester.path / "saved.yaml"
    bundle.write_text(f"applications:\n  target:\n    charm: {artifact}\n    base: ubuntu@22.04\n", encoding="utf-8")
    context = LocalCharmContext(
        path=artifact,
        sha256=_artifact_sha256(artifact),
        name="nrpe",
        channel=CharmChannel.model_validate("1/stable"),
        revision=42,
        architecture="amd64",
        base="22.04",
    )
    bundle.with_suffix(".local-charm.json").write_text(context.model_dump_json(), encoding="utf-8")
    pytester.makepyfile("""
        def test_resolved(target_resolved_charm):
            assert target_resolved_charm.source_path.name == "nrpe.charm"
    """)

    result = pytester.runpytest(
        "-q",
        "--spec",
        str(spec),
        "--current-state",
        "deployed",
        "--target-controller",
        "existing",
        "--target-model",
        "existing",
        "--target-bundle",
        str(bundle),
        "--target-arch",
        "amd64",
    )

    result.assert_outcomes(passed=1)


@pytest.mark.parametrize("cmr", [False, True], ids=["solver-alternative", "cmr"])
def test_target_uses_the_exported_solution(pytester: pytest.Pytester, cmr: bool) -> None:
    # GIVEN the default target base is incompatible with its principal
    pytester.makeconftest(_FIXTURES + _CATALOG)
    pytester.makepyfile(
        test_00_selection="""
        def test_selection_before_export(target_resolved_charm, charmhub_client):
            default = charmhub_client.charm_from_store(charm_name="nrpe", ubuntu_arch="amd64")
            assert default.revision == 100
            assert target_resolved_charm.revision == 200
            assert str(target_resolved_charm.channel) == "1/stable"
            assert target_resolved_charm.ubuntu_version == "22.04"
        """,
        test_01_export="from test_suite.test_build_bundle import test_build_bundle",
        test_02_verify=(_TEMPLATES / "verify_export.py").read_text(),
        test_03_restore="""
        import logging
        from test_suite import test_downgrade_charm as downgrade_module
        from test_suite import test_upgrade_charm as module

        class JujuStub:
            logger = logging.getLogger("restore")
            refreshed = None

            def refresh_application(self, **kwargs):
                self.refreshed = kwargs

            def wait_for_application_revision(self, **kwargs):
                pass

            def multi_model_idle_for_period(self, *args, **kwargs):
                pass

            def application_revision(self, **kwargs):
                return self.refreshed["revision"]

            def validate_model(self, **kwargs):
                pass

        def test_restore_bundle_release(target_resolved_charm_for_refresh, target_model_ref, neighbor_model_ref, target_bundle):
            juju = JujuStub()
            module.test_upgrade_charm(
                juju_client=juju,
                target_downgrade_revision=50,
                target_model_ref=target_model_ref,
                neighbor_model_ref=neighbor_model_ref,
                target_application="target",
                target_resolved_charm_for_refresh=target_resolved_charm_for_refresh,
                target_bundle=target_bundle,
            )
            assert juju.refreshed["revision"] == 200
            assert juju.refreshed["channel"] == "1/stable"

        def test_downgrade_uses_bundle_release(
            target_resolved_charm_for_refresh, target_model_ref, neighbor_model_ref, target_downgrade_resources
        ):
            juju = JujuStub()
            downgrade_module.test_downgrade_charm(
                juju_client=juju,
                target_downgrade_revision=50,
                target_downgrade_resources=target_downgrade_resources,
                target_model_ref=target_model_ref,
                neighbor_model_ref=neighbor_model_ref,
                target_application="target",
                target_resolved_charm_for_refresh=target_resolved_charm_for_refresh,
            )
            assert juju.refreshed["revision"] == 50
            assert juju.refreshed["channel"] == "1/stable"
            assert juju.refreshed["resources"] is None
        """,
        test_04_source="""
        import pytest
        from test_suite.fixtures.charm_source import target_charm_source

        class DownloadProbe:
            def download_charm(self, name, revision, destination):
                raise RuntimeError(f"Download requested: {name} revision {revision}")

        @pytest.fixture(scope="session")
        def juju_client():
            return DownloadProbe()

        def test_lint_source_downloads_selected_revision(request):
            with pytest.raises(RuntimeError, match="Download requested: nrpe revision 200"):
                request.getfixturevalue("target_charm_source")
        """,
    )
    args = [
        "--target-charm",
        "nrpe",
        "--target-application",
        "target",
        "--target-endpoint",
        "general-info",
        "--neighbor-charm",
        "ubuntu",
        "--neighbor-application",
        "neighbor",
        "--neighbor-endpoint",
        "juju-info",
        "--target-platform",
        "machine",
        "--current-state",
        "no_bundle",
        "--prefix",
        "bundle-test",
        "--mermaid-output",
        str(pytester.path / "bundle.mmd"),
    ]
    if cmr:
        args += [
            "--neighbor-cloud",
            "localhost",
            "--target-channel",
            "1/stable",
            "--target-revision",
            "200",
            "--neighbor-arch",
            "arm64",
        ]

    # WHEN selection runs before bundle export, using real fixtures and the real solver
    result = pytester.runpytest(*args, "-q")

    # THEN selection and exported deployment both use the same release, with one build
    result.assert_outcomes(passed=6)
    if cmr:
        assert (pytester.path / "generated-neighbor-bundle.yaml").is_file()


@pytest.mark.parametrize(
    ("selectors", "expected_revision", "requested_revision", "expected_track", "expected_risk"),
    [
        pytest.param(
            "    revision: 200\n    channel: 1/stable\n    base: ubuntu@22.04\n",
            200,
            200,
            "1",
            "stable",
            id="pinned",
        ),
        pytest.param(
            "    channel: 1/stable\n    base: ubuntu@22.04\n",
            200,
            None,
            "1",
            "stable",
            id="channel-and-base",
        ),
        pytest.param("", 100, None, None, None, id="charm-only"),
        pytest.param("    channel: stable\n", 100, None, None, "stable", id="default-track"),
    ],
)
def test_resumed_run_uses_saved_target_selectors(
    pytester: pytest.Pytester,
    monkeypatch: pytest.MonkeyPatch,
    selectors: str,
    expected_revision: int,
    requested_revision: int | None,
    expected_track: str | None,
    expected_risk: str | None,
) -> None:
    # GIVEN a saved bundle with an unpinned neighbor and optional target selectors
    bundle = pytester.path / "saved.yaml"
    bundle.write_text(
        "applications:\n  target:\n    charm: nrpe\n" + selectors + "  neighbor:\n    charm: ubuntu\n"
        "---\napplications:\n  target:\n    offers: {}\n"
    )
    pytester.makeconftest(
        _FIXTURES
        + _CATALOG
        + dedent("""
        @pytest.fixture(scope="session")
        def bundle_solution():
            pytest.fail("A resumed run must not synthesize a replacement bundle")
        """)
    )
    monkeypatch.setenv(
        "BUNDLE_TEST_EXPECTED",
        json.dumps(
            {
                "revision": expected_revision,
                "requested_revision": requested_revision,
                "track": expected_track,
                "risk": expected_risk,
            }
        ),
    )
    pytester.makepyfile((_TEMPLATES / "verify_resumed.py").read_text())
    if requested_revision is None:
        pytester.makepyfile(
            test_downgrade="""
            import pytest

            def test_downgrade_requires_original_revision(target_downgrade_revision):
                if target_downgrade_revision is None:
                    pytest.skip("No original target revision is available for refresh.")
                raise AssertionError("Downgrade must not run without an original revision")
            """
        )
    original = bundle.read_text()

    # WHEN resuming with selectors that would otherwise choose the default release
    result = pytester.runpytest(
        "--current-state",
        "deployed",
        "--target-controller",
        "existing",
        "--target-model",
        "existing",
        "--target-application",
        "target",
        "--target-platform",
        "machine",
        "--target-bundle",
        str(bundle),
        "-q",
        "-rs",
    )

    # THEN lookup honors saved selectors, while the test decides to skip when refresh is unavailable
    if requested_revision is None:
        result.assert_outcomes(passed=2, skipped=1)
        result.stdout.fnmatch_lines(
            ["*SKIPPED *test_downgrade.py:*No original target revision is available for refresh.*"]
        )
    else:
        result.assert_outcomes(passed=2)
    assert bundle.read_text() == original


def test_unavailable_saved_release_returns_none_for_refresh(pytester: pytest.Pytester) -> None:
    # GIVEN a saved bundle whose pinned revision is absent from Charmhub
    bundle = pytester.path / "saved.yaml"
    bundle.write_text("applications:\n  target:\n    charm: nrpe\n    revision: 999\n")
    pytester.makeconftest(_FIXTURES + _CATALOG)
    pytester.makepyfile(
        """
        def test_target_resolution_returns_none(target_resolved_charm):
            assert target_resolved_charm is None

        def test_refresh_requires_resolved_target(target_resolved_charm_for_refresh):
            assert target_resolved_charm_for_refresh is None
        """
    )

    # WHEN resuming with the unavailable revision
    result = pytester.runpytest(
        "--current-state",
        "deployed",
        "--target-controller",
        "existing",
        "--target-model",
        "existing",
        "--target-application",
        "target",
        "--target-platform",
        "machine",
        "--target-bundle",
        str(bundle),
        "-q",
        "-rs",
    )

    # THEN resolution returns None without making the test case skip
    result.assert_outcomes(passed=2)


def test_unexpected_charmhub_response_remains_an_error(pytester: pytest.Pytester) -> None:
    # GIVEN a saved bundle whose Charmhub lookup receives an unexpected store response
    bundle = pytester.path / "saved.yaml"
    bundle.write_text("applications:\n  target:\n    charm: nrpe\n    revision: 100\n")
    pytester.makeconftest(
        _FIXTURES
        + _CATALOG
        + dedent("""
        from bundle_builder_x import ReleaseRequest, UnexpectedStoreResponseError

        @pytest.fixture(scope="session")
        def charmhub_client():
            class UnexpectedResponse:
                def charm_from_store(self, **kwargs):
                    raise UnexpectedStoreResponseError(
                        request=ReleaseRequest(charm_name="nrpe"),
                        detail="Synthetic malformed store response",
                    )
            return UnexpectedResponse()
        """)
    )
    pytester.makepyfile(
        """
        def test_target_resolution(target_resolved_charm):
            pass
        """
    )

    # WHEN resolving the pinned release
    result = pytester.runpytest(
        "--current-state",
        "deployed",
        "--target-controller",
        "existing",
        "--target-model",
        "existing",
        "--target-application",
        "target",
        "--target-platform",
        "machine",
        "--target-bundle",
        str(bundle),
        "-q",
    )

    # THEN the unexpected store response propagates instead of returning None
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*UnexpectedStoreResponseError*"])


def test_unexpected_store_response_in_bundle_synthesis_remains_an_error(pytester: pytest.Pytester) -> None:
    # GIVEN a fresh bundle synthesis with an unexpected Charmhub error
    pytester.makeconftest(
        _FIXTURES
        + _CATALOG
        + dedent("""
        from bundle_builder_x import ReleaseRequest, UnexpectedStoreResponseError

        @pytest.fixture(scope="session")
        def bundle_solution():
            raise UnexpectedStoreResponseError(
                request=ReleaseRequest(charm_name="nrpe"),
                detail="Synthetic malformed store response",
            )
        """)
    )
    pytester.makepyfile(
        """
        def test_target_resolution(target_resolved_charm):
            pass
        """
    )

    # WHEN resolving the lint target, THEN the unexpected error remains a failure
    result = pytester.runpytest(
        "--target-charm",
        "nrpe",
        "--target-application",
        "target",
        "--target-endpoint",
        "general-info",
        "--neighbor-charm",
        "ubuntu",
        "--neighbor-application",
        "neighbor",
        "--neighbor-endpoint",
        "juju-info",
        "--target-platform",
        "machine",
        "--current-state",
        "no_bundle",
        "--prefix",
        "bundle-test",
        "--mermaid-output",
        str(pytester.path / "bundle.mmd"),
        "-q",
    )
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*UnexpectedStoreResponseError*"])


def test_target_downgrade_uses_compatible_historical_revision(pytester: pytest.Pytester) -> None:
    # GIVEN the historical revision list includes an incompatible candidate first
    pytester.makeconftest(
        _FIXTURES
        + _CATALOG
        + """
class HistoricalRevisions:
    def iter_historical_revisions_with_passing_deploy(self, **kwargs):
        return [70, 60, 50]

@pytest.fixture(scope="session")
def test_observer_client():
    return HistoricalRevisions()
"""
    )
    bundle = pytester.path / "saved.yaml"
    bundle.write_text(
        "applications:\n"
        "  target:\n"
        "    charm: nrpe\n"
        "    revision: 200\n"
        "    channel: 1/stable\n"
        "    base: ubuntu@22.04\n"
    )
    pytester.makepyfile((_TEMPLATES / "verify_downgrade.py").read_text())

    # WHEN downgrade selection checks candidates against the resumed target environment
    result = pytester.runpytest(
        "--current-state",
        "deployed",
        "--target-controller",
        "existing",
        "--target-model",
        "existing",
        "--target-application",
        "target",
        "--target-platform",
        "machine",
        "--target-bundle",
        str(bundle),
        "--target-downgrade-revision",
        "default",
        "-q",
    )

    # THEN it skips the unsupported platform and selects the compatible revision
    result.assert_outcomes(passed=1)


def test_unexpected_store_error_in_historical_lookup_remains_an_error(pytester: pytest.Pytester) -> None:
    # GIVEN a historical revision lookup with an unexpected Charmhub response
    pytester.makeconftest(
        _FIXTURES
        + _CATALOG
        + """
class UnexpectedCatalog(Catalog):
    def charm_from_store(self, *args, **kwargs):
        if kwargs.get("charm_revision") == 60:
            raise UnexpectedStoreResponseError(
                request=ReleaseRequest(charm_name="nrpe", platform="machine", revision=60),
                detail="Synthetic unexpected store response",
            )
        return super().charm_from_store(*args, **kwargs)

@pytest.fixture(scope="session")
def charmhub_client(is_cmr_test):
    return UnexpectedCatalog(is_cmr_test)

class HistoricalRevisions:
    def iter_historical_revisions_with_passing_deploy(self, **kwargs):
        return [60]

@pytest.fixture(scope="session")
def test_observer_client():
    return HistoricalRevisions()
"""
    )
    bundle = pytester.path / "saved.yaml"
    bundle.write_text(
        "applications:\n"
        "  target:\n"
        "    charm: nrpe\n"
        "    revision: 200\n"
        "    channel: 1/stable\n"
        "    base: ubuntu@22.04\n"
    )
    pytester.makepyfile(
        """
        def test_downgrade_revision(target_downgrade_revision):
            pass
        """
    )

    # WHEN downgrade selection queries Charmhub for the historical revision
    result = pytester.runpytest(
        "--current-state",
        "deployed",
        "--target-controller",
        "existing",
        "--target-model",
        "existing",
        "--target-application",
        "target",
        "--target-platform",
        "machine",
        "--target-bundle",
        str(bundle),
        "--target-downgrade-revision",
        "default",
        "-q",
    )

    # THEN the unexpected store response remains an error instead of becoming None
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*Synthetic unexpected store response*"])


@pytest.mark.parametrize("revision", ["true", "-1", "0", "'200'"])
def test_resumed_bundle_rejects_invalid_revision(pytester: pytest.Pytester, revision: str) -> None:
    # GIVEN an existing bundle with a malformed explicit revision
    bundle: Path = pytester.path / "saved.yaml"
    bundle.write_text(f"applications:\n  target:\n    charm: nrpe\n    revision: {revision}\n")
    pytester.makeconftest(_FIXTURES + _CATALOG)
    pytester.makepyfile(
        """
        def test_selected(target_resolved_charm):
            pass
        """
    )

    # WHEN resolving the target, THEN invalid provenance fails rather than falling back
    result = pytester.runpytest(
        "--current-state",
        "deployed",
        "--target-controller",
        "existing",
        "--target-model",
        "existing",
        "--target-application",
        "target",
        "--target-bundle",
        str(bundle),
        "-q",
    )
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*ValidationError*"])


def test_failed_synthesis_is_shared_and_reported_by_build_test(pytester: pytest.Pytester) -> None:
    # GIVEN an explicit revision absent from the catalog
    pytester.makeconftest(_FIXTURES + _CATALOG)
    pytester.makepyfile(
        test_00_selection="""
        def test_target_cannot_resolve(target_resolved_charm):
            assert target_resolved_charm is None
        """,
        test_01_export="from test_suite.test_build_bundle import test_build_bundle",
        test_02_refresh="""
        def test_refresh_skips_for_unresolved_target(target_resolved_charm_for_refresh):
            assert target_resolved_charm_for_refresh is None
        """,
        test_03_verify="""
        def test_only_one_attempt(bundle_builder):
            assert bundle_builder.builds == 1
        """,
    )
    junit = pytester.path / "junit.xml"

    # WHEN selection fails before the build test runs
    result = pytester.runpytest(
        "--target-charm",
        "nrpe",
        "--target-application",
        "target",
        "--target-endpoint",
        "general-info",
        "--neighbor-charm",
        "ubuntu",
        "--neighbor-application",
        "neighbor",
        "--neighbor-endpoint",
        "juju-info",
        "--target-revision",
        "999",
        "--target-platform",
        "machine",
        "--current-state",
        "no_bundle",
        "--prefix",
        "bundle-test",
        "--mermaid-output",
        str(pytester.path / "bundle.mmd"),
        f"--junitxml={junit}",
        "-q",
    )

    # THEN resolution returns None, refresh can inspect it, and the build keeps its failure
    result.assert_outcomes(passed=3, failed=1)
    build = next(case for case in ElementTree.parse(junit).iter("testcase") if case.get("name") == "test_build_bundle")
    failure = build.find("failure")
    assert failure is not None
    assert "UnsatisfiableBundleError" in failure.get("message", "")
    assert build.find("error") is None


def test_internal_synthesis_failure_is_not_converted_to_none(pytester: pytest.Pytester) -> None:
    # GIVEN an internal bundle-builder failure
    pytester.makeconftest(
        _FIXTURES
        + _CATALOG
        + dedent("""
        from bundle_builder_x import BundleBuildFailureDiagnostic, BundleBuildFailureKind, UncompletableBundleError

        @pytest.fixture(scope="session")
        def bundle_solution():
            diagnostic = BundleBuildFailureDiagnostic(
                kind=BundleBuildFailureKind.SOLVER_TIMEOUT,
                detail="Synthetic solver timeout",
            )
            raise UncompletableBundleError([diagnostic])
        """)
    )
    pytester.makepyfile(
        """
        def test_target_resolution(target_resolved_charm):
            pass
        """
    )

    # WHEN resolving the target
    result = pytester.runpytest(
        "--target-charm",
        "nrpe",
        "--target-application",
        "target",
        "--target-endpoint",
        "general-info",
        "--neighbor-charm",
        "ubuntu",
        "--neighbor-application",
        "neighbor",
        "--neighbor-endpoint",
        "juju-info",
        "--target-platform",
        "machine",
        "--current-state",
        "no_bundle",
        "--prefix",
        "bundle-test",
        "--mermaid-output",
        str(pytester.path / "bundle.mmd"),
        "-q",
    )

    # THEN the internal error propagates instead of becoming None
    result.assert_outcomes(errors=1)
    result.stdout.fnmatch_lines(["*UncompletableBundleError*Synthetic solver timeout*"])


@pytest.mark.parametrize("lint_before_build", [True, False], ids=["lint-first", "build-first"])
def test_failed_synthesis_skips_only_charmlint(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch, lint_before_build: bool
) -> None:
    # GIVEN an unsatisfiable bundle and lint/download probes that must not run
    executable = pytester.path / "charmlint"
    executable.write_text(f"#!{sys.executable}\nraise AssertionError('charmlint must not run')\n")
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(pytester.path))
    pytester.makeconftest(
        _FIXTURES
        + _CATALOG
        + dedent("""
        from test_suite.fixtures.charm_source import target_charm_source

        @pytest.fixture(scope="session")
        def juju_client():
            pytest.fail("Juju must not be acquired for an unresolved target")
        """)
    )
    lint_module = "test_00_lint" if lint_before_build else "test_02_lint"
    pytester.makepyfile(
        **{lint_module: "from test_suite.test_charmlint import test_charmlint, test_charmlint_strict"},
        test_01_export="from test_suite.test_build_bundle import test_build_bundle",
        test_03_verify="""
        def test_only_one_attempt(bundle_builder):
            assert bundle_builder.builds == 1
        """,
    )
    junit = pytester.path / "junit.xml"

    # WHEN both lint cases and the production build test request the same solution
    result = pytester.runpytest(
        "--target-charm",
        "nrpe",
        "--target-application",
        "target",
        "--target-endpoint",
        "general-info",
        "--neighbor-charm",
        "ubuntu",
        "--neighbor-application",
        "neighbor",
        "--neighbor-endpoint",
        "juju-info",
        "--target-revision",
        "999",
        "--target-platform",
        "machine",
        "--current-state",
        "no_bundle",
        "--prefix",
        "bundle-test",
        "--mermaid-output",
        str(pytester.path / "bundle.mmd"),
        f"--junitxml={junit}",
        "-q",
        "-rs",
    )

    # THEN only linting skips, preserving the solver reason and original build failure
    result.assert_outcomes(passed=1, failed=1, skipped=2)
    cases = {case.get("name"): case for case in ElementTree.parse(junit).iter("testcase")}
    for name in ("test_charmlint", "test_charmlint_strict"):
        skipped = cases[name].find("skipped")
        assert skipped is not None
        assert "Target charm could not be resolved for linting." in skipped.get("message", "")
    failure = cases["test_build_bundle"].find("failure")
    assert failure is not None
    assert "UnsatisfiableBundleError" in failure.get("message", "")
    assert "charmlint must not run" not in result.stdout.str()
