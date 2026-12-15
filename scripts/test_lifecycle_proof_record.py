#!/usr/bin/env python3
"""Focused tests for lifecycle proof planning, recording, and collection."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_lifecycle_proof_support import PASS_LOG, WINDOWS_PASS_LOG, record_mod


class LifecycleProofRecordTests(unittest.TestCase):
    def test_records_failed_target_when_setup_has_no_log(self):
        proof = record_mod.build_preflight_failure(
            record_mod.ProofExpectation(
                commands=["init", "install"], nu_version="0.116.1"
            ),
            "windows/x86_64",
        )
        self.assertEqual(
            {key: proof[key] for key in ("os", "arch", "nu_version", "result")},
            {
                "os": "windows",
                "arch": "x86_64",
                "nu_version": "0.116.1",
                "result": "failed",
            },
        )
        self.assertTrue(proof["timestamp"].endswith("Z"))

    def test_preflight_failure_requires_an_exact_known_target(self):
        expectation = record_mod.ProofExpectation(commands=[], nu_version="0.116.1")
        for platform in ("linux/arm", "unknown/x86_64"):
            with self.subTest(platform=platform):
                with self.assertRaises(ValueError):
                    record_mod.build_preflight_failure(expectation, platform)

    def test_creates_passed_record_with_commands(self):
        proof = record_mod.build_proof(
            PASS_LOG,
            record_mod.ProofExpectation(
                commands=["init", "install", "gc"],
                package="acme/pkg",
                package_version="1.2.3",
                nu_version="0.116.1",
            ),
            process_exit_code=0,
        )
        self.assertEqual(
            proof,
            {
                "os": "linux",
                "arch": "aarch64",
                "nu_version": "0.116.1",
                "result": "passed",
                "timestamp": "2026-11-11T12:01:00Z",
                "commands": ["init", "install", "gc"],
            },
        )

    def test_creates_windows_passed_record(self):
        proof = record_mod.build_proof(
            WINDOWS_PASS_LOG,
            record_mod.ProofExpectation(
                commands=["init", "install", "gc"],
                package="acme/pkg",
                package_version="1.2.3",
                nu_version="0.116.1",
            ),
            process_exit_code=0,
        )
        self.assertEqual(proof["os"], "windows")
        self.assertEqual(proof["arch"], "x86_64")
        self.assertEqual(proof["result"], "passed")
        self.assertEqual(proof["commands"], ["init", "install", "gc"])

    def test_creates_failed_record_without_commands(self):
        failed = PASS_LOG.replace("OK: lifecycle-prove passed.\n", "").replace(
            "exit_code=0", "exit_code=7"
        )
        proof = record_mod.build_proof(
            failed,
            record_mod.ProofExpectation(commands=["init", "install"]),
            process_exit_code=7,
        )
        self.assertEqual(proof["result"], "failed")
        self.assertNotIn("commands", proof)

    def test_rejects_mismatched_expected_package(self):
        with self.assertRaisesRegex(ValueError, "does not match expected"):
            record_mod.build_proof(
                PASS_LOG,
                record_mod.ProofExpectation(commands=["init"], package="other/pkg"),
                process_exit_code=0,
            )

    def test_later_equals_lines_do_not_overwrite_header(self):
        text = PASS_LOG + "sha256=not-a-header\nnu_version=9.9.9\n"
        proof = record_mod.build_proof(
            text,
            record_mod.ProofExpectation(commands=["init"]),
            process_exit_code=0,
        )
        self.assertEqual(proof["nu_version"], "0.116.1")

    def test_real_process_status_overrides_package_writable_log_trailer(self):
        forged = PASS_LOG + "exit_code=0\nOK: lifecycle-prove passed.\n"
        proof = record_mod.build_proof(
            forged,
            record_mod.ProofExpectation(commands=["init", "install"]),
            process_exit_code=7,
        )
        self.assertEqual(proof["result"], "failed")
        self.assertNotIn("commands", proof)

    def test_process_status_is_authoritative_over_log_exit_code(self):
        untrusted_trailer = PASS_LOG.replace("exit_code=0", "exit_code=7")
        proof = record_mod.build_proof(
            untrusted_trailer,
            record_mod.ProofExpectation(commands=["init", "install"]),
            process_exit_code=0,
        )
        self.assertEqual(proof["result"], "passed")


if __name__ == "__main__":
    unittest.main()
