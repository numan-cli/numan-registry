#!/usr/bin/env python3
"""Unit checks for the reusable lifecycle proof workflow helpers."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
import workflow_executor


def load_mod(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


plan_mod = load_mod("lifecycle_proof_plan", "lifecycle_proof_plan.py")
record_mod = load_mod("lifecycle_proof_record", "lifecycle_proof_record.py")
collect_mod = load_mod("lifecycle_proof_collect", "lifecycle_proof_collect.py")

WINDOWS_PASS_LOG = """\
package=acme/pkg
package_version=1.2.3
nu_version=0.116.1
started_at=2026-11-11T12:00:00Z
platform=windows/x86_64
runner_image=Windows Server 2025 test
numan_version=numan 0.4.0
numan_source=source-build
numan_sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
candidate_index_sha256=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
nu_archive_url=https://example.invalid/nu.zip
nu_archive_sha256=
nu_exe_sha256=dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd
command: lifecycle-prove
OK: lifecycle-prove passed.
finished_at=2026-11-11T12:01:00Z
exit_code=0
"""

PASS_LOG = """\
package=acme/pkg
package_version=1.2.3
nu_version=0.116.1
started_at=2026-11-11T12:00:00Z
platform=linux/aarch64
runner_image=ubuntu24-arm64 test
numan_version=numan 0.4.0
numan_source=release-asset
numan_sha256=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
candidate_index_sha256=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
nu_archive_url=https://example.invalid/nu.tar.gz
nu_archive_sha256=cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc
nu_exe_sha256=dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd
command: lifecycle-prove
OK: lifecycle-prove passed.
finished_at=2026-11-11T12:01:00Z
exit_code=0
"""


def index_for(package_type="plugin", activation=None):
    version = {
        "version": "1.2.3",
        "nu_version": ">=0.116.0 <0.117.0",
        "artifact": {
            "kind": "binary",
            "targets": {
                "aarch64-unknown-linux-gnu": {
                    "url": "https://example.invalid/linux.tar.gz",
                    "sha256": "a" * 64,
                    "executable_path": "nu_plugin_pkg",
                },
                "aarch64-apple-darwin": {
                    "url": "https://example.invalid/macos.tar.gz",
                    "sha256": "b" * 64,
                    "executable_path": "nu_plugin_pkg",
                },
                "x86_64-pc-windows-msvc": {
                    "url": "https://example.invalid/windows.zip",
                    "sha256": "c" * 64,
                    "executable_path": "nu_plugin_pkg.exe",
                },
            },
        },
    }
    if activation is not None:
        version["activation"] = activation
    return {
        "schema_version": 1,
        "updated_at": "2026-11-11T00:00:00Z",
        "packages": [
            {
                "id": {"owner": "acme", "name": "pkg"},
                "description": "test",
                "repo": "https://example.invalid/repo",
                "type": package_type,
                "tags": [],
                "versions": [version],
            }
        ],
    }


class LifecycleProofPlanTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.index_path = Path(self.tmp.name) / "index.json"
        self.index_path.write_text(json.dumps(index_for()), encoding="utf-8")

    def build(self, **overrides):
        values = {
            "package": "acme/pkg",
            "package_version": "1.2.3",
            "nu_version": "0.116.1",
            "targets": '["linux/aarch64","macos/aarch64"]',
            "activation_kind": "",
            "commands": "",
            "numan_version": "0.4.0",
            "numan_repo": "numan-cli/numan",
            "artifact_prefix": "lifecycle-proof",
            "index_path": self.index_path,
        }
        index_path = values.pop("index_path")
        values.update(overrides)
        return plan_mod.build_plan(plan_mod.ProofRequest(**values), index_path)

    def test_resolves_real_runner_matrix_and_default_commands(self):
        plan = self.build()
        self.assertEqual(plan["activation_kind"], "plugin")
        self.assertEqual(plan["commands"], plan_mod.STANDARD_COMMANDS)
        targets = plan["matrix"]["include"]
        self.assertEqual(targets[0]["runner"], "ubuntu-24.04-arm")
        self.assertEqual(targets[1]["runner"], "macos-15")
        self.assertEqual(
            targets[0]["log_name"],
            "acme__pkg__1.2.3__nu-0.116.1__linux-aarch64.log",
        )
        self.assertEqual(targets[0]["artifact_sha256"], "a" * 64)
        self.assertEqual(
            plan["artifact_pattern"],
            "lifecycle-proof-{linux-aarch64,macos-aarch64}",
        )

    def test_resolves_windows_target_to_hosted_runner_and_zip(self):
        target = self.build(targets='["windows/x86_64"]')["matrix"]["include"][0]
        self.assertEqual(target["runner"], "windows-latest")
        self.assertEqual(target["triple"], "x86_64-pc-windows-msvc")
        self.assertEqual(target["archive"], "zip")
        self.assertEqual(target["artifact_sha256"], "c" * 64)
        self.assertEqual(
            target["log_name"],
            "acme__pkg__1.2.3__nu-0.116.1__windows-x86_64.log",
        )

    def test_infers_module_and_install_only_kinds(self):
        self.index_path.write_text(
            json.dumps(index_for("module", {"kind": "nu-module"})), encoding="utf-8"
        )
        self.assertEqual(self.build()["activation_kind"], "nu-module")
        self.index_path.write_text(json.dumps(index_for("module")), encoding="utf-8")
        plan = self.build()
        self.assertEqual(plan["activation_kind"], "install-only")
        self.assertEqual(plan["commands"], plan_mod.INSTALL_ONLY_COMMANDS)

    def test_explicit_commands_override_kind_defaults_with_lifecycle_contract(self):
        commands = ["init", "install", "activate", "deactivate", "remove", "gc"]
        plan = self.build(commands=json.dumps(commands))
        self.assertEqual(plan["commands"], commands)

    def test_install_only_override_requires_install_and_removal_without_activation(self):
        self.index_path.write_text(json.dumps(index_for("module")), encoding="utf-8")
        commands = ["init", "install", "remove", "gc"]
        plan = self.build(commands=json.dumps(commands))
        self.assertEqual(plan["activation_kind"], "install-only")
        self.assertEqual(plan["commands"], commands)

    def test_rejects_source_artifact_until_installation_is_supported(self):
        data = index_for()
        artifact = data["packages"][0]["versions"][0]["artifact"]
        artifact["kind"] = "source"
        self.index_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "source artifacts are not supported"):
            self.build(targets='["linux/aarch64"]')

    def test_rejects_artifact_prefix_glob_characters(self):
        with self.assertRaisesRegex(ValueError, "artifact_prefix may contain only"):
            self.build(artifact_prefix="proofs-*")

    def test_rejects_invalid_inputs(self):
        cases = [
            ({"targets": '["solaris/sparc"]'}, "unsupported target"),
            ({"targets": '["linux/aarch64","linux/aarch64"]'}, "duplicate target"),
            ({"activation_kind": "nu-module"}, "does not match"),
            ({"commands": '["init","explode"]'}, "unsupported lifecycle command"),
            ({"commands": '["install"]'}, "must include"),
            ({"commands": '["init"]'}, "must include: install"),
            (
                {"commands": '["init","activate","install","deactivate","remove","gc"]'},
                "preserve lifecycle order",
            ),
            ({"nu_version": "0.115.1"}, "does not satisfy"),
            ({"nu_version": "0.116"}, "exact MAJOR.MINOR.PATCH"),
        ]
        for overrides, message in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaisesRegex(ValueError, message):
                    self.build(**overrides)

    def test_rejects_target_without_published_artifact(self):
        data = index_for()
        del data["packages"][0]["versions"][0]["artifact"]["targets"]["aarch64-apple-darwin"]
        self.index_path.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "no published artifact"):
            self.build(targets='["macos/aarch64"]')

    def test_github_output_is_compact_single_line_values(self):
        plan = self.build()
        output = Path(self.tmp.name) / "github-output"
        plan_mod.write_github_output(output, plan)
        lines = output.read_text(encoding="utf-8").splitlines()
        values = dict(line.split("=", 1) for line in lines)
        self.assertEqual(values["package"], "acme/pkg")
        self.assertEqual(json.loads(values["commands"]), plan["commands"])
        self.assertEqual(json.loads(values["matrix"])["include"][0]["runner"], "ubuntu-24.04-arm")
        self.assertEqual(
            values["artifact_pattern"],
            "lifecycle-proof-{linux-aarch64,macos-aarch64}",
        )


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


class RegistryCheckoutWorkflowTests(unittest.TestCase):
    def test_all_jobs_reject_normalized_numan_checkout_paths(self):
        workflow_path = SCRIPTS.parent / ".github" / "workflows" / "lifecycle-proof.yml"
        text = workflow_path.read_text(encoding="utf-8")
        data, node = workflow_executor.load_workflow(workflow_path)
        invalid_paths = (
            "_numan",
            "./_numan/registry",
            ".\\_NuMaN\\registry\\",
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
