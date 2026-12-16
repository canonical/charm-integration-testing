# Copyright 2026 Canonical Ltd.
# See LICENSE file for licensing details.

"""Command-line entrypoint for charm-test-reporter."""

import argparse
import os
import sys
from collections.abc import Callable
from pathlib import Path

import yaml

from .context import ReportContext
from .models import Link, ReportError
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
    report.add_argument("--context", type=Path, required=True, help="versioned YAML report context")
    report.add_argument("--junit", type=Path, required=True)
    report.add_argument("--execution-id", type=int, help="resume an existing execution")
    report.add_argument("--link", type=_pair, action="append", default=[], metavar="LABEL=URL")
    report.set_defaults(handler=_report)
    return parser


def _show_warnings(warnings: tuple[str, ...], truncated: int) -> None:
    for warning in warnings:
        print(f"Test Observer warning: {warning}", file=sys.stderr)
    if truncated:
        print(f"Test Observer truncated {truncated} field(s)", file=sys.stderr)


def _report(args: argparse.Namespace, token: str) -> int:
    try:
        context = ReportContext.from_yaml(args.context.read_text(encoding="utf-8"))
        junit = args.junit.read_bytes()
        with Reporter.connect(args.api_url, token) as reporter:
            result = reporter.report(
                context, junit, links=tuple(Link(*link) for link in args.link), execution_id=args.execution_id
            )
    except ReportError as exc:
        _show_warnings(exc.warnings, exc.truncated)
        print(f"charm-test-reporter: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, yaml.YAMLError) as exc:
        print(f"charm-test-reporter: {exc}", file=sys.stderr)
        return 1
    _show_warnings(result.warnings, result.truncated)
    print(result.execution_id)
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the reporter CLI."""
    parser = _parser()
    args = parser.parse_args(argv)
    token = os.environ.get("TEST_OBSERVER_TOKEN")
    if not args.api_url or not token:
        parser.error("--api-url (or TEST_OBSERVER_API) and TEST_OBSERVER_TOKEN are required")
    handler: Callable[[argparse.Namespace, str], int] = args.handler
    return handler(args, token)


if __name__ == "__main__":
    sys.exit(main())
