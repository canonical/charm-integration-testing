# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.
"""Install an exact Juju snap version for workflow setup."""

import json
import re
import subprocess  # nosec B404
import sys
import urllib.error
import urllib.request

SNAP_INFO_URL = "https://api.snapcraft.io/v2/snaps/info/juju?fields=version,revision,confinement,channel-map"


def resolve_revision(version: str, architecture: str) -> tuple[int, str]:
    request = urllib.request.Request(SNAP_INFO_URL, headers={"Snap-Device-Series": "16"})
    with urllib.request.urlopen(request, timeout=30) as response:  # nosec B310
        info = json.load(response)
    revisions = {
        (entry["revision"], entry["confinement"])
        for entry in info["channel-map"]
        if entry["version"] == version and entry["channel"]["architecture"] == architecture
    }
    if not revisions:
        raise ValueError(f"Juju version {version} is not available in the Snap Store channel map for {architecture}")
    if not all(type(revision) is int and revision > 0 for revision, _ in revisions):
        raise ValueError("Invalid Juju snap revision in Snap Store response")
    revision, confinement = max(revisions)
    if confinement not in {"strict", "classic"}:
        raise ValueError(f"Unsupported Juju snap confinement: {confinement}")
    return revision, confinement


def verify_client_version(version: str, architecture: str) -> None:
    actual = subprocess.check_output(["juju", "version"], text=True)  # nosec B603, B607
    actual = actual.strip()
    parts = actual.rsplit("-", 2)
    if actual != version and not (
        len(parts) == 3
        and parts[0] == version
        and re.fullmatch(r"[A-Za-z0-9_.]+", parts[1])
        and parts[2] == architecture
    ):
        raise ValueError(f"Expected Juju client {version}, got {actual}")


def install(version: str) -> None:
    if not re.fullmatch(r"[0-9][A-Za-z0-9.+-]*", version):
        raise ValueError(f"Invalid Juju version: {version!r}")

    architecture = subprocess.check_output(["dpkg", "--print-architecture"], text=True)  # nosec B603, B607
    architecture = architecture.strip()
    installed = subprocess.run(["snap", "list", "juju"], capture_output=True, text=True, check=False)  # nosec B603, B607
    installed_version = None
    if installed.returncode == 0:
        lines = installed.stdout.splitlines()
        if len(lines) != 2 or len(lines[1].split()) < 3:
            raise ValueError("Unexpected output from snap list juju")
        installed_version = lines[1].split()[1]
    if installed_version != version:
        revision, confinement = resolve_revision(version, architecture)
        operation = "refresh" if installed.returncode == 0 else "install"
        print(f"Installing Juju {version} ({architecture}, snap revision {revision})", flush=True)
        command = ["sudo", "snap", operation, "juju", f"--revision={revision}"]
        if confinement == "classic":
            command.append("--classic")
        subprocess.run(command, check=True)  # nosec B603
    else:
        print(f"Juju {version} is already installed")

    subprocess.run(["sudo", "snap", "refresh", "--hold", "juju"], check=True)  # nosec B603, B607
    listing = subprocess.check_output(["snap", "list", "juju"], text=True)  # nosec B603, B607
    actual = listing.splitlines()[1].split()[1]
    if actual != version:
        raise ValueError(f"Expected Juju {version}, installed {actual}")
    verify_client_version(version, architecture)


if __name__ == "__main__":
    try:
        if len(sys.argv) != 2:
            raise ValueError("Usage: install_juju_version.py VERSION")
        install(sys.argv[1])
    except (ValueError, KeyError, json.JSONDecodeError, urllib.error.URLError, subprocess.CalledProcessError) as exc:
        print(f"Cannot install pinned Juju: {exc}", file=sys.stderr)
        sys.exit(1)
