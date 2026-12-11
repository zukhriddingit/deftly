"""Filesystem locations used across the harness. Everything is derived from this file's location."""

from __future__ import annotations

import os
from pathlib import Path

EVAL_ROOT = Path(__file__).resolve().parent.parent
REPO_ROOT = EVAL_ROOT.parent
SCHEMAS_DIR = Path(os.environ.get("HANDIWORK_SCHEMAS_DIR", REPO_ROOT / "shared" / "schemas"))
AGENT_CORE_DIR = REPO_ROOT / "agent-core"

SANDBOX_DIR = EVAL_ROOT / "drift_sandboxes"
TASKS_DIR = EVAL_ROOT / "tasks"
RESULTS_DIR = EVAL_ROOT / "results"
REPORT_DIR = RESULTS_DIR / "report"
TMP_ROOT = EVAL_ROOT / "tmp"

SANDBOX_HOST = "127.0.0.1"
SANDBOX_PORT = 18431
CORE_PORT = 18420


def inside_tmp(path: str | Path) -> Path:
    """Resolve `path` (absolute, or relative to eval-bench/) and refuse anything outside eval-bench/tmp.

    Every file operation a native or dense task performs goes through this guard.
    """
    p = Path(path)
    if not p.is_absolute():
        p = EVAL_ROOT / p
    resolved = p.resolve()
    root = TMP_ROOT.resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise PermissionError(f"refusing to touch {resolved}: tasks may only write inside {root}")
    return resolved
