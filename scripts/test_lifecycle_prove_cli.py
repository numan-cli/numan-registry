#!/usr/bin/env python3.12
"""Cli lifecycle-prove tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest import mock

from test_lifecycle_prove_support import LifecycleProveTestCase, load_mod


class LifecycleProveCliTests(LifecycleProveTestCase):
    def test_validate_package_id_valid(self):
        # Valid package IDs should not raise
        self.mod.validate_package_id("owner/name")
        self.mod.validate_package_id("my-owner/my-name")
        self.mod.validate_package_id("o/n")

    def test_validate_package_id_rejects_malformed_values(self):
        cases = [
            ("noslash", "must be owner/name"),
            ("/name", "empty owner"),
            ("owner/", "empty name"),
            ("owner/name/extra", "exactly two components"),
        ]
        for package, message in cases:
            with self.subTest(package=package):
                with self.assertRaisesRegex(ValueError, message):
                    self.mod.validate_package_id(package)

    def test_main_rejects_malformed_package_ids(self):
        for package in ("noslash", "/name", "owner/", "owner/name/extra"):
            with self.subTest(package=package):
                code = self.mod.main(
                    [
                        "--package",
                        package,
                        "--numan",
                        "/nonexistent/numan",
                        "--nu",
                        "/nonexistent/nu",
                    ]
                )
                self.assertEqual(code, 2)

    def test_main_rejects_non_executable_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            numan = root / "numan"
            nu = root / "nu"
            numan.write_bytes(b"")
            nu.write_bytes(b"")
            # Make files non-executable
            numan.chmod(0o644)
            nu.chmod(0o644)
            code = self.mod.main(
                [
                    "--package",
                    "owner/name",
                    "--numan",
                    str(numan),
                    "--nu",
                    str(nu),
                    "--root",
                    str(root / "numan-root"),
                ]
            )
        self.assertEqual(code, 2)

    def test_main_rejects_non_empty_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root_dir = Path(tmp) / "existing-root"
            root_dir.mkdir()
            # Make it non-empty
            (root_dir / "somefile.txt").write_text("content")

            suffix = ".exe" if os.name == "nt" else ""
            numan = Path(tmp) / f"numan{suffix}"
            nu = Path(tmp) / f"nu{suffix}"
            numan.write_bytes(b"#!/bin/sh\n")
            nu.write_bytes(b"#!/bin/sh\n")
            numan.chmod(0o755)
            nu.chmod(0o755)

            code = self.mod.main(
                [
                    "--package",
                    "owner/name",
                    "--numan",
                    str(numan),
                    "--nu",
                    str(nu),
                    "--root",
                    str(root_dir),
                ]
            )
        self.assertEqual(code, 2)

    def test_main_accepts_empty_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root_dir = Path(tmp) / "empty-root"
            root_dir.mkdir()

            suffix = ".exe" if os.name == "nt" else ""
            numan = Path(tmp) / f"numan{suffix}"
            nu = Path(tmp) / f"nu{suffix}"
            numan.write_bytes(b"#!/bin/sh\nexit 0\n")
            nu.write_bytes(b"#!/bin/sh\nexit 0\n")
            numan.chmod(0o755)
            nu.chmod(0o755)

            with mock.patch.object(self.mod, "build_steps", return_value=[]):
                code = self.mod.main(
                    [
                        "--package",
                        "owner/name",
                        "--numan",
                        str(numan),
                        "--nu",
                        str(nu),
                        "--root",
                        str(root_dir),
                    ]
                )
        self.assertEqual(code, 0)
