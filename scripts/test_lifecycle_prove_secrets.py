#!/usr/bin/env python3.12
"""Credential redaction and forwarding checks for lifecycle proofs."""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent / "lifecycle-prove.py"
if str(SCRIPT.parent) not in sys.path:
    sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location("lifecycle_prove_secrets", SCRIPT)
LIFECYCLE_PROVE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = LIFECYCLE_PROVE
SPEC.loader.exec_module(LIFECYCLE_PROVE)


class LifecycleSecretHandlingTests(unittest.TestCase):
    def test_nu_check_redacts_environment_values_from_printed_command(self):
        env = {"TOKEN": "supersecrettoken"}
        result = mock.Mock(
            returncode=0,
            stdout="plugin output: supersecrettoken\n",
            stderr="plugin error: supersecrettoken\n",
        )
        with (
            mock.patch.object(
                LIFECYCLE_PROVE.subprocess, "run", return_value=result
            ) as run,
            mock.patch("builtins.print") as mock_print,
        ):
            LIFECYCLE_PROVE.run_nu_check(
                "echo supersecrettoken", nu=Path("nu"), env=env
            )
        mock_print.assert_has_calls(
            [
                mock.call("==> nu check: echo [REDACTED]", flush=True),
                mock.call("plugin output: [REDACTED]\n", end="", flush=True),
                mock.call(
                    "plugin error: [REDACTED]\n",
                    end="",
                    file=sys.stderr,
                    flush=True,
                ),
            ]
        )
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["nu", "-c", "echo supersecrettoken"])
        self.assertTrue(kwargs["capture_output"])

    def test_nu_check_merges_overlapping_secrets_in_command_and_output(self):
        env = {
            "AUTH_PREFIX": "Bearer ",
            "AUTHORIZATION": "Bearer live-token",
        }
        result = mock.Mock(
            returncode=0,
            stdout="plugin output: Bearer live-token\n",
            stderr="",
        )
        with (
            mock.patch.object(
                LIFECYCLE_PROVE.subprocess, "run", return_value=result
            ) as run,
            mock.patch("builtins.print") as mock_print,
        ):
            LIFECYCLE_PROVE.run_nu_check(
                'curl -H "Authorization: Bearer live-token"',
                nu=Path("nu"),
                env=env,
            )

        mock_print.assert_has_calls(
            [
                mock.call(
                    '==> nu check: curl -H "Authorization: [REDACTED]"',
                    flush=True,
                ),
                mock.call("plugin output: [REDACTED]\n", end="", flush=True),
            ]
        )
        args, _kwargs = run.call_args
        self.assertEqual(
            args[0],
            ["nu", "-c", 'curl -H "Authorization: Bearer live-token"'],
        )

    def test_missing_forwarded_environment_name_is_not_echoed(self):
        with mock.patch.dict(LIFECYCLE_PROVE.os.environ, {}, clear=True):
            with self.assertRaises(ValueError) as ctx:
                LIFECYCLE_PROVE.forward_environment(["ghp_abc123"])
        self.assertEqual(
            str(ctx.exception), "requested environment variable is not set"
        )

    def test_nu_check_decodes_utf8_output_independent_of_locale(self):
        command = 'import sys; sys.stdout.buffer.write("Москва".encode("utf-8"))'
        with (
            mock.patch.object(
                LIFECYCLE_PROVE.subprocess,
                "run",
                wraps=LIFECYCLE_PROVE.subprocess.run,
            ) as run,
            mock.patch("builtins.print") as mock_print,
        ):
            result = LIFECYCLE_PROVE.run_nu_check(
                command,
                nu=Path(sys.executable),
                env=os.environ.copy(),
            )
        self.assertEqual(result.stdout, "Москва")
        mock_print.assert_any_call("Москва", end="", flush=True)
        self.assertEqual(run.call_args.kwargs["encoding"], "utf-8")


if __name__ == "__main__":
    unittest.main()
