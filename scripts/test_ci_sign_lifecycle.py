#!/usr/bin/env python3
"""Production lifecycle proof gate checks for signing."""

import base64
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from test_ci_sign import CI_SIGN


class ProductionLifecycleProofGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.ci_sign = CI_SIGN

    def _index(self, package):
        return {
            "schema_version": 1,
            "updated_at": "2026-10-18T00:00:00Z",
            "packages": [package],
        }

    def _package(
        self,
        *,
        package_type="plugin",
        activation=None,
        proofs=None,
        constraint=">=0.113.0 <0.114.0",
    ):
        version = {
            "version": "1.0.0",
            "nu_version": constraint,
            "verified_with": ["0.113.1"],
            "artifact": {
                "kind": "archive",
                "url": "https://example.com/pkg.zip",
                "sha256": "a" * 64,
            },
        }
        if activation is not None:
            version["activation"] = activation
        if proofs is not None:
            version["proofs"] = proofs
        return {
            "id": {"owner": "acme", "name": "pkg"},
            "description": "fixture",
            "repo": "https://example.com/acme/pkg",
            "type": package_type,
            "tags": [package_type],
            "versions": [version],
        }

    def _proof(
        self,
        *,
        nu_version="0.113.1",
        result="passed",
        commands=("init", "install", "activate", "doctor", "deactivate", "remove", "gc"),
    ):
        proof = {
            "os": "linux",
            "arch": "x86_64",
            "nu_version": nu_version,
            "result": result,
            "timestamp": "2026-10-18T12:00:00Z",
        }
        if commands is not None:
            proof["commands"] = list(commands)
        return proof

    def _run(self, index, *, production=True):
        private_key = Ed25519PrivateKey.generate()
        priv_b64 = base64.b64encode(private_key.private_bytes_raw()).decode()

        with tempfile.TemporaryDirectory() as tmp:
            index_path = Path(tmp) / "index.json"
            sig_path = Path(tmp) / "index.json.sig"
            index_path.write_text(json.dumps(index), encoding="utf-8")

            argv = [
                "ci-sign.py",
                "--index",
                str(index_path),
                "--sig",
                str(sig_path),
                "--key-id",
                "test-key",
                "--priv-b64",
                priv_b64,
            ]
            if production:
                argv.append("--production")

            stdout = StringIO()
            stderr = StringIO()
            with (
                patch.object(sys, "argv", argv),
                redirect_stdout(stdout),
                redirect_stderr(stderr),
            ):
                rc = self.ci_sign.main()
            return rc, sig_path.exists(), stdout.getvalue(), stderr.getvalue()

    def test_rejects_explicitly_activated_package_with_no_proofs(self):
        package = self._package(
            package_type="module",
            activation={"kind": "nu-module", "import": "all"},
        )
        rc, signed, _stdout, stderr = self._run(self._index(package))

        self.assertEqual(rc, 1)
        self.assertFalse(signed)
        self.assertIn("acme/pkg@1.0.0", stderr)
        self.assertIn("version.activation.kind == 'nu-module'", stderr)
        self.assertIn("no lifecycle proofs", stderr)
        self.assertIn("version.proofs is absent or empty", stderr)

    def test_rejects_activatable_package_with_only_failed_proofs(self):
        package = self._package(proofs=[self._proof(result="failed")])
        rc, signed, _stdout, stderr = self._run(self._index(package))

        self.assertEqual(rc, 1)
        self.assertFalse(signed)
        self.assertIn("package.type == 'plugin'", stderr)
        self.assertIn("no successful proof", stderr)
        self.assertIn("'failed'", stderr)

    def test_rejects_passed_proof_without_usable_commands(self):
        for commands in (
            None,
            [],
            ["install", "  "],
            ["init"],
            ["init", "install", "remove", "gc"],
            ["init", "install", "activate", "remove", "deactivate", "gc"],
        ):
            with self.subTest(commands=commands):
                package = self._package(
                    proofs=[self._proof(commands=commands)]
                )
                rc, signed, _stdout, stderr = self._run(self._index(package))

                self.assertEqual(rc, 1)
                self.assertFalse(signed)
                self.assertIn("no usable successful proof", stderr)
                self.assertIn("required lifecycle commands in order", stderr)

    def test_legacy_failed_proof_without_commands_does_not_block_valid_proof(self):
        package = self._package(
            proofs=[
                self._proof(result="failed", commands=None),
                self._proof(),
            ]
        )
        rc, signed, _stdout, stderr = self._run(self._index(package))

        self.assertEqual(rc, 0)
        self.assertTrue(signed)
        self.assertIn("lifecycle proof gate passed for 1", stderr)

    def test_rejects_successful_proof_outside_claimed_range(self):
        package = self._package(proofs=[self._proof(nu_version="0.114.1")])
        rc, signed, _stdout, stderr = self._run(self._index(package))

        self.assertEqual(rc, 1)
        self.assertFalse(signed)
        self.assertIn("none match the claimed Nu range", stderr)
        self.assertIn("version.nu_version='>=0.113.0 <0.114.0'", stderr)
        self.assertIn("'0.114.1'", stderr)

    def test_signs_activatable_package_with_matching_successful_proof(self):
        package = self._package(proofs=[self._proof(nu_version="0.113.1")])
        rc, signed, stdout, stderr = self._run(self._index(package))

        self.assertEqual(rc, 0)
        self.assertTrue(signed)
        self.assertIn("lifecycle proof gate passed for 1", stderr)
        self.assertIn("Signed", stdout)

    def test_install_only_package_signs_without_proofs(self):
        package = self._package(package_type="script")
        rc, signed, stdout, stderr = self._run(self._index(package))

        self.assertEqual(rc, 0)
        self.assertTrue(signed)
        self.assertIn("lifecycle proof gate passed for 0", stderr)
        self.assertIn("Signed", stdout)

    def test_yanked_version_is_not_checked_for_proofs(self):
        package = self._package(proofs=[])
        package["versions"][0]["yanked"] = {
            "reason_code": "nu-parser-incompatible",
            "evidence_url": "https://example.com/evidence.md",
        }
        rc, signed, _stdout, stderr = self._run(self._index(package))

        self.assertEqual(rc, 0)
        self.assertTrue(signed)
        self.assertIn("lifecycle proof gate passed for 0", stderr)

    def test_null_yanked_marker_does_not_bypass_proof_gate(self):
        package = self._package(proofs=[])
        package["versions"][0]["yanked"] = None
        rc, signed, _stdout, stderr = self._run(self._index(package))

        self.assertEqual(rc, 1)
        self.assertFalse(signed)
        self.assertIn("no lifecycle proofs", stderr)

    def test_non_production_signing_is_unchanged(self):
        package = self._package()
        rc, signed, stdout, stderr = self._run(self._index(package), production=False)

        self.assertEqual(rc, 0)
        self.assertTrue(signed)
        self.assertNotIn("Lifecycle proof gate", stderr)
        self.assertIn("Signed", stdout)

    def test_allow_missing_proofs_flag_is_rejected(self):
        package = self._package()
        private_key = Ed25519PrivateKey.generate()
        priv_b64 = base64.b64encode(private_key.private_bytes_raw()).decode()

        with tempfile.TemporaryDirectory() as tmp:
            index_path = Path(tmp) / "index.json"
            sig_path = Path(tmp) / "index.json.sig"
            index_path.write_text(json.dumps(self._index(package)), encoding="utf-8")
            argv = [
                "ci-sign.py",
                "--index",
                str(index_path),
                "--sig",
                str(sig_path),
                "--key-id",
                "test-key",
                "--priv-b64",
                priv_b64,
                "--production",
                "--allow-missing-proofs",
            ]
            with (
                patch.object(sys, "argv", argv),
                redirect_stdout(StringIO()),
                redirect_stderr(StringIO()),
                self.assertRaises(SystemExit) as raised,
            ):
                self.ci_sign.main()

        self.assertEqual(raised.exception.code, 2)
        self.assertFalse(sig_path.exists())


if __name__ == "__main__":
    unittest.main()
