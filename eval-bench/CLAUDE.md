# eval-bench — Agentic AI Controlled Ablation Harness

## Research Question
How much do (1) Hybrid AX+SoM Grounding and (2) Procedural Skill Compilation with VLM Self-Healing improve desktop agent latency, token cost, and robustness under UI drift compared to Pure-Screenshot VLM baselines?

A second, narrower question that prior work has not measured: **which selector signal survives which kind of drift?** Heal rate by drift type (moved / renamed / popup) against the signals the skill runner is allowed to use (accessibility selector, image fingerprint, relative position).

## Experimental Conditions (3 Arms)
1. `arm_a_pure_vlm`: Full-window screenshots only; VLM outputs raw `(x, y)` coordinates on every step.
2. `arm_b_hybrid_ax_vlm`: Pruned macOS AX tree + SoM-annotated screenshot + high-res cursor crop.
3. `arm_c_compiled_self_heal`: First run compiles deterministic skill from Arm B; subsequent runs execute via AX/anchor selectors (0 tokens) with automatic VLM self-healing on UI drift.

## Benchmark Suite (`/eval-bench/tasks/`)
15 reproducible desktop tasks across 3 categories (5 each), one YAML file per task:
- **Structured Native Apps** (Finder, Preview, System Settings, Notes, Calendar).
- **Dense Creative/Dev UIs** (VS Code, Cursor, Chrome DevTools, Figma web / local canvas).
- **UI-Drift Stress Suite**: 5 controlled mock web apps in `/eval-bench/drift_sandboxes/` where button positions, labels, and modal popups programmatically mutate between Run 1 (compile) and Run 2 (replay) to measure **Self-Healing Recovery Rate** reproducibly.

Safety rule for native and dense tasks: a task may only read, navigate, or create things inside `eval-bench/tmp/`. It must not change system settings, delete or modify the user's files, notes or calendar, or send anything. Every task states how to undo itself.

## Metrics Logged (`results/runs.jsonl`)
One JSON object per line, shaped by `eval_row` in `shared/schemas/run.schema.json`:
- `task_id`, `arm`, `run_index` (1 = cold, 2 = repeat, 3 = drifted UI)
- `success` (bool verified by deterministic postcondition check)
- `click_error_px` (Euclidean distance to ground-truth target center)
- `total_latency_ms`, `vlm_calls`, `input_tokens`, `output_tokens`, `estimated_cost_usd`
- `healed_automatically` (bool)
- plus `drift_type`, `selector_signals`, `trial`, `model`, `mode`

## Reporting (`eval-bench/analyze.py`)
Generates publication-ready PNG/SVG charts and a Markdown LaTeX-ready results table:
1. Bar chart: Median End-to-End Latency (Arm A vs. Arm B vs. Arm C Cold vs. Arm C Warm).
2. Pareto scatter plot: Task Success Rate vs. Cost per Task (USD) across Arms.
3. UI-Drift Recovery breakdown: Percentage of mutated tasks healed in <= 1 VLM call and re-compiled cleanly.
4. Heat map: success rate by drift type (rows) and selector-signal set (columns), with and without healing.

Charts must be readable on a projector: large fonts, one message per chart, direct labels instead of a distant legend where possible, a colorblind-safe palette, medians with a visible spread (interquartile range or bootstrap interval) whenever there is more than one trial. `analyze.py` refuses to mix `mode: "sim"` rows with `mode: "real"` rows and stamps every simulated chart with a visible "SIMULATED" watermark.

## Integration Requirements (the contract with agent-core)
`shared/schemas/run.schema.json` defines `POST /api/run` and the result row; `shared/schemas/ipc.schema.json` defines the daemon protocol. Examples are in `shared/schemas/fixtures/`. Do not edit anything under `shared/`; if a field is missing, write it in `eval-bench/SCHEMA_REQUESTS.md` and mention it in your report.

### Drift sandboxes (`drift_sandboxes/`)
- Five self-contained HTML/JS apps (no CDN, no build step) mimicking realistic workflows: settings panel, data table exporter, modal form, toolbar editor, multi-step wizard. Each needs a task of 3 to 5 steps with at least one text field.
- Served by `drift_sandboxes/server.py` on `127.0.0.1:18431`.
- Query parameters: `?drift=none|moved|renamed|renamed_id|popup|combined` (`drift=1` is an alias for `combined`) and `&run=<id>`.
  - `moved`: target controls change position (reorder, different panel side), labels unchanged.
  - `renamed`: labels change slightly ("Export" -> "Export data"); positions and DOM ids unchanged.
  - `renamed_id`: the same label change, and the DOM ids change too, so neither the accessible name nor the identifier matches.
  - `popup`: an unexpected confirmation or cookie-style dialog blocks the flow until dismissed.
  - `combined`: all of the above.
- Every interactive element has a stable DOM `id` (except in `renamed_id`), an accessible name, and a real semantic element (`<button>`, `<input>`, `<select>`) so the browser exposes it in the accessibility tree.
- **Success beacon.** When the task's end state is reached, the page POSTs to `/beacon` with the run id and the final state (for example the chosen export format and file name). The runner reads `GET /state?run=<id>` to decide `success`. Success is never taken from the agent's own claim.
- **Ground truth.** Each page also reports, to `/layout`, the bounding boxes of its target elements in viewport coordinates, so the runner can compute `click_error_px` after converting with the window frame from the observation.
- Each sandbox has a machine-readable spec (`drift_sandboxes/<name>/spec.json`): the task prompt, its parameters, the ordered target element ids, and the expected final state. The HTML, the simulated daemon and the runner all read this one file.

### Simulated daemon (`sim/`)
A Python WebSocket client that speaks the daemon side of `ipc.schema.json` against a model of the sandbox apps, so the whole pipeline can run with no macOS permissions, no browser and no model key:
- Builds an `ax_tree_json` and a synthetic window image (drawn with Pillow: rectangles and labels) from a sandbox's `spec.json` and drift setting.
- Answers `observe_request`, auto-confirms `flight_path_preview` when `auto_confirm` is true, and applies `execute_step` to the model (a click inside an element's box activates it; typing fills the focused field), then acknowledges with `execution_result`.
- Reaching the expected final state marks success, through the same `/state` path the real pages use.
- Supports all drift types, so healing can be exercised end to end.

### Mock-model script
In sim mode the core runs its `mock` provider, which needs to be told how to solve each task. Before starting the core, the runner writes one script file covering every task, shaped by `shared/schemas/mock_script.schema.json` (example: `shared/schemas/fixtures/mock_script_example.json`), generated from each sandbox's `spec.json`, and passes its path to the core in `HANDIWORK_MOCK_SCRIPT` along with `HANDIWORK_VLM=mock` and a temporary `HANDIWORK_DB_PATH`. The mock stands in for a perfect model, so simulated success rates mean nothing; sim mode exists to prove the pipeline and the charts work.

### Runner (`runner.py`)
- `--mode sim` (simulated daemon + the core's `mock` provider) or `--mode real` (real daemon, real browser, real model).
- For each task and arm: run 1 (cold, `drift=none`), run 2 (repeat, `drift=none`), run 3 (drifted). For arm C, run 1 compiles, run 2 replays, run 3 replays against drift. `--trials N` repeats each cell.
- `--ablate-selectors` additionally runs arm C run 3 for each drift type under each `selector_signals` subset (`ax`; `ax,phash`; `ax,phash,relative_xy`; and `relative_xy` alone as the naive baseline), with and without `allow_heal`.
- Real mode opens the sandbox URL in the chosen browser (`--browser "Google Chrome"`), waits for the page to report ready, makes sure the window is frontmost, then calls `POST /api/run` on the core.
- `--budget-usd X` stops the run cleanly when cumulative `estimated_cost_usd` reaches X. Default 2.00. Print the running total.
- Appends to `results/runs.jsonl`; never overwrites. Each row validates against `eval_row`.
- Starts and stops the core and the simulated daemon itself in sim mode, so `make eval-sim` works from a clean checkout.

## Testing Requirements
- Unit tests for the sandbox server (beacon, state, layout), for each drift transform (the spec's targets are still reachable after each drift), for the simulated daemon's state machine, for row validation against the schema, and for `analyze.py` on a small fixture `runs.jsonl` (charts are written, the table has the right numbers, mixing sim and real rows is refused).
- A dry-run test of the runner against a tiny in-test fake core that implements `/api/run` per the schema, so the harness is tested without agent-core present.
- No test may touch the network beyond localhost or need a key.
- Run with `make test-eval` from the repo root (`uv sync`, `uv run pytest -q`, `uv run ruff check`).
