#!/usr/bin/env python3.12
"""Shared isolated test setup for lifecycle-prove test modules."""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parent / "lifecycle-prove.py"


def load_mod():
    spec = importlib.util.spec_from_file_location("lifecycle_prove", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class LifecycleProveTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mod = load_mod()

    def setUp(self):
        for name, value in (
            ("isolated_environment", {"PATH": os.environ.get("PATH", "")}),
            ("probe_isolated_nu", {"version": "0.114.1"}),
            ("sha256_file", "a" * 64),
        ):
            patcher = mock.patch.object(
                self.mod,
                name,
                return_value=value.copy() if isinstance(value, dict) else value,
            )
            patcher.start()
            self.addCleanup(patcher.stop)
