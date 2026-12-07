#!/usr/bin/env python3
"""Focused tests for lifecycle proof planning, recording, and collection."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_lifecycle_proof_support import PASS_LOG, WINDOWS_PASS_LOG, collect_mod, record_mod


class LifecycleProofCollectTests(unittest.TestCase):
    def test_expected_targets_accept_planner_matrix_object(self):
        targets = collect_mod.parse_expected_targets(
            json.dumps({"include": [{"os": "linux", "arch": "x86_64"}]})
        )
        self.assertEqual(targets, {("linux", "x86_64")})

    def make_artifacts(self, proofs):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for index, proof in enumerate(proofs):
            directory = root / f"lifecycle-proof-{index}"
            directory.mkdir()
            (directory / "proof.json").write_text(json.dumps(proof), encoding="utf-8")
        return root

    def test_collects_sorted_proofs_and_summary(self):
        root = self.make_artifacts(
            [
                {
                    "os": "macos",
                    "arch": "aarch64",
                    "nu_version": "0.116.1",
                    "result": "passed",
                    "timestamp": "2026-11-11T12:00:00Z",
                    "commands": ["init"],
                },
                {
                    "os": "linux",
                    "arch": "aarch64",
                    "nu_version": "0.116.1",
                    "result": "passed",
                    "timestamp": "2026-11-11T12:00:00Z",
                    "commands": ["init"],
                },
                {
                    "os": "windows",
                    "arch": "x86_64",
                    "nu_version": "0.116.1",
                    "result": "passed",
                    "timestamp": "2026-11-11T12:00:00Z",
                    "commands": ["init"],
                },
            ]
        )
        proofs = collect_mod.load_proofs(
            root,
            {("macos", "aarch64"), ("linux", "aarch64"), ("windows", "x86_64")},
        )
        self.assertEqual(
            [proof["os"] for proof in proofs], ["windows", "linux", "macos"]
        )
        summary = collect_mod.render_summary(proofs, "acme/pkg", "1.2.3", "0.116.1")
        self.assertIn("acme/pkg@1.2.3", summary)
        self.assertIn("| windows | x86_64 | passed |", summary)
        self.assertIn("| linux | aarch64 | passed |", summary)

    def test_rejects_duplicate_targets(self):
        root = self.make_artifacts(
            [
                {
                    "os": "linux",
                    "arch": "aarch64",
                    "nu_version": "0.116.1",
                    "result": "passed",
                    "timestamp": "2026-11-11T12:00:00Z",
                    "commands": ["init"],
                },
                {
                    "os": "linux",
                    "arch": "aarch64",
                    "nu_version": "0.116.1",
                    "result": "passed",
                    "timestamp": "2026-11-11T12:00:00Z",
                    "commands": ["init"],
                },
            ]
        )
        with self.assertRaisesRegex(ValueError, "duplicate proof"):
            collect_mod.load_proofs(root, {("linux", "aarch64")})

    def test_rejects_incomplete_expected_target_batch(self):
        root = self.make_artifacts(
            [
                {
                    "os": "linux",
                    "arch": "aarch64",
                    "nu_version": "0.116.1",
                    "result": "passed",
                    "timestamp": "2026-11-11T12:00:00Z",
                    "commands": ["init"],
                }
            ]
        )
        with self.assertRaisesRegex(ValueError, "missing planned proof target.*macos/x86_64"):
            collect_mod.load_proofs(
                root, {("linux", "aarch64"), ("macos", "x86_64")}
            )

    def test_rejects_unexpected_proof_target(self):
        root = self.make_artifacts(
            [
                {
                    "os": "linux",
                    "arch": "aarch64",
                    "nu_version": "0.116.1",
                    "result": "passed",
                    "timestamp": "2026-11-11T12:00:00Z",
                    "commands": ["init"],
                },
                {
                    "os": "macos",
                    "arch": "x86_64",
                    "nu_version": "0.116.1",
                    "result": "passed",
                    "timestamp": "2026-11-11T12:00:00Z",
                    "commands": ["init"],
                },
            ]
        )
        with self.assertRaisesRegex(ValueError, "unexpected proof target.*macos/x86_64"):
            collect_mod.load_proofs(root, {("linux", "aarch64")})

    def test_rejects_wrong_field_types_and_invalid_timestamp(self):
        valid = {
            "os": "linux",
            "arch": "aarch64",
            "nu_version": "0.116.1",
            "result": "passed",
            "timestamp": "2026-11-11T12:00:00Z",
            "commands": ["init"],
        }
        invalid = [
            ({**valid, "os": []}, "os must be a string"),
            ({**valid, "arch": ["aarch64"]}, "arch must be a string"),
            ({**valid, "result": []}, "result must be a string"),
            ({**valid, "nu_version": []}, "nu_version must be a string"),
            ({**valid, "commands": ["init", 3]}, "each command must be a non-empty string"),
            ({**valid, "timestamp": "2026-02-30T12:00:00Z"}, "valid date and time"),
            ({**valid, "evidence_url": []}, "evidence_url must be a string"),
            ({**valid, "evidence_url": "not a URI"}, "evidence_url must be a URI"),
            ({**valid, "commands": None}, "commands must be an array"),
        ]
        for proof, message in invalid:
            with self.subTest(proof=proof):
                root = self.make_artifacts([proof])
                with self.assertRaisesRegex(ValueError, message):
                    collect_mod.load_proofs(root, {("linux", "aarch64")})

    def test_parses_planned_target_objects(self):
        targets = collect_mod.parse_expected_targets(
            '[{"os":"linux","arch":"aarch64","runner":"ubuntu-24.04-arm"}]'
        )
        self.assertEqual(targets, {("linux", "aarch64")})
        with self.assertRaisesRegex(ValueError, "must be a non-empty JSON array"):
            collect_mod.parse_expected_targets("{}")

    def test_main_rejects_proof_for_a_different_requested_nu_version(self):
        root = self.make_artifacts(
            [
                {
                    "os": "linux",
                    "arch": "aarch64",
                    "nu_version": "0.114.1",
                    "result": "passed",
                    "timestamp": "2026-11-11T12:00:00Z",
                    "commands": ["init", "install", "activate"],
                }
            ]
        )
        output = root / "proofs.json"
        summary = root / "proofs.md"
        code = collect_mod.main(
            [
                "--artifacts",
                str(root),
                "--package",
                "acme/pkg",
                "--package-version",
                "1.2.3",
                "--nu-version",
                "0.116.1",
                "--expected-targets",
                '[{"os":"linux","arch":"aarch64"}]',
                "--output",
                str(output),
                "--summary",
                str(summary),
            ]
        )
        self.assertEqual(code, 2)
        self.assertFalse(output.exists())
        self.assertFalse(summary.exists())

    def test_main_writes_batch_and_fails_on_failed_proof(self):
        root = self.make_artifacts(
            [
                {
                    "os": "linux",
                    "arch": "aarch64",
                    "nu_version": "0.116.1",
                    "result": "failed",
                    "timestamp": "2026-11-11T12:00:00Z",
                }
            ]
        )
        output = root / "proofs.json"
        summary = root / "proofs.md"
        code = collect_mod.main(
            [
                "--artifacts",
                str(root),
                "--package",
                "acme/pkg",
                "--package-version",
                "1.2.3",
                "--nu-version",
                "0.116.1",
                "--expected-targets",
                '[{"os":"linux","arch":"aarch64"}]',
                "--output",
                str(output),
                "--summary",
                str(summary),
                "--fail-on-failure",
            ]
        )
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))[0]["result"], "failed")
        self.assertIn("failed", summary.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
