"""Charts and tables from results/runs.jsonl.

    uv run python analyze.py                       # all rows; refuses if sim and real rows are mixed
    uv run python analyze.py --mode real           # only the real rows
    uv run python analyze.py --session 20261120-...   # one runner session (needs runs_meta.jsonl)

Writes to results/report/:
  1_latency.png/.svg         median end-to-end latency: arm A, arm B, arm C cold, arm C warm (runs 1-2)
  2_pareto.png/.svg          success rate vs cost per task, one point per arm (runs 1-3, main grid)
  3_drift_recovery.png/.svg  arm C run 3 outcomes per drift type (healed in <= 1 call, clean re-replay, ...)
  4_selector_heatmap.png/.svg  arm C run 3 success by drift type x selector signals, without / with healing
  results_table.md           Markdown tables (main table, drift recovery, heat-map numbers)
  results_table.tex          the main table as a LaTeX booktabs tabular
  summary.json               every number behind the charts

Simulated rows (mode "sim") produce charts stamped SIMULATED; sim and real rows are never combined.
"""

from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.cm  # noqa: E402
import matplotlib.colors  # noqa: E402
import matplotlib.patches  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import matplotlib.ticker  # noqa: E402
from matplotlib import patheffects  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402

from harness.paths import REPORT_DIR, RESULTS_DIR  # noqa: E402

ARM_A, ARM_B, ARM_C = "arm_a_pure_vlm", "arm_b_hybrid_ax_vlm", "arm_c_compiled_self_heal"
ARM_LABEL = {ARM_A: "A  Pure VLM", ARM_B: "B  Hybrid AX+VLM", ARM_C: "C  Compiled + heal"}
# Colorblind-safe categorical slots (validated with the dataviz palette validator, all pairs, light mode).
ARM_COLOR = {ARM_A: "#2a78d6", ARM_B: "#eb6834", ARM_C: "#1baf7a"}
INK, INK2, GRID, SURFACE = "#1d1d1f", "#52514e", "#e4e4e1", "#ffffff"
DRIFTS = ["moved", "renamed", "renamed_id", "popup", "combined", "appearance"]
DRIFT_LABEL = {
    "appearance": "Dark appearance",
    "moved": "Moved",
    "renamed": "Renamed",
    "renamed_id": "Renamed + new id",
    "popup": "Popup",
    "combined": "All combined",
}
SIGNAL_SETS = [("relative_xy",), ("ax",), ("ax", "phash"), ("ax", "phash", "relative_xy")]
SIGNAL_LABEL = {
    ("relative_xy",): "Position\nonly",
    ("ax",): "AX",
    ("ax", "phash"): "AX +\nimage",
    ("ax", "phash", "relative_xy"): "AX + image\n+ position",
}
# Ordinal blue ramp for outcome quality (validated: monotone, single hue, light end clears the surface).
OUTCOMES = [
    ("no_call", "Survived, 0 model calls", "#0d366b"),
    ("healed_clean", "Verified clean re-replay", "#256abf"),
    ("unverified", "Not verified", "#86b6ef"),
    ("failed", "Failed", "#d9d9d6"),
]
SEQ_RAMP = ["#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5", "#256abf", "#184f95", "#0d366b"]

plt.rcParams.update(
    {
        "font.size": 20,
        "axes.titlesize": 28,
        "axes.titleweight": "bold",
        "axes.labelsize": 21,
        "xtick.labelsize": 19,
        "ytick.labelsize": 19,
        "legend.fontsize": 18,
        "axes.edgecolor": GRID,
        "axes.labelcolor": INK,
        "xtick.color": INK2,
        "ytick.color": INK2,
        "text.color": INK,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "figure.facecolor": SURFACE,
        "axes.facecolor": SURFACE,
        "savefig.facecolor": SURFACE,
        "svg.fonttype": "none",
        "font.family": "sans-serif",
        "font.sans-serif": ["Helvetica Neue", "Helvetica", "Arial", "DejaVu Sans"],
    }
)
FIGSIZE = (13.33, 7.5)  # 16:9 slide


@dataclass(frozen=True)
class Cohort:
    mode: str
    provider: str
    model: str

    @property
    def caption(self):
        interface = "Simulated interface" if self.mode == "sim" else "Real browser"
        model = "scripted model" if self.provider == "mock" else "real model"
        return f"{interface} with {model} · {self.provider} / {self.model}"


class MixedModesError(ValueError):
    pass


# ----- loading ---------------------------------------------------------------------------------
def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def load(
    rows_path: Path,
    meta_path: Path,
    checks_path: Path,
    mode: str | None,
    session: str | None,
    provider: str | None = None,
) -> tuple[list[dict], dict[str, dict], dict[str, dict], Cohort]:
    rows = read_jsonl(rows_path)
    if not rows:
        raise ValueError(f"no rows in {rows_path}")
    meta = {m["run_id"]: m for m in read_jsonl(meta_path)}
    for row in rows:
        info = meta.get(row.get("run_id"), {})
        if row.get("drift_type") is None and info.get("vm") and info.get("drift_type") == "appearance":
            row["drift_type"] = "appearance"
    checks = {c["run_id"]: c for c in read_jsonl(checks_path)}
    if session:
        rows = [
            r for r in rows if (r.get("session") or meta.get(r.get("run_id"), {}).get("session")) == session
        ]
        if not rows:
            raise ValueError(f"no rows for session {session}")
    modes = {r.get("mode") for r in rows}
    if None in modes:
        raise MixedModesError("some rows have no 'mode'; cannot tell simulated rows from real ones")
    if mode is None:
        if len(modes) > 1:
            raise MixedModesError(
                "runs.jsonl mixes mode 'sim' and mode 'real' rows. Refusing to combine them; "
                "pass --mode real or --mode sim to report one of them."
            )
        mode = modes.pop()
    rows = [r for r in rows if r["mode"] == mode]
    if not rows:
        raise ValueError(f"no rows with mode {mode}")
    if provider:
        rows = [r for r in rows if r.get("provider") == provider]
    partitions = {(r.get("provider"), r.get("model")) for r in rows}
    if len(partitions) != 1:
        raise MixedModesError("choose a single provider and model with --provider or --session")
    provider, model = partitions.pop()
    if provider not in {"mock", "local", "anthropic", "openai"} or not model:
        raise MixedModesError("session provider and model are required, including on zero-call rows")
    return rows, meta, checks, Cohort(mode, provider, model)


def purpose(row: dict, meta: dict[str, dict]) -> str:
    """The row's own `purpose` (eval_row since the schema update), else runs_meta.jsonl, else main."""
    if row.get("purpose"):
        return row["purpose"]
    if row.get("run_index") == 4:
        return "verify"
    return meta.get(row.get("run_id"), {}).get("purpose") or "main"


def allow_heal(row: dict, meta: dict[str, dict]) -> bool:
    v = row.get("allow_heal")
    if v is None:
        v = meta.get(row.get("run_id"), {}).get("allow_heal")
    return True if v is None else bool(v)


def agent_ok(row: dict, meta: dict[str, dict]) -> bool | None:
    v = row.get("agent_ok")
    return meta.get(row.get("run_id"), {}).get("agent_ok") if v is None else v


def silent(row: dict, meta: dict[str, dict]) -> bool:
    """A silent failure: the agent said it finished (agent_ok) and the end state was wrong."""
    return agent_ok(row, meta) is True and row["success"] is False


def verify_links(rows: list[dict], checks: dict[str, dict]) -> dict[str, dict]:
    by_id = {r["run_id"]: r for r in rows}
    links = {}
    for rid, check in checks.items():
        run, verify = by_id.get(rid), by_id.get(check.get("verify_run_id"))
        if (
            run
            and verify
            and run["run_index"] == 3
            and verify["run_index"] == 4
            and verify.get("purpose") == "verify"
            and run.get("skill_id")
            and run.get("session")
            and all(
                run.get(k) == verify.get(k)
                for k in ("skill_id", "session", "task_id", "trial", "drift_type", "arm")
            )
            and run.get("arm") == ARM_C
        ):
            links[rid] = verify
    return links


# ----- statistics ------------------------------------------------------------------------------
def median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return float("nan") if n == 0 else (s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2)


def quantile(xs: list[float], q: float) -> float:
    s = sorted(xs)
    if not s:
        return float("nan")
    pos = (len(s) - 1) * q
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def mean(xs: Iterable[float]) -> float:
    xs = list(xs)
    return sum(xs) / len(xs) if xs else float("nan")


def task_interval(rows, metric, n=1000):
    """Resample entire task blocks. Keep all related trials and drifts together."""
    blocks = defaultdict(list)
    for row in rows:
        blocks[row["task_id"]].append(metric(row))
    if len(blocks) < 2 or any(not math.isfinite(x) for b in blocks.values() for x in b):
        return [math.nan, math.nan]
    totals = [(sum(b), len(b)) for b in blocks.values()]
    rng = random.Random(7)
    values = []
    for _ in range(n):
        drawn = rng.choices(totals, k=len(totals))
        values.append(sum(x for x, _ in drawn) / sum(count for _, count in drawn))
    return [quantile(values, 0.025), quantile(values, 0.975)]


def row_cost(r: dict, ref_price: tuple[float, float] | None) -> float:
    if ref_price is None:
        value = r.get("estimated_cost_usd")
        return math.nan if value is None or r.get("price_unknown") else float(value)
    if r.get("input_tokens") is None or r.get("output_tokens") is None:
        return math.nan
    return (r["input_tokens"] * ref_price[0] + r["output_tokens"] * ref_price[1]) / 1e6


# ----- groups ----------------------------------------------------------------------------------
def condition_groups(rows: list[dict], meta: dict) -> dict[str, list[dict]]:
    main = [r for r in rows if purpose(r, meta) == "main"]
    verify = [r for r in rows if purpose(r, meta) == "verify" and r["arm"] == ARM_C]
    g = {
        "A": [r for r in main if r["arm"] == ARM_A and r["run_index"] in (1, 2)],
        "B": [r for r in main if r["arm"] == ARM_B and r["run_index"] in (1, 2)],
        "C cold": [r for r in main if r["arm"] == ARM_C and r["run_index"] == 1],
        "C warm": [r for r in main if r["arm"] == ARM_C and r["run_index"] == 2],
        "A drifted": [r for r in main if r["arm"] == ARM_A and r["run_index"] == 3],
        "B drifted": [r for r in main if r["arm"] == ARM_B and r["run_index"] == 3],
        "C drifted": [r for r in main if r["arm"] == ARM_C and r["run_index"] == 3],
        "C verify": [r for r in verify if r["run_index"] == 4],
    }
    return g


COND_LABEL = {
    "A": "Arm A  Pure VLM (runs 1-2)",
    "B": "Arm B  Hybrid AX+VLM (runs 1-2)",
    "C cold": "Arm C  cold, compiles (run 1)",
    "C warm": "Arm C  warm, replays (run 2)",
    "A drifted": "Arm A  drifted UI (run 3)",
    "B drifted": "Arm B  drifted UI (run 3)",
    "C drifted": "Arm C  drifted UI (run 3)",
    "C verify": "Arm C  healed skill replayed (run 4)",
}
COND_ARM = {
    "A": ARM_A,
    "B": ARM_B,
    "C cold": ARM_C,
    "C warm": ARM_C,
    "A drifted": ARM_A,
    "B drifted": ARM_B,
    "C drifted": ARM_C,
    "C verify": ARM_C,
}


def summarize(
    rs: list[dict], ref_price: tuple[float, float] | None = None, meta: dict | None = None
) -> dict[str, Any]:
    n = len(rs)
    k = sum(r["success"] for r in rs)
    sil = sum(silent(r, meta or {}) for r in rs)
    observations = [(meta or {}).get(r.get("run_id"), {}) for r in rs]
    graded = [m for m in observations if m.get("submissions") is not None]
    duplicates = sum(m.get("end_state_matches") is True and m["submissions"] > 1 for m in graded)
    successful = [r for r in rs if r["success"] and r.get("total_latency_ms") is not None]
    lat = [r["total_latency_ms"] for r in successful]
    excluding = [
        r["total_latency_ms"] - r["preview_wait_ms"]
        for r in successful
        if r.get("preview_wait_ms") is not None
    ]
    known = sum(agent_ok(r, meta or {}) is not None for r in rs)
    costs = [row_cost(r, ref_price) for r in rs]
    lo, hi = task_interval(rs, lambda r: r["success"])
    return {
        "n": n,
        "successes": k,
        "success_rate": k / n if n else float("nan"),
        "success_ci": [lo, hi],
        "latency_median_ms": median(lat),
        "latency_without_preview_ms": median(excluding),
        "failure_latency_ms": median(
            [r["total_latency_ms"] for r in rs if not r["success"] and r.get("total_latency_ms") is not None]
        ),
        "per_task": dict(Counter(r["task_id"] for r in rs)),
        "latency_q1_ms": quantile(lat, 0.25),
        "latency_q3_ms": quantile(lat, 0.75),
        "vlm_calls_mean": mean(r["vlm_calls"] if r.get("vlm_calls") is not None else math.nan for r in rs),
        "input_tokens_mean": mean(
            r["input_tokens"] if r.get("input_tokens") is not None else math.nan for r in rs
        ),
        "output_tokens_mean": mean(
            r["output_tokens"] if r.get("output_tokens") is not None else math.nan for r in rs
        ),
        "cost_mean_usd": mean(costs),
        "cost_ci_usd": task_interval(rs, lambda r: row_cost(r, ref_price)),
        "heal_rate": mean(1.0 if r["healed_automatically"] else 0.0 for r in rs) if rs else float("nan"),
        "duplicate_actions": duplicates if graded else None,
        "silent_failures": sil,
        "silent_rate": sil / known if known else float("nan"),
        "agent_ok_known": sum(agent_ok(r, meta or {}) is not None for r in rs),
    }


def drift_outcome(row: dict, check: dict | None) -> str:
    if not row["success"]:
        return "failed"
    if (row.get("heals") or 0) > 0:
        if check and check["success"] and check.get("agent_ok") is True and check["vlm_calls"] == 0:
            return "healed_clean"
        return "unverified"
    return "no_call" if row["vlm_calls"] == 0 else "unverified"


def drift_recovery(rows: list[dict], meta: dict, checks: dict) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for d in DRIFTS:
        rs = [
            r
            for r in rows
            if r["arm"] == ARM_C
            and r["run_index"] == 3
            and r["drift_type"] == d
            and purpose(r, meta) == "main"
            and allow_heal(r, meta)
        ]
        counts = {k: 0 for k, _, _ in OUTCOMES}
        for r in rs:
            counts[drift_outcome(r, checks.get(r["run_id"]))] += 1
        out[d] = {
            "n": len(rs),
            "counts": counts,
            "share": {k: (v / len(rs) if rs else float("nan")) for k, v in counts.items()},
        }
    return out


def heatmap_data(rows: list[dict], meta: dict) -> dict[bool, dict[tuple[str, tuple], dict[str, int]]]:
    data: dict[bool, dict] = {False: {}, True: {}}
    for r in rows:
        if r["arm"] != ARM_C or r["run_index"] != 3 or purpose(r, meta) != "ablation":
            continue
        sig = tuple(r.get("selector_signals") or ())
        canon = next((s for s in SIGNAL_SETS if set(s) == set(sig)), None)
        if canon is None or r["drift_type"] not in DRIFTS:
            continue
        cell = data[allow_heal(r, meta)].setdefault(
            (r["drift_type"], canon), {"n": 0, "k": 0, "silent": 0, "known": 0, "resolved_by": Counter()}
        )
        cell["n"] += 1
        cell["k"] += int(r["success"])
        cell["silent"] += int(silent(r, meta))
        cell["known"] += int(agent_ok(r, meta) is not None)
        cell["resolved_by"].update(r.get("resolved_by", {}))
    return data


# ----- drawing helpers -------------------------------------------------------------------------
def stamp(fig, cohort: Cohort, note: str | None = None) -> None:
    """Footnotes go below everything already drawn (tick labels, axis labels, legends), so they never
    collide; simulated charts also get a diagonal SIMULATED watermark and a boxed badge."""
    fig.canvas.draw()
    bb = fig.get_tightbbox(fig.canvas.get_renderer())
    w, h = fig.get_size_inches()
    left, right, y = bb.x0 / w, bb.x1 / w, bb.y0 / h - 0.02
    fig.text(
        0.52,
        0.5,
        cohort.caption.split(" · ")[0].upper().replace(" WITH ", "\nWITH "),
        ha="center",
        va="center",
        rotation=20,
        fontsize=55,
        weight="bold",
        color="#8a8a86",
        alpha=0.12,
        zorder=90,
    )
    fig.text(right, y, cohort.caption, ha="right", va="top", fontsize=15, color=INK, weight="bold")
    y -= 0.06
    if note:
        fig.text(left, y, note, ha="left", va="top", fontsize=15, color=INK2)


def title(ax, main: str, sub: str | None = None) -> None:
    ax.set_title(main, loc="left", pad=46 if sub else 18)
    if sub:
        ax.text(0, 1.035, sub, transform=ax.transAxes, fontsize=18, color=INK2, va="bottom")


def save(fig, out: Path, stem: str) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    paths = [out / f"{stem}.png", out / f"{stem}.svg"]
    fig.savefig(paths[0], dpi=150, bbox_inches="tight")
    fig.savefig(paths[1], bbox_inches="tight")
    plt.close(fig)
    return paths


def fmt_ms(v: float) -> str:
    if v != v:
        return "n/a"
    return f"{v / 1000:.2f} s" if v >= 1000 else f"{v:.0f} ms"


def fmt_usd(v: float) -> str:
    if v != v:
        return "n/a"
    return f"${v:.4f}" if v < 0.1 else f"${v:.3f}"


def _ink_for(hex_color: str) -> str:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return INK if lum > 0.55 else "#ffffff"


# ----- charts ----------------------------------------------------------------------------------
def chart_latency(groups: dict[str, list[dict]], out: Path, cohort: Cohort) -> list[Path]:
    attempted = groups
    groups = {
        c: [r for r in rs if r["success"] and r.get("total_latency_ms") is not None]
        for c, rs in groups.items()
    }
    conds = [c for c in ("A", "B", "C cold", "C warm") if groups[c]]
    fig, ax = plt.subplots(figsize=FIGSIZE)
    meds = [median([r["total_latency_ms"] for r in groups[c]]) for c in conds]
    positive = [m for m in meds if m > 0]
    log = bool(positive) and max(positive) / max(min(positive), 1e-9) >= 20
    xs = list(range(len(conds)))
    for x, c, m in zip(xs, conds, meds, strict=True):
        vals = [r["total_latency_ms"] for r in groups[c]]
        color = ARM_COLOR[COND_ARM[c]]
        ax.bar(
            x,
            m,
            width=0.62,
            color=color,
            hatch="//" if c == "C cold" else None,
            edgecolor=SURFACE,
            linewidth=2,
            zorder=2,
        )
        if len(vals) > 1:
            q1, q3 = quantile(vals, 0.25), quantile(vals, 0.75)
            ax.errorbar(
                x, m, yerr=[[m - q1], [q3 - m]], fmt="none", ecolor=INK, elinewidth=2.5, capsize=10, zorder=3
            )
            rng = random.Random(x)
            ax.scatter(
                [x + rng.uniform(-0.2, 0.2) for _ in vals],
                vals,
                s=40,
                color=INK,
                alpha=0.35,
                zorder=4,
                linewidths=0,
            )
        top = quantile(vals, 0.75) if len(vals) > 1 else m
        ax.text(
            x,
            top * (1.25 if log else 1) + (0 if log else max(meds) * 0.03),  # just above the IQR whisker
            fmt_ms(m),
            ha="center",
            va="bottom",
            fontsize=24,
            weight="bold",
            color=INK,
            zorder=6,
            path_effects=[patheffects.withStroke(linewidth=6, foreground=SURFACE)],
        )
    ax.set_xticks(xs, [COND_LABEL[c].replace("  ", "\n", 1).split(" (")[0] for c in conds])
    if log:
        ax.set_yscale("log")
        ax.set_ylabel("Median end-to-end latency, ms (log scale)")
    else:
        ax.set_ylabel("Median end-to-end latency, ms")
        # leave room above the highest dot or whisker for the value label
        highest = max([r["total_latency_ms"] for c in conds for r in groups[c]] + meds + [1])
        ax.set_ylim(0, highest * 1.22)
    ax.yaxis.grid(True, color=GRID, linewidth=1)
    ax.set_axisbelow(True)
    sub = (
        "Median and interquartile range · each dot is a successful attempt"
        if any(len(groups[c]) > 1 for c in conds)
        else "Median per task"
    )
    # No speed-up claim on simulated charts: the mock model answers in ~20 ms, so the ratio says nothing
    # about Handiwork and is the one line someone could screenshot out of context.
    if cohort.provider != "mock" and "A" in conds and "C warm" in conds and meds[conds.index("C warm")] > 0:

        def key(r):
            return r.get("session"), r["task_id"], r.get("trial")

        baseline = {key(r): r["total_latency_ms"] for r in groups["A"] if r["run_index"] == 2}
        ratios = [
            baseline[key(r)] / r["total_latency_ms"]
            for r in groups["C warm"]
            if key(r) in baseline and r["total_latency_ms"] > 0
        ]
        if ratios:
            sub = f"Warm replay {median(ratios):.1f}x faster than pure vision ({len(ratios)} pairs)"
    title(ax, "Core elapsed time for successful attempts", sub)
    stamp(
        fig,
        cohort,
        "Completed / attempted   "
        + "   ".join(
            f"{c} {len(groups[c])}/{len(attempted[c])}"
            for c in attempted
            if c in ("A", "B", "C cold", "C warm")
        ),
    )
    return save(fig, out, "1_latency")


def chart_pareto(
    rows: list[dict], meta: dict, out: Path, cohort: Cohort, ref_price: tuple[float, float] | None
) -> list[Path]:
    main = [r for r in rows if purpose(r, meta) == "main"]

    def cell(r):
        return (r.get("session"), r["task_id"], r.get("trial"), r["run_index"], r.get("drift_type"))

    grids = [{cell(r) for r in main if r["arm"] == a} for a in {r["arm"] for r in main}]
    common = set.intersection(*grids) if grids else set()
    main = [r for r in main if cell(r) in common]
    free = cohort.provider in {"local", "mock"}
    if (ref_price is None and free) or any(not math.isfinite(row_cost(r, ref_price)) for r in main):
        fig, ax = plt.subplots(figsize=FIGSIZE)
        for index, arm in enumerate((ARM_A, ARM_B, ARM_C)):
            group = [r for r in main if r["arm"] == arm]
            if not group:
                continue
            summary = summarize(group, None, meta)
            tokens = summary["input_tokens_mean"] + summary["output_tokens_mean"]
            if math.isfinite(tokens):
                y = summary["success_rate"] * 100
                ax.scatter(tokens, y, color=ARM_COLOR[arm], s=240)
                ax.annotate(
                    f"{ARM_LABEL[arm]}\n{tokens:,.0f} tokens",
                    (tokens, y),
                    xytext=(0, -28 - index * 26),
                    textcoords="offset points",
                    ha="center",
                    va="top",
                    fontsize=15,
                    color=ARM_COLOR[arm],
                )
        ax.margins(x=0.25)
        ax.set_ylim(0, 115)
        ax.set_xlabel("Mean input and output tokens per attempt")
        ax.set_ylabel("Verified success, %")
        title(
            ax,
            "Success and model usage",
            "Free provider" if cohort.provider in {"local", "mock"} else "Incomplete pricing",
        )
        stamp(fig, cohort)
        return save(fig, out, "2_pareto")
    fig, ax = plt.subplots(figsize=FIGSIZE)
    pts = []
    for arm in (ARM_A, ARM_B, ARM_C):
        rs = [r for r in main if r["arm"] == arm]
        if not rs:
            continue
        s = summarize(rs, ref_price, meta)
        pts.append((arm, s))
        x, y = s["cost_mean_usd"], s["success_rate"] * 100
        lo, hi = (v * 100 for v in s["success_ci"])
        clo, chi = s["cost_ci_usd"]
        if s["n"] > 1:
            ax.errorbar(
                x,
                y,
                yerr=[[max(0.0, y - lo)], [max(0.0, hi - y)]],
                xerr=None if clo != clo else [[max(0.0, x - clo)], [max(0.0, chi - x)]],
                fmt="none",
                ecolor=ARM_COLOR[arm],
                elinewidth=3,
                capsize=8,
                alpha=0.8,
                zorder=2,
            )
        ax.scatter([x], [y], s=520, color=ARM_COLOR[arm], edgecolor=SURFACE, linewidth=3, zorder=3)
    # direct labels: alternate below / above the points in cost order so neighbours never collide
    for rank, (arm, s) in enumerate(sorted(pts, key=lambda p: p[1]["cost_mean_usd"])):
        x, y = s["cost_mean_usd"], s["success_rate"] * 100
        below = rank % 2 == 0
        ax.annotate(
            f"{ARM_LABEL[arm]}\n{y:.0f}% at {fmt_usd(x)}",
            (x, y),
            xytext=(0, -30 if below else 30),
            textcoords="offset points",
            fontsize=20,
            color=INK,
            weight="bold",
            ha="center",
            va="top" if below else "bottom",
            linespacing=1.15,
            path_effects=[patheffects.withStroke(linewidth=6, foreground=SURFACE)],
            zorder=5,
        )
    # Pareto frontier: points not dominated (cheaper or equal and at least as successful)
    front = [
        p
        for p in pts
        if not any(
            (q[1]["cost_mean_usd"] <= p[1]["cost_mean_usd"] and q[1]["success_rate"] >= p[1]["success_rate"])
            and (q[1]["cost_mean_usd"] < p[1]["cost_mean_usd"] or q[1]["success_rate"] > p[1]["success_rate"])
            for q in pts
        )
    ]
    front.sort(key=lambda p: p[1]["cost_mean_usd"])
    if len(front) > 1:
        ax.plot(
            [p[1]["cost_mean_usd"] for p in front],
            [p[1]["success_rate"] * 100 for p in front],
            color=INK2,
            linewidth=2,
            zorder=1,
        )
    xmax = max([p[1]["cost_mean_usd"] for p in pts] + [1e-6])
    ax.set_xlim(-xmax * 0.25, xmax * 1.35)
    ax.set_ylim(-5, 128)
    ax.set_yticks([0, 25, 50, 75, 100])
    ax.yaxis.grid(True, color=GRID, linewidth=1)
    ax.set_axisbelow(True)
    ax.set_ylabel("Task success rate, %")
    if ref_price is not None:
        ax.set_xlabel(
            f"Cost per task, USD, from token counts at ${ref_price[0]:g} / ${ref_price[1]:g} per M "
            "in / out (reference estimate)"
        )
    else:
        ax.set_xlabel("Mean cost per task, USD (as reported by the core)")
    ax.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: fmt_usd(v) if v >= 0 else ""))
    title(
        ax,
        "Success rate vs cost per task",
        "Matched task and drift cells from runs 1–3. Whiskers show 95% task-bootstrap intervals.",
    )
    stamp(fig, cohort, f"n = {', '.join(f'{ARM_LABEL[a].split()[0]}: {s["n"]}' for a, s in pts)}")
    return save(fig, out, "2_pareto")


def chart_drift(rec: dict[str, dict], out: Path, cohort: Cohort) -> list[Path]:
    drifts = [d for d in DRIFTS if rec[d]["n"] > 0] or DRIFTS
    fig, ax = plt.subplots(figsize=FIGSIZE)
    ys = list(range(len(drifts)))[::-1]
    for y, d in zip(ys, drifts, strict=True):
        left = 0.0
        for key, _, color in OUTCOMES:
            share = rec[d]["share"].get(key, 0.0)
            share = 0.0 if share != share else share * 100
            if share <= 0:
                continue
            ax.barh(
                y,
                share,
                left=left,
                height=0.66,
                color=color,
                edgecolor=SURFACE,
                linewidth=2,
                hatch="xx" if key == "failed" else None,
                zorder=2,
            )
            if share >= 7:
                ax.text(
                    left + share / 2,
                    y,
                    f"{share:.0f}%",
                    ha="center",
                    va="center",
                    fontsize=19,
                    weight="bold",
                    color=_ink_for(color),
                )
            left += share
        good = (
            sum(rec[d]["share"].get(k, 0) for k in ("no_call", "healed_clean"))
            if rec[d]["n"]
            else float("nan")
        )
        ax.text(
            101.5,
            y,
            f"{good * 100:.0f}% need no\nextra calls, n={rec[d]['n']}" if rec[d]["n"] else "no runs",
            va="center",
            fontsize=15,
            color=INK2,
        )
    ax.set_yticks(ys, [DRIFT_LABEL[d] for d in drifts])
    ax.set_xlim(0, 100)
    ax.set_xticks([0, 25, 50, 75, 100], ["0%", "25%", "50%", "75%", "100%"])
    ax.xaxis.grid(True, color=GRID, linewidth=1)
    ax.set_axisbelow(True)
    ax.spines["left"].set_visible(False)
    ax.tick_params(axis="y", length=0)
    handles = [
        matplotlib.patches.Patch(
            facecolor=c, edgecolor=SURFACE, hatch="xx" if k == "failed" else None, label=lab
        )
        for k, lab, c in OUTCOMES
    ]
    ax.legend(
        handles=handles,
        loc="upper center",
        bbox_to_anchor=(0.5, -0.1),
        ncol=3,
        frameon=False,
        fontsize=16,
        handlelength=1.4,
    )
    title(
        ax,
        "How compiled skills recover from UI drift",
        "Arm C run 3 (all selector signals, healing on). Clean = the patched skill replays the drifted UI "
        "again with no new calls",
    )
    stamp(fig, cohort)
    return save(fig, out, "3_drift_recovery")


def chart_heatmap(data: dict[bool, dict], out: Path, cohort: Cohort) -> list[Path]:
    fig, axes = plt.subplots(1, 2, figsize=(14.5, 7.8), sharey=True)
    cmap = LinearSegmentedColormap.from_list("blue_seq", SEQ_RAMP)
    for ax, heal in zip(axes, (False, True), strict=True):
        cells = data[heal]
        for i, d in enumerate(DRIFTS):
            for j, s in enumerate(SIGNAL_SETS):
                c = cells.get((d, s))
                if not c or c["n"] == 0:
                    ax.add_patch(
                        matplotlib.patches.Rectangle(
                            (j - 0.5, i - 0.5),
                            1,
                            1,
                            facecolor="#f1f1ef",
                            edgecolor=SURFACE,
                            linewidth=3,
                            hatch="...",
                        )
                    )
                    ax.text(j, i, "not run", ha="center", va="center", fontsize=14, color=INK2)
                    continue
                rate = c["k"] / c["n"]
                color = matplotlib.colors.to_hex(cmap(rate))
                ax.add_patch(
                    matplotlib.patches.Rectangle(
                        (j - 0.5, i - 0.5), 1, 1, facecolor=color, edgecolor=SURFACE, linewidth=3
                    )
                )
                n_silent = c.get("silent", 0)
                ink = _ink_for(color)
                ax.text(
                    j,
                    i - (0.17 if n_silent else 0.08),
                    f"{rate * 100:.0f}%",
                    ha="center",
                    va="center",
                    fontsize=22,
                    weight="bold",
                    color=ink,
                )
                if n_silent:
                    ax.text(
                        j,
                        i + 0.1,
                        f"{n_silent} silent",
                        ha="center",
                        va="center",
                        fontsize=15,
                        weight="bold",
                        color=ink,
                    )
                ax.text(
                    j,
                    i + (0.32 if n_silent else 0.27),
                    f"n={c['n']}",
                    ha="center",
                    va="center",
                    fontsize=13,
                    color=ink,
                )
        ax.set_xlim(-0.5, len(SIGNAL_SETS) - 0.5)
        ax.set_ylim(len(DRIFTS) - 0.5, -0.5)
        ax.set_xticks(range(len(SIGNAL_SETS)), [SIGNAL_LABEL[s] for s in SIGNAL_SETS], fontsize=16)
        ax.set_yticks(range(len(DRIFTS)), [DRIFT_LABEL[d] for d in DRIFTS])
        ax.tick_params(length=0)
        for sp in ax.spines.values():
            sp.set_visible(False)
        ax.set_title("With healing" if heal else "Without healing", fontsize=22, loc="left", pad=12)
    sm = matplotlib.cm.ScalarMappable(cmap=cmap, norm=matplotlib.colors.Normalize(0, 100))
    cb = fig.colorbar(sm, ax=axes, fraction=0.025, pad=0.02)
    cb.set_label("Task success, %")
    cb.outline.set_visible(False)
    fig.text(
        0.06,
        1.035,
        "Replay success by selector policy",
        ha="left",
        va="bottom",
        fontsize=28,
        weight="bold",
    )
    fig.text(
        0.06,
        0.985,
        "Arm C run 3 success rate by drift type and the signals the skill runner may use",
        fontsize=18,
        color=INK2,
        va="bottom",
    )
    stamp(fig, cohort)
    return save(fig, out, "4_selector_heatmap")


def silent_totals(rows: list[dict], meta: dict) -> dict[str, Any]:
    known = [r for r in rows if agent_ok(r, meta) is not None]
    out: dict[str, Any] = {
        "rows": len(rows),
        "rows_with_agent_ok": len(known),
        "silent_failures": sum(silent(r, meta) for r in rows),
        "failures": sum(not r["success"] for r in rows),
        "by_arm": {},
        "by_purpose": {},
    }
    for arm in (ARM_A, ARM_B, ARM_C):
        rs = [r for r in rows if r["arm"] == arm]
        out["by_arm"][arm] = {"rows": len(rs), "silent_failures": sum(silent(r, meta) for r in rs)}
    for p in ("main", "ablation", "verify"):
        rs = [r for r in rows if purpose(r, meta) == p]
        out["by_purpose"][p] = {"rows": len(rs), "silent_failures": sum(silent(r, meta) for r in rs)}
    return out


def chart_silent(
    heat: dict[bool, dict], rows: list[dict], meta: dict, out: Path, cohort: Cohort
) -> list[Path]:
    """Silent-failure rate by selector-signal set, without and with healing (arm C run 3)."""
    fig, ax = plt.subplots(figsize=FIGSIZE)
    series = [(False, "Without healing", "#86b6ef"), (True, "With healing", "#256abf")]
    width = 0.36
    any_data = False
    top = 0.0
    total_silent = 0
    for k, (heal, label, color) in enumerate(series):
        for j, sig in enumerate(SIGNAL_SETS):
            cells = [c for (d, s), c in heat[heal].items() if s == sig]
            n = sum(c["known"] for c in cells)
            x = j + (k - 0.5) * width
            if n == 0:
                ax.text(x, 1, "not run", ha="center", va="bottom", fontsize=14, color=INK2, rotation=90)
                continue
            any_data = True
            sil = sum(c.get("silent", 0) for c in cells)
            total_silent += sil
            rate = 100 * sil / n
            top = max(top, rate)
            ax.bar(
                x,
                rate,
                width=width * 0.94,
                color=color,
                edgecolor=SURFACE,
                linewidth=2,
                zorder=2,
                label=label if j == 0 else None,
            )
            ax.text(
                x,
                rate + 1,
                f"{rate:.0f}%\n{sil}/{n}",
                ha="center",
                va="bottom",
                fontsize=16,
                color=INK,
                linespacing=1.1,
            )
    ax.set_xticks(range(len(SIGNAL_SETS)), [SIGNAL_LABEL[s] for s in SIGNAL_SETS])
    ax.set_ylim(0, max(25.0, top * 1.35))
    ax.set_ylabel("Silent failures, % of runs")
    ax.yaxis.grid(True, color=GRID, linewidth=1)
    ax.set_axisbelow(True)
    if any_data:
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.16), ncol=2, frameon=False, fontsize=18)
    all_silent = sum(silent(r, meta) for r in rows)
    if not any_data:
        sub = "No arm C run 3 rows to show"
    elif total_silent == 0:
        sub = "No silent failures among the plotted ablations with known verdicts"
    else:
        sub = "Arm C run 3: the agent reported success but the app's end state was wrong"
    title(ax, "When the agent says done but is wrong", sub)
    stamp(fig, cohort, f"silent failures across all {len(rows)} rows (every arm and run): {all_silent}")
    return save(fig, out, "5_silent_failures")


# ----- tables ----------------------------------------------------------------------------------
def pct(v: float) -> str:
    return "n/a" if v != v else f"{v * 100:.0f}%"


def main_table(groups: dict[str, list[dict]], ref_price, meta: dict) -> list[dict]:
    out = []
    for c in ("A", "B", "C cold", "C warm", "A drifted", "B drifted", "C drifted", "C verify"):
        if groups[c]:
            out.append({"condition": c, "label": COND_LABEL[c], **summarize(groups[c], ref_price, meta)})
    return out


def silent_text(n_silent: int, n: int) -> str:
    return f"{n_silent} ({pct(n_silent / n) if n else 'n/a'})"


def markdown(table: list[dict], rec: dict, heat: dict, mode: Cohort, ref_price) -> str:
    lines = [
        f"> **{mode.caption}**",
        "",
        "Success intervals resample task blocks. Latencies are medians in milliseconds.",
        "",
    ]
    cost_note = (
        f" (from token counts at ${ref_price[0]:g}/${ref_price[1]:g} per M tokens)" if ref_price else ""
    )
    lines += [
        "## Results by arm",
        "",
        "| Condition | n | Success [95% CI] | Silent failures | Duplicate actions | Success latency [IQR] | "
        "Without preview | Failure latency | VLM calls | "
        f"Input tok | Output tok | Cost/task{cost_note} |",
        "|---|" + "---:|" * 11,
    ]
    for t in table:
        lo, hi = t["success_ci"]
        lines.append(
            f"| {t['label']} | {t['n']} | {pct(t['success_rate'])} [{pct(lo)}, {pct(hi)}] | "
            f"{silent_text(t['silent_failures'], t['agent_ok_known'])} | "
            f"{t['duplicate_actions'] if t['duplicate_actions'] is not None else 'n/a'} | "
            f"{t['latency_median_ms']:.0f} ms [{t['latency_q1_ms']:.0f}, {t['latency_q3_ms']:.0f}] | "
            f"{fmt_ms(t['latency_without_preview_ms'])} | {fmt_ms(t['failure_latency_ms'])} | "
            f"{t['vlm_calls_mean']:.2f} | {t['input_tokens_mean']:.0f} | {t['output_tokens_mean']:.0f} | "
            f"{fmt_usd(t['cost_mean_usd'])} |"
        )
    lines += [
        "",
        "## Drift recovery (arm C run 3, all signals, healing on)",
        "",
        "| Drift | n | " + " | ".join(lab for _, lab, _ in OUTCOMES) + " |",
        "|---|---:|" + "---:|" * len(OUTCOMES),
    ]
    lines.insert(
        lines.index("## Results by arm") + 1,
        "\nA *silent failure* is a run where the agent reported success (`agent_ok`) but the app's end "
        "state failed verification. Duplicate actions counts measured runs with the expected final state "
        "and multiple submissions. n/a means no submission count was available.",
    )
    for d in DRIFTS:
        r = rec[d]
        lines.append(
            f"| {DRIFT_LABEL[d]} | {r['n']} | "
            + " | ".join(f"{r['counts'][k]} ({pct(r['share'][k])})" for k, _, _ in OUTCOMES)
            + " |"
        )
    for heal in (False, True):
        lines += [
            "",
            "## Selector ablation, success rate and silent failures "
            f"({'with' if heal else 'without'} healing)",
            "",
            "| Drift | " + " | ".join(SIGNAL_LABEL[s].replace("\n", " ") for s in SIGNAL_SETS) + " |",
            "|---|" + "---:|" * len(SIGNAL_SETS),
        ]
        for d in DRIFTS:
            cells = []
            for s in SIGNAL_SETS:
                c = heat[heal].get((d, s))
                cells.append(
                    "not run"
                    if not c
                    else f"{pct(c['k'] / c['n'])} ({c['k']}/{c['n']}), {c.get('silent', 0)} silent"
                    f" · {dict(c['resolved_by'])}"
                )
            lines.append(f"| {DRIFT_LABEL[d]} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "## Limits of the drift suite",
        "",
        "The five controlled apps preserve familiar words in renamed controls. "
        "The scripted model knows the action order and dialog buttons. Position and visual anchors can "
        "survive renames. These conditions limit generalization to other apps.",
        "",
    ]
    return "\n".join(lines) + "\n"


def latex(table: list[dict], mode: Cohort) -> str:
    def esc(s: str) -> str:
        return s.replace("&", r"\&").replace("%", r"\%").replace("$", r"\$").replace("_", r"\_")

    rows = []
    for t in table:
        lo, hi = t["success_ci"]
        rows.append(
            f"{esc(t['label'])} & {t['n']} & {esc(pct(t['success_rate']))} "
            f"[{esc(pct(lo))}, {esc(pct(hi))}] & "
            f"{esc(silent_text(t['silent_failures'], t['agent_ok_known']))} & "
            f"{t['duplicate_actions'] if t['duplicate_actions'] is not None else 'n/a'} & "
            f"{t['latency_median_ms']:.0f} & {t['vlm_calls_mean']:.2f} & "
            f"{t['input_tokens_mean']:.0f} & {t['output_tokens_mean']:.0f} & "
            f"{esc(fmt_usd(t['cost_mean_usd']))} & {t['latency_without_preview_ms']:.0f} \\\\"
        )
    cap = esc(mode.caption)
    return "\n".join(
        [
            "% generated by eval-bench/analyze.py; needs \\usepackage{booktabs}",
            "\\begin{table}[t]",
            "\\centering",
            "\\small",
            "\\begin{tabular}{lrrrrrrrrrr}",
            "\\toprule",
            "Condition & $n$ & Success [95\\% CI] & Silent fail. & Duplicate actions & "
            "Latency (ms) & VLM calls & In tok & "
            "Out tok & Cost/task & Excl. preview (ms) \\\\",
            "\\midrule",
            *rows,
            "\\bottomrule",
            "\\end{tabular}",
            f"\\caption{{{cap} Latency is median core elapsed time among successful attempts. "
            "A silent failure is a run the agent reported as successful whose end state was wrong.}}",
            "\\label{tab:handiwork-results}",
            "\\end{table}",
            "",
        ]
    )


# ----- main ------------------------------------------------------------------------------------
def run(args: argparse.Namespace) -> dict[str, Any]:
    rows, meta, checks, cohort = load(
        Path(args.rows), Path(args.meta), Path(args.heal_checks), args.mode, args.session, args.provider
    )
    out = Path(args.out)
    all_rows = rows
    exclusions = Counter(r.get("outcome") for r in rows if r.get("outcome", "attempt") != "attempt")
    rows = [r for r in rows if r.get("outcome", "attempt") == "attempt"]
    ref_price = tuple(map(float, args.reference_price.split(","))) if args.reference_price else None
    groups = condition_groups(rows, meta)
    rec = drift_recovery(rows, meta, verify_links(rows, checks))
    heat = heatmap_data(rows, meta)
    table = main_table(groups, None, meta)
    charts = []
    charts += chart_latency(groups, out, cohort)
    charts += chart_pareto(rows, meta, out, cohort, ref_price)
    charts += chart_drift(rec, out, cohort)
    charts += chart_heatmap(heat, out, cohort)
    charts += chart_silent(heat, rows, meta, out, cohort)
    report = markdown(table, rec, heat, cohort, None)
    if exclusions:
        report += "\n## Attempts excluded from performance comparisons\n\n"
        report += "\n".join(f"- {reason}: {count}" for reason, count in sorted(exclusions.items())) + "\n"
    report += "\n## Attempts by task\n\n| Task | " + " | ".join(t["condition"] for t in table) + " |\n"
    report += "|---|" + "---:|" * len(table) + "\n"
    for task in sorted({r["task_id"] for r in all_rows}):
        report += "| " + task + " | " + " | ".join(str(t["per_task"].get(task, 0)) for t in table) + " |\n"
    (out / "results_table.md").write_text(report)
    (out / "results_table.tex").write_text(latex(table, cohort))
    summary = {
        "mode": cohort.mode,
        "provider": cohort.provider,
        "model": cohort.model,
        "rows": len(all_rows),
        "outcomes_excluded": dict(exclusions),
        "reference_price": ref_price,
        "table": table,
        "drift_recovery": rec,
        "heatmap": {
            ("heal" if h else "no_heal"): {f"{d}|{'+'.join(s)}": v for (d, s), v in cells.items()}
            for h, cells in heat.items()
        },
        "silent_failures": silent_totals(rows, meta),
        "charts": [str(p) for p in charts],
    }
    # JSON has no NaN literal. Preserve unknown measurements as null for downstream readers.
    summary = json.loads(json.dumps(summary), parse_constant=lambda _: None)
    (out / "summary.json").write_text(json.dumps(summary, indent=1, allow_nan=False))
    return summary


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Charts and tables from results/runs.jsonl")
    ap.add_argument(
        "--results-dir",
        help="shortcut: read DIR/runs.jsonl, DIR/runs_meta.jsonl, DIR/heal_checks.jsonl and write DIR/report "
        "(explicit --rows/--meta/--heal-checks/--out still win)",
    )
    ap.add_argument("--rows")
    ap.add_argument("--meta")
    ap.add_argument("--heal-checks")
    ap.add_argument("--out")
    ap.add_argument("--provider", choices=("mock", "local", "anthropic", "openai"))
    ap.add_argument("--mode", choices=("sim", "real"), help="report only rows of this mode")
    ap.add_argument("--session", help="only rows from this runner session (needs runs_meta.jsonl)")
    ap.add_argument(
        "--reference-price",
        default=None,
        help="Optional reference input,output USD per million tokens for a separate estimated-cost chart",
    )
    args = ap.parse_args(argv)
    base = Path(args.results_dir) if args.results_dir else RESULTS_DIR
    args.rows = args.rows or str(base / "runs.jsonl")
    args.meta = args.meta or str(base / "runs_meta.jsonl")
    args.heal_checks = args.heal_checks or str(base / "heal_checks.jsonl")
    args.out = args.out or str(base / "report" if args.results_dir else REPORT_DIR)
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        summary = run(args)
    except MixedModesError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"{summary['rows']} {summary['mode']} rows -> {args.out}")
    for p in summary["charts"]:
        print(f"  {p}")
    print(f"  {Path(args.out) / 'results_table.md'}\n  {Path(args.out) / 'results_table.tex'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
