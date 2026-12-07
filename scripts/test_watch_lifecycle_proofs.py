import json
import tempfile
import unittest
from pathlib import Path

import watch_lifecycle_proofs as proofs


class WatchLifecycleProofTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.spec_path = self.root / "candidate.json"
        self.spec_path.write_text(
            json.dumps(
                {
                    "spec": {
                        "owner": "acme",
                        "name": "plugin",
                        "version": "1.2.3",
                        "nu_version": ">=0.114.0 <0.115.0",
                    },
                    "_meta": {"source": "watch"},
                }
            ),
            encoding="utf-8",
        )

    def _record(self, os_name, *, package_version="1.2.3", nu_version="0.114.1"):
        return {
            "package": "acme/plugin",
            "package_version": package_version,
            "proof": {
                "os": os_name,
                "arch": "x86_64",
                "nu_version": nu_version,
                "result": "passed",
                "timestamp": "2026-12-07T12:00:00Z",
                "evidence_url": "https://github.com/acme/registry/actions/runs/123",
            },
        }

    def test_record_binds_pass_to_exact_candidate_and_runner(self):
        record = proofs.make_record(
            self.spec_path,
            "acme/plugin",
            "linux",
            "X64",
            "0.114.1",
            "https://github.com/acme/registry/actions/runs/123",
            timestamp="2026-12-07T12:00:00Z",
        )

        self.assertEqual(record["package"], "acme/plugin")
        self.assertEqual(record["package_version"], "1.2.3")
        self.assertEqual(
            record["proof"],
            {
                "os": "linux",
                "arch": "x86_64",
                "nu_version": "0.114.1",
                "result": "passed",
                "timestamp": "2026-12-07T12:00:00Z",
                "evidence_url": "https://github.com/acme/registry/actions/runs/123",
            },
        )

    def test_attach_requires_matching_linux_and_windows_proofs(self):
        proofs.attach_proofs(
            self.spec_path,
            "acme/plugin",
            "0.114.1",
            json.dumps([self._record("linux")]),
            json.dumps([self._record("windows")]),
        )

        document = json.loads(self.spec_path.read_text(encoding="utf-8"))
        spec = document["spec"]
        self.assertEqual(document["_meta"], {"source": "watch"})
        self.assertEqual(spec["verified_with"], ["0.114.1"])
        self.assertEqual([proof["os"] for proof in spec["proofs"]], ["linux", "windows"])
        self.assertTrue(all(proof["result"] == "passed" for proof in spec["proofs"]))

    def test_attach_rejects_a_proof_for_another_candidate_version(self):
        with self.assertRaisesRegex(ValueError, "expected exactly one linux proof"):
            proofs.attach_proofs(
                self.spec_path,
                "acme/plugin",
                "0.114.1",
                json.dumps([self._record("linux", package_version="9.9.9")]),
                json.dumps([self._record("windows")]),
            )

    def test_attach_rejects_a_failed_or_wrong_nu_proof(self):
        failed = self._record("linux")
        failed["proof"]["result"] = "failed"
        with self.assertRaisesRegex(ValueError, "only successful lifecycle runs"):
            proofs.attach_proofs(
                self.spec_path,
                "acme/plugin",
                "0.114.1",
                json.dumps([failed]),
                json.dumps([self._record("windows")]),
            )

        with self.assertRaisesRegex(ValueError, "Nu version does not match"):
            proofs.attach_proofs(
                self.spec_path,
                "acme/plugin",
                "0.114.1",
                json.dumps([self._record("linux", nu_version="0.113.1")]),
                json.dumps([self._record("windows")]),
            )

    def test_record_output_appends_compact_json_records(self):
        output = self.root / "proofs.json"
        output.write_text("[]\n", encoding="utf-8")
        record = self._record("linux")

        proofs.append_record(output, record)

        self.assertEqual(json.loads(output.read_text(encoding="utf-8")), [record])


if __name__ == "__main__":
    unittest.main()
