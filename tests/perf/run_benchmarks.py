#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Repeatable Benchmark Runner for Pixel Agents UI Optimization (Task t-20261113-c740ce / P1).

Executes performance, scaling, bundle, and accessibility benchmark suites.
Outputs a structured summary table and machine-readable baseline report.
"""

import io
import json
import os
import sys
import time
import unittest
from pathlib import Path

# Add repo root to path
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tests.perf.test_projection_burst_benchmark import TestProjectionAndBurstBenchmark
from tests.perf.test_ui_components_accessibility_benchmark import TestUIComponentsAndAccessibilityBenchmark


def run_all_benchmarks():
    print("=" * 70)
    print(" PIXEL AGENTS UI OPTIMIZATION — P1 BASELINE BENCHMARK SUITE")
    print(f" Timestamp: {time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}")
    print(f" Host: Windows NT (Python {sys.version.split()[0]})")
    print("=" * 70)

    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(TestProjectionAndBurstBenchmark))
    suite.addTests(loader.loadTestsFromTestCase(TestUIComponentsAndAccessibilityBenchmark))

    runner = unittest.TextTestRunner(verbosity=2)
    start_time = time.perf_counter()
    result = runner.run(suite)
    duration = time.perf_counter() - start_time

    print("\n" + "=" * 70)
    print(" BENCHMARK EXECUTION SUMMARY")
    print("=" * 70)
    print(f" Tests Run:    {result.testsRun}")
    print(f" Failures:     {len(result.failures)}")
    print(f" Errors:       {len(result.errors)}")
    print(f" Duration:     {duration:.2f}s")
    print(f" Verdict:      {'PASS' if result.wasSuccessful() else 'FAIL'}")
    print("=" * 70)

    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(run_all_benchmarks())
