"""Shared test fixtures.

Keeps per-package fixtures (``tests/butler_evaluator/conftest.py`` etc.)
responsible for their own domain-specific doubles. This top-level conftest
only holds cross-cutting plumbing (asyncio mode, path setup if setuptools
namespace isn't yet installed).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# ``packages/`` is the source root for the repo; add it to sys.path so tests
# can run without requiring ``pip install -e .`` (convenient for CI + dev).
# ``pyproject.toml`` also sets ``pythonpath`` under pytest, so this is a
# belt-and-braces safety net for non-pytest invocations that still import
# the conftest (e.g. ``python -c 'import tests.butler_evaluator.test_service'``).
_REPO_ROOT = Path(__file__).resolve().parent.parent
_PACKAGES = str(_REPO_ROOT / "packages")
if _PACKAGES not in sys.path:
    sys.path.insert(0, _PACKAGES)

# aiohttp / httpx sometimes warn about old SSL on CI nodes — silence for
# test noise hygiene only; never silence in production.
os.environ.setdefault("PYTHONWARNINGS", "ignore::DeprecationWarning")
