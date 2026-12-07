"""Command-line parsing for the lifecycle proof runner."""

from __future__ import annotations

import argparse
import json
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Stage 1 lifecycle-prove: search→info→install→activate→doctor→"
            "list→deactivate→remove→gc on a temp Numan root"
        )
    )
    parser.add_argument(
        "--package",
        required=True,
        help="Package id (owner/name), e.g. FMotalleb/nu_plugin_desktop_notifications",
    )
    parser.add_argument("--numan", type=Path, help="Path to numan binary (default: numan on PATH)")
    parser.add_argument(
        "--nu",
        type=Path,
        help="Path to nu binary (default: nu on PATH); prepended to PATH for init",
    )
    parser.add_argument(
        "--root",
        type=Path,
        help="Numan root to use (default: fresh temp dir, deleted on success/fail)",
    )
    parser.add_argument("--keep-root", action="store_true", help="Do not delete the temp root after the run")
    parser.add_argument(
        "--candidate-index",
        type=Path,
        help="Prove this local candidate through a loopback registry signed with an ephemeral key; never uses production keys",
    )
    parser.add_argument("--package-version", help="Install and prove this exact catalog version")
    parser.add_argument(
        "--forward-env",
        action="append",
        default=[],
        metavar="NAME",
        help=(
            "Forward this caller environment variable to the post-activation Nu "
            "check only; repeatable. Values are never printed."
        ),
    )
    parser.add_argument(
        "--nu-check",
        help=(
            "Exact Nushell command to run after activation and before doctor; "
            "a nonzero exit fails the lifecycle proof. Must not contain credential "
            "literals (use --forward-env instead)."
        ),
    )
    parser.add_argument(
        "--commands-json",
        help="JSON array of lifecycle step names to run in order; defaults to the full standard lifecycle",
    )
    return parser


def parse_commands_input(raw: str | None) -> tuple[str, ...] | None:
    """Parse and validate an optional JSON command sequence."""
    if not raw:
        return None
    return tuple(_validate_commands(_decode_commands(raw)))


def _decode_commands(raw: str) -> object:
    try:
        return json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc


def _validate_commands(parsed: object) -> list[str]:
    if not isinstance(parsed, list):
        raise ValueError("commands must be a non-empty JSON array")
    if not parsed:
        raise ValueError("commands must be a non-empty JSON array")
    for command in parsed:
        _validate_command(command)
    return parsed


def _validate_command(command: object) -> None:
    if not isinstance(command, str) or not command:
        raise ValueError("each lifecycle command must be a non-empty string")
