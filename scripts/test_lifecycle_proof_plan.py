#!/usr/bin/env python3
"""Focused tests for lifecycle proof planning, recording, and collection."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_lifecycle_proof_support import index_for, plan_mod


class LifecycleProofPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.index_path = Path(self.tmp.name) / "index.json"
        self.index_path.write_text(json.dumps(index_for()), encoding="utf-8")

    def build(self, **overrides):
        values = {
            "package": "acme/pkg",
            "package_version": "1.2.3",
            "nu_version": "0.116.1",
            "targets": '["linux/aarch64","macos/aarch64"]',
            "activation_kind": "",
            "commands": "",
            "numan_version": "0.4.0",
            "numan_repo": "numan-cli/numan",
            "artifact_prefix": "lifecycle-proof",
            "index_path": self.index_path,
        }
        index_path = values.pop("index_path")
        values.update(overrides)
        return plan_mod.build_plan(plan_mod.ProofRequest(**values), index_path)

    def test_resolves_real_runner_matrix_and_default_commands(self):
        plan = self.build()
        self.assertEqual(plan["activation_kind"], "plugin")
        self.assertEqual(plan["commands"], plan_mod.STANDARD_COMMANDS)
        targets = plan["matrix"]["include"]
        self.assertEqual(targets[0]["runner"], "ubuntu-24.04-arm")
        self.assertEqual(targets[1]["runner"], "macos-15")
        self.assertEqual(
            targets[0]["log_name"],
            "acme__pkg__1.2.3__nu-0.116.1__linux-aarch64.log",
        )
        self.assertEqual(targets[0]["artifact_sha256"], "a" * 64)
        self.assertEqual(
            plan["artifact_pattern"],
            "lifecycle-proof-{linux-aarch64,macos-aarch64}",
        )

    def test_resolves_windows_target_to_hosted_runner_and_zip(self):
        target = self.build(targets='["windows/x86_64"]')["matrix"]["include"][0]
        self.assertEqual(target["runner"], "windows-latest")
        self.assertEqual(target["triple"], "x86_64-pc-windows-msvc")
        self.assertEqual(target["archive"], "zip")
        self.assertEqual(target["artifact_sha256"], "c" * 64)
        self.assertEqual(
            target["log_name"],
            "acme__pkg__1.2.3__nu-0.116.1__windows-x86_64.log",
        )

    def test_infers_module_and_install_only_kinds(self):
        self.index_path.write_text(
            json.dumps(index_for("module", {"kind": "nu-module"})), encoding="utf-8"
        )
        self.assertEqual(self.build()["activation_kind"], "nu-module")
        self.index_path.write_text(json.dumps(index_for("module")), encoding="utf-8")
        plan = self.build()
        self.assertEqual(plan["activation_kind"], "install-only")
        self.assertEqual(plan["commands"], plan_mod.INSTALL_ONLY_COMMANDS)

    def test_explicit_commands_override_kind_defaults_with_lifecycle_contract(self):
        commands = ["init", "install", "activate", "deactivate", "remove", "gc"]
        plan = self.build(commands=json.dumps(commands))
        self.assertEqual(plan["commands"], commands)

    def test_install_only_override_requires_install_and_removal_without_activation(self):
        self.index_path.write_text(json.dumps(index_for("module")), encoding="utf-8")
        commands = ["init", "install", "remove", "gc"]
        plan = self.build(commands=json.dumps(commands))
        self.assertEqual(plan["activation_kind"], "install-only")
        self.assertEqual(plan["commands"], commands)

    def test_rejects_source_artifact_until_installation_is_supported(self):
        data = index_for()
        artifact = data["packages"][0]["versions"][0]["artifact"]
        artifact["kind"] = "source"
        self.index_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "source artifacts are not supported"):
            self.build(targets='["linux/aarch64"]')

    def test_rejects_artifact_prefix_glob_characters(self):
        with self.assertRaisesRegex(ValueError, "artifact_prefix may contain only"):
            self.build(artifact_prefix="proofs-*")

    def test_rejects_invalid_inputs(self):
        cases = [
            ({"targets": '["solaris/sparc"]'}, "unsupported target"),
            ({"targets": '["linux/aarch64","linux/aarch64"]'}, "duplicate target"),
            ({"activation_kind": "nu-module"}, "does not match"),
            ({"commands": '["init","explode"]'}, "unsupported lifecycle command"),
            ({"commands": '["install"]'}, "must include"),
            ({"commands": '["init"]'}, "must include: install"),
            (
                {"commands": '["init","activate","install","deactivate","remove","gc"]'},
                "preserve lifecycle order",
            ),
            ({"nu_version": "0.115.1"}, "does not satisfy"),
            ({"nu_version": "0.116"}, "exact MAJOR.MINOR.PATCH"),
        ]
        for overrides, message in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaisesRegex(ValueError, message):
                    self.build(**overrides)

    def test_rejects_target_without_published_artifact(self):
        data = index_for()
        del data["packages"][0]["versions"][0]["artifact"]["targets"]["aarch64-apple-darwin"]
        self.index_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no published artifact"):
            self.build(targets='["macos/aarch64"]')

    def test_github_output_is_compact_single_line_values(self):
        plan = self.build()
        output = Path(self.tmp.name) / "github-output"
        plan_mod.write_github_output(output, plan)
        lines = output.read_text(encoding="utf-8").splitlines()
        values = dict(line.split("=", 1) for line in lines)
        self.assertEqual(values["package"], "acme/pkg")
        self.assertEqual(json.loads(values["commands"]), plan["commands"])
        self.assertEqual(json.loads(values["matrix"])["include"][0]["runner"], "ubuntu-24.04-arm")
        self.assertEqual(
            values["artifact_pattern"],
            "lifecycle-proof-{linux-aarch64,macos-aarch64}",
        )


if __name__ == "__main__":
    unittest.main()
