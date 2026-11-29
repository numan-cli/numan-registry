#!/usr/bin/env python3

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_workflows

VALID = """\
name: ok
on:
  push:
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - run: echo ok
"""

MALFORMED = "name: bad\non: [push\n"

DUPLICATE_KEY = """\
name: dup
on: push
on: pull_request
"""


def init_repo(root: Path) -> None:
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)


def add_workflow(root: Path, name: str, text: str, tracked: bool = True) -> Path:
    path = root / ".github" / "workflows" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if tracked:
        subprocess.run(
            ["git", "-C", str(root), "add", ".github/workflows/" + name],
            check=True,
        )
    return path


class CheckWorkflowsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        init_repo(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_valid_workflow_passes(self):
        add_workflow(self.root, "ci.yml", VALID)
        self.assertEqual(check_workflows.validate_workflows(self.root), [])

    def test_malformed_yaml_fails(self):
        add_workflow(self.root, "ci.yml", MALFORMED)
        errors = check_workflows.validate_workflows(self.root)
        self.assertEqual(len(errors), 1)
        self.assertIn("ci.yml", errors[0])

    def test_duplicate_mapping_key_fails(self):
        add_workflow(self.root, "ci.yml", DUPLICATE_KEY)
        errors = check_workflows.validate_workflows(self.root)
        self.assertEqual(len(errors), 1)
        self.assertIn("duplicate", errors[0].lower())
        self.assertIn("ci.yml", errors[0])

    def test_on_key_stays_literal(self):
        path = add_workflow(self.root, "ci.yml", VALID)
        doc = check_workflows.load_workflow(path.read_text(encoding="utf-8"))
        self.assertIn("on", doc)
        self.assertNotIn(True, doc)

    def test_both_extensions_checked(self):
        add_workflow(self.root, "a.yml", VALID)
        add_workflow(self.root, "b.yaml", MALFORMED)
        errors = check_workflows.validate_workflows(self.root)
        self.assertEqual(len(errors), 1)
        self.assertIn("b.yaml", errors[0])

    def test_untracked_malformed_workflow_ignored(self):
        add_workflow(self.root, "ci.yml", VALID)
        add_workflow(self.root, "draft.yml", MALFORMED, tracked=False)
        self.assertEqual(check_workflows.validate_workflows(self.root), [])

    def test_no_tracked_workflows_fails(self):
        errors = check_workflows.validate_workflows(self.root)
        self.assertEqual(len(errors), 1)
        self.assertIn("no tracked workflow", errors[0].lower())

    def test_unhashable_key_and_other_errors_collected(self):
        add_workflow(self.root, "complex.yml", "name: x\n? [a, b]\n: value\n")
        add_workflow(self.root, "bad.yml", MALFORMED)
        errors = check_workflows.validate_workflows(self.root)
        self.assertEqual(len(errors), 2)
        joined = "\n".join(errors)
        self.assertIn("complex.yml", joined)
        self.assertIn("bad.yml", joined)

    def test_load_workflow_rejects_undefined_alias(self):
        with self.assertRaises(check_workflows.yaml.YAMLError):
            check_workflows.load_workflow("key: *missing")

    def test_load_workflow_rejects_recursive_alias(self):
        with self.assertRaises(check_workflows.yaml.YAMLError):
            check_workflows.load_workflow("key: &self {child: *self}")

    def test_load_workflow_accepts_valid_alias(self):
        doc = check_workflows.load_workflow("a: &x 1\nb: *x\n")
        self.assertEqual(doc["b"], 1)

    def test_resolver_equivalent_duplicate_keys_fail(self):
        with self.assertRaises(check_workflows.yaml.YAMLError):
            check_workflows.load_workflow("1: a\n01: b\n")

    def test_boolean_forms_still_resolve(self):
        doc = check_workflows.load_workflow("a: true\nb: on\nc: yes\n")
        self.assertIs(doc["a"], True)
        self.assertEqual(doc["b"], "on")
        self.assertEqual(doc["c"], "yes")

    def test_main_enumerates_once_and_uses_passed_files(self):
        root = Path(check_workflows.__file__).resolve().parent.parent
        fake_files = [root / ".github" / "workflows" / "only.yml"]
        with patch.object(
            check_workflows, "workflow_files", return_value=fake_files
        ) as wf, patch.object(
            check_workflows, "validate_workflows", return_value=[]
        ) as vw, patch("builtins.print") as pr:
            rc = check_workflows.main([])
        self.assertEqual(rc, 0)
        wf.assert_called_once_with(root, include_untracked=False)
        vw.assert_called_once_with(root, files=fake_files)
        pr.assert_called_once_with("validated 1 workflow files")

    def test_include_untracked_validates_untracked_files(self):
        add_workflow(self.root, "ci.yml", VALID)
        add_workflow(self.root, "draft.yml", MALFORMED, tracked=False)
        errors = check_workflows.validate_workflows(
            self.root, include_untracked=True
        )
        self.assertEqual(len(errors), 1)
        self.assertIn("draft.yml", errors[0])

    def test_main_can_include_untracked_workflows(self):
        root = Path(check_workflows.__file__).resolve().parent.parent
        fake_files = [root / ".github" / "workflows" / "only.yml"]
        with patch.object(
            check_workflows, "workflow_files", return_value=fake_files
        ) as wf, patch.object(
            check_workflows, "validate_workflows", return_value=[]
        ) as vw, patch("builtins.print"):
            rc = check_workflows.main(["--include-untracked"])
        self.assertEqual(rc, 0)
        wf.assert_called_once_with(root, include_untracked=True)
        vw.assert_called_once_with(root, files=fake_files)

    def test_invalid_non_first_workflow_still_found(self):
        add_workflow(self.root, "a.yml", VALID)
        add_workflow(self.root, "b.yml", VALID)
        add_workflow(self.root, "c.yml", MALFORMED)
        errors = check_workflows.validate_workflows(self.root)
        self.assertEqual(len(errors), 1)
        self.assertIn("c.yml", errors[0])




class PlatformCoverageAuditWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(check_workflows.__file__).resolve().parent.parent
        self.path = self.root / ".github" / "workflows" / "platform-coverage-audit.yml"

    def test_workflow_parses(self):
        self.assertEqual(
            check_workflows.validate_workflows(self.root, files=[self.path]), []
        )

    def test_workflow_is_index_scoped_and_read_only(self):
        doc = check_workflows.load_workflow(self.path.read_text(encoding="utf-8"))
        self.assertIn("registry/index.json", doc["on"]["pull_request"]["paths"])
        self.assertIn("registry/index.json", doc["on"]["push"]["paths"])
        self.assertTrue((self.root / "registry/index.json").is_file())
        self.assertEqual(doc["permissions"], {"contents": "read"})
        self.assertEqual(
            doc["on"]["workflow_dispatch"]["inputs"]["base_ref"]["type"],
            "string",
        )

    def test_workflow_checks_out_shallow_and_resolves_an_explicit_base(self):
        doc = check_workflows.load_workflow(self.path.read_text(encoding="utf-8"))
        checkout = doc["jobs"]["audit"]["steps"][0]
        self.assertEqual(checkout["with"]["fetch-depth"], 1)
        resolve_step = doc["jobs"]["audit"]["steps"][2]
        self.assertEqual(
            resolve_step["run"],
            "python scripts/resolve_coverage_base.py",
        )
        self.assertEqual(
            resolve_step["env"],
            {
                "PR_BASE_SHA": "${{ github.event.pull_request.base.sha }}",
                "PUSH_BEFORE": "${{ github.event.before }}",
                "INPUT_BASE_REF": "${{ github.event.inputs.base_ref }}",
                "INDEX_PATH": "registry/index.json",
                "GITHUB_TOKEN": "${{ github.token }}",
                "GITHUB_REPOSITORY": "${{ github.repository }}",
            },
        )
        audit_step = doc["jobs"]["audit"]["steps"][3]
        self.assertEqual(
            audit_step["env"],
            {
                "BASE_INDEX": "${{ steps.base.outputs.base_index }}",
                "BASE_MISSING": "${{ steps.base.outputs.base_missing }}",
            },
        )
        self.assertIn('"${RUNNER_TEMP}/base-index.json"', audit_step["run"])

    def test_workflow_runs_the_audit_and_publishes_reports(self):
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("scripts/audit_platform_coverage.py", text)
        self.assertIn("scripts/resolve_coverage_base.py", text)
        self.assertIn("--base-index", text)
        self.assertIn("--base-missing", text)
        self.assertIn("GITHUB_STEP_SUMMARY", text)
        self.assertIn("actions/upload-artifact@", text)


if __name__ == "__main__":
    unittest.main()
