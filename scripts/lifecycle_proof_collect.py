#!/usr/bin/env python3
"""Collect per-target proof artifacts into a deterministic proof batch."""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from nu_version_constraint import EXACT_NU_VERSION

PROOF_KEYS = {"os", "arch", "nu_version", "result", "commands", "timestamp", "evidence_url"}
REQUIRED_KEYS = {"os", "arch", "nu_version", "result", "timestamp"}
OS_ORDER = {"windows": 0, "linux": 1, "macos": 2}
ARCH_ORDER = {"x86_64": 0, "aarch64": 1}
TIMESTAMP_RE = re.compile(
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
    r"(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2})$"
)


def _check_fields(proof: dict, source: Path) -> None:
    missing = REQUIRED_KEYS - set(proof)
    if missing:
        raise ValueError(f"{source}: missing proof field(s): {', '.join(sorted(missing))}")
    extra = set(proof) - PROOF_KEYS
    if extra:
        raise ValueError(f"{source}: unsupported proof field(s): {', '.join(sorted(extra))}")


def _check_platform_values(proof: dict, source: Path) -> None:
    for key in ("os", "arch"):
        if not isinstance(proof[key], str):
            raise ValueError(f"{source}: {key} must be a string")
    if proof["os"] not in OS_ORDER:
        raise ValueError(f"{source}: unsupported os {proof['os']!r}")
    if proof["arch"] not in ARCH_ORDER:
        raise ValueError(f"{source}: unsupported arch {proof['arch']!r}")


def _check_result(proof: dict, source: Path) -> None:
    if not isinstance(proof["result"], str):
        raise ValueError(f"{source}: result must be a string")
    if proof["result"] not in {"passed", "failed"}:
        raise ValueError(f"{source}: unsupported result {proof['result']!r}")


def _check_nu_version(proof: dict, source: Path) -> None:
    if not isinstance(proof["nu_version"], str):
        raise ValueError(f"{source}: nu_version must be a string")
    if EXACT_NU_VERSION.fullmatch(proof["nu_version"]) is None:
        raise ValueError(f"{source}: nu_version is not exact")


def _check_timestamp(proof: dict, source: Path) -> None:
    timestamp = proof["timestamp"]
    if not isinstance(timestamp, str) or TIMESTAMP_RE.fullmatch(timestamp) is None:
        raise ValueError(f"{source}: timestamp is not an ISO 8601 timestamp")
    try:
        datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{source}: timestamp is not a valid date and time") from exc


def _check_evidence_url(proof: dict, source: Path) -> None:
    if "evidence_url" not in proof:
        return
    value = proof["evidence_url"]
    if not isinstance(value, str):
        raise ValueError(f"{source}: evidence_url must be a string")
    try:
        valid_uri = bool(value.strip()) and bool(urlsplit(value).scheme)
    except ValueError:
        valid_uri = False
    if not valid_uri:
        raise ValueError(f"{source}: evidence_url must be a URI")


def _check_values(proof: dict, source: Path) -> None:
    _check_platform_values(proof, source)
    _check_result(proof, source)
    _check_nu_version(proof, source)
    _check_timestamp(proof, source)
    _check_evidence_url(proof, source)


def _check_command_values(commands: object, source: Path) -> list[str]:
    if not isinstance(commands, list):
        raise ValueError(f"{source}: commands must be an array")
    for command in commands:
        if not isinstance(command, str) or not command.strip():
            raise ValueError(f"{source}: each command must be a non-empty string")
    return commands


def _check_command_result(commands: list[str], result: str, source: Path) -> None:
    if result == "passed" and not commands:
        raise ValueError(f"{source}: passed proof requires commands")
    if len(set(commands)) != len(commands):
        raise ValueError(f"{source}: commands must not contain duplicates")


def _check_command_list(commands: object, result: str, source: Path) -> None:
    values = _check_command_values(commands, source)
    _check_command_result(values, result, source)


def _check_commands(proof: dict, source: Path) -> None:
    if "commands" not in proof:
        if proof["result"] == "passed":
            raise ValueError(f"{source}: passed proof requires commands")
        return
    _check_command_list(proof["commands"], proof["result"], source)


def _validate_proof(proof: object, source: Path) -> dict:
    if not isinstance(proof, dict):
        raise ValueError(f"{source}: proof must be a JSON object")
    _check_fields(proof, source)
    _check_values(proof, source)
    _check_commands(proof, source)
    return proof


def _proof_files(artifacts_dir: Path) -> list[Path]:
    files = sorted(artifacts_dir.rglob("proof.json"))
    if not files:
        raise ValueError(f"no proof.json files under {artifacts_dir}")
    return files


def _read_proofs(files: list[Path]) -> list[dict]:
    return [
        _validate_proof(json.loads(path.read_text(encoding="utf-8")), path)
        for path in files
    ]


def _unique_proofs(proofs: list[dict]) -> list[dict]:
    seen = set()
    for proof in proofs:
        key = (proof["os"], proof["arch"])
        if key in seen:
            raise ValueError(f"duplicate proof for {key[0]}/{key[1]}")
        seen.add(key)
    return proofs


def _sorted_proofs(proofs: list[dict]) -> list[dict]:
    return sorted(
        proofs,
        key=lambda proof: (OS_ORDER[proof["os"]], ARCH_ORDER[proof["arch"]]),
    )


def _decode_expected_targets(raw: str) -> list:
    try:
        targets = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"expected targets are not valid JSON: {exc}") from exc
    if isinstance(targets, dict) and set(targets) == {"include"}:
        targets = targets["include"]
    if not isinstance(targets, list) or not targets:
        raise ValueError("expected targets must be a non-empty JSON array")
    return targets


def _expected_target_field(value: object, name: str, allowed: dict) -> str:
    if not isinstance(value, str):
        raise ValueError(f"unsupported expected target {name} {value!r}")
    if value not in allowed:
        raise ValueError(f"unsupported expected target {name} {value!r}")
    return value


def _parse_expected_target(target: object) -> tuple[str, str]:
    if not isinstance(target, dict):
        raise ValueError("each expected target must be an object")
    os_name = _expected_target_field(target.get("os"), "os", OS_ORDER)
    arch = _expected_target_field(target.get("arch"), "arch", ARCH_ORDER)
    return os_name, arch


def parse_expected_targets(raw: str) -> set[tuple[str, str]]:
    """Read and validate the target objects from the planner's matrix output."""
    expected: set[tuple[str, str]] = set()
    for target in _decode_expected_targets(raw):
        key = _parse_expected_target(target)
        if key in expected:
            raise ValueError(f"duplicate expected target {key[0]}/{key[1]}")
        expected.add(key)
    return expected


def _require_expected_targets(
    proofs: list[dict], expected_targets: set[tuple[str, str]]
) -> None:
    actual = {(proof["os"], proof["arch"]) for proof in proofs}
    missing = sorted(expected_targets - actual)
    unexpected = sorted(actual - expected_targets)
    if missing:
        labels = ", ".join(f"{os_name}/{arch}" for os_name, arch in missing)
        raise ValueError(f"missing planned proof target(s): {labels}")
    if unexpected:
        labels = ", ".join(f"{os_name}/{arch}" for os_name, arch in unexpected)
        raise ValueError(f"unexpected proof target(s): {labels}")


def load_proofs(
    artifacts_dir: Path, expected_targets: set[tuple[str, str]]
) -> list[dict]:
    """Load the complete set of requested proof artifacts."""
    proofs = _unique_proofs(_read_proofs(_proof_files(artifacts_dir)))
    _require_expected_targets(proofs, expected_targets)
    return _sorted_proofs(proofs)


def _require_requested_nu_version(proofs: list[dict], expected: str) -> None:
    for proof in proofs:
        actual = proof["nu_version"]
        if actual != expected:
            target = f"{proof['os']}/{proof['arch']}"
            raise ValueError(
                f"{target} proof is for Nu {actual}, expected {expected}"
            )


def render_summary(proofs: list[dict], package: str, package_version: str, nu_version: str) -> str:
    """Render a compact human-readable proof summary."""
    lines = [
        f"## Lifecycle proofs for `{package}@{package_version}` on Nu `{nu_version}`",
        "",
        "| OS | Arch | Result | Commands |",
        "|---|---|---|---|",
    ]
    for proof in proofs:
        commands = ", ".join(proof.get("commands", [])) or "—"
        lines.append(
            f"| {proof['os']} | {proof['arch']} | {proof['result']} | {commands} |"
        )
    return "\n".join(lines) + "\n"


def _write_batch(args: argparse.Namespace, proofs: list[dict]) -> None:
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(proofs, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def _write_summary(args: argparse.Namespace, proofs: list[dict]) -> None:
    if args.summary is None:
        return
    args.summary.write_text(
        render_summary(proofs, args.package, args.package_version, args.nu_version),
        encoding="utf-8",
        newline="\n",
    )


def _write_github_output(args: argparse.Namespace, proofs: list[dict]) -> None:
    if args.github_output is None:
        return
    with args.github_output.open("a", encoding="utf-8", newline="\n") as output:
        output.write(f"proofs={json.dumps(proofs, separators=(',', ':'))}\n")


def _write_outputs(args: argparse.Namespace, proofs: list[dict]) -> None:
    _write_batch(args, proofs)
    _write_summary(args, proofs)
    _write_github_output(args, proofs)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--package", required=True)
    parser.add_argument("--package-version", required=True)
    parser.add_argument("--nu-version", required=True)
    parser.add_argument("--expected-targets", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--github-output", type=Path)
    parser.add_argument("--fail-on-failure", action="store_true")
    args = parser.parse_args(argv)

    try:
        expected_targets = parse_expected_targets(args.expected_targets)
        proofs = load_proofs(args.artifacts, expected_targets)
        _require_requested_nu_version(proofs, args.nu_version)
    except (OSError, ValueError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    _write_outputs(args, proofs)
    failed = [proof for proof in proofs if proof["result"] != "passed"]
    print(f"collected {len(proofs)} proof(s); {len(failed)} failed")
    if args.fail_on_failure and failed:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
