#!/usr/bin/env python3
"""Resolve a pinned lifecycle job from workflow YAML and emit executable steps.

The executor is intentionally narrow: it reads the same reusable
``lifecycle-proof.yml`` steps that GitHub runs, resolves the caller's package
and target inputs, and emits a shell script for a bare Linux container. It
does not replace GitHub Actions; it makes the checked-in YAML independently
executable so CI can catch drift between the workflow and the scripts it
claims to run.

Supported actions are the ones used by the lifecycle proof workflow:
checkout, setup-python, the Rust toolchain, and artifact upload/download.
Cross-repository checkout steps copy the registry tree from the explicit
`/registry` mount; same-repository checkout steps use the caller checkout at
`/src`.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

from check_workflows import load_workflow as load_strict_workflow
from workflow_actions import action_commands
from workflow_expressions import (
    _stringify,
    eval_expr,
    eval_expression,
    resolve_map,
    resolve_text,
    runtime_status_condition,
    step_condition,
)

CALLER_WORKFLOW = ".github/workflows/linux-lifecycle-proof.yml"
REUSABLE_WORKFLOW = ".github/workflows/lifecycle-proof.yml"
WRAPPER_WORKFLOW = ".github/workflows/platform-gap-lifecycle-proof.yml"
BASH = "bash"
if os.name == "nt":
    _git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
    if _git_bash.exists():
        BASH = str(_git_bash)

STEP_OUTPUT_RE = re.compile(
    r"^\s*\$\{\{\s*steps\.([A-Za-z_][A-Za-z0-9_-]*)\.outputs\."
    r"([A-Za-z_][A-Za-z0-9_-]*)(?:\s*\|\|\s*(?:'([^']*)'|\"([^\"]*)\"))?"
    r"\s*\}\}\s*$"
)


@dataclass(frozen=True)
class StepOutputRef:
    step_id: str
    output: str
    fallback: str

    @property
    def shell_variable(self) -> str:
        return f"WORKFLOW_OUTPUT_{self.step_id}_{self.output}".upper().replace("-", "_")


def _step_output_ref(value: object) -> StepOutputRef | None:
    if not isinstance(value, str):
        return None
    match = STEP_OUTPUT_RE.fullmatch(value)
    if match is None:
        return None
    return StepOutputRef(
        step_id=match.group(1),
        output=match.group(2),
        fallback=match.group(3) if match.group(3) is not None else (match.group(4) or ""),
    )

def mapping_value(node, key):
    """Return a mapping node's value for ``key``, or ``None``."""
    if not isinstance(node, yaml.MappingNode):
        return None
    for key_node, value_node in node.value:
        if key_node.value == key:
            return value_node
    return None


def sequence_values(node):
    """Return a sequence node's values."""
    if not isinstance(node, yaml.SequenceNode):
        raise ValueError("expected a YAML sequence")
    return node.value


def line_number(node):
    """Return the one-based source line for a YAML node."""
    return node.start_mark.line + 1


def source_line(text, line):
    """Return the stripped source line at ``line``."""
    lines = text.splitlines()
    return lines[line - 1].strip() if 0 < line <= len(lines) else ""


def load_workflow(path):
    """Load a workflow both as data (BaseLoader) and as line-aware nodes."""
    text = path.read_text(encoding="utf-8")
    load_strict_workflow(text)
    return (
        yaml.load(text, Loader=yaml.BaseLoader),
        yaml.compose(text),
    )


def workflow_steps(data, root, job_name, text):
    """Return step mappings with their source locations."""
    job = data["jobs"][job_name]
    job_node = mapping_value(mapping_value(root, "jobs"), job_name)
    steps_node = mapping_value(job_node, "steps")
    result = []
    for index, step_node in enumerate(sequence_values(steps_node)):
        step = job["steps"][index]
        run_node = mapping_value(step_node, "run")
        uses_node = mapping_value(step_node, "uses")
        anchor = run_node or uses_node
        if anchor is None:
            raise ValueError(f"step {index} in {job_name} has neither run nor uses")
        line = line_number(anchor)
        result.append(
            {
                "step": step,
                "index": index,
                "line": line,
                "line_text": source_line(text, line),
            }
        )
    return result


def _workflow_call_defaults(workflow: dict) -> dict[str, str]:
    call = workflow.get("on", {}).get("workflow_call", {})
    inputs = call.get("inputs", {})
    return {
        name: _stringify(spec.get("default", ""))
        for name, spec in inputs.items()
    }


def _base_context(inputs: dict[str, str]) -> dict:
    return {
        "inputs": inputs,
        "needs": {},
        "matrix": {},
        "env": {},
        "runner": {"os": "Linux", "temp": "/tmp/runner-temp"},
    }


def _resolve_wrapper_with(workflow_root: Path, caller_job: dict) -> dict:
    wrapper, _ = load_workflow(workflow_root / WRAPPER_WORKFLOW)
    inputs = _workflow_call_defaults(wrapper)
    inputs.update(
        {key: _stringify(value) for key, value in (caller_job.get("with", {}) or {}).items()}
    )
    prove = wrapper["jobs"]["prove"]
    if prove.get("uses") != f"./{REUSABLE_WORKFLOW}":
        raise RuntimeError(f"wrapper prove job does not call {REUSABLE_WORKFLOW}")
    return resolve_map(prove.get("with", {}), _base_context(inputs))


def _resolve_reusable_with(workflow_root: Path, caller_job: dict) -> dict:
    """Resolve a caller job into the inputs passed to the reusable workflow."""
    uses = caller_job.get("uses")
    if uses == f"./{REUSABLE_WORKFLOW}":
        return dict(caller_job.get("with", {}) or {})
    if uses == f"./{WRAPPER_WORKFLOW}":
        return _resolve_wrapper_with(workflow_root, caller_job)
    raise RuntimeError(
        f"{caller_job.get('name', 'caller job')} does not call "
        f"{REUSABLE_WORKFLOW} or {WRAPPER_WORKFLOW}"
    )


def _bash_path(value: str | Path) -> str:
    path = str(value)
    if os.name == "nt":
        try:
            return subprocess.check_output(["cygpath", "-u", path], text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            pass
    return Path(path).as_posix()


def _plan_python_path(temp_path: Path) -> str:
    python_dir = _bash_path(Path(sys.executable).parent)
    if shutil.which("python") is not None:
        return python_dir

    shim_dir = temp_path / "python-shim"
    shim_dir.mkdir()
    shim = shim_dir / ("python.exe" if os.name == "nt" else "python")
    try:
        shim.symlink_to(Path(sys.executable))
    except OSError:
        shutil.copy2(sys.executable, shim)
    return _bash_path(shim_dir)


def _plan_step(reusable: dict, reusable_path: Path) -> dict:
    reusable_text = reusable_path.read_text(encoding="utf-8")
    steps = workflow_steps(reusable, yaml.compose(reusable_text), "plan", reusable_text)
    return next(item["step"] for item in steps if item["step"].get("id") == "plan")


def _registry_tree_for_plan(repo_root: Path, inputs: dict[str, str]) -> Path:
    """Use the registry mount that checkout actions expose to execution."""
    if not inputs.get("registry_repository"):
        return repo_root
    configured = os.environ.get("REGISTRY_CHECKOUT", "").strip()
    if not configured:
        raise RuntimeError(
            "REGISTRY_CHECKOUT is required when planning an external registry checkout"
        )
    registry_root = Path(configured)
    if not registry_root.is_absolute():
        registry_root = repo_root / registry_root
    registry_root = registry_root.resolve()
    if not (registry_root / "registry" / "index.json").is_file():
        raise RuntimeError(
            f"external registry checkout has no registry/index.json: {registry_root}"
        )
    return registry_root


def _isolated_step_command(
    commands: list[str],
    environment: dict[str, str],
    working_directory: str = "/work",
    runtime_environment: dict[str, StepOutputRef] | None = None,
) -> str:
    """Run one Actions step in a fresh strict Bash process."""
    process_lines = ["set -euo pipefail"]
    if working_directory:
        process_lines.append(f"cd {shlex.quote(working_directory)}")
    runtime_environment = runtime_environment or {}
    for key, value in environment.items():
        if key in runtime_environment:
            variable = runtime_environment[key].shell_variable
            process_lines.append(f'export {key}="${{{variable}:-}}"')
        else:
            process_lines.append(f"export {key}={shlex.quote(str(value))}")
    process_lines.extend(commands)
    return "bash -euo pipefail -c " + shlex.quote("\n".join(process_lines))


def _read_plan_outputs(output: Path) -> dict:
    outputs = {}
    for line in output.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            outputs[key] = value
    required = (
        "package",
        "package_version",
        "nu_version",
        "activation_kind",
        "commands",
        "matrix",
        "numan_version",
        "numan_repo",
        "artifact_pattern",
    )
    missing = [key for key in required if key not in outputs]
    if missing:
        raise RuntimeError(f"plan did not emit {', '.join(missing)}")
    outputs["matrix_value"] = json.loads(outputs["matrix"])
    return outputs


def run_plan_scaffold(
    reusable: dict,
    inputs: dict[str, str],
    repo_root: Path,
    reusable_path: Path,
):
    """Run the reusable plan step on the host to resolve matrix/outputs."""
    ctx = _base_context(inputs)
    ctx["env"] = resolve_map(reusable.get("env", {}), ctx)
    if inputs.get("registry_repository"):
        # The external registry supplies index data, while executable planner
        # code stays in the trusted workflow checkout.
        trusted_root = reusable_path.resolve().parents[2]
        ctx["env"]["PROOF_CODE_RELATIVE"] = _bash_path(trusted_root)
    with tempfile.TemporaryDirectory() as temporary:
        temp_path = Path(temporary)
        output = temp_path / "github-output"
        output.write_text("", encoding="utf-8")
        env = os.environ.copy()
        env.update(ctx["env"])
        env["GITHUB_OUTPUT"] = str(output)
        env["RUNNER_TEMP"] = str(temp_path / "runner-temp")
        Path(env["RUNNER_TEMP"]).mkdir()

        # PATH uses ':' for the Git Bash process even when the host is Windows.
        env["PATH"] = _plan_python_path(temp_path) + ":" + env.get("PATH", "")
        plan_step = _plan_step(reusable, reusable_path)
        script = resolve_text(plan_step["run"], ctx)
        result = subprocess.run(
            [BASH, "-c", script],
            cwd=repo_root,
            env=env,
            text=True,
            capture_output=True,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"plan step failed:\nstdout={result.stdout}\nstderr={result.stderr}"
            )
        outputs = _read_plan_outputs(output)
        return outputs, ctx


def _resolve_step_commands(step: dict, step_ctx: dict, source: str) -> tuple[list[str], str]:
    if "uses" in step:
        with_values = resolve_map(step.get("with", {}), step_ctx)
        return action_commands(step["uses"], with_values, step_ctx), step["uses"]
    if "run" not in step:
        raise RuntimeError(f"step at {source} has neither run nor uses")
    commands = [resolve_text(step["run"], step_ctx)]
    working_directory = step.get("working-directory")
    if working_directory:
        resolved = resolve_text(working_directory, step_ctx)
        commands.insert(0, f"cd {shlex.quote(resolved)}")
    return commands, "run"


@dataclass(frozen=True)
class EmittedStepContext:
    workflow_root: Path
    reusable_path: Path
    job_label: str
    job_env: dict[str, str]
    job_context: dict


@dataclass(frozen=True)
class JobStepContext:
    reusable: dict
    reusable_root: Path
    reusable_path: Path
    reusable_text: str
    workflow_root: Path
    job_label: str
    inputs: dict[str, str]
    plan_outputs: dict
    matrix_entry: dict


def _resolve_emitted_step(item: dict, context: EmittedStepContext):
    step = item["step"]
    step_ctx = dict(context.job_context)
    step_ctx["env"] = {**context.job_context["env"], **context.job_env}
    step_env = {}
    runtime_env = {}
    for key, value in (step.get("env", {}) or {}).items():
        output_ref = _step_output_ref(value)
        if output_ref is None:
            step_env[key] = resolve_text(value, step_ctx)
        else:
            runtime_env[key] = output_ref
    step_ctx["env"].update(step_env)
    status_condition = runtime_status_condition(str(step.get("if", "")))
    enabled, always = step_condition(step, step_ctx)
    if status_condition is not None:
        enabled = True
        always = status_condition == "failure"
    if not enabled:
        return None

    source = (
        f"{context.reusable_path.relative_to(context.workflow_root)}:{item['line']}"
    )
    commands, kind = _resolve_step_commands(step, step_ctx, source)

    return {
        "always": always,
        "status_condition": status_condition,
        "step_id": step.get("id") or f"step-{item['index']}",
        "runtime_env": runtime_env,
        "source": source,
        "manifest": {
            "job": context.job_label,
            "source": source,
            "line_text": source_line(
                context.reusable_path.read_text(encoding="utf-8"), item["line"]
            ),
            "kind": kind,
            "commands": commands,
        },
        "command": _isolated_step_command(
            commands,
            {**context.job_env, **step_env, **runtime_env},
            runtime_environment=runtime_env,
        ),
    }


def _append_emitted_step(
    script_lines: list[str], manifest: list[dict], emitted: dict
) -> None:
    manifest.append(emitted["manifest"])
    step_id = emitted["step_id"]
    if re.fullmatch(r"[A-Za-z0-9_-]+", step_id) is None:
        raise ValueError(f"unsupported workflow step id: {step_id!r}")
    output_path = f"/tmp/github-output-${{CURRENT_JOB}}-{step_id}"
    script_lines.extend(
        [
            "",
            f"# source: {emitted['source']}",
            f'export GITHUB_OUTPUT="{output_path}"',
            ': > "$GITHUB_OUTPUT"',
            "STEP_ALWAYS=1" if emitted["always"] else "STEP_ALWAYS=0",
            "STEP_RC=0",
            'if [ "${JOB_FAILED}" -eq 0 ] || [ "${STEP_ALWAYS}" -eq 1 ]; then',
        ]
    )
    for ref in emitted["runtime_env"].values():
        variable = ref.shell_variable
        script_lines.extend(
            [
                f"  if workflow_output {shlex.quote(ref.step_id)} "
                f"{shlex.quote(ref.output)} {shlex.quote(ref.fallback)} {variable}; then",
                f"    export {variable}",
                "  else",
                "    STEP_RC=$?",
                "  fi",
            ]
        )
    script_lines.append('  if [ "${STEP_RC}" -eq 0 ]; then')
    if emitted["status_condition"] == "failure":
        script_lines.extend(
            [
                '    if [ "${JOB_FAILED}" -eq 1 ]; then',
                f"      {emitted['command']} || STEP_RC=$?",
                "    fi",
            ]
        )
    elif emitted["status_condition"] == "success":
        script_lines.extend(
            [
                '    if [ "${JOB_FAILED}" -eq 0 ]; then',
                f"      {emitted['command']} || STEP_RC=$?",
                "    fi",
            ]
        )
    else:
        script_lines.append(f"    {emitted['command']} || STEP_RC=$?")
    script_lines.extend(
        [
            "  fi",
            "fi",
            'if [ "${STEP_RC}" -ne 0 ]; then JOB_FAILED=1; fi',
            'if ! load_github_env; then JOB_FAILED=1; fi',
        ]
    )


def _append_job_steps(
    script_lines: list[str],
    manifest: list[dict],
    context: JobStepContext,
) -> None:
    job = context.reusable["jobs"][context.job_label]
    job_ctx = {
        "inputs": context.inputs,
        "needs": {"plan": {"outputs": context.plan_outputs}},
        "matrix": context.matrix_entry,
        "env": {},
        "runner": {"os": "Linux", "temp": "/tmp/runner-temp"},
    }
    job_ctx["env"] = resolve_map(context.reusable.get("env", {}), job_ctx)
    job_env = {**job_ctx["env"], **resolve_map(job.get("env", {}), job_ctx)}
    script_lines.extend(
        [
            "",
            f"# job: {context.job_label}",
            f"CURRENT_JOB={shlex.quote(context.job_label)}",
            "JOB_FAILED=0",
            f"export GITHUB_ENV=/tmp/github-env-{context.job_label}",
            ': > "$GITHUB_ENV"',
            f"export GITHUB_STEP_SUMMARY=/tmp/github-summary-{context.job_label}",
            ': > "$GITHUB_STEP_SUMMARY"',
        ]
    )
    script_lines.extend(
        f"export {key}={shlex.quote(str(value))}" for key, value in job_env.items()
    )
    resolution_context = EmittedStepContext(
        workflow_root=context.workflow_root,
        reusable_path=context.reusable_path,
        job_label=context.job_label,
        job_env=job_env,
        job_context=job_ctx,
    )
    for item in workflow_steps(
        context.reusable,
        context.reusable_root,
        context.job_label,
        context.reusable_text,
    ):
        emitted = _resolve_emitted_step(item, resolution_context)
        if emitted is not None:
            _append_emitted_step(script_lines, manifest, emitted)
    script_lines.append('if [ "${JOB_FAILED}" -ne 0 ]; then OVERALL_FAILED=1; fi')


def _initial_script_lines() -> list[str]:
    return [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        "# Generated from workflow YAML; do not edit.",
        "mkdir -p /out/artifacts /tmp/runner-temp",
        "export RUNNER_TEMP=/tmp/runner-temp",
        "workflow_output() {",
        '  local step_id="$1" output_name="$2" fallback="$3" target="$4"',
        '  local path="/tmp/github-output-${CURRENT_JOB}-${step_id}" line found=0 value=""',
        '  if [ -f "${path}" ]; then',
        '    while IFS= read -r line || [ -n "${line}" ]; do',
        '      if [[ "${line}" == "${output_name}="* ]]; then',
        '        value="${line#*=}"',
        '        found=1',
        '      elif [[ "${line}" == "${output_name}<<"* ]]; then',
        '        echo "unsupported multiline GITHUB_OUTPUT value: ${output_name}" >&2',
        '        return 1',
        '      fi',
        '    done < "${path}"',
        '  fi',
        '  if [ "${found}" -eq 0 ] || [ -z "${value}" ]; then value="${fallback}"; fi',
        '  export "${target}=${value}"',
        "}",
        "load_github_env() {",
        '  local line key value',
        '  [ -s "${GITHUB_ENV:-/dev/null}" ] || return 0',
        '  while IFS= read -r line || [ -n "${line}" ]; do',
        '    if [[ "${line}" != *=* && "${line}" == *"<<"* ]]; then',
        '      echo "unsupported multiline GITHUB_ENV entry" >&2',
        '      return 1',
        '    fi',
        '    if [[ "${line}" != *=* ]]; then',
        '      echo "malformed GITHUB_ENV assignment" >&2',
        '      return 1',
        '    fi',
        '    key="${line%%=*}"',
        '    value="${line#*=}"',
        '    if [[ ! "${key}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then',
        '      echo "invalid GITHUB_ENV variable name: ${key}" >&2',
        '      return 1',
        '    fi',
        '    export "${key}=${value}"',
        '  done < "${GITHUB_ENV}"',
        '  : > "${GITHUB_ENV}"',
        "}",
        "for tool in python python3 pip pip3 curl git xz cargo rustc uv; do",
        "  if command -v \"$tool\" >/dev/null 2>&1; then",
        "    echo \"unexpected preinstalled tool: $tool\" >&2",
        "    exit 1",
        "  fi",
        "done",
        "echo BARE_IMAGE_ASSERTION_OK",
        "mkdir -p /work",
        "cd /work",
        "export PATH=\"/opt/venv/bin:/opt/cargo/bin:${PATH}\"",
        "export RUSTUP_HOME=/opt/rustup",
        "export CARGO_HOME=/opt/cargo",
        "OVERALL_FAILED=0",
    ]


def emit_job(workflow_root: Path, repo_root: Path, job_name: str):
    """Emit a shell script and manifest for one pinned caller job."""
    caller, _ = load_workflow(workflow_root / CALLER_WORKFLOW)
    reusable_path = workflow_root / REUSABLE_WORKFLOW
    reusable, reusable_root = load_workflow(reusable_path)
    resolved_with = _resolve_reusable_with(workflow_root, caller["jobs"][job_name])
    inputs = _workflow_call_defaults(reusable)
    inputs.update({key: _stringify(value) for key, value in resolved_with.items()})

    plan_root = _registry_tree_for_plan(repo_root, inputs)
    plan_outputs, _ = run_plan_scaffold(reusable, inputs, plan_root, reusable_path)
    registry_revision = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=plan_root,
        text=True,
        capture_output=True,
        check=False,
    )
    plan_outputs["registry_sha"] = (
        registry_revision.stdout.strip() if registry_revision.returncode == 0 else ""
    )
    matrix = plan_outputs["matrix_value"]["include"]
    if len(matrix) != 1:
        raise RuntimeError(f"expected one matrix target, got {matrix}")

    manifest: list[dict] = []
    script_lines = _initial_script_lines()
    reusable_text = reusable_path.read_text(encoding="utf-8")
    for job_label in ("plan", "prove", "collect"):
        _append_job_steps(
            script_lines,
            manifest,
            JobStepContext(
                reusable=reusable,
                reusable_root=reusable_root,
                reusable_path=reusable_path,
                reusable_text=reusable_text,
                workflow_root=workflow_root,
                job_label=job_label,
                inputs=inputs,
                plan_outputs=plan_outputs,
                matrix_entry=matrix[0],
            ),
        )
    script_lines.extend(
        [
            'if [ "${OVERALL_FAILED}" -ne 0 ]; then',
            "  echo WORKFLOW_DERIVED_JOB_FAILED >&2",
            "  exit 1",
            "fi",
            "echo WORKFLOW_DERIVED_JOB_OK",
        ]
    )
    script = "\n".join(script_lines) + "\n"
    return script, manifest, inputs, plan_outputs


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workflow-root", type=Path, required=True)
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--job", required=True)
    parser.add_argument("--script", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--emit-only", action="store_true")
    args = parser.parse_args(argv)

    script, manifest, inputs, plan_outputs = emit_job(
        args.workflow_root, args.repo_root, args.job
    )
    args.script.parent.mkdir(parents=True, exist_ok=True)
    args.manifest.parent.mkdir(parents=True, exist_ok=True)
    args.script.write_text(script, encoding="utf-8", newline="\n")
    args.manifest.write_text(
        json.dumps(manifest, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(f"job={args.job}")
    print(f"inputs={json.dumps(inputs, sort_keys=True)}")
    print(f"matrix={json.dumps(plan_outputs['matrix_value'], sort_keys=True)}")
    for entry in manifest:
        print(f"{entry['source']} [{entry['kind']}]")
        for command in entry["commands"]:
            print(f"  {command}")
    if not args.emit_only:
        print(f"script={args.script}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
