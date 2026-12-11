"""No-click preflight: does the core see the sandbox page the way the benchmark assumes?

`runner.py --mode real --preflight --tasks <sandbox task>` opens one sandbox page (drift none), asks
the core for a summary of what the daemon sees (`POST /api/observe`), and compares it with the page's
spec and with the page's own layout report. It sends no run request and no synthetic input.

This module holds the comparison and reporting logic; runner.py does the opening and the HTTP calls.
The comparison is unit-tested with fixture data (tests/test_preflight.py). In real mode the whole
preflight is NOT EXERCISED (no browser window was opened while building it). In sim mode the same
code path runs against the simulated daemon, which checks the plumbing but not Chrome.

/api/observe response (agent-core's observation.summary): bundle_id, app_name, window_title,
window_frame, window/crop image sizes, node_count, truncated, role_histogram, interactive_count,
deepest_depth, interactive_sample (first 60 interactive nodes as {role, title, identifier,
description}, strings cut to 60 characters).

SEAM (SCHEMA_REQUESTS.md #8): interactive_sample has no frames, so the layout comparison can only
run if the core adds `frame` to those entries. Until then the layout section says so instead of
guessing.
"""

from __future__ import annotations

import math
from typing import Any

from sim.render import ROLE_BY_KIND

SAMPLE_TEXT_LIMIT = 60
OFFSET_WARN_PT = 4.0


def _cut(s: str | None) -> str:
    return (s or "")[:SAMPLE_TEXT_LIMIT]


def name_field(node: dict, label: str) -> str:
    """Where the node carries the element's accessible name."""
    title, desc = _cut(node.get("title")), _cut(node.get("description"))
    want = _cut(label)
    if title and title == want:
        return "title"
    if desc and desc == want:
        return "description"
    if title:
        return "title (different text)"
    if desc:
        return "description (different text)"
    return "none"


def compare_targets(summary: dict, view: dict) -> list[dict[str, Any]]:
    """For each target element of the task (in step order): is there an interactive node with its DOM
    id as identifier, does its role match the element kind, and is the name in title or description."""
    sample = summary.get("interactive_sample") or []
    sample_complete = len(sample) >= int(summary.get("interactive_count") or 0)
    elements = {e["key"]: e for e in view["elements"]}
    out = []
    for key in view["targets"]:
        el = elements[key]
        expected_role = ROLE_BY_KIND[el["kind"]]
        node = next((n for n in sample if n.get("identifier") == el["dom_id"]), None)
        row: dict[str, Any] = {
            "key": key,
            "dom_id": el["dom_id"],
            "label": el["label"],
            "expected_role": expected_role,
            "found": node is not None,
        }
        if node is None:
            # A target that is hidden at load (e.g. inside a closed panel) is legitimately absent.
            row["note"] = (
                "not visible at page load"
                if el.get("visible_when")
                else (
                    "not in the tree"
                    if sample_complete
                    else f"not in the first {len(sample)} interactive nodes the summary lists"
                )
            )
        else:
            row.update(
                role=node.get("role"),
                role_ok=node.get("role") == expected_role,
                name_field=name_field(node, el["label"]),
                title=node.get("title"),
                description=node.get("description"),
            )
        out.append(row)
    return out


def viewport_fit(layout: dict | None, tolerance: float = 1.0) -> list[str]:
    """Problems that would hide controls: the stage or any reported element box extends outside the
    visible viewport. Off-screen web controls are missing from the accessibility tree, so a run would
    fail before its first click. Empty list = everything fits (or there is no viewport to compare with)."""
    if not layout:
        return ["the page never reported its layout"]
    vp = layout.get("viewport") or {}
    vw, vh = vp.get("w"), vp.get("h")
    if not isinstance(vw, int | float) or not isinstance(vh, int | float):
        return []

    def outside(r: dict) -> bool:
        return (
            r["x"] < -tolerance
            or r["y"] < -tolerance
            or r["x"] + r["w"] > vw + tolerance
            or r["y"] + r["h"] > vh + tolerance
        )

    out = []
    stage = layout.get("stage")
    if isinstance(stage, dict) and outside(stage):
        out.append(
            f"the sandbox stage ({stage['w']:.0f}x{stage['h']:.0f} at scale {layout.get('scale')}) "
            f"does not fit the {vw:.0f}x{vh:.0f} viewport"
        )
    for key, r in sorted((layout.get("elements") or {}).items()):
        if outside(r):
            out.append(
                f"{key} at ({r['x']:.0f}, {r['y']:.0f}, {r['w']:.0f}x{r['h']:.0f}) is outside the "
                f"{vw:.0f}x{vh:.0f} viewport"
            )
    return out


def _center(r: dict) -> tuple[float, float]:
    return r["x"] + r["w"] / 2, r["y"] + r["h"] / 2


def compare_layout(summary: dict, layout: dict | None, view: dict) -> dict[str, Any]:
    """Page-reported boxes (viewport points + viewport_origin -> screen points) against the AX frames of
    the same elements. Large offsets mean click_error_px ground truth cannot be trusted in real mode."""
    if not layout or not layout.get("elements"):
        return {"available": False, "reason": "the page did not report a layout"}
    frames = {
        n.get("identifier"): n["frame"]
        for n in summary.get("interactive_sample") or []
        if isinstance(n.get("frame"), dict)
    }
    if not frames:
        return {
            "available": False,
            "reason": "the core's /api/observe summary carries no AX frames (SCHEMA_REQUESTS.md #8)",
        }
    origin = layout.get("viewport_origin") or {"x": 0.0, "y": 0.0}
    dom = {e["key"]: e["dom_id"] for e in view["elements"]}
    rows = []
    for key, rect in sorted(layout["elements"].items()):
        ax = frames.get(dom.get(key, key))
        if ax is None:
            continue
        page = {"x": origin["x"] + rect["x"], "y": origin["y"] + rect["y"], "w": rect["w"], "h": rect["h"]}
        (pcx, pcy), (acx, acy) = _center(page), _center(ax)
        rows.append(
            {
                "key": key,
                "page": page,
                "ax": ax,
                "dx": round(acx - pcx, 2),
                "dy": round(acy - pcy, 2),
                "dw": round(ax["w"] - page["w"], 2),
                "dh": round(ax["h"] - page["h"], 2),
                "center_offset": round(math.dist((pcx, pcy), (acx, acy)), 2),
            }
        )
    if not rows:
        return {"available": False, "reason": "no element appears in both the page layout and the AX frames"}
    worst = max(r["center_offset"] for r in rows)
    return {
        "available": True,
        "elements": rows,
        "max_center_offset": worst,
        "trustworthy": worst <= OFFSET_WARN_PT,
    }


def verdict(
    summary: dict, targets: list[dict], layout_cmp: dict, fit: list[str] | None = None
) -> dict[str, Any]:
    visible = [t for t in targets if t.get("note") != "not visible at page load"]
    fields = sorted({t["name_field"] for t in targets if t.get("found")})
    return {
        "interactive_count": summary.get("interactive_count"),
        "truncated": summary.get("truncated"),
        "targets_visible_at_load": len(visible),
        "targets_found": sum(t["found"] for t in visible),
        "roles_ok": all(t.get("role_ok") for t in visible if t["found"]),
        "name_fields": fields,
        "layout_trustworthy": layout_cmp.get("trustworthy") if layout_cmp.get("available") else None,
        "fits_viewport": not fit,
        "fit_problems": list(fit or []),
        "ok": bool(visible)
        and all(t["found"] and t.get("role_ok") for t in visible)
        and not summary.get("truncated")
        and not fit,
    }


def format_report(task_id: str, summary: dict, targets: list[dict], layout_cmp: dict, v: dict) -> str:
    lines = [
        f"PREFLIGHT {task_id}: {'OK' if v['ok'] else 'PROBLEMS FOUND'} (no clicks were sent)",
        f"  core sees: {summary.get('app_name')} / {summary.get('window_title')!r}, "
        f"window {summary.get('window_frame')}",
        f"  nodes {summary.get('node_count')} (interactive {summary.get('interactive_count')}), "
        f"deepest depth {summary.get('deepest_depth')}, truncated={summary.get('truncated')}",
        "  roles: "
        + ", ".join(
            f"{k} {n}"
            for k, n in sorted((summary.get("role_histogram") or {}).items(), key=lambda kv: -kv[1])[:8]
        ),
        "  targets:",
    ]
    for t in targets:
        if t["found"]:
            role = t["role"] if t["role_ok"] else f"{t['role']} (expected {t['expected_role']})"
            lines.append(f"    {t['key']:<22} found  role {role}  name in {t['name_field']}")
        else:
            if t["note"] == "not visible at page load":
                lines.append(f"    {t['key']:<22} hidden at load (appears later in the task; not checked)")
            else:
                lines.append(f"    {t['key']:<22} MISSING ({t['note']})")
    if layout_cmp.get("available"):
        lines.append(
            f"  layout vs AX frames (max center offset {layout_cmp['max_center_offset']} pt, "
            f"{'trustworthy' if layout_cmp['trustworthy'] else 'NOT trustworthy for click error'}):"
        )
        for r in layout_cmp["elements"]:
            d = f"dx {r['dx']:+.1f}  dy {r['dy']:+.1f}  dw {r['dw']:+.1f}  dh {r['dh']:+.1f}"
            lines.append(f"    {r['key']:<22} {d}")
    else:
        lines.append(f"  layout vs AX frames: not compared ({layout_cmp['reason']})")
    if v.get("fit_problems"):
        lines.append("  ! controls would be off screen (off-screen web controls vanish from the AX tree):")
        lines += [f"    {p}" for p in v["fit_problems"]]
    if v["truncated"]:
        lines.append("  ! the tree was truncated; raise max_depth/max_nodes or targets may be cut off")
    return "\n".join(lines)
