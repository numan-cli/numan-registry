"""Withdrawal metadata must not be written without schema validation."""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent / "add-package.py"
spec = importlib.util.spec_from_file_location("add_package_schema", SCRIPT)
add_package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(add_package)


class AddPackageSchemaTests(unittest.TestCase):
    def test_write_fails_closed_without_jsonschema_and_preserves_index(self):
        spec_data = {
            "owner": "acme",
            "name": "pkg",
            "description": "d",
            "repo": "https://x",
            "type": "script",
            "tags": [],
            "version": "1.0.0",
            "nu_version": "0.100.0",
            "artifact": {"kind": "archive", "url": "https://x/y.tar.gz"},
            "yanked": None,
        }
        with tempfile.TemporaryDirectory() as tmp:
            spec_path = Path(tmp) / "spec.json"
            spec_path.write_text(json.dumps(spec_data), encoding="utf-8")
            index_path = Path(tmp) / "index.json"
            original = b'{"schema_version":1,"updated_at":"x","packages":[]}\n'
            index_path.write_bytes(original)
            argv = [
                "add-package.py", "--spec", str(spec_path),
                "--write", "--index", str(index_path),
            ]
            stderr = io.StringIO()
            with (
                mock.patch.object(add_package.sys, "argv", argv),
                mock.patch.object(
                    add_package,
                    "build_artifact",
                    return_value={"kind": "archive", "url": "x", "sha256": "y"},
                ),
                mock.patch.dict(sys.modules, {"jsonschema": None}),
                contextlib.redirect_stderr(stderr),
            ):
                with self.assertRaises(SystemExit) as raised:
                    add_package.main()
            self.assertEqual(raised.exception.code, 1)
            self.assertIn("jsonschema' is required", stderr.getvalue())
            self.assertEqual(index_path.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
