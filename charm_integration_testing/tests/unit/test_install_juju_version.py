# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import call, patch

spec = importlib.util.spec_from_file_location(
    "install_juju_version", Path(__file__).resolve().parents[3] / "scripts/helpers/install_juju_version.py"
)
assert spec is not None and spec.loader is not None
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class InstallJujuVersionTests(unittest.TestCase):
    def test_selects_revision_for_architecture_and_installs_or_refreshes(self) -> None:
        entries = [
            {"version": "3.6.29", "revision": 10, "confinement": "strict", "channel": {"architecture": "amd64"}},
            {"version": "3.6.29", "revision": 11, "confinement": "strict", "channel": {"architecture": "arm64"}},
            {"version": "3.6.30", "revision": 12, "confinement": "strict", "channel": {"architecture": "amd64"}},
        ]
        for arch, revision in (("amd64", 10), ("arm64", 11)):
            for installed, operation in ((False, "install"), (True, "refresh")):
                with self.subTest(arch=arch, operation=operation):
                    result = subprocess.CompletedProcess([], 0 if installed else 1, "Name Version Rev\njuju 3.6.28 9\n")
                    response = io.BytesIO(json.dumps({"channel-map": entries}).encode())
                    with (
                        patch.object(installer.subprocess, "run", side_effect=[result, None, None]) as run,
                        patch.object(
                            installer.subprocess,
                            "check_output",
                            side_effect=[
                                f"{arch}\n",
                                f"Name Version Rev\njuju 3.6.29 {revision}\n",
                                f"3.6.29-genericlinux-{arch}\n",
                            ],
                        ),
                        patch.object(installer.urllib.request, "urlopen", return_value=response),
                    ):
                        installer.install("3.6.29")
                    self.assertEqual(
                        run.call_args_list[-2],
                        call(["sudo", "snap", operation, "juju", f"--revision={revision}"], check=True),
                    )
                    self.assertEqual(
                        run.call_args_list[-1], call(["sudo", "snap", "refresh", "--hold", "juju"], check=True)
                    )

    def test_reuses_installed_version_without_querying_store(self) -> None:
        result = subprocess.CompletedProcess([], 0, "Name Version Rev\njuju 3.6.29 10\n")
        with (
            patch.object(installer.subprocess, "run", side_effect=[result, None]) as run,
            patch.object(
                installer.subprocess,
                "check_output",
                side_effect=["amd64\n", "Name Version Rev\njuju 3.6.29 10\n", "3.6.29-genericlinux-amd64\n"],
            ),
            patch.object(installer.urllib.request, "urlopen") as urlopen,
        ):
            installer.install("3.6.29")
        self.assertEqual(run.call_args_list[-1], call(["sudo", "snap", "refresh", "--hold", "juju"], check=True))
        urlopen.assert_not_called()

    def test_unavailable_version_fails_without_installing(self) -> None:
        result = subprocess.CompletedProcess([], 1, "")
        response = io.BytesIO(
            b'{"channel-map": [{"version": "3.6.29", "revision": 10, "confinement": "strict", '
            b'"channel": {"architecture": "amd64"}}]}'
        )
        with (
            patch.object(installer.subprocess, "run", return_value=result) as run,
            patch.object(installer.subprocess, "check_output", return_value="arm64\n"),
            patch.object(installer.urllib.request, "urlopen", return_value=response),
            self.assertRaisesRegex(ValueError, "not available"),
        ):
            installer.install("3.6.29")
        self.assertEqual(run.call_count, 1)

    def test_invalid_store_revision_fails(self) -> None:
        response = io.BytesIO(
            b'{"channel-map": [{"version": "3.6.29", "revision": "-1", "confinement": "strict", '
            b'"channel": {"architecture": "amd64"}}]}'
        )
        with (
            patch.object(installer.urllib.request, "urlopen", return_value=response),
            self.assertRaisesRegex(ValueError, "Invalid Juju snap revision"),
        ):
            installer.resolve_revision("3.6.29", "amd64")

    def test_devmode_revision_fails(self) -> None:
        response = io.BytesIO(
            b'{"channel-map": [{"version": "3.6.29", "revision": 10, "confinement": "devmode", '
            b'"channel": {"architecture": "amd64"}}]}'
        )
        with (
            patch.object(installer.urllib.request, "urlopen", return_value=response),
            self.assertRaisesRegex(ValueError, "Unsupported Juju snap confinement: devmode"),
        ):
            installer.resolve_revision("3.6.29", "amd64")

    def test_detects_mismatched_client_even_if_snap_version_matches(self) -> None:
        result = subprocess.CompletedProcess([], 0, "Name Version Rev\njuju 3.6.29 10\n")
        with (
            patch.object(installer.subprocess, "run", side_effect=[result, None]),
            patch.object(
                installer.subprocess,
                "check_output",
                side_effect=["amd64\n", "Name Version Rev\njuju 3.6.29 10\n", "3.6.30-genericlinux-amd64\n"],
            ),
            self.assertRaisesRegex(ValueError, "Expected Juju client 3.6.29"),
        ):
            installer.install("3.6.29")

    def test_hold_failure_fails_setup(self) -> None:
        result = subprocess.CompletedProcess([], 0, "Name Version Rev\njuju 3.6.29 10\n")
        failure = subprocess.CalledProcessError(1, ["snap", "refresh", "--hold", "juju"])
        with (
            patch.object(installer.subprocess, "run", side_effect=[result, failure]),
            patch.object(installer.subprocess, "check_output", return_value="amd64\n"),
            self.assertRaises(subprocess.CalledProcessError),
        ):
            installer.install("3.6.29")

    def test_classic_revision_uses_classic_confinement(self) -> None:
        for installed, operation in ((False, "install"), (True, "refresh")):
            with self.subTest(operation=operation):
                result = subprocess.CompletedProcess([], 0 if installed else 1, "Name Version Rev\njuju 3.6.28 9\n")
                response = io.BytesIO(
                    b'{"channel-map": [{"version": "2.9.60", "revision": 10, "confinement": "classic", '
                    b'"channel": {"architecture": "amd64"}}]}'
                )
                with (
                    patch.object(installer.subprocess, "run", side_effect=[result, None, None]) as run,
                    patch.object(
                        installer.subprocess,
                        "check_output",
                        side_effect=["amd64\n", "Name Version Rev\njuju 2.9.60 10\n", "2.9.60-ubuntu-amd64\n"],
                    ),
                    patch.object(installer.urllib.request, "urlopen", return_value=response),
                ):
                    installer.install("2.9.60")
                self.assertEqual(
                    run.call_args_list[-2],
                    call(["sudo", "snap", operation, "juju", "--revision=10", "--classic"], check=True),
                )

    def test_prerelease_client_version_requires_exact_suffix(self) -> None:
        with patch.object(installer.subprocess, "check_output", return_value="4.1-beta1-abc-genericlinux-arm64\n"):
            installer.verify_client_version("4.1-beta1-abc", "arm64")
            with self.assertRaisesRegex(ValueError, "Expected Juju client"):
                installer.verify_client_version("4.1-beta1", "arm64")

    def test_invalid_version_fails_before_running_commands(self) -> None:
        with (
            patch.object(installer.subprocess, "run") as run,
            self.assertRaisesRegex(ValueError, "Invalid Juju version"),
        ):
            installer.install("3/stable")
        run.assert_not_called()

    def test_detects_mismatched_installed_version(self) -> None:
        result = subprocess.CompletedProcess([], 1, "")
        response = io.BytesIO(
            b'{"channel-map": [{"version": "3.6.29", "revision": 10, "confinement": "strict", '
            b'"channel": {"architecture": "amd64"}}]}'
        )
        with (
            patch.object(installer.subprocess, "run", side_effect=[result, None, None]),
            patch.object(
                installer.subprocess, "check_output", side_effect=["amd64\n", "Name Version Rev\njuju 3.6.30 12\n"]
            ),
            patch.object(installer.urllib.request, "urlopen", return_value=response),
            self.assertRaisesRegex(ValueError, "Expected Juju 3.6.29"),
        ):
            installer.install("3.6.29")


class SetupJujuVersionTests(unittest.TestCase):
    def test_cloud_setup_preserves_the_pin_and_channel_only_setup_is_unchanged(self) -> None:
        root = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as directory:
            temp = Path(directory)
            log = temp / "commands"
            for command in ("mise", "python3"):
                executable = temp / command
                executable.write_text(f'#!/bin/sh\nprintf "{command} %s\\n" "$*" >> "$COMMAND_LOG"\n')
                executable.chmod(0o755)
            env = {
                **os.environ,
                "PATH": f"{temp}:{os.environ['PATH']}",
                "COMMAND_LOG": str(log),
                "XDG_CONFIG_HOME": str(temp / "config"),
            }
            env.pop("CIT_JUJU_VERSION", None)
            for version in ("3.6.29", ""):
                with self.subTest(version=version):
                    log.write_text("")
                    subprocess.run(
                        ["bash", str(root / "mise-tasks/setup"), "--group", "cloud-openstack"],
                        env={**env, "CIT_JUJU_VERSION": version},
                        check=True,
                    )
                    lines = log.read_text().splitlines()
                    apply = next(line for line in lines if line.startswith("mise bootstrap packages apply"))
                    self.assertIn("snap:openstackclients", apply)
                    if version:
                        self.assertNotIn("snap:juju", apply)
                        self.assertIn("python3 scripts/helpers/install_juju_version.py 3.6.29", lines)
                    else:
                        self.assertIn("snap:juju", apply)
                        self.assertFalse(any(line.startswith("python3 ") for line in lines))


if __name__ == "__main__":
    unittest.main()
