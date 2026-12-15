#!/usr/bin/env python3
"""Record and attach lifecycle results bound to the tested catalog artifacts."""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

NU_VERSION_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ARCH_ALIASES = {"X64": "x86_64", "ARM64": "aarch64"}
ARCH_VALUES = {"x86_64", "aarch64"}
OS_VALUES = {"linux", "windows"}


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _spec(document: object) -> dict:
    if not isinstance(document, dict):
        raise ValueError("candidate spec must be a JSON object")
    spec = document.get("spec", document)
    if not isinstance(spec, dict):
        raise ValueError("candidate spec wrapper must contain a spec object")
    return spec


def _read_candidate(path: Path, package: str) -> tuple[dict, str]:
    document = _read_json(path)
    spec = _spec(document)
    identity = (spec.get("owner"), spec.get("name"), spec.get("version"))
    if not all(isinstance(value, str) and value.strip() for value in identity):
        raise ValueError("candidate spec requires non-empty owner, name, and version")
    if f"{identity[0]}/{identity[1]}" != package:
        raise ValueError("candidate spec package does not match requested package")
    return document, identity[2]


def _valid_timestamp(value: object) -> bool:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _https_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlparse(value)
    return parsed.scheme == "https" and bool(parsed.netloc)


def _validate_proof(proof: object, expected_os: str, nu_version: str) -> dict:
    if not isinstance(proof, dict):
        raise ValueError("proof record must be an object")
    checks = (
        (proof.get("os") == expected_os, f"expected a {expected_os} proof record"),
        (proof.get("arch") in ARCH_VALUES, "proof record has an unsupported architecture"),
        (proof.get("nu_version") == nu_version, "proof record Nu version does not match the requested version"),
        (proof.get("result") == "passed", "only successful lifecycle runs can be attached"),
        (_valid_timestamp(proof.get("timestamp")), "proof timestamp must be an ISO-8601 date-time with a timezone"),
        (_https_url(proof.get("evidence_url")), "proof evidence_url must be an HTTPS URL"),
    )
    for valid, message in checks:
        if not valid:
            raise ValueError(message)
    return proof


def _validate_nu(version: str) -> None:
    if not NU_VERSION_RE.fullmatch(version):
        raise ValueError(f"invalid Nu version {version!r}")


def _artifact_entries(artifact: dict) -> list[dict]:
    if artifact.get("kind") == "archive":
        return [artifact]
    if artifact.get("kind") == "binary":
        return list(artifact["targets"].values())
    raise ValueError("proof requires a binary or archive artifact")


def _validate_artifact(artifact: dict) -> dict:
    entries = _artifact_entries(artifact)
    if not entries:
        raise ValueError("proof requires at least one artifact")
    for entry in entries:
        if not SHA256_RE.fullmatch(str(entry.get("sha256", ""))):
            raise ValueError("proof requires a SHA-256 for every artifact")
    return artifact


def _package_entry(index: dict, package: str) -> dict:
    return next((
        entry for entry in index["packages"]
        if f'{entry["id"]["owner"]}/{entry["id"]["name"]}' == package
    ), {})


def _version_entry(package: dict, version: str) -> dict:
    return next((entry for entry in package.get("versions", []) if entry["version"] == version), {})


def _tested_artifact(index_path: Path, package: str, version: str) -> dict:
    entry = _version_entry(_package_entry(_read_json(index_path), package), version)
    if entry:
        return _validate_artifact(entry["artifact"])
    raise ValueError(f"tested candidate absent from index: {package}@{version}")


@dataclass(frozen=True)
class ProofRun:
    os: str
    arch: str
    nu_version: str
    evidence_url: str
    timestamp: str | None = None


def make_record(spec_path: Path, package: str, index_path: Path, run: ProofRun) -> dict:
    _, version = _read_candidate(spec_path, package)
    _validate_nu(run.nu_version)
    proof = {
        "os": run.os,
        "arch": ARCH_ALIASES.get(run.arch, run.arch.lower()),
        "nu_version": run.nu_version,
        "result": "passed",
        "timestamp": run.timestamp or datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        "evidence_url": run.evidence_url,
    }
    if run.os not in OS_VALUES:
        raise ValueError(f"unsupported proof OS {run.os!r}")
    _validate_proof(proof, run.os, run.nu_version)
    return {
        "package": package,
        "package_version": version,
        "artifact": _tested_artifact(index_path, package, version),
        "proof": proof,
    }


def append_record(records_path: Path, record: dict) -> None:
    records = _read_json(records_path) if records_path.exists() else []
    if not isinstance(records, list):
        raise ValueError("proof output must contain a JSON array")
    records.append(record)
    records_path.write_text(json.dumps(records, separators=(",", ":")) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class Candidate:
    package: str
    version: str
    nu_version: str


def _select_record(records_json: str, candidate: Candidate, os_name: str) -> dict:
    records = json.loads(records_json)
    if not isinstance(records, list):
        raise ValueError(f"{os_name} proof output must be a JSON array")
    matches = [
        record for record in records
        if isinstance(record, dict)
        and record.get("package") == candidate.package
        and record.get("package_version") == candidate.version
    ]
    if len(matches) != 1:
        raise ValueError(f"expected exactly one {os_name} proof for {candidate.package}@{candidate.version}")
    record = matches[0]
    _validate_proof(record.get("proof"), os_name, candidate.nu_version)
    _validate_artifact(record["artifact"])
    return record


def _pin_artifact(spec: dict, artifact: dict) -> None:
    unpinned = copy.deepcopy(artifact)
    for entry in _artifact_entries(unpinned):
        del entry["sha256"]
    if spec.get("artifact") != unpinned:
        raise ValueError("tested artifact metadata differs from candidate spec")
    spec["artifact"] = copy.deepcopy(artifact)


def _update_verified_versions(spec: dict, nu_version: str) -> None:
    verified = spec.get("verified_with", [])
    if not isinstance(verified, list) or any(not isinstance(value, str) for value in verified):
        raise ValueError("candidate verified_with must be a list of Nu versions")
    spec["verified_with"] = sorted(set(verified) | {nu_version})


def _merge_proofs(spec: dict, new_proofs: list[dict]) -> None:
    existing = spec.get("proofs", [])
    if not isinstance(existing, list):
        raise ValueError("candidate proofs must be a list")
    platforms = {(p["os"], p["arch"], p["nu_version"]) for p in new_proofs}
    retained = [p for p in existing if _proof_platform(p) not in platforms]
    spec["proofs"] = retained + new_proofs


def _attach_records(spec: dict, records: list[dict], nu_version: str) -> None:
    if records[0]["artifact"] != records[1]["artifact"]:
        raise ValueError("Linux and Windows tested different artifacts")
    _pin_artifact(spec, records[0]["artifact"])
    _update_verified_versions(spec, nu_version)
    _merge_proofs(spec, [record["proof"] for record in records])


def _proof_platform(proof: object) -> tuple:
    if not isinstance(proof, dict):
        return ()
    return proof.get("os"), proof.get("arch"), proof.get("nu_version")


def attach_proofs(spec_path: Path, package: str, nu_version: str, proofs: dict[str, str]) -> None:
    document, version = _read_candidate(spec_path, package)
    _validate_nu(nu_version)
    candidate = Candidate(package, version, nu_version)
    records = [_select_record(proofs[os_name], candidate, os_name) for os_name in ("linux", "windows")]
    _attach_records(_spec(document), records, nu_version)
    spec_path.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    version = commands.add_parser("version")
    record = commands.add_parser("record")
    attach = commands.add_parser("attach")
    for command in (version, record, attach):
        command.add_argument("--spec", type=Path, required=True)
        command.add_argument("--package", required=True)
    record.add_argument("--candidate-index", type=Path, required=True)
    record.add_argument("--os", choices=sorted(OS_VALUES), required=True)
    record.add_argument("--arch", required=True)
    record.add_argument("--evidence-url", required=True)
    record.add_argument("--records", type=Path, required=True)
    for command in (record, attach):
        command.add_argument("--nu-version", required=True)
    attach.add_argument("--linux-proofs", required=True)
    attach.add_argument("--windows-proofs", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "version":
            print(_read_candidate(args.spec, args.package)[1])
        elif args.command == "record":
            run = ProofRun(args.os, args.arch, args.nu_version, args.evidence_url)
            append_record(args.records, make_record(args.spec, args.package, args.candidate_index, run))
        else:
            attach_proofs(args.spec, args.package, args.nu_version, {
                "linux": args.linux_proofs, "windows": args.windows_proofs,
            })
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
