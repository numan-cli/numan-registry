#!/usr/bin/env python3
"""Record and attach per-platform proof results for watched upstream candidates."""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse


NU_VERSION_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
OS_VALUES = {"linux", "windows"}
ARCH_VALUES = {"x86_64", "aarch64"}
ARCH_ALIASES = {"X64": "x86_64", "ARM64": "aarch64"}


def _spec(document: object) -> dict:
    if not isinstance(document, dict):
        raise ValueError("candidate spec must be a JSON object")
    spec = document.get("spec", document)
    if not isinstance(spec, dict):
        raise ValueError("candidate spec wrapper must contain a spec object")
    return spec


def _candidate_identity(spec: dict) -> tuple[str, str]:
    owner, name, version = spec.get("owner"), spec.get("name"), spec.get("version")
    if not all(isinstance(value, str) and value.strip() for value in (owner, name, version)):
        raise ValueError("candidate spec requires non-empty owner, name, and version")
    return f"{owner}/{name}", version


def _read_candidate(path: Path, package: str) -> tuple[dict, str]:
    document = json.loads(path.read_text(encoding="utf-8"))
    spec = _spec(document)
    candidate, version = _candidate_identity(spec)
    if candidate != package:
        raise ValueError(f"candidate spec is for {candidate}, not {package}")
    return document, version


def _normalize_arch(arch: str) -> str:
    normalized = ARCH_ALIASES.get(arch, arch.lower())
    if normalized not in ARCH_VALUES:
        raise ValueError(f"unsupported runner architecture {arch!r}")
    return normalized


def _validate_proof(proof: object, *, expected_os: str, nu_version: str) -> dict:
    if not isinstance(proof, dict):
        raise ValueError("proof record must be an object")
    if proof.get("os") != expected_os:
        raise ValueError(f"expected a {expected_os} proof record")
    if proof.get("arch") not in ARCH_VALUES:
        raise ValueError("proof record has an unsupported architecture")
    if proof.get("nu_version") != nu_version:
        raise ValueError("proof record Nu version does not match the requested version")
    if proof.get("result") != "passed":
        raise ValueError("only successful lifecycle runs can be attached")
    timestamp = proof.get("timestamp")
    try:
        parsed_timestamp = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("proof timestamp must be an ISO-8601 date-time") from exc
    if parsed_timestamp.tzinfo is None:
        raise ValueError("proof timestamp must include a timezone")
    evidence_url = proof.get("evidence_url")
    parsed_url = urlparse(evidence_url) if isinstance(evidence_url, str) else None
    if parsed_url is None or parsed_url.scheme != "https" or not parsed_url.netloc:
        raise ValueError("proof evidence_url must be an HTTPS URL")
    return proof


def make_record(
    spec_path: Path,
    package: str,
    os_name: str,
    arch: str,
    nu_version: str,
    evidence_url: str,
    *,
    timestamp: str | None = None,
) -> dict:
    _, candidate_version = _read_candidate(spec_path, package)
    if os_name not in OS_VALUES:
        raise ValueError(f"unsupported proof OS {os_name!r}")
    if not NU_VERSION_RE.fullmatch(nu_version):
        raise ValueError(f"invalid Nu version {nu_version!r}")
    proof_timestamp = timestamp or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    proof = {
        "os": os_name,
        "arch": _normalize_arch(arch),
        "nu_version": nu_version,
        "result": "passed",
        "timestamp": proof_timestamp,
        "evidence_url": evidence_url,
    }
    _validate_proof(proof, expected_os=os_name, nu_version=nu_version)
    return {"package": package, "package_version": candidate_version, "proof": proof}


def append_record(records_path: Path, record: dict) -> None:
    records = []
    if records_path.exists():
        content = records_path.read_text(encoding="utf-8").strip()
        if content:
            records = json.loads(content)
    if not isinstance(records, list):
        raise ValueError("proof output must contain a JSON array")
    records.append(record)
    records_path.write_text(json.dumps(records, separators=(",", ":")) + "\n", encoding="utf-8")


def _select_proof_records(
    records_json: str, *, package: str, package_version: str, os_name: str, nu_version: str
) -> list[dict]:
    records = json.loads(records_json)
    if not isinstance(records, list):
        raise ValueError(f"{os_name} proof output must be a JSON array")
    matches = [
        record for record in records
        if isinstance(record, dict)
        and record.get("package") == package
        and record.get("package_version") == package_version
    ]
    if len(matches) != 1:
        raise ValueError(
            f"expected exactly one {os_name} proof for {package}@{package_version}, found {len(matches)}"
        )
    return [_validate_proof(matches[0].get("proof"), expected_os=os_name, nu_version=nu_version)]


def attach_proofs(
    spec_path: Path,
    package: str,
    nu_version: str,
    linux_proofs_json: str,
    windows_proofs_json: str,
) -> None:
    document, candidate_version = _read_candidate(spec_path, package)
    spec = _spec(document)
    if not NU_VERSION_RE.fullmatch(nu_version):
        raise ValueError(f"invalid Nu version {nu_version!r}")
    proof_records = [
        *_select_proof_records(
            linux_proofs_json,
            package=package,
            package_version=candidate_version,
            os_name="linux",
            nu_version=nu_version,
        ),
        *_select_proof_records(
            windows_proofs_json,
            package=package,
            package_version=candidate_version,
            os_name="windows",
            nu_version=nu_version,
        ),
    ]

    verified_with = spec.get("verified_with", [])
    if not isinstance(verified_with, list) or any(not isinstance(value, str) for value in verified_with):
        raise ValueError("candidate verified_with must be a list of Nu versions")
    spec["verified_with"] = sorted(set(verified_with) | {nu_version})

    existing_proofs = spec.get("proofs", [])
    if not isinstance(existing_proofs, list):
        raise ValueError("candidate proofs must be a list")
    new_platforms = {(proof["os"], proof["arch"], proof["nu_version"]) for proof in proof_records}
    retained = [
        proof for proof in existing_proofs
        if not isinstance(proof, dict)
        or (proof.get("os"), proof.get("arch"), proof.get("nu_version")) not in new_platforms
    ]
    spec["proofs"] = [*retained, *proof_records]
    spec_path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    version_parser = subparsers.add_parser("version", help="print the exact candidate version")
    version_parser.add_argument("--spec", type=Path, required=True)
    version_parser.add_argument("--package", required=True)
    record_parser = subparsers.add_parser("record", help="record a successful platform proof")
    record_parser.add_argument("--spec", type=Path, required=True)
    record_parser.add_argument("--package", required=True)
    record_parser.add_argument("--os", choices=sorted(OS_VALUES), required=True)
    record_parser.add_argument("--arch", required=True)
    record_parser.add_argument("--nu-version", required=True)
    record_parser.add_argument("--evidence-url", required=True)
    record_parser.add_argument("--records", type=Path, required=True)
    attach_parser = subparsers.add_parser("attach", help="attach matching Linux and Windows proofs to a spec")
    attach_parser.add_argument("--spec", type=Path, required=True)
    attach_parser.add_argument("--package", required=True)
    attach_parser.add_argument("--nu-version", required=True)
    attach_parser.add_argument("--linux-proofs", required=True)
    attach_parser.add_argument("--windows-proofs", required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "version":
            _document, version = _read_candidate(args.spec, args.package)
            print(version)
        elif args.command == "record":
            record = make_record(
                args.spec,
                args.package,
                args.os,
                args.arch,
                args.nu_version,
                args.evidence_url,
            )
            append_record(args.records, record)
        else:
            attach_proofs(
                args.spec,
                args.package,
                args.nu_version,
                args.linux_proofs,
                args.windows_proofs,
            )
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
