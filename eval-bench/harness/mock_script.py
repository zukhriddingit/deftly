"""Generate the mock-model script (shared/schemas/mock_script.schema.json) from the sandbox specs.

The core's `mock` provider reads it from HANDIWORK_MOCK_SCRIPT. Targets carry the canonical DOM id,
the canonical accessible name and the AX role, so the mock's documented matching rule (identifier,
then title exact, then case-insensitive containment either way) still finds every target after a
`renamed` or `renamed_id` drift; tests/test_drift.py proves that for every sandbox and drift type.
"""

from __future__ import annotations

import json
from pathlib import Path

from drift_sandboxes.model import load_all_specs, task_steps
from harness.schemas import mock_script_problems
from sim.render import ROLE_BY_KIND


def task_entry(spec: dict) -> dict:
    by_id = {e["id"]: e for e in spec["elements"]}
    steps = []
    for s in task_steps(spec):
        if s["action"] == "click":
            el = by_id[s["target"]]
            steps.append(
                {
                    "action": "click",
                    "target": {
                        "identifier": el["id"],
                        "title": el["label"],
                        "role": ROLE_BY_KIND[el["kind"]],
                    },
                    "label": s.get("label"),
                }
            )
        else:
            steps.append({"action": "type", "text": s["text"], "label": s.get("label")})
    entry: dict = {"steps": steps}
    popup = spec.get("popup")
    if popup:
        first = next(b for b in popup["buttons"] if b.get("dismiss", True))
        entry["dismiss"] = [{"identifier": first["id"], "title": first["label"], "role": "AXButton"}]
    return entry


def build_mock_script(
    aliases: dict[str, list[str]] | None = None,
    click_noise_px: float = 3.0,
    latency_ms: float = 20.0,
    specs: dict | None = None,
) -> dict:
    """aliases maps a canonical task id to extra request task ids that should get the same entry
    (used by --isolation task-suffix, where each skill lineage has its own request task id)."""
    specs = specs or load_all_specs()
    tasks: dict[str, dict] = {}
    for spec in specs.values():
        entry = task_entry(spec)
        tasks[spec["task_id"]] = entry
        for alias in (aliases or {}).get(spec["task_id"], []):
            tasks[alias] = entry
    script = {"click_noise_px": click_noise_px, "latency_ms": latency_ms, "tasks": tasks}
    problems = mock_script_problems(script)
    if problems:
        raise ValueError(f"generated mock script is invalid: {problems}")
    return script


def write_mock_script(path: Path, **kwargs) -> dict:
    script = build_mock_script(**kwargs)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(script, indent=2))
    return script
