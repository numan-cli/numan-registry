#!/usr/bin/env python3.12
"""Static release-workflow safety checks."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
SHA_USE = re.compile(r"^\s*(?:-\s+)?uses:\s+[^@\s]+@[0-9a-f]{40}(?:\s+#.*)?$", re.MULTILINE)
ANY_USE = re.compile(r"^\s*(?:-\s+)?uses:\s+\S+", re.MULTILINE)


def job_block(text: str, name: str, next_name: str | None = None) -> str:
    """
    Extract a named job section from workflow text.
    
    Parameters:
    	text (str): Workflow YAML content.
    	name (str): Job name whose section should be extracted.
    	next_name (str | None): Optional name of the following job that marks the section boundary.
    
    Returns:
    	str: The text spanning the named job section.
    
    Raises:
    	ValueError: If the named job or specified following job is not found.
    """
    start = text.index(f"  {name}:\n")
    end = text.index(f"  {next_name}:\n", start) if next_name else len(text)
    return text[start:end]


class WorkflowSafetyTests(unittest.TestCase):
    def test_privileged_agent_workflows_use_trusted_dispatch_paths(self):
        opencode = (WORKFLOWS / "opencode.yml").read_text(encoding="utf-8")
        self.assertNotRegex(opencode, r"(?m)^  issue_comment:")
        self.assertNotRegex(opencode, r"(?m)^  pull_request_target:")
        self.assertIn("pull_request_review_comment:", opencode)
        self.assertIn("opencode-version: 1.19.6", opencode)
        self.assertIn(
            'contains(fromJSON(\'["OWNER", "MEMBER", "COLLABORATOR"]\')', opencode
        )
        self.assertNotIn("CONTRIBUTOR", opencode)

        refactoring = (WORKFLOWS / "refactoring-agent.yml").read_text(encoding="utf-8")
        self.assertNotRegex(refactoring, r"(?m)^  issue_comment:")
        self.assertNotRegex(refactoring, r"(?m)^  pull_request_target:")
        self.assertIn("workflow_dispatch:", refactoring)
        self.assertNotIn("github.event.comment", refactoring)

    def test_lifecycle_prove_dispatch_input_is_validated_and_passed_as_data(self):
        workflow = (WORKFLOWS / "lifecycle-prove-windows.yml").read_text(encoding="utf-8")
        resolve = workflow.split("      - name: Resolve package list", 1)[1].split(
            "      - name:", 1
        )[0]
        resolve_script = resolve.split("run: |", 1)[1]
        self.assertIn("DISPATCH_PACKAGES: ${{ inputs.packages }}", resolve)
        self.assertIn("$env:DISPATCH_PACKAGES", resolve_script)
        self.assertIn("-notmatch '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$'", resolve_script)
        self.assertNotIn("${{ inputs.packages }}", resolve_script)

        prove = workflow.split("      - name: Run lifecycle-prove for each package", 1)[1].split(
            "      - name:", 1
        )[0]
        prove_script = prove.split("run: |", 1)[1]
        self.assertIn("PACKAGES: ${{ steps.pkgs.outputs.packages }}", prove)
        self.assertIn("$env:PACKAGES", prove_script)
        self.assertNotIn("${{ steps.pkgs.outputs.packages }}", prove_script)

    def test_every_action_is_pinned_to_full_commit(self):
        """Verify that every GitHub Actions workflow action references a full commit SHA."""
        for name in (
            "repo-safety.yml",
            "staging.yml",
            "production.yml",
            "watch-indexed-updates.yml",
            "platform-coverage-audit.yml",
        ):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertEqual(
                len(ANY_USE.findall(text)),
                len(SHA_USE.findall(text)),
                f"{name} contains an action not pinned to a 40-character commit",
            )

    def test_upstream_candidate_preparation_installs_schema_validator(self):
        text = (WORKFLOWS / "watch-indexed-updates.yml").read_text(encoding="utf-8")
        prepare = job_block(text, "prepare-upstream", "prove-upstream-linux")
        dependency = re.search(r"(?m)^\s*run: python -m pip install[^\n]*\bjsonschema\b", prepare)
        self.assertIsNotNone(dependency, "candidate writes require jsonschema")
        self.assertLess(dependency.start(), prepare.index("scripts/add-package.py"))

    def test_workflows_default_to_read_only(self):
        for name in (
            "repo-safety.yml",
            "staging.yml",
            "production.yml",
            "platform-coverage-audit.yml",
        ):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertRegex(text, r"(?m)^permissions:\n  contents: read$")

    def test_production_secret_is_only_in_protected_publish_job(self):
        text = (WORKFLOWS / "production.yml").read_text(encoding="utf-8")
        validate = job_block(text, "validate", "sign-and-publish")
        publish = job_block(text, "sign-and-publish")
        self.assertNotIn("${{ secrets.", validate)
        self.assertNotIn("environment:", validate)
        self.assertIn("needs: validate", publish)
        self.assertIn("environment: production", publish)
        self.assertIn("contents: write", publish)
        self.assertIn("secrets.NUMAN_REGISTRY_PRIVATE_KEY", publish)
        self.assertNotIn("--allow-provisional-lifecycle", text)
        for command in (
            "scan_for_secrets.py",
            "preflight.py",
            "validate.py",
            "--skip-signature",
            "numan-parser-check/Cargo.toml",
            "lint-manifest-index.py",
        ):
            self.assertIn(command, validate)
        self.assertNotIn("--skip-signature", publish)

    def test_staging_write_permission_is_only_in_publish_job(self):
        """Verify that staging write permission is restricted to the publish job."""
        text = (WORKFLOWS / "staging.yml").read_text(encoding="utf-8")
        validate = job_block(text, "validate", "publish")
        publish = job_block(text, "publish")
        self.assertNotIn("contents: write", validate)
        self.assertIn("needs: validate", publish)
        self.assertIn("contents: write", publish)

    def test_signing_values_are_passed_as_data_not_shell_templates(self):
        production = (WORKFLOWS / "production.yml").read_text(encoding="utf-8")
        production_publish = job_block(production, "sign-and-publish")
        self.assertIn("PRODUCTION_KEY_ID: ${{ steps.key_id.outputs.key_id }}", production_publish)
        self.assertIn('--key-id "${PRODUCTION_KEY_ID}"', production_publish)
        self.assertNotIn('--key-id "${{ steps.key_id.outputs.key_id }}"', production_publish)
        self.assertIn("^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$", production_publish)

        staging = (WORKFLOWS / "staging.yml").read_text(encoding="utf-8")
        staging_validate = job_block(staging, "validate", "publish")
        self.assertIn('STAGING_PUB="${RUNNER_TEMP}/staging-key.pub.json"', staging_validate)
        self.assertIn("trap 'rm -f \"${STAGING_PUB}\"' EXIT", staging_validate)
        self.assertIn("--allow-provisional-lifecycle", staging_validate)
        self.assertIn("export STAGING_PRIVATE_KEY", staging_validate)
        self.assertNotIn("steps.sign.outputs", staging_validate)
        self.assertNotIn("GITHUB_OUTPUT", staging_validate)

    def test_lifecycle_tests_run_on_windows_and_ubuntu(self):
        text = (WORKFLOWS / "repo-safety.yml").read_text(encoding="utf-8")
        self.assertIn("os: [ubuntu-latest, windows-latest]", text)
        self.assertIn("python -m pip install cryptography jsonschema", text)
        self.assertRegex(
            text,
            r'(?:python -m )?coverage run\s+-m unittest discover -s scripts -p "test_\*\.py" -v',
        )

    def test_manifest_lint_uses_immutable_plugins_merge(self):
        sha = "eb435983cfd8bed568a3c275ba6518607e904e89"
        for name in ("repo-safety.yml", "production.yml"):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertIn(f"ref: {sha}", text)

    def test_platform_coverage_audit_is_report_only_and_index_scoped(self):
        text = (WORKFLOWS / "platform-coverage-audit.yml").read_text(encoding="utf-8")
        self.assertIn('"registry/index.json"', text)
        self.assertIn('"scripts/audit_platform_coverage.py"', text)
        self.assertIn("GITHUB_STEP_SUMMARY", text)
        self.assertIn("--base-index", text)
        self.assertIn("--base-missing", text)
        self.assertIn("scripts/audit_platform_coverage.py", text)
        self.assertIn("scripts/resolve_coverage_base.py", text)
        self.assertIn('cron: "17 6 * * *"', text)
        self.assertIn("fetch-depth: 2", text)
        self.assertNotIn("contents: write", text)
        self.assertNotIn("secrets.", text)
        self.assertNotIn("--fail-on-regression", text)

    def test_production_signing_enforces_proofs_without_exemption(self):
        text = (WORKFLOWS / "production.yml").read_text(encoding="utf-8")
        publish = job_block(text, "sign-and-publish")
        self.assertNotIn("allow_missing_proofs", text)
        self.assertNotIn("ALLOW_MISSING_PROOFS", publish)
        self.assertIn("--production", publish)
        self.assertNotIn("--allow-missing-proofs", publish)

    def test_upstream_watch_records_exact_dual_platform_proofs(self):
        text = (WORKFLOWS / "watch-indexed-updates.yml").read_text(encoding="utf-8")
        linux = job_block(text, "prove-upstream-linux", "prove-upstream-windows")
        windows = job_block(text, "prove-upstream-windows", "open-upstream-prs")
        open_prs = job_block(text, "open-upstream-prs", "upstream-issues")
        for block in (linux, windows):
            self.assertIn("proofs: ${{ steps.prove.outputs.proofs }}", block)
            self.assertIn("--package-version", block)
            self.assertIn("watch_lifecycle_proofs.py record", block)
        self.assertIn("--os linux", linux)
        self.assertIn("--os windows", windows)
        self.assertIn("LINUX_PROOFS:", open_prs)
        self.assertIn("WINDOWS_PROOFS:", open_prs)
        self.assertIn("watch_lifecycle_proofs.py attach", open_prs)

    def test_production_validates_source_before_materializing_candidate(self):
        text = (WORKFLOWS / "production.yml").read_text(encoding="utf-8")
        validate = job_block(text, "validate", "sign-and-publish")
        publish = job_block(text, "sign-and-publish")
        source_validation = (
            "python scripts/validate.py --index registry/index.json --schema "
            "schemas/index-v1.json --skip-signature --skip-artifacts --skip-lifecycle-evidence"
        )
        candidate_validation_prefix = (
            "python scripts/validate.py --index registry/index.json --schema "
            "schemas/index-v1.json --skip-signature"
        )
        self.assertIn("materialize_candidate.py", validate)
        self.assertIn("materialize_candidate.py", publish)
        self.assertIn(source_validation, validate)
        candidate_commands = [
            line.strip()
            for line in validate[validate.index("materialize_candidate.py"):].splitlines()
            if line.strip().startswith(candidate_validation_prefix)
        ]
        self.assertEqual(len(candidate_commands), 1)
        candidate_validation = candidate_commands[0]
        candidate_validation_position = validate.index(
            candidate_validation, validate.index("materialize_candidate.py")
        )
        self.assertLess(
            validate.index(source_validation), validate.index("materialize_candidate.py")
        )
        self.assertLess(
            validate.index("materialize_candidate.py"), candidate_validation_position
        )
        self.assertLess(
            validate.index('cp "${RUNNER_TEMP}/materialized-index.json"'),
            candidate_validation_position,
        )
        self.assertNotIn("--skip-lifecycle-evidence", candidate_validation)
        self.assertNotIn("--skip-artifacts", candidate_validation)
        self.assertLess(publish.index("materialize_candidate.py"), publish.index("ci-sign.py"))
        self.assertLess(
            publish.index('cp "${RUNNER_TEMP}/materialized-index.json"'),
            publish.index("ci-sign.py"),
        )
        signed_commands = [
            line.strip()
            for line in publish[publish.index("ci-sign.py"):].splitlines()
            if line.strip().startswith("python scripts/validate.py ")
        ]
        self.assertEqual(len(signed_commands), 1)
        self.assertNotIn("--skip-lifecycle-evidence", signed_commands[0])
        self.assertNotIn("--skip-artifacts", signed_commands[0])
        self.assertNotIn("--skip-signature", signed_commands[0])
        self.assertIn("branches: [main]", text)
        self.assertIn("- 'registry/index.json'", text)

    def test_staging_validates_both_sources_before_filtering(self):
        text = (WORKFLOWS / "staging.yml").read_text(encoding="utf-8")
        validate = job_block(text, "validate", "publish")
        source_check = "--schema schemas/index-v1.json --skip-signature --skip-artifacts --skip-lifecycle-evidence"
        self.assertIn(f"--index registry/index.json {source_check}", validate)
        self.assertIn(f"--index registry/provisional.json {source_check}", validate)
        self.assertLess(validate.index("validate.py --index registry/index.json"), validate.index("prepare-staging.py"))
        self.assertLess(validate.index("validate.py --index registry/provisional.json"), validate.index("prepare-staging.py"))

    def test_opencode_review_pins_compatible_cli_version(self):
        text = (WORKFLOWS / "opencode-review.yml").read_text(encoding="utf-8")
        self.assertIn("opencode-version: 1.19.6", text)


if __name__ == "__main__":
    unittest.main()
