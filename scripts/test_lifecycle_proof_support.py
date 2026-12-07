#!/usr/bin/env python3
"""Shared fixtures for reusable lifecycle proof workflow tests."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import workflow_executor


def load_mod(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


plan_mod = load_mod("lifecycle_proof_plan", "lifecycle_proof_plan.py")
record_mod = load_mod("lifecycle_proof_record", "lifecycle_proof_record.py")
collect_mod = load_mod("lifecycle_proof_collect", "lifecycle_proof_collect.py")

WINDOWS_PASS_LOG = """\
package=acme/pkg
package_version=1.2.3
nu_version=0.116.1
started_at=2026-11-11T12:00:00Z
platform=windows/x86_64
runner_image=Windows Server 2025 test
numan_version=numan 0.4.0
numan_source=source-build
numan_sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
candidate_index_sha256=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
nu_archive_url=https://example.invalid/nu.zip
nu_archive_sha256=
nu_exe_sha256=dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd
command: lifecycle-prove
OK: lifecycle-prove passed.
finished_at=2026-11-11T12:01:00Z
exit_code=0
"""

PASS_LOG = """\
package=acme/pkg
package_version=1.2.3
nu_version=0.116.1
started_at=2026-11-11T12:00:00Z
platform=linux/aarch64
runner_image=ubuntu24-arm64 test
numan_version=numan 0.4.0
numan_source=release-asset
numan_sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
candidate_index_sha256=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
nu_archive_url=https://example.invalid/nu.tar.gz
nu_archive_sha256=cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc
nu_exe_sha256=dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd
command: lifecycle-prove
OK: lifecycle-prove passed.
finished_at=2026-11-11T12:01:00Z
exit_code=0
"""


def index_for(package_type="plugin", activation=None):
    version = {
        "version": "1.2.3",
        "nu_version": ">=0.116.0 <0.117.0",
        "artifact": {
            "kind": "binary",
            "targets": {
                "aarch64-unknown-linux-gnu": {
                    "url": "https://example.invalid/linux.tar.gz",
                    "sha256": "a" * 64,
                    "executable_path": "nu_plugin_pkg",
                },
                "aarch64-apple-darwin": {
                    "url": "https://example.invalid/macos.tar.gz",
                    "sha256": "b" * 64,
                    "executable_path": "nu_plugin_pkg",
                },
                "x86_64-pc-windows-msvc": {
                    "url": "https://example.invalid/windows.zip",
                    "sha256": "c" * 64,
                    "executable_path": "nu_plugin_pkg.exe",
                },
            },
        },
    }
    if activation is not None:
        version["activation"] = activation
    return {
        "schema_version": 1,
        "updated_at": "2026-11-11T00:00:00Z",
        "packages": [
            {
                "id": {"owner": "acme", "name": "pkg"},
                "description": "test",
                "repo": "https://example.invalid/repo",
                "type": package_type,
                "tags": [],
                "versions": [version],
            }
        ],
    }

\r\n