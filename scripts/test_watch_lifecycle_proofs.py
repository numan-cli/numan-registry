import copy
import json
import tempfile
import unittest
from pathlib import Path

import watch_lifecycle_proofs as proofs


class WatchLifecycleProofTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.spec_path = root / "spec.json"
        self.index_path = root / "index.json"
        self.artifact = {
            "kind": "archive", "url": "https://example.com/pkg.zip",
            "entry": "mod.nu", "sha256": "a" * 64,
        }
        unpinned = {k: v for k, v in self.artifact.items() if k != "sha256"}
        self.spec_path.write_text(json.dumps({"spec": {
            "owner": "acme", "name": "plugin", "version": "1.2.3", "artifact": unpinned,
        }, "_meta": {"source": "watch"}}), encoding="utf-8")
        self.index_path.write_text(json.dumps({"packages": [{
            "id": {"owner": "acme", "name": "plugin"},
            "versions": [{"version": "1.2.3", "artifact": self.artifact}],
        }]}), encoding="utf-8")

    def record(self, os_name):
        return proofs.make_record(
            self.spec_path, "acme/plugin", self.index_path,
            proofs.ProofRun(os_name, "X64", "0.114.1", "https://example.com/run", "2026-12-07T12:00:00Z"),
        )

    def attach(self, linux, windows):
        proofs.attach_proofs(self.spec_path, "acme/plugin", "0.114.1", {
            "linux": json.dumps([linux]), "windows": json.dumps([windows]),
        })

    def test_attach_pins_tested_artifacts_and_preserves_wrapper(self):
        linux, windows = self.record("linux"), self.record("windows")
        self.assertEqual(linux["artifact"], self.artifact)
        self.attach(linux, windows)
        document = json.loads(self.spec_path.read_text(encoding="utf-8"))
        self.assertEqual(document["_meta"], {"source": "watch"})
        self.assertEqual(document["spec"]["artifact"], self.artifact)
        self.assertEqual(document["spec"]["verified_with"], ["0.114.1"])
        self.assertEqual([p["os"] for p in document["spec"]["proofs"]], ["linux", "windows"])
        self.assertEqual(linux["proof"]["arch"], "x86_64")

    def test_rejects_wrong_version_result_and_nu(self):
        linux, windows = self.record("linux"), self.record("windows")
        linux["package_version"] = "9.9.9"
        with self.assertRaisesRegex(ValueError, "expected exactly one linux proof"):
            self.attach(linux, windows)
        linux = self.record("linux")
        linux["proof"]["result"] = "failed"
        with self.assertRaisesRegex(ValueError, "only successful"):
            self.attach(linux, windows)
        linux["proof"].update(result="passed", nu_version="0.113.1")
        with self.assertRaisesRegex(ValueError, "Nu version does not match"):
            self.attach(linux, windows)

    def test_rejects_different_tested_bytes_or_spec_metadata(self):
        linux, windows = self.record("linux"), self.record("windows")
        windows["artifact"] = copy.deepcopy(windows["artifact"])
        windows["artifact"]["sha256"] = "b" * 64
        with self.assertRaisesRegex(ValueError, "tested different artifacts"):
            self.attach(linux, windows)
        linux["artifact"]["url"] = "https://example.com/other.zip"
        with self.assertRaisesRegex(ValueError, "metadata differs"):
            self.attach(linux, copy.deepcopy(linux) | {"proof": self.record("windows")["proof"]})

    def test_append_records(self):
        path = self.spec_path.with_name("proofs.json")
        record = self.record("linux")
        proofs.append_record(path, record)
        proofs.append_record(path, record)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8")), [record, record])


if __name__ == "__main__":
    unittest.main()
