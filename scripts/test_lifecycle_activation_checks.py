"""Lifecycle activation check ordering and credential isolation."""
import unittest
from pathlib import Path
from unittest import mock
from test_lifecycle_prove_support import load_mod


class LifecycleActivationCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_mod()

    def setUp(self):
        for name, value in (("isolated_environment", {}), ("probe_isolated_nu", {"version": "0.114.1"}), ("sha256_file", "a" * 64)):
            patcher = mock.patch.object(self.mod, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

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
                self.mod.ProofRequest(
                    package_id="acme/pkg",
                    numan=Path("numan"),
                    nu=Path("nu"),
                    root=Path("root"),
                    keep_root=True,
                    nu_check="bq query \"SELECT 1 AS proof\"",
                )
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
                self.mod.ProofRequest(
                    package_id="acme/pkg",
                    numan=Path("numan"),
                    nu=Path("nu"),
                    root=Path("root"),
                    keep_root=True,
                    forward_env=("SECRET_TOKEN",),
                    nu_check="echo test",
                )
            )
        self.assertEqual(code, 0)
        for name, env in step_envs:
            self.assertNotIn("SECRET_TOKEN", env, f"SECRET_TOKEN leaked to step {name}")
        self.assertEqual(len(check_envs), 1)
        self.assertIn("SECRET_TOKEN", check_envs[0][1])
        self.assertEqual(check_envs[0][1]["SECRET_TOKEN"], "shh-secret")
