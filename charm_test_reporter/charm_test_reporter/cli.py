# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Command-line entrypoint for charm-test-reporter."""

import argparse
import os
import sys
from pathlib import Path

from .models import ExecutionContext, Link, ReportError
from .reporter import Reporter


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
    report.add_argument("--execution-id", type=int, help="resume an existing execution")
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
    context = ExecutionContext(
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
        metadata=metadata,
    )
    try:
        junit = args.junit.read_bytes()
        result = Reporter.connect(args.api_url, token).report(
            context, junit, links=tuple(Link(*link) for link in args.link), execution_id=args.execution_id
        )
    except ReportError as exc:
        for warning in exc.warnings:
            print(f"Test Observer warning: {warning}", file=sys.stderr)
        if exc.truncated:
            print(f"Test Observer truncated {exc.truncated} field(s)", file=sys.stderr)
        print(f"charm-test-reporter: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"charm-test-reporter: {exc}", file=sys.stderr)
        return 1
    for warning in result.warnings:
        print(f"Test Observer warning: {warning}", file=sys.stderr)
    if result.truncated:
        print(f"Test Observer truncated {result.truncated} field(s)", file=sys.stderr)
    print(result.execution_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
