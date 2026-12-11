"""Success and click-error computation, and eval_row construction.

Success is decided only by the end state the app itself reports (the sandbox page's beacon, read
from GET /state?run=<id>, or a native/dense postcondition check). The agent's `ok` flag is recorded
in the trace but never used here.
"""

from __future__ import annotations

import math
import time
from typing import Any

from harness.schemas import row_problems

CLICK_ACTIONS = ("click", "double_click", "right_click")


def is_silent_failure(row: dict) -> bool:
    """The agent claimed it finished, and the app's end state says it did not."""
    return row.get("agent_ok") is True and row.get("success") is False


def state_diff(expected: dict[str, Any], state: dict[str, Any] | None) -> dict[str, tuple[Any, Any]]:
    """Keys whose value differs: {key: (expected, actual)}. A missing beacon differs on every key."""
    state = state or {}
    return {k: (v, state.get(k)) for k, v in expected.items() if state.get(k) != v}


def sandbox_success(expected: dict[str, Any], record: dict | None) -> tuple[bool, dict]:
    """record is the JSON of GET /state?run=<id> (None for a 404)."""
    if not record or not record.get("found", True) or not isinstance(record.get("state"), dict):
        return False, {
            "reason": "no beacon: the page never reached its submit action",
            "diff": state_diff(expected, None),
        }
    diff = state_diff(expected, record["state"])
    submissions = [
        item for item in record["history"] if not item.get("challenge") and item.get("submitted") is not False
    ]
    saved_correctly = len(submissions) == 1 and not state_diff(expected, submissions[0]["state"])
    ok = not diff and saved_correctly and record.get("submitted") is True
    return ok, {
        "reason": "verified submission" if ok else "final state or submitted artifact failed verification",
        "diff": diff,
        "end_state_matches": not diff,
        "submissions": len(submissions),
    }


def click_error_px(
    steps: list[dict], layout: dict | None, target_keys: list[str], dismiss_keys: list[str] | None = None
) -> float | None:
    """Mean distance in points from each click to the center of the element it was meant to hit.

    The page reports element boxes in viewport points plus the viewport's origin in global points;
    clicks in run_result.steps are global points. Clicks are aligned with the spec's ordered click
    targets: each click is compared with the next expected target and, when a popup was on screen,
    with its dismiss button; whichever is nearer is the intended one (a popup dismissal does not
    consume a task target). Clicks after the last target are compared with the last target.
    Returns None when there is no click with coordinates or no layout.
    """
    if not layout or not layout.get("elements"):
        return None
    els = layout["elements"]
    origin = layout.get("viewport_origin") or {"x": 0.0, "y": 0.0}

    def center(key: str) -> tuple[float, float] | None:
        r = els.get(key)
        if r is None:
            return None
        return origin["x"] + r["x"] + r["w"] / 2, origin["y"] + r["y"] + r["h"] / 2

    queue = [k for k in target_keys if k in els]
    dismiss = [c for c in (center(k) for k in (dismiss_keys or [])) if c is not None]
    errors: list[float] = []
    last: tuple[float, float] | None = None
    for s in steps:
        if s.get("action") not in CLICK_ACTIONS or s.get("x") is None or s.get("y") is None:
            continue
        p = (float(s["x"]), float(s["y"]))
        head = center(queue[0]) if queue else last
        options: list[tuple[float, bool]] = []
        if head is not None:
            options.append((math.dist(p, head), True))
        options += [(math.dist(p, c), False) for c in dismiss]
        if not options:
            continue
        dist, is_target = min(options, key=lambda o: o[0])
        errors.append(dist)
        if is_target and queue:
            last = center(queue.pop(0))
    return round(sum(errors) / len(errors), 3) if errors else None


def build_row(
    *,
    task_id: str,
    category: str,
    arm: str,
    run_index: int,
    drift_type: str | None,
    selector_signals: list[str] | None,
    trial: int,
    success: bool,
    click_error: float | None,
    result: dict | None,
    mode: str,
    run_id: str,
    error: str | None,
    wall_ms: float,
    purpose: str = "main",
    allow_heal: bool | None = None,
    agent_ok: bool | None = None,
    provider: str | None = None,
    model: str | None = None,
    outcome: str = "attempt",
    session: str | None = None,
    seed: int | None = None,
) -> dict:
    """Assemble one eval_row. Telemetry comes from the core's run_result when there is one; a missing
    result leaves calls, tokens, cost and core latency unknown.

    `agent_ok` is the agent's own claim (run_result.ok), recorded but never used for `success`:
    agent_ok true with success false is a silent failure."""
    tel = (result or {}).get("telemetry") or {}
    row = {
        "task_id": task_id,
        "category": category,
        "arm": arm,
        "run_index": run_index,
        "drift_type": drift_type,
        "selector_signals": list(selector_signals) if selector_signals is not None else None,
        "trial": trial,
        "success": bool(success),
        "click_error_px": click_error,
        "total_latency_ms": tel.get("total_latency_ms"),
        "vlm_calls": tel.get("vlm_calls"),
        "input_tokens": tel.get("input_tokens") if not tel.get("usage_unknown") else None,
        "output_tokens": tel.get("output_tokens") if not tel.get("usage_unknown") else None,
        "estimated_cost_usd": None
        if tel.get("price_unknown") or tel.get("usage_unknown")
        else tel.get("cost_usd"),
        "healed_automatically": bool(tel.get("healed_automatically", False)),
        "heals": int(tel.get("heals", 0)),
        "model": model or tel.get("model_used"),
        "outcome": outcome,
        "preview_wait_ms": tel.get("preview_wait_ms"),
        "vlm_latency_ms": tel.get("vlm_latency_ms"),
        "skill_id": (result or {}).get("skill_id"),
        "mode": mode,
        "run_id": run_id,
        "error": error,
        "ts": int(time.time() * 1000),
        "allow_heal": allow_heal,
        "purpose": purpose,
        "agent_ok": agent_ok,
    }
    row.update(
        {k: v for k, v in dict(provider=provider, session=session, seed=seed).items() if v is not None}
    )
    counts = {}
    for step in (result or {}).get("steps", []):
        signal = step.get("resolved_by")
        if signal:
            counts[signal] = counts.get(signal, 0) + 1
    row["resolved_by"] = counts
    if "price_unknown" in tel:
        row["price_unknown"] = bool(tel["price_unknown"])
    problems = row_problems(row)
    if problems:
        raise ValueError(f"row does not validate against eval_row: {problems}")
    return row
