#!/usr/bin/env python3.12
"""Run Stage 1 lifecycle-prove for a registry package against a real Nu.

Given a package id (`owner/name`) and paths to `numan` + `nu`, creates a
temporary Numan root and runs:

  init → registry sync → search → info → install → activate → doctor →
  list → deactivate → remove → gc

Fails nonzero on the first failing step and prints which step failed.
Does not commit, push, or sign anything.

Usage:
  python3 scripts/lifecycle-prove.py \\
      --package FMotalleb/nu_plugin_desktop_notifications \\
      --numan /path/to/numan \\
      --nu /path/to/nu

  # PATH lookup for numan/nu when flags omitted:
  python3 scripts/lifecycle-prove.py --package vyadh/nutest
"""

from __future__ import annotations

import argparse
import base64
import filecmp
import hashlib
import importlib.util
import json
import locale
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from nu_version_constraint import matches_nu_constraint


@dataclass(frozen=True)
class Step:
    name: str
    args: list[str]


@dataclass(frozen=True)
class ProofRun:
    """Resolved paths and environment for one lifecycle proof."""

    package_id: str
    package_version: str | None
    candidate_index: Path | None
    probe: dict
    numan: Path
    nu: Path
    root: Path
    env: dict[str, str]
    check_env: dict[str, str]
    nu_check: str | None
    commands: tuple[str, ...] | None


class NuIsolationError(Exception):
    """The selected Nu could not be isolated for the lifecycle run."""


def which(name: str) -> Path | None:
    """Locate an executable by name on the system PATH.
    
    Parameters:
    	name (str): The executable name to locate.
    
    Returns:
    	Path | None: The executable path if found, otherwise `None`.
    """
    found = shutil.which(name)
    return Path(found) if found else None


def is_executable(path: Path, *, platform: str | None = None) -> bool:
    """
    Determine whether a path points to an executable file for the target platform.
    
    Parameters:
        path (Path): File path to check.
        platform (str | None): Platform identifier used for the executable check. Defaults to the current platform.
    
    Returns:
        bool: `True` if the path is an executable file, `False` otherwise.
    """
    platform = platform or sys.platform
    if not path.is_file():
        return False
    if platform == "win32":
        return path.suffix.lower() in {".exe", ".cmd"}
    return os.access(path, os.X_OK)


def resolve_binary(
    explicit: Path | None,
    names: list[str],
    label: str,
    *,
    platform: str | None = None,
) -> Path:
    """
    Resolve an executable from an explicit path or a list of names on `PATH`.
    
    Parameters:
        explicit (Path | None): Optional executable path to validate and resolve.
        names (list[str]): Executable names to search for when no explicit path is provided.
        label (str): Binary label used in error messages and the suggested CLI option.
        platform (str | None): Optional platform identifier used for executable validation.
    
    Returns:
        Path: The resolved executable path.
    
    Raises:
        FileNotFoundError: If the explicit path is not executable or no named executable is found.
    """
    if explicit is not None:
        path = explicit
        if not is_executable(path, platform=platform):
            raise FileNotFoundError(f"{label} is not executable: {path}")
        return path.resolve()
    for name in names:
        found = which(name)
        if found is not None:
            return found.resolve()
    raise FileNotFoundError(
        f"{label} not found on PATH (tried {', '.join(names)}); pass --{label}"
    )


def validate_package_id(package_id: str) -> None:
    """Validate package ID has exactly owner/name format (two non-empty components).

    Raises ValueError if the package_id is malformed.
    """
    if "/" not in package_id:
        raise ValueError(f"package id must be owner/name, got {package_id!r}")
    parts = package_id.split("/")
    if len(parts) != 2:
        raise ValueError(
            f"package id must have exactly two components (owner/name), got {package_id!r}"
        )
    owner, name = parts
    if not owner:
        raise ValueError(f"package id has empty owner: {package_id!r}")
    if not name:
        raise ValueError(f"package id has empty name: {package_id!r}")


def package_search_query(package_id: str) -> str:
    """Prefer the short name so search matches typical user queries."""
    if "/" in package_id:
        return package_id.split("/", 1)[1]
    return package_id


def build_steps(
    package_id: str,
    package_version: str | None = None,
    commands: list[str] | tuple[str, ...] | None = None,
) -> list[Step]:
    query = package_search_query(package_id)
    steps = [
        Step("init", ["init"]),
        Step("registry sync", ["registry", "sync"]),
        Step("search", ["search", query]),
        Step("info", ["info", package_id]),
        Step("install", ["install", package_id + (f"@{package_version}" if package_version else "")]),
        Step("activate", ["activate", package_id]),
        Step("doctor", ["doctor"]),
        Step("list", ["list"]),
        # Plugins gate remove while active; deactivate first (modules too).
        Step("deactivate", ["deactivate", package_id]),
        Step("remove", ["remove", "--yes", package_id]),
        Step("gc", ["gc"]),
    ]
    if commands is None:
        return steps
    if not isinstance(commands, (list, tuple)) or not commands:
        raise ValueError("commands must be a non-empty sequence")
    if not all(isinstance(command, str) and command for command in commands):
        raise ValueError("each lifecycle command must be a non-empty string")
    if len(set(commands)) != len(commands):
        raise ValueError("commands must not contain duplicates")
    by_name = {step.name: step for step in steps}
    unknown = sorted(set(commands) - set(by_name))
    if unknown:
        raise ValueError(f"unsupported lifecycle command(s): {', '.join(unknown)}")
    required = ("init", "install")
    missing = [name for name in required if name not in commands]
    if missing:
        raise ValueError("commands must include init and install")
    positions = [commands.index(name) for name in required]
    if positions != sorted(positions):
        raise ValueError("commands must run init before install")
    return [by_name[command] for command in commands]


def run_step(
    step: Step,
    *,
    numan: Path,
    root: Path,
    env: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    """
    Run a lifecycle step with the specified Numan executable and root.
    
    Parameters:
    	step (Step): The lifecycle step and its command-line arguments.
    	numan (Path): Path to the Numan executable.
    	root (Path): Numan root directory for the step.
    	env (dict[str, str]): Environment variables used to run the command.
    
    Returns:
    	subprocess.CompletedProcess[str]: The completed process result.
    """
    cmd = [str(numan), "--root", str(root), *step.args]
    print(f"==> {step.name}: {' '.join(cmd)}", flush=True)
    return subprocess.run(
        cmd,
        env=env,
        text=True,
        capture_output=False,
        check=False,
        timeout=300,
    )


def redact_values(text: str, values: tuple[str, ...]) -> str:
    """Redact the union of sensitive spans in their original text."""
    spans = []
    for value in values:
        if not value:
            continue
        start = 0
        while (start := text.find(value, start)) != -1:
            spans.append((start, start + len(value)))
            start += 1

    merged_spans = []
    for start, end in sorted(spans):
        if merged_spans and start <= merged_spans[-1][1]:
            previous_start, previous_end = merged_spans[-1]
            merged_spans[-1] = (previous_start, max(previous_end, end))
        else:
            merged_spans.append((start, end))

    parts = []
    cursor = 0
    for start, end in merged_spans:
        parts.extend((text[cursor:start], "[REDACTED]"))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)


def decode_subprocess_output(output: bytes | str | None) -> str:
    """Decode Nu output as UTF-8, falling back safely for native diagnostics."""
    if isinstance(output, str):
        return output
    if not output:
        return ""
    try:
        return output.decode("utf-8")
    except UnicodeDecodeError:
        encoding = locale.getpreferredencoding(False) or "utf-8"
        return output.decode(encoding, errors="replace")


def write_log_output(text: str, *, stream) -> None:
    """Write output without failing when the destination cannot encode Unicode."""
    encoding = getattr(stream, "encoding", None) or "utf-8"
    try:
        safe_text = text.encode(encoding, errors="backslashreplace").decode(encoding)
    except LookupError:
        safe_text = text.encode("utf-8", errors="backslashreplace").decode("utf-8")
    stream.write(safe_text)
    stream.flush()


def run_nu_check(
    command: str,
    *,
    nu: Path,
    env: dict[str, str],
    explicit_secrets: tuple[str, ...] = (),
) -> subprocess.CompletedProcess[str]:
    """Run one real-Nu check after activation in the isolated Numan home."""
    sensitive_values = tuple(
        value for value in env.values() if value and len(value) >= 4
    ) + tuple(value for value in explicit_secrets if value)
    display_cmd = redact_values(command, sensitive_values)
    write_log_output(f"==> nu check: {display_cmd}\n", stream=sys.stdout)
    command_args = [str(nu), "-c", command]
    try:
        result = subprocess.run(
            command_args,
            env=env,
            capture_output=True,
            check=False,
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("Nu check timed out after 300 seconds") from None

    stdout = redact_values(decode_subprocess_output(result.stdout), sensitive_values)
    stderr = redact_values(decode_subprocess_output(result.stderr), sensitive_values)
    if stdout:
        write_log_output(stdout, stream=sys.stdout)
    if stderr:
        write_log_output(stderr, stream=sys.stderr)
    return subprocess.CompletedProcess(command_args, result.returncode, stdout, stderr)


def isolated_environment(home: Path) -> dict[str, str]:
    """Give child processes private Nu config/data paths and no inherited secrets."""
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "PATHEXT", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR"}
    env = {name: value for name, value in os.environ.items() if name.upper() in allowed}
    locations = {
        "HOME": home,
        "USERPROFILE": home,
        "APPDATA": home / "appdata/roaming",
        "LOCALAPPDATA": home / "appdata/local",
        "XDG_CONFIG_HOME": home / "xdg/config",
        "XDG_DATA_HOME": home / "xdg/data",
        "XDG_CACHE_HOME": home / "xdg/cache",
        "XDG_DATA_DIRS": home / "xdg/vendor",
        "TEMP": home / "temp",
        "TMP": home / "temp",
    }
    for name, path in locations.items():
        path.mkdir(parents=True, exist_ok=True)
        env[name] = str(path.resolve())
    for path in (home / "xdg/config/nushell", home / "xdg/data/nushell/vendor/autoload"):
        path.mkdir(parents=True, exist_ok=True)
    env["NO_COLOR"] = "1"
    return env


_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED_ENV = {
    "APPDATA",
    "COMSPEC",
    "HOME",
    "LOCALAPPDATA",
    "NO_COLOR",
    "NUPM_HOME",
    "NUMAN_ALLOW_UNSIGNED",
    "NUMAN_ROOT",
    "PATH",
    "PATHEXT",
    "SYSTEMDRIVE",
    "SYSTEMROOT",
    "TEMP",
    "TMP",
    "USERPROFILE",
    "WINDIR",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_DIRS",
    "XDG_DATA_HOME",
}


def forward_environment(names: list[str] | tuple[str, ...]) -> dict[str, str]:
    """Collect explicitly named caller variables without printing values.

    The lifecycle steps do not receive these variables. They are merged only
    into the optional post-activation Nu check, so a proof that needs cloud
    credentials cannot leak the rest of the caller's environment into install,
    activation, or cleanup.
    """
    forwarded = {}
    for name in names:
        if not _ENV_NAME.fullmatch(name):
            raise ValueError("invalid environment variable name; expected [A-Za-z_][A-Za-z0-9_]*")
        if name.upper() in _RESERVED_ENV:
            raise ValueError(f"refusing to forward reserved environment variable: {name}")
        if name not in os.environ:
            raise ValueError("requested environment variable is not set")
        forwarded[name] = os.environ[name]
    return forwarded


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def probe_isolated_nu(nu: Path, home: Path, env: dict[str, str]) -> dict:
    """Refuse activation when real Nu reports a mutable path outside the test home."""
    script = "{version: (version | get version), plugin_path: $nu.plugin-path, data_dir: $nu.data-dir, vendor: $nu.vendor-autoload-dirs} | to json"
    result = subprocess.run([str(nu), "--no-config-file", "-c", script], env=env, capture_output=True, text=True, timeout=30, check=True)
    probe = json.loads(result.stdout)
    boundary = home.resolve()
    for name in ("plugin_path", "data_dir"):
        path = Path(probe[name]).resolve()
        if not path.is_relative_to(boundary):
            raise ValueError(f"Nu {name} escaped isolated home: {path}")
    # Older Nu versions can lack the user vendor target. Plugins only need the
    # isolated plugin registry; module activation checks its vendor target separately.
    return probe


@contextmanager
def candidate_registry(index_path: Path):
    """Serve exact candidate bytes with an in-memory ephemeral Ed25519 key."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    spec = importlib.util.spec_from_file_location("lifecycle_ci_sign", Path(__file__).with_name("ci-sign.py"))
    if spec is None or spec.loader is None:
        raise FileNotFoundError("ci-sign.py not found alongside lifecycle-prove.py")
    signer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(signer)
    index_bytes = index_path.read_bytes()
    index = json.loads(index_bytes)
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
    signature = key.sign(signer.canonical_json(index).encode("utf-8"))
    envelope = json.dumps({"key_id": "lifecycle-candidate", "algorithm": "ed25519", "signature": base64.b64encode(signature).decode()}).encode()
    content = {"/index.json": index_bytes, "/index.json.sig": envelope}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = content.get(self.path)
            self.send_response(200 if body is not None else 404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            if body is not None:
                self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/index.json", public
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def render_nu_shim(nu: Path, *, platform: str | None = None) -> bytes:
    """Render an exact-path Nu launcher for the requested platform."""
    platform = platform or sys.platform
    if platform == "win32":
        return f'@echo off\r\n"{nu}" %*\r\n'.encode("utf-8")
    return f'#!/bin/sh\nexec "{nu}" "$@"\n'.encode("utf-8")


def prepare_nu_search_dir(
    nu: Path,
    shim_dir: Path,
    *,
    platform: str | None = None,
) -> Path:
    """
    Ensure the selected Nu executable is discoverable under the name used by Numan.
    
    Parameters:
        nu (Path): Path to the selected Nu executable.
        shim_dir (Path): Directory used for Nu PATH isolation.
    
    Returns:
        Path: The directory containing the isolated Nu executable.
    
    Raises:
        ValueError: If Windows is used and `nu` does not have an `.exe` suffix.
        OSError: If the isolated Windows copy does not match the selected executable.
    """
    platform = platform or sys.platform
    if platform != "win32":
        return shim_dir
    if nu.suffix.lower() != ".exe":
        raise ValueError(
            "the selected Nu must be an .exe on Windows; .cmd launchers cannot "
            "safely forward Numan's probe arguments"
        )

    alias = shim_dir / "nu.exe"
    try:
        os.link(nu, alias)
    except OSError as link_error:
        shutil.copy2(nu, alias)
        if not filecmp.cmp(nu, alias, shallow=False):
            alias.unlink(missing_ok=True)
            raise OSError(
                "the isolated nu.exe copy does not match the selected Nu"
            ) from link_error
    return shim_dir


def _requested_candidate_version(versions, package_id, package_version):
    version = next((v for v in versions if v["version"] == package_version), None)
    if version is None:
        raise ValueError(f"version absent from candidate: {package_version}")
    if "yanked" in version:
        raise ValueError(f"requested version is withdrawn: {package_id}@{package_version}")
    return version


def _latest_available_candidate_version(versions, package_id):
    version = next((v for v in reversed(versions) if "yanked" not in v), None)
    if version is None:
        raise ValueError(f"candidate has no non-withdrawn versions: {package_id}")
    return version


def _select_candidate_version(package, package_id, package_version):
    if package_version:
        return _requested_candidate_version(
            package["versions"], package_id, package_version
        )
    return _latest_available_candidate_version(package["versions"], package_id)


def _validate_module_vendor(package, probe):
    if package["type"] != "module":
        return
    vendor = Path(probe["data_dir"]) / "vendor/autoload"
    if vendor.resolve() not in [Path(value).resolve() for value in probe["vendor"]]:
        raise ValueError("Nu does not report the isolated user vendor-autoload target required for modules")


def candidate_version(candidate_index, package_id, package_version, probe):
    index = json.loads(candidate_index.read_text(encoding="utf-8"))
    package = next((p for p in index["packages"] if p["id"]["owner"] + "/" + p["id"]["name"] == package_id), None)
    if package is None:
        raise ValueError(f"package absent from candidate: {package_id}")
    if not package["versions"]:
        raise ValueError(f"candidate has no versions: {package_id}")
    version = _select_candidate_version(package, package_id, package_version)
    if not matches_nu_constraint(probe["version"], version["nu_version"]):
        raise ValueError(f"Nu {probe['version']} does not satisfy {version['nu_version']}")
    _validate_module_vendor(package, probe)
    return version


def _parse_commands_input(raw: str | None) -> tuple[str, ...] | None:
    """Parse the optional JSON command sequence from the CLI."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if not isinstance(parsed, list) or not parsed:
        raise ValueError("commands must be a non-empty JSON array")
    if not all(isinstance(command, str) and command for command in parsed):
        raise ValueError("each lifecycle command must be a non-empty string")
    return tuple(parsed)


def _runtime_env(root: Path, nu: Path, forward_env: tuple[str, ...]) -> tuple[dict, dict, dict]:
    env = isolated_environment(root / "lifecycle-home")
    env["NUMAN_ROOT"] = str(root.resolve())
    forwarded_env = forward_environment(forward_env)
    if forward_env:
        print("forwarded to Nu check only: " + ", ".join(forward_env), flush=True)
    probe = probe_isolated_nu(nu, root / "lifecycle-home", env)
    print("isolated Nu probe: " + json.dumps(probe), flush=True)
    return env, forwarded_env, probe


def _configure_nu_shim(nu: Path, shim_dir: Path, is_windows: bool) -> Path:
    try:
        shim_path = shim_dir / "nu"
        if not is_windows:
            shim_path.write_bytes(render_nu_shim(nu))
            shim_path.chmod(0o755)
        return prepare_nu_search_dir(nu, shim_dir)
    except (OSError, ValueError) as exc:
        raise NuIsolationError(str(exc)) from exc


def _configure_candidate_root(root: Path) -> None:
    (root / "config.toml").write_text(
        '[general]\ndefault_registry = "lifecycle-candidate"\n',
        encoding="utf-8",
    )


def _insert_registry_steps(steps: list[Step], url: str, public: str) -> None:
    insert_at = next((i for i, step in enumerate(steps) if step.name == "init"), None)
    if insert_at is None:
        raise ValueError("commands must include init")
    steps[insert_at + 1:insert_at + 1] = [
        Step("remove official test-root registry", ["registry", "remove", "official"]),
        Step("add signed candidate registry", ["registry", "add", "lifecycle-candidate", url, "--key", public]),
    ]


def _prepare_steps(run: ProofRun, stack: ExitStack) -> tuple[list[Step], dict | None]:
    steps = build_steps(run.package_id, run.package_version, run.commands)
    if run.nu_check and not any(step.name == "activate" for step in steps):
        raise ValueError("--nu-check requires an activate command")
    if run.candidate_index is None:
        return steps, None
    version = candidate_version(run.candidate_index, run.package_id, run.package_version, run.probe)
    url, public = stack.enter_context(candidate_registry(run.candidate_index))
    _configure_candidate_root(run.root)
    steps = build_steps(run.package_id, version["version"], run.commands)
    _insert_registry_steps(steps, url, public)
    print(f"candidate package version: {version['version']}", flush=True)
    print("candidate file SHA256: " + hashlib.sha256(run.candidate_index.read_bytes()).hexdigest(), flush=True)
    return steps, version


def _check_candidate_version(root: Path, package_id: str, version: dict) -> int:
    lockfile = json.loads((root / "lockfile").read_text(encoding="utf-8"))
    if lockfile["packages"][package_id]["version"] != version["version"]:
        raise ValueError("installed version differs from requested candidate")
    return 0


def _post_step_failure(step: Step, run: ProofRun, version: dict | None) -> int:
    if step.name == "activate" and run.nu_check:
        check = run_nu_check(run.nu_check, nu=run.nu, env=run.check_env)
        if check.returncode != 0:
            print(f"FAILED at step 'nu check' (exit {check.returncode})", file=sys.stderr)
            return check.returncode
    if step.name == "install" and run.candidate_index is not None:
        return _check_candidate_version(run.root, run.package_id, version)
    return 0


def _run_steps(steps: list[Step], run: ProofRun, version: dict | None) -> int:
    for step in steps:
        result = run_step(step, numan=run.numan, root=run.root, env=run.env)
        if result.returncode != 0:
            print(f"FAILED at step {step.name!r} (exit {result.returncode})", file=sys.stderr)
            return result.returncode
        failure = _post_step_failure(step, run, version)
        if failure:
            return failure
    return 0


def _print_run(run: ProofRun) -> None:
    print("Nu SHA256: " + sha256_file(run.nu), flush=True)
    print("Numan SHA256: " + sha256_file(run.numan), flush=True)
    print(f"package: {run.package_id}")
    print(f"numan:   {run.numan}")
    print(f"nu:      {run.nu}")
    print(f"root:    {run.root}")
    print(flush=True)


def _execute_stack(run: ProofRun) -> int:
    with ExitStack() as stack:
        steps, version = _prepare_steps(run, stack)
        return _run_steps(steps, run, version)


def _run_proof(run: ProofRun, shim_dir: Path, is_windows: bool) -> int:
    steps = build_steps(run.package_id, run.package_version, run.commands)
    if run.nu_check and not any(step.name == "activate" for step in steps):
        raise ValueError("--nu-check requires an activate step in commands")
    # Rust rejects some arguments when Command launches a batch file, so
    # Windows exposes an isolated nu.exe hardlink/copy of the exact binary.
    nu_search_dir = _configure_nu_shim(run.nu, shim_dir, is_windows)
    run.env["PATH"] = str(nu_search_dir) + os.pathsep + run.env.get("PATH", "")
    run.check_env["PATH"] = run.env["PATH"]
    _print_run(run)
    result = _execute_stack(run)
    if result == 0:
        print("OK: lifecycle-prove passed.")
    return result


def _cleanup(root: Path, shim_dir: Path, keep_root: bool) -> None:
    shutil.rmtree(shim_dir, ignore_errors=True)
    if keep_root:
        print(f"kept root at {root}")
    else:
        shutil.rmtree(root, ignore_errors=True)


def _report_failure(exc: Exception) -> None:
    print(f"FAILED lifecycle preflight/run: {exc}", file=sys.stderr)
    if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
        print(exc.stderr, file=sys.stderr)


def prove(
    package_id: str,
    *,
    numan: Path,
    nu: Path,
    root: Path,
    keep_root: bool,
    candidate_index: Path | None = None,
    package_version: str | None = None,
    forward_env: tuple[str, ...] = (),
    nu_check: str | None = None,
    commands: tuple[str, ...] | None = None,
) -> int:
    """Run the complete lifecycle verification sequence for a package.

    Args:
        package_id: Package identifier in ``owner/name`` format.
        numan: Path to the Numan executable.
        nu: Path to the Nu executable used during initialization.
        root: Numan root directory for the verification.
        keep_root: Whether to preserve the root directory after completion.
        candidate_index: Optional path to candidate index for loopback registry.
        package_version: Optional package version to verify.
        forward_env: Names of environment variables to forward to the Nu check.
        nu_check: Optional Nushell command to run after activation.
        commands: Optional ordered lifecycle command names; defaults to the full sequence.
    Returns:
        ``0`` if every lifecycle step succeeds, ``2`` if Nu isolation fails,
        or the failing step's exit code otherwise.

    The temporary Nu shim is removed after execution. The root directory is
    removed unless ``keep_root`` is true.
    """
    # Prefer the requested Nu for `numan init` probing without mutating the
    # caller's shell permanently: create a temporary shim that invokes the
    # exact nu binary, ensuring numan doesn't find a different nu on PATH.
    shim_dir = Path(tempfile.mkdtemp(prefix="numan-lifecycle-prove-shim-"))
    try:
        env, forwarded_env, probe = _runtime_env(root, nu, forward_env)
        check_env = {**env, **forwarded_env}
        run = ProofRun(
            package_id=package_id,
            package_version=package_version,
            candidate_index=candidate_index,
            probe=probe,
            numan=numan,
            nu=nu,
            root=root,
            env=env,
            check_env=check_env,
            nu_check=nu_check,
            commands=commands,
        )
        return _run_proof(run, shim_dir, sys.platform == "win32")
    except NuIsolationError as exc:
        print(f"error: could not isolate selected Nu: {exc}", file=sys.stderr)
        return 2
    except (OSError, ValueError, KeyError, IndexError, subprocess.SubprocessError) as exc:
        _report_failure(exc)
        return 2
    finally:
        _cleanup(root, shim_dir, keep_root)


def _resolve_root(root_arg: Path | None, keep_root: bool) -> tuple[Path, bool]:
    if root_arg is None:
        return Path(tempfile.mkdtemp(prefix="numan-lifecycle-prove-")), bool(keep_root)
    root = root_arg.resolve()
    if not root.exists():
        root.mkdir(parents=True, exist_ok=True)
        return root, True
    if not root.is_dir():
        raise ValueError(f"--root exists but is not a directory: {root}")
    if any(root.iterdir()):
        raise ValueError(f"--root directory must be empty: {root}")
    return root, True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Stage 1 lifecycle-prove: search→info→install→activate→doctor→"
            "list→deactivate→remove→gc on a temp Numan root"
        )
    )
    parser.add_argument(
        "--package",
        required=True,
        help="Package id (owner/name), e.g. FMotalleb/nu_plugin_desktop_notifications",
    )
    parser.add_argument(
        "--numan",
        type=Path,
        default=None,
        help="Path to numan binary (default: numan on PATH)",
    )
    parser.add_argument(
        "--nu",
        type=Path,
        default=None,
        help="Path to nu binary (default: nu on PATH); prepended to PATH for init",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=None,
        help="Numan root to use (default: fresh temp dir, deleted on success/fail)",
    )
    parser.add_argument(
        "--keep-root",
        action="store_true",
        help="Do not delete the temp root after the run",
    )
    parser.add_argument("--candidate-index", type=Path, help="Prove this local candidate through a loopback registry signed with an ephemeral key; never uses production keys")
    parser.add_argument("--package-version", help="Install and prove this exact catalog version")
    parser.add_argument(
        "--forward-env",
        action="append",
        default=[],
        metavar="NAME",
        help=(
            "Forward this caller environment variable to the post-activation Nu "
            "check only; repeatable. Values are never printed."
        ),
    )
    parser.add_argument(
        "--nu-check",
        help=(
            "Exact Nushell command to run after activation and before doctor; "
            "a nonzero exit fails the lifecycle proof. Must not contain credential "
            "literals (use --forward-env instead)."
        ),
    )
    parser.add_argument(
        "--commands-json",
        help=(
            "JSON array of lifecycle step names to run in order; defaults to the "
            "full standard lifecycle"
        ),
    )
    args = parser.parse_args(argv)

    try:
        commands = _parse_commands_input(args.commands_json)
    except ValueError as exc:
        print(f"error: invalid --commands-json: {exc}", file=sys.stderr)
        return 2

    try:
        validate_package_id(args.package.strip())
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        numan = resolve_binary(
            args.numan,
            ["numan", "numan.exe"],
            "numan",
        )
        nu = resolve_binary(args.nu, ["nu", "nu.exe"], "nu")
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    try:
        root, keep_root = _resolve_root(args.root, args.keep_root)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    return prove(
        args.package.strip(),
        numan=numan,
        nu=nu,
        root=root,
        keep_root=keep_root,
        candidate_index=args.candidate_index.resolve() if args.candidate_index else None,
        package_version=args.package_version,
        forward_env=tuple(args.forward_env),
        nu_check=args.nu_check,
        commands=commands,
    )


if __name__ == "__main__":
    raise SystemExit(main())
