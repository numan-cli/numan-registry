#!/usr/bin/env python3
"""Focused tests for registry checkout validation in lifecycle workflows."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_lifecycle_proof_support import SCRIPTS, workflow_executor


class RegistryCheckoutWorkflowTests(unittest.TestCase):
    def test_all_jobs_reject_normalized_reserved_checkout_paths(self):
        workflow_path = SCRIPTS.parent / ".github" / "workflows" / "lifecycle-proof.yml"
        text = workflow_path.read_text(encoding="utf-8")
        data, node = workflow_executor.load_workflow(workflow_path)
        invalid_paths = (
            "_numan",
            "./_numan/registry",
            ".\\_NuMaN\\registry\\",
            "_workflow",
            "./_workflow/scripts",
            ".\\_WoRkFlOw\\scripts\\",
        )

        for job_name in ("plan", "prove", "collect"):
            steps = workflow_executor.workflow_steps(data, node, job_name, text)
            validate = next(
                entry["step"]["run"]
                for entry in steps
                if entry["step"].get("name") == "Validate registry checkout"
            )
            for checkout in invalid_paths:
                with self.subTest(job=job_name, checkout=checkout):
                    env = {
                        **os.environ,
                        "PROOF_REGISTRY_CHECKOUT": checkout,
                        "PROOF_REGISTRY_REPOSITORY": "",
                        "PROOF_REGISTRY_REF": "",
                        "MSYS_NO_PATHCONV": "1",
                    }
                    result = subprocess.run(
                        [workflow_executor.BASH, "-e", "-c", validate],
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertNotEqual(result.returncode, 0, result.stdout)

            env = {
                **os.environ,
                "PROOF_REGISTRY_CHECKOUT": "registry_checkout",
                "PROOF_REGISTRY_REPOSITORY": "",
                "PROOF_REGISTRY_REF": "",
                "MSYS_NO_PATHCONV": "1",
            }
            result = subprocess.run(
                [workflow_executor.BASH, "-e", "-c", validate],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
