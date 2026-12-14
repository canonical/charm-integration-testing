# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Command-line entrypoint for charm-test-reporter."""

import argparse
import os
import sys
from pathlib import Path

from .reporter import Context, Link, Reporter, ReportError


def _pair(value: str) -> tuple[str, str]:
    key, separator, item = value.partition("=")
    if not separator or not key or not item:
        raise argparse.ArgumentTypeError("expected KEY=VALUE")
    return key, item


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="charm-test-reporter")
    subparsers = parser.add_subparsers(dest="command", required=True)
    report = subparsers.add_parser("report", help="create and report a test execution")
    report.add_argument("--api-url", default=os.environ.get("TEST_OBSERVER_API"), required=False)
    report.add_argument("--charm", required=True)
    report.add_argument("--revision", type=int, required=True)
    report.add_argument("--channel", required=True)
    report.add_argument("--architecture", "--arch", required=True)
    report.add_argument("--test-plan", required=True)
    report.add_argument("--junit", type=Path, required=True)
    report.add_argument("--juju")
    report.add_argument("--base")
    report.add_argument("--topology")
    report.add_argument("--test-source")
    report.add_argument("--version")
    report.add_argument("--env", type=_pair, action="append", default=[], metavar="KEY=VALUE")
    report.add_argument("--metadata", type=_pair, action="append", default=[], metavar="KEY=VALUE")
    report.add_argument("--link", type=_pair, action="append", default=[], metavar="LABEL=URL")
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the reporter CLI."""
    parser = _parser()
    args = parser.parse_args(argv)
    token = os.environ.get("TEST_OBSERVER_TOKEN")
    if not args.api_url or not token:
        parser.error("--api-url (or TEST_OBSERVER_API) and TEST_OBSERVER_TOKEN are required")
    environment = dict(args.env)
    if len(environment) != len(args.env):
        parser.error("environment keys must not be repeated")
    metadata: dict[str, list[str]] = {}
    for key, value in args.metadata:
        metadata.setdefault(key, []).append(value)
    context = Context(
        charm=args.charm,
        revision=args.revision,
        channel=args.channel,
        architecture=args.architecture,
        test_plan=args.test_plan,
        juju=args.juju,
        base=args.base,
        topology=args.topology,
        environment=environment,
        test_source=args.test_source,
        version=args.version,
    )
    try:
        junit = args.junit.read_bytes()
        execution_id = Reporter.connect(args.api_url, token).report(
            context, junit, metadata=metadata, links=tuple(Link(*link) for link in args.link)
        )
    except (OSError, ValueError, ReportError) as exc:
        print(f"charm-test-reporter: {exc}", file=sys.stderr)
        return 1
    print(execution_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
