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

    def test_validate_package_id_missing_slash(self):
        with self.assertRaises(ValueError) as ctx:
            self.mod.validate_package_id("noslash")
        self.assertIn("must be owner/name", str(ctx.exception))

    def test_validate_package_id_empty_owner(self):
        with self.assertRaises(ValueError) as ctx:
            self.mod.validate_package_id("/name")
        self.assertIn("empty owner", str(ctx.exception))

    def test_validate_package_id_empty_name(self):
        with self.assertRaises(ValueError) as ctx:
            self.mod.validate_package_id("owner/")
        self.assertIn("empty name", str(ctx.exception))

    def test_validate_package_id_extra_components(self):
        with self.assertRaises(ValueError) as ctx:
            self.mod.validate_package_id("owner/name/extra")
        self.assertIn("exactly two components", str(ctx.exception))

    def test_main_rejects_missing_slash(self):
        code = self.mod.main(
            [
                "--package",
                "noslash",
                "--numan",
                "/nonexistent/numan",
                "--nu",
                "/nonexistent/nu",
            ]
        )
        self.assertEqual(code, 2)

    def test_main_rejects_empty_owner(self):
        code = self.mod.main(
            [
                "--package",
                "/name",
                "--numan",
                "/nonexistent/numan",
                "--nu",
                "/nonexistent/nu",
            ]
        )
        self.assertEqual(code, 2)

    def test_main_rejects_empty_name(self):
        code = self.mod.main(
            [
                "--package",
                "owner/",
                "--numan",
                "/nonexistent/numan",
                "--nu",
                "/nonexistent/nu",
            ]
        )
        self.assertEqual(code, 2)

    def test_main_rejects_extra_components(self):
        code = self.mod.main(
            [
                "--package",
                "owner/name/extra",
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
