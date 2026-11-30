"""Command-line entry point for the `obr` tool."""

import argparse

from openboardroom import __version__, companies
from openboardroom.pipeline import (
    discover,
    extract_cli,
    fetch,
    procedures,
    publish,
    reconcile,
    supplements,
)
from openboardroom.quality import cli as quality_cli
from openboardroom.review import cli as review_cli


def build_parser() -> argparse.ArgumentParser:
    """Build the top-level parser.

    Later tasks add subcommands by calling their own `register(subparsers)`
    functions on the object returned by `add_subparsers` here.

    Returns:
        The configured argument parser.
    """
    parser = argparse.ArgumentParser(prog="obr", description="OpenBoardroom backend tools.")
    parser.add_argument("--version", action="version", version=f"obr {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    companies.register(subparsers)
    discover.register(subparsers)
    fetch.register(subparsers)
    extract_cli.register(subparsers)
    publish.register(subparsers)
    supplements.register(subparsers)
    procedures.register(subparsers)
    reconcile.register(subparsers)
    review_cli.register(subparsers)
    quality_cli.register(subparsers)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the `obr` command.

    Args:
        argv: Arguments to parse; defaults to `sys.argv[1:]`.

    Returns:
        The process exit code.
    """
    parser = build_parser()
    args = parser.parse_args(argv)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
        return 0
    return func(args)
