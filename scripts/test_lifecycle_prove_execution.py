#!/usr/bin/env python3.12
"""Execution lifecycle-prove tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path, PurePosixPath
from unittest import mock

from test_lifecycle_prove_support import LifecycleProveTestCase, load_mod


class LifecycleProveExecutionTests(LifecycleProveTestCase):
    def test_prove_uses_custom_commands_in_order(self):
        calls: list[str] = []

        def fake_run(step, **_kwargs):
            calls.append(step.name)
            return mock.Mock(returncode=0)

        with (
            mock.patch.object(self.mod, "run_step", side_effect=fake_run),
            mock.patch.object(
                self.mod,
                "prepare_nu_search_dir",
                side_effect=lambda _nu, shim_dir: shim_dir,
            ),
        ):
            code = self.mod.prove(
                "acme/pkg",
                numan=Path("numan"),
                nu=Path("nu"),
                root=Path("root"),
                keep_root=True,
                commands=("init", "install", "gc"),
            )
        self.assertEqual(code, 0)
        self.assertEqual(calls, ["init", "install", "gc"])

    def test_prove_stops_on_first_failure(self):
        calls: list[str] = []

        def fake_run(step, **_kwargs):
            calls.append(step.name)

            class R:
                returncode = 0 if step.name != "install" else 7

            return R()

        with (
            mock.patch.object(self.mod, "run_step", side_effect=fake_run),
            mock.patch.object(
                self.mod,
                "prepare_nu_search_dir",
                side_effect=lambda _nu, shim_dir: shim_dir,
            ),
        ):
            code = self.mod.prove(
                "acme/pkg",
                numan=Path("numan"),
                nu=Path("nu"),
                root=Path("root"),
                keep_root=True,
            )
        self.assertEqual(code, 7)
        self.assertEqual(
            calls,
            ["init", "registry sync", "search", "info", "install"],
        )

    def test_prove_runs_nu_check_after_activate_and_fails_before_doctor(self):
        calls: list[str] = []

        def fake_run(step, **_kwargs):
            calls.append(step.name)
            return mock.Mock(returncode=0)

        def fake_check(_command, **_kwargs):
            calls.append("nu check")
            return mock.Mock(returncode=9)

        with (
            mock.patch.object(self.mod, "run_step", side_effect=fake_run),
            mock.patch.object(self.mod, "run_nu_check", side_effect=fake_check),
            mock.patch.object(
                self.mod,
                "prepare_nu_search_dir",
                side_effect=lambda _nu, shim_dir: shim_dir,
            ),
            mock.patch.object(self.mod, "forward_environment", return_value={}),
        ):
            code = self.mod.prove(
                "acme/pkg",
                numan=Path("numan"),
                nu=Path("nu"),
                root=Path("root"),
                keep_root=True,
                nu_check="bq query \"SELECT 1 AS proof\"",
            )
        self.assertEqual(code, 9)
        self.assertEqual(
            calls,
            [
                "init",
                "registry sync",
                "search",
                "info",
                "install",
                "activate",
                "nu check",
            ],
        )

    def test_prove_forwards_credentials_only_to_nu_check(self):
        step_envs: list[tuple[str, dict[str, str]]] = []
        check_envs: list[tuple[str, dict[str, str]]] = []

        def fake_run(step, env, **_kwargs):
            step_envs.append((step.name, dict(env)))
            return mock.Mock(returncode=0)

        def fake_check(command, env, **_kwargs):
            check_envs.append((command, dict(env)))
            return mock.Mock(returncode=0)

        with (
            mock.patch.object(self.mod, "run_step", side_effect=fake_run),
            mock.patch.object(self.mod, "run_nu_check", side_effect=fake_check),
            mock.patch.object(
                self.mod,
                "prepare_nu_search_dir",
                side_effect=lambda _nu, shim_dir: shim_dir,
            ),
            mock.patch.object(
                self.mod,
                "forward_environment",
                return_value={"SECRET_TOKEN": "shh-secret"},
            ),
        ):
            code = self.mod.prove(
                "acme/pkg",
                numan=Path("numan"),
                nu=Path("nu"),
                root=Path("root"),
                keep_root=True,
                forward_env=("SECRET_TOKEN",),
                nu_check="echo test",
            )
        self.assertEqual(code, 0)
        for name, env in step_envs:
            self.assertNotIn("SECRET_TOKEN", env, f"SECRET_TOKEN leaked to step {name}")
        self.assertEqual(len(check_envs), 1)
        self.assertIn("SECRET_TOKEN", check_envs[0][1])
        self.assertEqual(check_envs[0][1]["SECRET_TOKEN"], "shh-secret")

    def test_nu_check_uses_selected_nu_shim_path_without_forwarding_credentials(self):
        step_envs: list[dict[str, str]] = []
        check_envs: list[dict[str, str]] = []

        def fake_run(_step, env, **_kwargs):
            step_envs.append(dict(env))
            return mock.Mock(returncode=0)

        def fake_check(_command, env, **_kwargs):
            check_envs.append(dict(env))
            return mock.Mock(returncode=0)

        with (
            mock.patch.object(self.mod, "run_step", side_effect=fake_run),
            mock.patch.object(self.mod, "run_nu_check", side_effect=fake_check),
            mock.patch.object(
                self.mod,
                "_configure_nu_shim",
                return_value=Path("selected-nu-shim"),
            ),
            mock.patch.object(
                self.mod,
                "forward_environment",
                return_value={"SECRET_TOKEN": "shh-secret"},
            ),
        ):
            code = self.mod.prove(
                "acme/pkg",
                numan=Path("numan"),
                nu=Path("nu"),
                root=Path("root"),
                keep_root=True,
                forward_env=("SECRET_TOKEN",),
                nu_check="echo test",
            )

        self.assertEqual(code, 0)
        expected_path = "selected-nu-shim" + os.pathsep
        self.assertTrue(all(env["PATH"].startswith(expected_path) for env in step_envs))
        self.assertTrue(check_envs[0]["PATH"].startswith(expected_path))
        self.assertNotIn("SECRET_TOKEN", step_envs[0])
        self.assertEqual(check_envs[0]["SECRET_TOKEN"], "shh-secret")

    def test_nu_check_rejects_command_sequence_without_activate_before_running_steps(self):
        with mock.patch.object(self.mod, "run_step") as run_step:
            code = self.mod.prove(
                "acme/pkg",
                numan=Path("numan"),
                nu=Path("nu"),
                root=Path("root"),
                keep_root=True,
                commands=("init", "install", "remove", "gc"),
                nu_check="echo test",
            )

        self.assertEqual(code, 2)
        run_step.assert_not_called()

    def test_nu_check_redacts_environment_values_from_printed_command(self):
        env = {"TOKEN": "supersecrettoken"}
        with (
            mock.patch.object(
                self.mod.subprocess,
                "run",
                return_value=mock.Mock(returncode=0, stdout=b"", stderr=b""),
            ),
            mock.patch.object(self.mod, "write_log_output") as log_output,
        ):
            self.mod.run_nu_check("echo supersecrettoken", nu=Path("nu"), env=env)
        log_output.assert_called_once()
        self.assertEqual(
            log_output.call_args.args[0], "==> nu check: echo [REDACTED]\n"
        )

    def test_forward_environment_rejects_malformed_name(self):
        with self.assertRaises(ValueError) as ctx:
            self.mod.forward_environment(["FOO=BAR"])
        self.assertIn("invalid environment variable name; expected", str(ctx.exception))
        self.assertNotIn("FOO=BAR", str(ctx.exception))

    def test_nu_check_uses_exact_command_and_isolated_environment(self):
        env = {"HOME": "isolated-home"}
        with mock.patch.object(
            self.mod.subprocess,
            "run",
            return_value=mock.Mock(returncode=0, stdout=b"", stderr=b""),
        ) as run:
            result = self.mod.run_nu_check("bq query \"SELECT 1 AS proof\"", nu=Path("nu"), env=env)
        self.assertEqual(result.returncode, 0)
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["nu", "-c", 'bq query "SELECT 1 AS proof"'])
        self.assertEqual(kwargs["env"], env)
        self.assertTrue(kwargs["capture_output"])

    def test_prove_runs_complete_lifecycle_and_cleans_temporary_paths(self):
        calls: list[str] = []
        paths: list[str] = []

        def fake_run(step, **kwargs):
            calls.append(step.name)
            paths.append(kwargs["env"]["PATH"].split(os.pathsep, 1)[0])
            return mock.Mock(returncode=0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "temporary root"
            root.mkdir()
            selected_nu = Path(tmp) / "Nu Shell" / "custom-nu.exe"
            selected_nu.parent.mkdir()
            selected_nu.write_bytes(b"selected nu")
            shim = Path(tmp) / "shim with spaces"
            shim.mkdir()
            with (
                mock.patch.object(self.mod, "run_step", side_effect=fake_run),
                mock.patch.object(self.mod.tempfile, "mkdtemp", return_value=str(shim)),
            ):
                code = self.mod.prove(
                    "acme/pkg",
                    numan=Path("numan"),
                    nu=selected_nu,
                    root=root,
                    keep_root=False,
                )
            self.assertEqual(code, 0)
            self.assertEqual(calls, [step.name for step in self.mod.build_steps("acme/pkg")])
            expected_path = str(shim)
            self.assertTrue(paths)
            self.assertTrue(all(path == expected_path for path in paths))
            self.assertFalse(shim.exists())
            self.assertFalse(root.exists())

    def test_prove_returns_two_and_cleans_shim_when_nu_isolation_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "caller root"
            root.mkdir()
            shim = Path(tmp) / "shim"
            shim.mkdir()
            with (
                mock.patch.object(self.mod, "run_step") as run_step,
                mock.patch.object(self.mod.tempfile, "mkdtemp", return_value=str(shim)),
                mock.patch.object(
                    self.mod,
                    "prepare_nu_search_dir",
                    side_effect=ValueError("must be an .exe"),
                ),
            ):
                code = self.mod.prove(
                    "acme/pkg",
                    numan=Path("numan"),
                    nu=Path("nu.cmd"),
                    root=root,
                    keep_root=True,
                )

            self.assertEqual(code, 2)
            run_step.assert_not_called()
            self.assertFalse(shim.exists())
            self.assertTrue(root.exists())

    def test_prove_preserves_caller_supplied_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "caller root"
            root.mkdir()
            with (
                mock.patch.object(self.mod, "build_steps", return_value=[]),
                mock.patch.object(
                    self.mod,
                    "prepare_nu_search_dir",
                    side_effect=lambda _nu, shim_dir: shim_dir,
                ),
            ):
                code = self.mod.prove(
                    "acme/pkg",
                    numan=Path("numan"),
                    nu=Path("nu"),
                    root=root,
                    keep_root=True,
                )
            self.assertEqual(code, 0)
            self.assertTrue(root.is_dir())
