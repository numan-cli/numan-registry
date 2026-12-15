#!/usr/bin/env python3.12
"""Commands lifecycle-prove tests."""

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


class LifecycleProveCommandTests(LifecycleProveTestCase):
    def test_sha256_file_computes_correct_hex_digest(self):
        """sha256_file is tested directly on an unpatched module instance."""
        import hashlib
        # Load an independent copy of the module to bypass the class-wide sha256_file mock.
        real_mod = load_mod()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.bin"
            path.write_bytes(b"hello world")
            expected = hashlib.sha256(b"hello world").hexdigest()
            self.assertEqual(real_mod.sha256_file(path), expected)

    def test_package_search_query(self):
        self.assertEqual(
            self.mod.package_search_query("owner/nu_plugin_x"),
            "nu_plugin_x",
        )
        self.assertEqual(self.mod.package_search_query("plain"), "plain")

    def test_runtime_env_passes_selected_nu_to_probe(self):
        with (
            mock.patch.object(
                self.mod,
                "isolated_environment",
                return_value={"PATH": ""},
            ),
            mock.patch.object(
                self.mod,
                "probe_isolated_nu",
                return_value={"version": "0.114.1"},
            ) as probe,
        ):
            _env, _check_env, result = self.mod._runtime_env(
                Path("root"), Path("nu"), ()
            )
        probe.assert_called_once()
        self.assertEqual(probe.call_args.args[0], Path("nu"))
        self.assertEqual(result["version"], "0.114.1")

    def test_build_steps_order(self):
        names = [s.name for s in self.mod.build_steps("acme/pkg")]
        self.assertEqual(
            names,
            [
                "init",
                "registry sync",
                "search",
                "info",
                "install",
                "activate",
                "doctor",
                "list",
                "deactivate",
                "remove",
                "gc",
            ],
        )

    def test_build_steps_mutation_flags(self):
        """Guard activate/deactivate/remove args against CLI flag drift."""
        by_name = {s.name: s.args for s in self.mod.build_steps("acme/pkg")}
        self.assertEqual(by_name["activate"], ["activate", "acme/pkg"])
        self.assertEqual(by_name["deactivate"], ["deactivate", "acme/pkg"])
        self.assertEqual(by_name["remove"], ["remove", "--yes", "acme/pkg"])

    def test_build_steps_custom_commands_preserve_order(self):
        steps = self.mod.build_steps(
            "acme/pkg", "1.2.3", commands=["init", "install", "gc"]
        )
        self.assertEqual([step.name for step in steps], ["init", "install", "gc"])
        self.assertEqual(steps[1].args, ["install", "acme/pkg@1.2.3"])

    def test_build_steps_rejects_unknown_and_duplicate_commands(self):
        with self.assertRaisesRegex(ValueError, "unsupported lifecycle command"):
            self.mod.build_steps("acme/pkg", commands=["init", "explode"])
        with self.assertRaisesRegex(ValueError, "must not contain duplicates"):
            self.mod.build_steps("acme/pkg", commands=["init", "init"])
        with self.assertRaisesRegex(ValueError, "must include init and install"):
            self.mod.build_steps("acme/pkg", commands=["install", "gc"])
        with self.assertRaisesRegex(ValueError, "must include init and install"):
            self.mod.build_steps("acme/pkg", commands=["init"])
        with self.assertRaisesRegex(ValueError, "init before install"):
            self.mod.build_steps("acme/pkg", commands=["install", "init"])
