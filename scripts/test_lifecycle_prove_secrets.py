#!/usr/bin/env python3.12
"""Credential redaction and forwarding checks for lifecycle proofs."""

from __future__ import annotations

import importlib.util
import io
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
    def test_forward_environment_rejects_malformed_name(self):
        with self.assertRaises(ValueError) as ctx:
            LIFECYCLE_PROVE.forward_environment(["FOO=BAR"])
        self.assertIn("invalid environment variable name; expected", str(ctx.exception))
        self.assertNotIn("FOO=BAR", str(ctx.exception))

    def test_nu_check_uses_exact_command_and_isolated_environment(self):
        env = {"HOME": "isolated-home"}
        with mock.patch.object(
            LIFECYCLE_PROVE.subprocess,
            "run",
            return_value=mock.Mock(returncode=0, stdout="", stderr=""),
        ) as run:
            result = LIFECYCLE_PROVE.run_nu_check(
                'bq query "SELECT 1 AS proof"', nu=Path("nu"), env=env
            )
        self.assertEqual(result.returncode, 0)
        run.assert_called_once()
        args, kwargs = run.call_args
        self.assertEqual(args[0], ["nu", "-c", 'bq query "SELECT 1 AS proof"'])
        self.assertEqual(kwargs["env"], env)
        self.assertTrue(kwargs["capture_output"])

    def test_nu_check_redacts_short_forwarded_secrets(self):
        result = mock.Mock(returncode=0, stdout="PIN 123\n", stderr="bad PIN 123\n")
        with (
            mock.patch.object(LIFECYCLE_PROVE.subprocess, "run", return_value=result),
            mock.patch("sys.stdout", new_callable=io.StringIO) as stdout,
            mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            LIFECYCLE_PROVE.run_nu_check(
                "echo 123", nu=Path("nu"), env={"PIN": "123"},
                explicit_secrets=("123",),
            )
        self.assertEqual(stdout.getvalue(), "==> nu check: echo [REDACTED]\nPIN [REDACTED]\n")
        self.assertEqual(stderr.getvalue(), "bad PIN [REDACTED]\n")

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
            mock.patch("sys.stdout", new_callable=io.StringIO) as stdout,
            mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            LIFECYCLE_PROVE.run_nu_check(
                "echo supersecrettoken", nu=Path("nu"), env=env
            )
        self.assertEqual(
            stdout.getvalue(), "==> nu check: echo [REDACTED]\nplugin output: [REDACTED]\n"
        )
        self.assertEqual(stderr.getvalue(), "plugin error: [REDACTED]\n")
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
            mock.patch("sys.stdout", new_callable=io.StringIO) as stdout,
        ):
            LIFECYCLE_PROVE.run_nu_check(
                'curl -H "Authorization: Bearer live-token"',
                nu=Path("nu"),
                env=env,
            )

        self.assertEqual(
            stdout.getvalue(),
            '==> nu check: curl -H "Authorization: [REDACTED]"\nplugin output: [REDACTED]\n',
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
        command = "import sys; sys.stdout.buffer.write(bytes([230,151,165,230,156,172]))"
        buffer = io.BytesIO()
        stdout_stream = io.TextIOWrapper(buffer, encoding="cp1252")
        with (
            mock.patch.object(
                LIFECYCLE_PROVE.subprocess,
                "run",
                wraps=LIFECYCLE_PROVE.subprocess.run,
            ) as run,
            mock.patch("sys.stdout", new=stdout_stream),
        ):
            result = LIFECYCLE_PROVE.run_nu_check(
                command,
                nu=Path(sys.executable),
                env=os.environ.copy(),
            )
        self.assertEqual(result.stdout, "日本")
        self.assertIn(r"\u65e5\u672c", buffer.getvalue().decode("cp1252"))
        self.assertTrue(run.call_args.kwargs["capture_output"])

    def test_nu_check_preserves_success_with_legacy_stderr(self):
        command = "import sys; sys.stderr.buffer.write(bytes([99,97,102,233]))"
        with (
            mock.patch.object(
                LIFECYCLE_PROVE.locale,
                "getpreferredencoding",
                return_value="cp1252",
            ),
            mock.patch("sys.stdout", new_callable=io.StringIO) as stdout,
            mock.patch("sys.stderr", new_callable=io.StringIO) as stderr,
        ):
            result = LIFECYCLE_PROVE.run_nu_check(
                command,
                nu=Path(sys.executable),
                env=os.environ.copy(),
            )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "café")
        self.assertIn("café", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
