#!/usr/bin/env python3
"""
Test runner — discovers all *Test.py files under tests/ and runs them.

Usage:
    python tests/run_tests.py            # run everything
    python tests/run_tests.py -v         # verbose output
"""
import sys
import os
import unittest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
os.chdir(PROJECT_ROOT)

# Make src/lib importable so tests can do: from mpexec import ...
# top_level_dir is the project root so test modules are imported as
# tests.lib.mpexec.ExecutorTest — preventing tests/lib/ from shadowing src/lib/
sys.path.insert(0, os.path.join(PROJECT_ROOT, 'src', 'lib'))
sys.path.insert(0, PROJECT_ROOT)

loader = unittest.TestLoader()
loader.testMethodPrefix = 'test'

suite = loader.discover(
    start_dir=os.path.join(PROJECT_ROOT, 'tests'),
    pattern='*Test.py',
    top_level_dir=PROJECT_ROOT,
)

verbosity = 2 if '-v' in sys.argv else 1
runner = unittest.TextTestRunner(verbosity=verbosity)
result = runner.run(suite)
sys.exit(0 if result.wasSuccessful() else 1)