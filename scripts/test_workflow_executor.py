#!/usr/bin/env python3

from __future__ import annotations

import sys
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import workflow_executor

ROOT = Path(workflow_executor.__file__).resolve().parent.parent


def context() -> dict:
    return {
        "inputs": {"package": "fennewald/nu_plugin_net"},
        "needs": {},
        "matrix": {},
        "env": {},
        "runner": {"os": "Linux", "temp": "/tmp/runner-temp"},
    }


class ExpressionTests(unittest.TestCase):
    def test_linux_and_windows_conditions(self):
        ctx = context()
        self.assertTrue(
            workflow_executor.eval_expression("runner.os == 'Linux'", ctx)
        )
        self.assertTrue(
            workflow_executor.eval_expression("runner.os != 'Windows'", ctx)
        )
        self.assertFalse(
            workflow_executor.eval_expression("runner.os == 'Windows'", ctx)
        )

    def test_always_combines_with_platform_checks(self):
        ctx = context()
        self.assertTrue(
            workflow_executor.eval_expression(
                "always() && runner.os != 'Windows'", ctx
            )
        )
        self.assertFalse(
            workflow_executor.eval_expression(
                "always() && runner.os == 'Windows'", ctx
            )
        )

    def test_unary_negation_preserves_precedence(self):
        ctx = context()
        self.assertFalse(workflow_executor.eval_expression("!true", ctx))
        self.assertTrue(workflow_executor.eval_expression("!!true", ctx))
        self.assertFalse(
            workflow_executor.eval_expression("!(false || true)", ctx)
        )

    def test_condition_reports_always_steps(self):
        ctx = context()
        self.assertEqual(
            workflow_executor.step_condition({"if": "always()"}, ctx),
            (True, True),
        )
        self.assertEqual(
            workflow_executor.step_condition(
                {"if": "runner.os != 'Windows'"}, ctx
            ),
            (True, False),
        )
        self.assertEqual(
            workflow_executor.step_condition(
                {"if": "runner.os == 'Windows'"}, ctx
            ),
            (False, False),
        )

    def test_values_and_format_are_available_to_expressions(self):
        ctx = context()
        self.assertEqual(
            workflow_executor.eval_expression("inputs.package", ctx),
            "fennewald/nu_plugin_net",
        )
        self.assertEqual(
            workflow_executor.eval_expression(
                "format('v{0}', '1.2.3')", ctx
            ),
            "v1.2.3",
        )

    def test_runtime_step_outputs_and_runner_temp_resolve(self):
        ctx = context()
        ctx["steps"] = {"proof": {"outputs": {"proof_exit": "0"}}}
        self.assertEqual(
            workflow_executor.eval_expression(
                "steps.proof.outputs.proof_exit", ctx
            ),
            "0",
        )
        self.assertEqual(
            workflow_executor.resolve_text(
                "${{ runner.temp }}/proof.json", ctx
            ),
            "/tmp/runner-temp/proof.json",
        )

    def test_job_status_conditions_are_deferred_or_rejected_explicitly(self):
        ctx = context()
        self.assertEqual(
            workflow_executor.step_condition({"if": "failure()"}, ctx),
            (True, True),
        )
        self.assertEqual(
            workflow_executor.step_condition({"if": "success()"}, ctx),
            (True, False),
        )
        with self.assertRaisesRegex(ValueError, "whole step condition"):
            workflow_executor.runtime_status_condition("failure() && true")


class ActionTests(unittest.TestCase):
    def test_checkout_copies_the_locked_requirements_file(self):
        commands = workflow_executor.action_commands(
            "actions/checkout@example", {}, context()
        )
        self.assertTrue(
            any("/src/requirements" in command for command in commands)
        )

    def test_cross_repository_checkout_uses_the_explicit_registry_mount(self):
        commands = workflow_executor.action_commands(
            "actions/checkout@example",
            {
                "repository": "numan-cli/numan-registry",
                "ref": "a" * 40,
                "path": "registry-src",
            },
            context(),
        )
        joined = "\n".join(commands)
        self.assertIn("/registry/scripts", joined)
        self.assertIn("/registry/requirements", joined)
        self.assertIn("cd /work/registry-src", joined)
        self.assertNotIn("cross-repository checkout is not supported", joined)

    def test_checkout_rejects_paths_outside_the_workspace(self):
        with self.assertRaisesRegex(RuntimeError, "must stay under the workspace"):
            workflow_executor.action_commands(
                "actions/checkout@example",
                {"repository": "numan-cli/numan-registry", "path": "../escape"},
                context(),
            )

    def test_setup_python_accepts_matching_patch_version(self):
        commands = workflow_executor.action_commands(
            "actions/setup-python@example",
            {"python-version": "3.12"},
            context(),
        )
        joined = "\n".join(commands)
        self.assertIn("grep -Eq '^Python 3\\.12(\\.[0-9]+)?$'", joined)
        self.assertIn("python3 --version", joined)
        self.assertIn("python --version", joined)

    def test_upload_artifact_honors_warn_mode(self):
        commands = workflow_executor.action_commands(
            "actions/upload-artifact@example",
            {
                "name": "summary",
                "path": "proofs.json\nproofs.md",
                "if-no-files-found": "warn",
            },
            context(),
        )
        joined = "\n".join(commands)
        self.assertIn("warning: no files found", joined)
        self.assertNotIn("exit 1", joined)


class EmitTests(unittest.TestCase):
    def test_emit_job_uses_pinned_inputs_and_collects_proof(self):
        script, manifest, inputs, plan = workflow_executor.emit_job(
            ROOT, ROOT, "nu-plugin-net"
        )
        self.assertEqual(inputs["package"], "fennewald/nu_plugin_net")
        self.assertEqual(inputs["nu_version"], "0.103.0")
        self.assertEqual(len(plan["matrix_value"]["include"]), 1)
        self.assertIn(
            "export PACKAGE=fennewald/nu_plugin_net", script
        )
        self.assertIn("export PROOF_NU_VERSION=0.103.0", script)
        self.assertIn('--output "${proof}"', script)
        self.assertIn("linux-net-linux-x86_64", script)
        self.assertNotIn("/out/artifacts/linux-net-*", script)
        self.assertIn('workflow_output proof proof_exit 1', script)
        self.assertIn("/tmp/runner-temp/proof.json", script)
        self.assertIn("bash -euo pipefail -c", script)
        self.assertIn("WORKFLOW_DERIVED_JOB_OK", script)
        self.assertEqual(manifest[0]["job"], "plan")
        self.assertTrue(any(entry["job"] == "collect" for entry in manifest))

    def test_emit_job_honors_workflow_working_directory(self):
        script, _, _, _ = workflow_executor.emit_job(ROOT, ROOT, "nu-plugin-net")
        self.assertIn("\ncd .\n", script)

    def test_each_step_process_stops_after_a_failed_command(self):
        command = workflow_executor._isolated_step_command(
            ["false", "echo after-failure"], {}, working_directory=""
        )
        result = subprocess.run(
            [workflow_executor.BASH, "-c", command],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("after-failure", result.stdout)


class WrapperResolutionTests(unittest.TestCase):
    def test_external_registry_plan_uses_trusted_planner_code(self):
        reusable_path = ROOT / workflow_executor.REUSABLE_WORKFLOW
        reusable, _ = workflow_executor.load_workflow(reusable_path)
        inputs = workflow_executor._workflow_call_defaults(reusable)
        inputs.update(
            {
                "package": "fennewald/nu_plugin_net",
                "package_version": "1.9.0",
                "nu_version": "0.103.0",
                "targets": '["linux/x86_64"]',
                "registry_repository": "numan-cli/numan-registry",
            }
        )
        with tempfile.TemporaryDirectory() as temporary:
            external_root = Path(temporary)
            registry = external_root / "registry"
            registry.mkdir()
            (registry / "index.json").write_bytes(
                (ROOT / "registry" / "index.json").read_bytes()
            )
            outputs, _ = workflow_executor.run_plan_scaffold(
                reusable, inputs, external_root, reusable_path
            )

            self.assertEqual(outputs["package"], "fennewald/nu_plugin_net")
            self.assertEqual(outputs["package_version"], "1.9.0")
            self.assertFalse((external_root / "_workflow").exists())

    def test_external_registry_plan_uses_the_execution_checkout(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "registry").mkdir()
            (root / "registry" / "index.json").write_text("{}", encoding="utf-8")
            with mock.patch.dict(os.environ, {"REGISTRY_CHECKOUT": str(root)}):
                planned_root = workflow_executor._registry_tree_for_plan(
                    ROOT, {"registry_repository": "numan-cli/numan-registry"}
                )
        self.assertEqual(planned_root, root.resolve())

    def test_pinned_caller_resolves_through_platform_gap_wrapper(self):
        caller, _ = workflow_executor.load_workflow(
            ROOT / ".github" / "workflows" / "linux-lifecycle-proof.yml"
        )
        resolved = workflow_executor._resolve_reusable_with(
            ROOT, caller["jobs"]["nu-plugin-net"]
        )
        self.assertEqual(resolved["package"], "fennewald/nu_plugin_net")
        self.assertEqual(resolved["package_version"], "1.9.0")
        self.assertEqual(resolved["nu_version"], "0.103.0")
        self.assertEqual(resolved["targets"], '["linux/x86_64"]')
        self.assertEqual(resolved["artifact_prefix"], "linux-net")
        self.assertEqual(
            resolved["artifact_summary_prefix"], "linux-net-proofs"
        )


class EnvironmentExecutionTests(unittest.TestCase):
    @staticmethod
    def _environment_helpers() -> str:
        lines = workflow_executor._initial_script_lines()
        helpers = []
        for name in ("workflow_output", "load_github_env"):
            start = lines.index(f"{name}() {{")
            end = next(
                index for index in range(start + 1, len(lines))
                if lines[index] == "}"
            )
            helpers.extend(lines[start : end + 1])
        return "\n".join(helpers)

    def test_github_env_assignments_are_literal_and_keep_spaces(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            env_file = root / "github-env"
            marker = root / "executed"
            env_file.write_text(
                f"GREETING=hello world\nCOMMAND=$(touch {marker})\n",
                encoding="utf-8",
            )
            command = (
                self._environment_helpers()
                + f'\nexport GITHUB_ENV={str(env_file)!r}\n'
                + 'load_github_env\nprintf "%s\\n%s" "$GREETING" "$COMMAND"\n'
            )
            result = subprocess.run(
                [workflow_executor.BASH, "-e", "-c", command],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertFalse(marker.exists())

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            result.stdout.splitlines(), ["hello world", f"$(touch {marker})"]
        )

    def test_github_env_rejects_multiline_format_explicitly(self):
        with tempfile.TemporaryDirectory() as temporary:
            env_file = Path(temporary) / "github-env"
            env_file.write_text("TOKEN<<EOF\nsecret\nEOF\n", encoding="utf-8")
            command = (
                self._environment_helpers()
                + f'\nexport GITHUB_ENV={str(env_file)!r}\nload_github_env\n'
            )
            result = subprocess.run(
                [workflow_executor.BASH, "-e", "-c", command],
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unsupported multiline GITHUB_ENV entry", result.stderr)

    def test_job_environment_values_are_shell_quoted(self):
        with tempfile.TemporaryDirectory() as temporary:
            marker = Path(temporary) / "executed"
            value = f"$nu.os-info.name $(touch {marker}) and spaces"
            command = workflow_executor._isolated_step_command(
                ['printf "%s" "$ENV_VALUE"'], {"ENV_VALUE": value}, ""
            )
            result = subprocess.run(
                [workflow_executor.BASH, "-c", command],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertFalse(marker.exists())

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, value)

    def test_step_output_value_is_resolved_after_its_producer(self):
        job = "output-test-" + str(os.getpid())
        dynamic = workflow_executor.StepOutputRef("proof", "proof_exit", "1")
        emitted = {
            "manifest": {"job": job, "source": "test"},
            "step_id": "record",
            "always": True,
            "status_condition": None,
            "runtime_env": {"PROOF_EXIT_CODE": dynamic},
            "source": "test",
            "command": workflow_executor._isolated_step_command(
                ['printf "%s" "$PROOF_EXIT_CODE"'],
                {"PROOF_EXIT_CODE": dynamic},
                working_directory="",
                runtime_environment={"PROOF_EXIT_CODE": dynamic},
            ),
        }
        script_lines = [
            self._environment_helpers(),
            f"CURRENT_JOB={job}",
            "JOB_FAILED=0",
            "GITHUB_ENV=/dev/null",
            'trap \'rm -f "/tmp/github-output-${CURRENT_JOB}-proof"\' EXIT',
            'printf "proof_exit=0\\n" > "/tmp/github-output-${CURRENT_JOB}-proof"',
        ]
        workflow_executor._append_emitted_step(script_lines, [], emitted)
        result = subprocess.run(
            [workflow_executor.BASH, "-e", "-c", "\n".join(script_lines)],
            capture_output=True,
            text=True,
            check=False,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("0", result.stdout, "\n".join(script_lines))


if __name__ == "__main__":
    unittest.main()
