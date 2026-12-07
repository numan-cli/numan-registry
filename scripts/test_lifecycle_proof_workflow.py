#!/usr/bin/env python3
"""Run the focused lifecycle proof workflow test modules together."""

from __future__ import annotations

import unittest

from test_lifecycle_proof_checkout import RegistryCheckoutWorkflowTests
from test_lifecycle_proof_collect import LifecycleProofCollectTests
from test_lifecycle_proof_plan import LifecycleProofPlanTests
from test_lifecycle_proof_record import LifecycleProofRecordTests


if __name__ == "__main__":
    unittest.main()
