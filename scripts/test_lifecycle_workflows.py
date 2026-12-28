#!/usr/bin/env python3

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_workflows


class PlatformGapWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(check_workflows.__file__).resolve().parent.parent
        self.path = (
            self.root
            / ".github"
            / "workflows"
            / "platform-gap-lifecycle-proof.yml"
        )

    def test_platform_gap_workflow_parses(self):
        self.assertEqual(
            check_workflows.validate_workflows(self.root, files=[self.path]), []
        )

    def test_platform_gap_workflow_is_reusable_and_forwards_contract(self):
        doc = check_workflows.load_workflow(
            self.path.read_text(encoding="utf-8")
        )
        call = doc["on"]["workflow_call"]
        self.assertEqual(
            set(call["inputs"]),
            {
                "package",
                "package_version",
                "nu_version",
                "targets",
                "activation_kind",
                "commands",
                "numan_version",
                "numan_repo",
                "registry_repository",
                "registry_ref",
                "registry_checkout",
                "artifact_prefix",
                "artifact_summary_prefix",
            },
        )
        for required in ("package", "package_version", "nu_version", "targets"):
            self.assertTrue(call["inputs"][required]["required"], required)
        self.assertEqual(
            call["outputs"]["proofs"]["value"],
            "${{ jobs.prove.outputs.proofs }}",
        )

        engine = check_workflows.load_workflow(
            (self.root / ".github" / "workflows" / "lifecycle-proof.yml").read_text(
                encoding="utf-8"
            )
        )
        engine_inputs = set(engine["on"]["workflow_call"]["inputs"])
        self.assertEqual(set(call["inputs"]), engine_inputs)

        prove = doc["jobs"]["prove"]
        self.assertEqual(
            prove["uses"],
            "./.github/workflows/lifecycle-proof.yml",
        )
        self.assertNotIn("@", prove["uses"])
        self.assertTrue((self.root / prove["uses"]).is_file())
        self.assertEqual(set(prove["with"]), engine_inputs)
        for name in call["inputs"]:
            self.assertEqual(prove["with"][name], f"${{{{ inputs.{name} }}}}")

        dispatch = doc["on"]["workflow_dispatch"]
        self.assertEqual(
            set(dispatch["inputs"]), set(call["inputs"])
        )
        self.assertTrue(dispatch["inputs"]["targets"]["required"])
        self.assertEqual(doc["permissions"], {"contents": "read"})
        self.assertEqual(
            dispatch["inputs"]["targets"]["default"],
            '["linux/x86_64","linux/aarch64","macos/x86_64","macos/aarch64","windows/x86_64"]',
        )

    def test_pinned_linux_caller_routes_through_platform_gap_wrapper(self):
        wrapper = check_workflows.load_workflow(
            self.path.read_text(encoding="utf-8")
        )
        wrapper_inputs = set(wrapper["on"]["workflow_call"]["inputs"])
        caller = check_workflows.load_workflow(
            (
                self.root
                / ".github"
                / "workflows"
                / "linux-lifecycle-proof.yml"
            ).read_text(encoding="utf-8")
        )
        for job_name in ("nu-plugin-net", "nu-plugin-dns"):
            with self.subTest(job=job_name):
                job = caller["jobs"][job_name]
                self.assertEqual(
                    job["uses"],
                    "./.github/workflows/platform-gap-lifecycle-proof.yml",
                )
                self.assertTrue((self.root / job["uses"]).is_file())
                self.assertNotEqual(
                    job["uses"], "./.github/workflows/lifecycle-proof.yml"
                )
                self.assertTrue(set(job["with"]) <= wrapper_inputs)
                for required in (
                    "package",
                    "package_version",
                    "nu_version",
                    "targets",
                ):
                    self.assertIn(required, job["with"])
        self.assertIn(
            ".github/workflows/platform-gap-lifecycle-proof.yml",
            caller["on"]["pull_request"]["paths"],
        )

    def test_engine_declares_external_registry_checkout_inputs(self):
        engine = check_workflows.load_workflow(
            (self.root / ".github" / "workflows" / "lifecycle-proof.yml").read_text(
                encoding="utf-8"
            )
        )
        for trigger in ("workflow_call", "workflow_dispatch"):
            with self.subTest(trigger=trigger):
                inputs = engine["on"][trigger]["inputs"]
                for name in (
                    "registry_repository",
                    "registry_ref",
                    "registry_checkout",
                ):
                    self.assertIn(name, inputs)
                    self.assertFalse(inputs[name].get("required", False))
                    self.assertEqual(inputs[name]["type"], "string")
                self.assertEqual(inputs["registry_checkout"]["default"], ".")

        env = engine["env"]
        self.assertIn("inputs.registry_checkout", env["PROOF_REGISTRY_CHECKOUT"])
        self.assertNotIn(
            "github.event.inputs.registry_checkout", env["PROOF_REGISTRY_CHECKOUT"]
        )
        self.assertIn("inputs.commands", env["PROOF_COMMANDS"])
        self.assertNotIn(
            "github.event.inputs.commands", env["PROOF_COMMANDS"]
        )
        self.assertIn("format(", env["PROOF_ARTIFACTS"])

    def test_external_registry_snapshot_is_data_and_workflow_code_stays_trusted(self):
        engine = check_workflows.load_workflow(
            (self.root / ".github" / "workflows" / "lifecycle-proof.yml").read_text(
                encoding="utf-8"
            )
        )
        for job_name in ("plan", "prove", "collect"):
            steps = engine["jobs"][job_name]["steps"]
            by_name = {step.get("name"): step for step in steps if step.get("name")}
            self.assertIn("Validate registry checkout", by_name)
            self.assertIn("Check out caller repository", by_name)
            trusted = by_name["Check out trusted workflow code"]
            self.assertEqual(trusted["if"], "env.PROOF_REGISTRY_REPOSITORY != ''")
            self.assertEqual(
                trusted["with"]["repository"],
                "${{ job.workflow_repository || github.repository }}",
            )
            self.assertEqual(
                trusted["with"]["ref"],
                "${{ job.workflow_sha || github.workflow_sha }}",
            )
            self.assertEqual(
                trusted["with"]["path"], "${{ env.PROOF_CODE_CHECKOUT }}"
            )
            self.assertNotIn("needs.plan.outputs.registry_sha", str(steps))
            if job_name == "plan":
                external = by_name["Check out registry (external)"]
                self.assertGreater(steps.index(trusted), steps.index(external))
                self.assertEqual(
                    external["if"], "env.PROOF_REGISTRY_REPOSITORY != ''"
                )
                self.assertEqual(
                    external["with"]["repository"],
                    "${{ env.PROOF_REGISTRY_REPOSITORY }}",
                )
                self.assertEqual(external["with"]["ref"], "${{ env.PROOF_REGISTRY_REF }}")
                self.assertEqual(
                    external["with"]["path"], "${{ env.PROOF_REGISTRY_CHECKOUT }}"
                )
                upload = next(
                    step
                    for step in steps
                    if step.get("uses", "").startswith("actions/upload-artifact@")
                    and step.get("if") == "env.PROOF_REGISTRY_REPOSITORY != ''"
                )
                self.assertEqual(
                    upload["with"]["name"],
                    "${{ env.PROOF_ARTIFACT_PREFIX }}-registry-index",
                )
            else:
                self.assertNotIn("Check out registry (external)", by_name)
            if job_name == "prove":
                download = by_name["Download pinned registry index"]
                self.assertEqual(
                    download["with"]["name"],
                    "${{ env.PROOF_ARTIFACT_PREFIX }}-registry-index",
                )
                self.assertEqual(download["with"]["path"], "${{ runner.temp }}")
            reusable = by_name["Check out reusable workflow repository"]
            self.assertIn("job.workflow_repository", reusable["if"])
            self.assertEqual(
                reusable["with"]["repository"], "${{ job.workflow_repository }}"
            )
            self.assertEqual(reusable["with"]["ref"], "${{ job.workflow_sha }}")
            caller = by_name["Check out caller repository"]
            self.assertIn("github.event_name != 'workflow_call'", caller["if"])
            self.assertEqual(
                caller["with"]["path"], "${{ env.PROOF_REGISTRY_CHECKOUT }}"
            )

    def test_plan_proof_and_collection_use_registry_checkout(self):
        engine = check_workflows.load_workflow(
            (self.root / ".github" / "workflows" / "lifecycle-proof.yml").read_text(
                encoding="utf-8"
            )
        )
        plan_step = next(
            step
            for step in engine["jobs"]["plan"]["steps"]
            if step.get("id") == "plan"
        )
        self.assertEqual(
            plan_step["working-directory"], "${{ env.PROOF_REGISTRY_CHECKOUT }}"
        )
        self.assertIn(
            "${PROOF_CODE_RELATIVE}/scripts/lifecycle_proof_plan.py",
            plan_step["run"],
        )
        self.assertIn(
            "format('{0}/_workflow'",
            engine["env"]["PROOF_CODE_CHECKOUT"],
        )
        self.assertIn(
            "inputs.registry_repository && '_workflow'",
            engine["env"]["PROOF_CODE_RELATIVE"],
        )
        expected_steps = {
            "prove": (
                "Run lifecycle proof",
                "Run lifecycle proof (Windows)",
                "Emit index proof record",
                "Emit index proof record (Windows)",
                "Verify proof record",
                "Verify proof record (Windows)",
            ),
            "collect": ("Collect proof records",),
        }
        for job_name, step_names in expected_steps.items():
            by_name = {
                step.get("name"): step for step in engine["jobs"][job_name]["steps"]
            }
            actual = {name: by_name[name]["working-directory"] for name in step_names}
            expected = {
                name: "${{ env.PROOF_REGISTRY_CHECKOUT }}" for name in step_names
            }
            self.assertEqual(actual, expected)
        prove_steps = {
            step.get("name"): step for step in engine["jobs"]["prove"]["steps"]
        }
        self.assertEqual(
            prove_steps["Install proof dependencies"]["working-directory"],
            "${{ env.PROOF_CODE_CHECKOUT }}",
        )
        for name in (
            "Run lifecycle proof",
            "Run lifecycle proof (Windows)",
            "Emit index proof record",
            "Emit index proof record (Windows)",
        ):
            self.assertIn("PROOF_CODE_RELATIVE", prove_steps[name]["run"])
        collect_step = next(
            step
            for step in engine["jobs"]["collect"]["steps"]
            if step.get("name") == "Collect proof records"
        )
        self.assertIn("PROOF_CODE_RELATIVE", collect_step["run"])

    def test_pinned_linux_caller_keeps_package_nu_target_tuples(self):
        workflow_path = (
            self.root
            / ".github"
            / "workflows"
            / "linux-lifecycle-proof.yml"
        )
        self.assertTrue(
            workflow_path.is_file(),
            f"missing pinned Linux proof workflow: {workflow_path}",
        )
        caller = check_workflows.load_workflow(
            workflow_path.read_text(encoding="utf-8")
        )
        expected = {
            "nu-plugin-net": {
                "package": "fennewald/nu_plugin_net",
                "package_version": "1.9.0",
                "nu_version": "0.103.0",
                "targets": '["linux/x86_64"]',
            },
            "nu-plugin-dns": {
                "package": "dead10ck/nu_plugin_dns",
                "package_version": "4.0.10",
                "nu_version": "0.113.1",
                "targets": '["linux/x86_64"]',
            },
        }
        self.assertEqual(
            set(caller["jobs"]),
            set(expected) | {"yaml-executor"},
            f"Linux proof job set drifted; expected {sorted(expected)}",
        )
        for job_name, expected_inputs in expected.items():
            with self.subTest(job=job_name):
                actual = {
                    key: caller["jobs"][job_name]["with"][key]
                    for key in expected_inputs
                }
                self.assertEqual(
                    actual,
                    expected_inputs,
                    f"{job_name} package/Nu/target tuple drifted",
                )

    def test_default_numan_build_uses_pinned_source_and_other_assets_require_signatures(self):
        engine = check_workflows.load_workflow(
            (self.root / ".github" / "workflows" / "lifecycle-proof.yml").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(
            engine["env"]["NUMAN_040_SOURCE_SHA"],
            "5af33b3756de3d1f9cff631989d9d9e62e215f2f",
        )
        steps = engine["jobs"]["prove"]["steps"]
        by_name = {step.get("name"): step for step in steps if step.get("name")}
        dependencies = by_name["Install system proof dependencies"]["run"]
        for package in ("build-essential", "pkg-config", "libssl-dev", "cmake"):
            self.assertIn(package, dependencies)
        checkout = by_name["Check out Numan source (Windows)"]["with"]["ref"]
        self.assertIn("env.NUMAN_040_SOURCE_SHA", checkout)
        resolve = by_name["Resolve Numan (release asset or source fallback)"]["run"]
        self.assertIn('[ "${NUMAN_REPO}" = numan-cli/numan ] && [ "${NUMAN_VERSION}" = 0.4.0 ]', resolve)
        self.assertIn('[ "${source_sha}" != "${NUMAN_040_SOURCE_SHA}" ]', resolve)
        self.assertIn("Ed25519PublicKey.from_public_bytes(public_key).verify", resolve)

    def test_engine_has_windows_proof_steps_and_conditions(self):
        engine = check_workflows.load_workflow(
            (self.root / ".github" / "workflows" / "lifecycle-proof.yml").read_text(
                encoding="utf-8"
            )
        )
        steps = engine["jobs"]["prove"]["steps"]
        by_name = {step.get("name"): step for step in steps if step.get("name")}
        for name in (
            "Check out Numan source (Windows)",
            "Build Numan (Windows)",
            "Download and verify Nu (Windows)",
            "Run lifecycle proof (Windows)",
            "Emit index proof record (Windows)",
            "Verify proof record (Windows)",
        ):
            with self.subTest(step=name):
                self.assertIn(name, by_name)
                self.assertIn("runner.os == 'Windows'", by_name[name]["if"])
        self.assertEqual(
            by_name["Run lifecycle proof"]["if"], "runner.os != 'Windows'"
        )
        for name in (
            "Emit index proof record (Windows)",
            "Verify proof record (Windows)",
        ):
            self.assertEqual(
                by_name[name]["if"], "always() && runner.os == 'Windows'"
            )
        self.assertEqual(
            by_name["Run lifecycle proof (Windows)"]["shell"], "pwsh"
        )
        verify_nu = by_name["Download and verify Nu (Windows)"]
        self.assertEqual(verify_nu["shell"], "pwsh")
        for snippet in (
            'SHA256SUMS',
            'Get-FileHash -LiteralPath $archivePath -Algorithm SHA256',
            'if ($archiveSha -ne $expected)',
            'Expand-Archive -LiteralPath $archivePath',
            'NU_PATH=$($nu.FullName)',
        ):
            self.assertIn(snippet, verify_nu["run"])
        self.assertNotIn("hustcer/setup-nu", verify_nu.get("uses", ""))

    def test_engine_proof_record_guards_cover_required_failures(self):
        engine = check_workflows.load_workflow(
            (self.root / ".github" / "workflows" / "lifecycle-proof.yml").read_text(
                encoding="utf-8"
            )
        )
        steps = engine["jobs"]["prove"]["steps"]
        by_name = {step.get("name"): step for step in steps if step.get("name")}
        guards = {
            "Verify proof record": {
                "if": "always() && runner.os != 'Windows'",
                "snippets": (
                    'if [ ! -s "${proof}" ]; then',
                    '("os", "arch", "nu_version", "result", "commands")',
                    'proof["os"] != os_name or proof["arch"] != arch',
                    'proof["nu_version"] != nu_version',
                    'proof["result"] != "passed"',
                    'not isinstance(proof["commands"], list) or not proof["commands"]',
                ),
            },
            "Verify proof record (Windows)": {
                "if": "always() && runner.os == 'Windows'",
                "snippets": (
                    "Get-Item -LiteralPath $proofPath).Length -eq 0",
                    '$required = @("os", "arch", "nu_version", "result", "commands")',
                    "$proof.os -ne $env:TARGET_OS -or $proof.arch -ne $env:TARGET_ARCH",
                    "$proof.nu_version -ne $env:NU_VERSION",
                    '$proof.result -ne "passed"',
                    "@($proof.commands).Count -eq 0",
                ),
            },
        }
        for name, contract in guards.items():
            with self.subTest(step=name):
                self.assertIn(name, by_name)
                self.assertEqual(by_name[name]["if"], contract["if"])
                run = by_name[name].get("run", "")
                for snippet in contract["snippets"]:
                    self.assertIn(snippet, run)

    def test_engine_artifact_summary_defaults_to_historical_name(self):
        engine = check_workflows.load_workflow(
            (self.root / ".github" / "workflows" / "lifecycle-proof.yml").read_text(
                encoding="utf-8"
            )
        )
        for trigger in ("workflow_call", "workflow_dispatch"):
            with self.subTest(trigger=trigger):
                summary = engine["on"][trigger]["inputs"]["artifact_summary_prefix"]
                self.assertFalse(summary.get("required", False))
                self.assertEqual(summary["type"], "string")
                self.assertEqual(summary["default"], "")

        fallback = engine["env"]["PROOF_SUMMARY_ARTIFACT"]
        self.assertIn("inputs.artifact_summary_prefix", fallback)
        self.assertNotIn("github.event.inputs.artifact_summary_prefix", fallback)
        self.assertIn("'lifecycle-proofs'", fallback)
        self.assertIn("(inputs.artifact_prefix || 'lifecycle-proof') == 'lifecycle-proof'", fallback)
        self.assertIn("format('{0}-proofs'", fallback)
        self.assertIn("inputs.artifact_prefix", fallback)

        uploads = [
            step
            for step in engine["jobs"]["collect"]["steps"]
            if str(step.get("uses", "")).startswith("actions/upload-artifact")
        ]
        self.assertEqual(len(uploads), 1)
        self.assertEqual(
            uploads[0]["with"]["name"], "${{ env.PROOF_SUMMARY_ARTIFACT }}"
        )
        self.assertEqual(
            uploads[0]["with"]["path"].splitlines(),
            [
                "${{ env.PROOF_REGISTRY_CHECKOUT }}/proofs.json",
                "${{ env.PROOF_REGISTRY_CHECKOUT }}/proofs.md",
            ],
        )

    def test_platform_gap_artifact_summary_has_distinct_default(self):
        doc = check_workflows.load_workflow(
            self.path.read_text(encoding="utf-8")
        )
        wrapper_default = None
        for trigger in ("workflow_call", "workflow_dispatch"):
            with self.subTest(trigger=trigger):
                summary = doc["on"][trigger]["inputs"]["artifact_summary_prefix"]
                self.assertFalse(summary.get("required", False))
                self.assertEqual(summary["type"], "string")
                self.assertEqual(summary["default"], "")
                wrapper_default = summary["default"]

        prove = doc["jobs"]["prove"]
        self.assertEqual(
            prove["with"]["artifact_summary_prefix"],
            "${{ inputs.artifact_summary_prefix }}",
        )

        engine = check_workflows.load_workflow(
            (self.root / ".github" / "workflows" / "lifecycle-proof.yml").read_text(
                encoding="utf-8"
            )
        )
        engine_default = engine["on"]["workflow_call"]["inputs"][
            "artifact_summary_prefix"
        ]["default"]
        self.assertEqual(engine_default, wrapper_default)

    def test_lifecycle_workflows_watch_the_actual_prove_script(self):
        for name in ("lifecycle-proof.yml", "linux-lifecycle-proof.yml"):
            with self.subTest(name=name):
                doc = check_workflows.load_workflow(
                    (self.root / ".github" / "workflows" / name).read_text(
                        encoding="utf-8"
                    )
                )
                paths = doc["on"]["pull_request"]["paths"]
                self.assertIn("scripts/lifecycle-prove.py", paths)
                self.assertNotIn("scripts/lifecycle-proof.py", paths)

    def test_yaml_executor_job_runs_pinned_and_withheld_cases(self):
        caller = check_workflows.load_workflow(
            (
                self.root
                / ".github"
                / "workflows"
                / "linux-lifecycle-proof.yml"
            ).read_text(encoding="utf-8")
        )
        job = caller["jobs"]["yaml-executor"]
        self.assertEqual(job["runs-on"], "ubuntu-latest")
        self.assertEqual(job["timeout-minutes"], 90)
        runs = [step.get("run", "") for step in job["steps"]]
        self.assertIn("bash scripts/run-workflow-executor-ci.sh", runs)
        paths = caller["on"]["pull_request"]["paths"]
        for path in (
            "scripts/workflow_executor.py",
            "scripts/workflow_actions.py",
            "scripts/workflow_expressions.py",
            "scripts/run-workflow-executor-ci.sh",
            "scripts/test_workflow_executor.py",
            "scripts/test_check_workflows.py",
            "scripts/test_lifecycle_workflows.py",
            ".github/workflows/linux-lifecycle-proof.yml",
            ".github/workflows/platform-gap-lifecycle-proof.yml",
            ".github/workflows/lifecycle-proof.yml",
        ):
            self.assertIn(path, paths)


if __name__ == "__main__":
    unittest.main()
