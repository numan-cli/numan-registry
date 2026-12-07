#!/usr/bin/env python3.12
"""Run the focused lifecycle-prove unit test modules together."""

from __future__ import annotations

import unittest

from test_lifecycle_prove_cli import LifecycleProveCliTests
from test_lifecycle_prove_commands import LifecycleProveCommandTests
from test_lifecycle_prove_execution import LifecycleProveExecutionTests
from test_lifecycle_prove_shims import LifecycleProveShimTests


if __name__ == "__main__":
    unittest.main()
