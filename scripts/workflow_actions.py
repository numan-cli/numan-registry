"""Translate the supported GitHub Actions into shell commands."""

from __future__ import annotations

import re
import shlex
from pathlib import PurePosixPath


def _python_version_check(executable: str, version: str) -> str:
    pattern = re.escape(version)
    return (
        f"{executable} --version 2>&1 | "
        f"grep -Eq '^Python {pattern}(\\.[0-9]+)?$'"
    )


def _work_checkout_target(path: str) -> str:
    value = str(path or ".")
    if value == ".":
        return "/work"
    candidate = PurePosixPath(value)
    if candidate.is_absolute() or ".." in candidate.parts:
        raise RuntimeError(f"checkout path must stay under the workspace: {value}")
    return "/work/" + candidate.as_posix()


def _checkout_commands(values: dict, registry_checkout: str) -> list[str]:
    target = _work_checkout_target(values.get("path", "."))
    source = registry_checkout if values.get("repository") else "/src"
    source_path = shlex.quote(source)
    target_path = shlex.quote(target)
    return [
        f"rm -rf {target_path}",
        f"mkdir -p {target_path}",
        f"cp -a {source_path}/scripts {source_path}/registry {source_path}/schemas {source_path}/requirements {target_path}/",
        f"cd {target_path}",
    ]


def _setup_python_commands(values: dict, _registry_checkout: str) -> list[str]:
    version = values.get("python-version", "")
    if not version:
        raise RuntimeError("setup-python has no python-version")
    return [
        "export DEBIAN_FRONTEND=noninteractive",
        "apt-get -o Acquire::ForceIPv4=true update -qq",
        "apt-get -o Acquire::ForceIPv4=true install -y -qq --no-install-recommends python3 python3-venv",
        _python_version_check("python3", version),
        "python3 -m venv /opt/venv",
        "export PATH=\"/opt/venv/bin:$PATH\"",
        _python_version_check("python", version),
    ]


def _rust_toolchain_commands(values: dict, _registry_checkout: str) -> list[str]:
    toolchain = values.get("toolchain", "")
    if not toolchain:
        raise RuntimeError("rust-toolchain has no toolchain")
    return [
        "export RUSTUP_HOME=/opt/rustup",
        "export CARGO_HOME=/opt/cargo",
        "mkdir -p \"$RUSTUP_HOME\" \"$CARGO_HOME\"",
        "curl --proto '=https' --tlsv1.2 -fsSL https://sh.rustup.rs -o /tmp/rustup-init.sh",
        f"sh /tmp/rustup-init.sh -y --no-modify-path --profile minimal --default-toolchain {toolchain} >/tmp/rustup.log 2>&1",
        "export PATH=\"$CARGO_HOME/bin:$PATH\"",
        f"rustc --version 2>&1 | grep -q '^rustc {toolchain} '",
    ]


def _upload_path_command(name: str, item: str) -> str:
    if item.endswith("/"):
        return (
            f"if [ -d '{item}' ]; then cp -a '{item}/.' /out/artifacts/{name}/; matched=1; fi"
        )
    return (
        f"if [ -e '{item}' ]; then cp -a '{item}' /out/artifacts/{name}/; matched=1; fi"
    )


def _upload_missing_command(name: str, missing: str) -> str:
    if missing == "error":
        return f"if [ \"$matched\" -eq 0 ]; then echo 'no files found for artifact {name}' >&2; exit 1; fi"
    return f"if [ \"$matched\" -eq 0 ]; then echo 'warning: no files found for artifact {name}' >&2; fi"


def _upload_commands(values: dict, _registry_checkout: str) -> list[str]:
    name = values.get("name", "")
    path = values.get("path", "")
    if not name:
        raise RuntimeError("upload-artifact needs name and path")
    if not path:
        raise RuntimeError("upload-artifact needs name and path")
    commands = [f"mkdir -p /out/artifacts/{name}", "matched=0"]
    commands.extend(
        _upload_path_command(name, line.strip())
        for line in path.splitlines()
        if line.strip()
    )
    missing = values.get("if-no-files-found", "warn")
    commands.append(_upload_missing_command(name, missing))
    return commands


def _download_commands(values: dict, _registry_checkout: str) -> list[str]:
    path = values.get("path", "")
    pattern = values.get("pattern", "")
    if not path or not pattern:
        raise RuntimeError("download-artifact needs path and pattern")
    return [
        f"mkdir -p '{path}'",
        f"matched=0; for src in /out/artifacts/{pattern}; do [ -e \"$src\" ] || continue; cp -a \"$src\" '{path}/'; matched=1; done",
        "if [ \"$matched\" -eq 0 ]; then echo 'no matching artifacts for pattern' >&2; exit 1; fi",
    ]


def _unsupported_nu(_values: dict, _registry_checkout: str) -> list[str]:
    raise RuntimeError("hustcer/setup-nu is only supported by GitHub-hosted Windows runners")


_ACTIONS = {
    "actions/checkout": _checkout_commands,
    "actions/setup-python": _setup_python_commands,
    "dtolnay/rust-toolchain": _rust_toolchain_commands,
    "actions/upload-artifact": _upload_commands,
    "actions/download-artifact": _download_commands,
    "hustcer/setup-nu": _unsupported_nu,
}


def action_commands(
    action: str,
    with_values: dict,
    ctx: dict,
    registry_checkout: str = "/registry",
) -> list[str]:
    """Translate one supported GitHub action with shallow dispatch."""
    action_name = action.split("@", 1)[0]
    try:
        handler = _ACTIONS[action_name]
    except KeyError as exc:
        raise RuntimeError(f"unsupported action: {action}") from exc
    return handler(with_values, registry_checkout)
