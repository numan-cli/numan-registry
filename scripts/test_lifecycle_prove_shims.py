#!/usr/bin/env python3.12
"""Shims lifecycle-prove tests."""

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


class LifecycleProveShimTests(LifecycleProveTestCase):
    def test_render_windows_shim_exact_crlf_and_quoted_path(self):
        nu = Path(r"C:\Program Files\Nushell\nu.exe")
        self.assertEqual(
            self.mod.render_nu_shim(nu, platform="win32"),
            b'@echo off\r\n"C:\\Program Files\\Nushell\\nu.exe" %*\r\n',
        )

    def test_render_unix_shim_exact_and_quoted_path(self):
        nu = PurePosixPath("/opt/Nu Shell/nu")
        self.assertEqual(
            self.mod.render_nu_shim(nu, platform="linux"),
            b'#!/bin/sh\nexec "/opt/Nu Shell/nu" "$@"\n',
        )

    def test_windows_executable_check_uses_suffix_not_posix_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "numan.exe"
            cmd = Path(tmp) / "nu.cmd"
            plain = Path(tmp) / "nu"
            for path in (exe, cmd, plain):
                path.write_bytes(b"")
                path.chmod(0o644)
            self.assertTrue(self.mod.is_executable(exe, platform="win32"))
            self.assertTrue(self.mod.is_executable(cmd, platform="win32"))
            self.assertFalse(self.mod.is_executable(plain, platform="win32"))

    def test_windows_search_dir_aliases_exact_custom_named_nu(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            selected = root / "selected" / "nu-0.114.1.exe"
            selected.parent.mkdir()
            selected.write_bytes(b"selected nu")
            (selected.parent / "nu.exe").write_bytes(b"competing nu")
            shim = root / "shim"
            shim.mkdir()

            search_dir = self.mod.prepare_nu_search_dir(
                selected,
                shim,
                platform="win32",
            )

            self.assertEqual(search_dir, shim)
            self.assertEqual((shim / "nu.exe").read_bytes(), b"selected nu")
            self.assertNotEqual((shim / "nu.exe").read_bytes(), b"competing nu")

    def test_windows_search_dir_rejects_cmd_nu(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            selected = root / "nu.cmd"
            selected.write_bytes(b"@echo off\r\n")
            with self.assertRaisesRegex(ValueError, "must be an .exe"):
                self.mod.prepare_nu_search_dir(selected, root, platform="win32")

    def test_windows_search_dir_removes_mismatched_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            selected = root / "selected.exe"
            selected.write_bytes(b"selected nu")
            shim = root / "shim"
            shim.mkdir()
            link_error = OSError("hardlink unavailable")

            def write_mismatched_copy(_source, destination):
                Path(destination).write_bytes(b"wrong binary")

            with (
                mock.patch.object(self.mod.os, "link", side_effect=link_error),
                mock.patch.object(
                    self.mod.shutil,
                    "copy2",
                    side_effect=write_mismatched_copy,
                ),
                self.assertRaisesRegex(OSError, "does not match") as raised,
            ):
                self.mod.prepare_nu_search_dir(
                    selected,
                    shim,
                    platform="win32",
                )

            self.assertIs(raised.exception.__cause__, link_error)
            self.assertFalse((shim / "nu.exe").exists())

    def test_unix_executable_check_requires_execute_bit(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "nu"
            binary.write_bytes(b"")
            with mock.patch.object(self.mod.os, "access", side_effect=[False, True]):
                self.assertFalse(self.mod.is_executable(binary, platform="linux"))
                self.assertTrue(self.mod.is_executable(binary, platform="linux"))
