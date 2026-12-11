# agent-core — Hybrid Grounding, Skill Compiler & Episodic Memory

## Stack
- Python 3.12 managed with `uv` (`pyproject.toml`). Dependencies are already installed in `.venv`; add one only if you truly need it.
- Core libs: `fastapi`, `uvicorn[standard]`, `pydantic>=2.9`, `httpx`, `pillow`, `imagehash`, `numpy`, `sqlite3`, `anthropic`, `openai`, `jsonschema`, `pytest`, `pytest-asyncio`, `ruff`.

## Directory Structure (`/agent-core/src/handiwork_core/`)
- `main.py` — FastAPI app, WebSocket hub (`/ws`), health check (`/health`), run API (`/api/run`), skill library REST API (`/api/skills`), memory inspector (`/api/memory`), debug dashboard (`/dashboard`).
- `vlm/router.py` — Unified async VLM client with **two-tier routing**:
  - **Tier 1 (Local Apple Silicon — Default for fast Hover-Ask & grounding)**: Connects to a local OpenAI-compatible `mlx_vlm.server` (default `http://127.0.0.1:8080/v1`).
  - **Tier 2 (Cloud Frontier — Escalation for complex multi-step planning & self-healing)**: Anthropic Claude or OpenAI vision endpoints when `confidence < 0.72`, `mode == "act"` on an unseen workflow, or local server is offline.
  - Every call returns strict telemetry: `{model_used, input_tokens, output_tokens, latency_ms, cost_usd}` for `eval-bench`.
- `grounding/hybrid_grounder.py` — The perception engine:
  1. **AX Fast-Path**: Filters `ax_tree_json` for interactive elements (`AXButton`, `AXMenuItem`, `AXMenuBarItem`, `AXTextField`, `AXTextArea`, `AXCheckBox`, `AXRadioButton`, `AXPopUpButton`, `AXLink`, `AXTab`). Assigns compact numeric IDs `[1]..[N]`.
  2. **Set-of-Marks (SoM) Overlay**: Uses `Pillow` to draw crisp, non-overlapping numbered tags `[1]..[N]` directly onto `window_b64` at each AX element's bounding box.
  3. **Hybrid Resolution**: Sends the SoM-annotated screenshot + high-res `crop_b64` + pruned AX table to the VLM. The VLM outputs structured JSON referencing either an `ax_id` (preferred, pixel-exact center) OR normalized `(x, y)` fallback for custom-rendered canvases (e.g., Blender/Figma/games with weak AX trees).
- `compiler/skill_schema.py` & `compiler/skill_compiler.py` — **Watch Once, Compile Forever**:
  - A **Compiled Skill** is a versioned DAG stored in SQLite (`skills` table). Its shape is `shared/schemas/skill.schema.json`; see `shared/schemas/fixtures/skill_example.json`.
  - **Compilation Pipeline**: Takes either (a) a user `Watch-Once` recording or (b) a successful VLM execution trace, strips redundant cursor jitter/dead clicks, parameterizes typed text fields, generates multi-signal selectors (`ax_selector` + `visual_anchor_phash` + `relative_window_xy`), and persists the skill.
- `compiler/skill_executor.py` — **Deterministic Runner + VLM Self-Healer**:
  1. On `user_invoke(mode="act")`, first runs semantic/FTS match against `skills` for the current `bundle_id`.
  2. If matched (score >= 0.80), resolves every step's `ax_selector` against the live `ax_tree_json` (0 tokens, < 20ms) and emits `flight_path_preview(source="compiled_skill")`.
  3. On user `Space` confirmation, runs steps sequentially.
  4. **Self-Healing Fallback**: If a step's target cannot be found (e.g., app update moved the button or an unexpected modal appeared), pauses deterministic playback, emits `cursor_halo_state("healing")`, captures a fresh SoM screenshot, asks the VLM to relocate that *single* step or dismiss the blocker, executes the recovery, **patches the compiled skill's selector in SQLite**, bumps `version`, and increments `stats.heals`.
- `memory/episodic_store.py` — **Per-App Episodic Memory Graph**:
  - SQLite + FTS5 tables: `episodes` (`id`, `bundle_id`, `window_context`, `task_summary`, `mistakes_or_quirks`, `resolution`, `ts`) and `user_habits` (`bundle_id`, `habit_key`, `habit_rule`, `confidence`, `last_seen`).
  - Before any `explain`, `guide`, or `act` prompt, retrieves top-3 relevant habits/episodes for `bundle_id` and injects them into the system prompt so tips are tailored to the user's real history.
  - After a task finishes (especially if preceded by high `frustration_score` or user corrections), asynchronously extracts a 1-sentence reusable habit into `user_habits`.

## Integration Requirements (the contract with the daemon and eval-bench)
`shared/schemas/` defines every message and API body: `ipc.schema.json`, `skill.schema.json`, `run.schema.json`, with examples in `shared/schemas/fixtures/`. Do not edit anything under `shared/`; if a field is missing, write it in `agent-core/SCHEMA_REQUESTS.md` and mention it in your report.

1. **Server.** `uv run python -m handiwork_core` starts it. Listen on `127.0.0.1:${HANDIWORK_PORT:-18420}`. The daemon connects to `/ws` as a client and may disconnect and reconnect at any time. One daemon at a time; a new connection replaces the old one. Validate every inbound envelope against the schema and answer bad ones with an `error` message instead of raising.
2. **Observations.** A `user_invoke` may carry an `observation`. Whenever the core needs a fresh look (after each executed step in a model loop, and before resolving a skill), send `observe_request` and await the `observation` whose `reply_to` matches, with a 5 second timeout.
3. **Coordinates.** Everything is global top-left points. To place a mark on `window_b64`: `px = (X - window_frame.x) * window_image_size.w / window_frame.w` (same for y). To turn a model's normalized `(nx, ny)` on the window image into points: `X = window_frame.x + nx * window_frame.w`. Windows can sit at negative x (a display to the left of the main one); never clamp to zero.
4. **Plans.** Before acting, send `flight_path_preview` and wait for `user_confirm_plan`. Set `auto_confirm` from the request's `autopilot`. If `approved` is false, stop and report. Then send `execute_step` messages one at a time, awaiting each `execution_result` (5 second ack timeout, hard rule 4). Send `confirmed: true` only when the user approved with `reason: "space"`.
5. **Risk.** Label every step `safe`, `caution` or `destructive`. Anything that deletes, sends, pays, overwrites, empties, formats, or runs `rm` is `destructive`. When unsure between two levels, pick the higher. A destructive step is never sent with `confirmed: true` under autopilot.
6. **`POST /api/run`** (`run.schema.json`: `run_request` -> `run_result`). This is how the benchmark drives the core:
   - `arm_a_pure_vlm`: each step, send the model only the full-window screenshot; it answers with an action and normalized `(x, y)`. No AX tree, no marks, no crop.
   - `arm_b_hybrid_ax_vlm`: each step, send the pruned AX table + SoM-annotated window + cursor crop; the model answers with an `ax_id` (preferred) or normalized `(x, y)`.
   - `arm_c_compiled_self_heal`: if a skill exists (`skill_id`, or looked up by `task_id`), replay it with zero model calls and heal on failure if `allow_heal`. If none exists, run like arm B and, on success, compile the trace into a skill and set `compiled: true`.
   - In arms A and B the model signals completion with a `done` flag; stop at `max_steps` regardless.
   - `telemetry.total_latency_ms` is wall clock for the whole request. `vlm_calls`, tokens and `cost_usd` are summed over every model call in the run.
7. **Selector resolution order and the ablation.** To find a step's target during replay, try in order, limited to the signals listed in `selector_signals`:
   - `ax`: match `ax_selector` against the live tree (role must match; then identifier, title, description, ancestors; `index` breaks ties). Record `resolved_by: "ax"`.
   - `phash`: take the 128x128 px region of the current window image around where `relative_window_xy` says the target should be, and around the best candidate positions nearby, and accept a position whose perceptual hash is within a small Hamming distance of `visual_anchor_phash`. Record `resolved_by: "phash"`.
   - `relative_xy`: click the stored fraction of the current window frame, with no verification. Record `resolved_by: "relative_xy"`.
   - If none succeeds or the step's `postcondition_ax_contains` fails afterward: heal with one model call (`resolved_by: "vlm"`, `source: "healed"`), then patch the skill.
8. **Unexpected dialogs.** If a step's target is missing and the tree now contains a sheet, dialog or alert that was not there at compile time, healing asks the model how to dismiss it first, then retries the original step.
9. **Storage.** SQLite at `${HANDIWORK_DB_PATH:-data/handiwork.db}`, created on demand. Tests use temporary files.
10. **Dashboard.** `/dashboard` is a single self-contained HTML page (no build step, no CDN) showing connection state, the latest AX tree, the skill library, recent runs with token and time savings, and episodic memory.

## Model Providers
Selected by `HANDIWORK_VLM`: `mock` | `local` | `anthropic` | `openai` | `auto` (local if reachable, else the first cloud provider with a key). Read keys from the environment (load `agent-core/.env` with `python-dotenv` at startup). Never log a key.

All providers implement one interface that takes text plus zero or more images and a JSON schema, and returns the parsed object plus telemetry.

**`mock` (required, no network).** A deterministic provider for tests and dry runs. Given the prompt and the AX table (arm B) it picks the element whose label best matches the task's next keyword; given only a screenshot (arm A) it returns a fixed plausible point. It reports fake but non-zero token counts and a small simulated latency so downstream math is exercised. It must be good enough to drive a simple multi-step task to completion against a simulated daemon.

**How the mock is told what to do.** eval-bench writes a script file shaped by `shared/schemas/mock_script.schema.json` (example: `shared/schemas/fixtures/mock_script_example.json`) and passes its path in `HANDIWORK_MOCK_SCRIPT`. Every provider call receives, next to the rendered prompt and images, a structured `context` (`task_id`, `arm`, `purpose` of `next_action` / `heal` / `explain` / `extract_habit`, the count of steps already completed, the full observation including the AX tree, and for heals the failing step). Real providers ignore `context`. The mock uses it:
- If any `dismiss` target is present in the tree, click it first; that does not advance the script.
- Otherwise take the next scripted step, find its target in the live tree (identifier, then title, then case-insensitive containment), and answer with the `ax_id` in arm B or the element's normalized center plus `click_noise_px` in arm A. After the last step, answer `done`.
- For a heal, locate the failing step's target the same way.
- With no script entry for a task, fall back to keyword matching between the prompt and element labels.

**`anthropic`.** Use the official `anthropic` SDK (`anthropic.AsyncAnthropic()`), model from `HANDIWORK_ANTHROPIC_MODEL`, default `claude-opus-5-5`. These shapes come from current documentation; do not substitute remembered ones:
```python
import anthropic

client = anthropic.AsyncAnthropic(max_retries=0)

response = await client.with_options(timeout=15.0).beta.messages.create(
    model="claude-opus-5-5",
    max_tokens=16000,
    betas=["server-side-fallback-2026-07-01"],
    fallbacks="default",
    system="...",
    messages=[{
        "role": "user",
        "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": window_b64}},
            {"type": "text", "text": "..."},
        ],
    }],
    output_config={
        "effort": "low",
        "format": {"type": "json_schema", "schema": ACTION_SCHEMA},
    },
)
if response.stop_reason == "refusal":
    ...  # treat as a failed grounding; do not read content
text = next(b.text for b in response.content if b.type == "text")
data = json.loads(text)
usage = response.usage  # .input_tokens, .output_tokens
```
- Do **not** send `temperature`, `top_p`, `top_k`, a `thinking` parameter, an assistant prefill, or a forced `tool_choice`; current models reject them with a 400.
- The JSON schema needs `"additionalProperties": false` and a `required` list on every object.
- Catch errors most specific first: `anthropic.RateLimitError`, `anthropic.APIStatusError`, `anthropic.APIConnectionError` (timeouts are a subclass). Turn each into a failed call with telemetry, not an unhandled exception.
- The `fallbacks` request shape has not been exercised from this repo yet. Isolate it in one function so it can be adjusted after the first live call.

**`openai`.** Use the official `openai` SDK (`AsyncOpenAI`), model from `HANDIWORK_OPENAI_MODEL` with **no default**. Read the installed package's own types and docstrings for the image-input and structured-output shapes instead of writing them from memory. Same 15 second timeout, same telemetry.

**`local`.** OpenAI-compatible endpoint at `LOCAL_VLM_URL`, model from `HANDIWORK_LOCAL_MODEL`, 8 second timeout. If unreachable, `auto` falls through to cloud.

**Prices** live in `src/handiwork_core/vlm/pricing.toml`, not in code. Seed it with (USD per million tokens, input / output, as of 2026-11-03): `claude-opus-5-5` 4.00 / 20.00, `claude-sonnet-5-5` 2.00 / 10.00, `claude-haiku-5-5` 0.10 / 0.50, `claude-fable-5-2` 8.00 / 40.00. Local and mock cost 0. An unknown model costs 0 and sets a `price_unknown` flag in telemetry rather than guessing.

## Testing Requirements
- Every module MUST have offline unit tests using recorded fixture payloads (`tests/fixtures/` containing sample macOS AX trees, synthetic PNG screenshots, and mocked VLM JSON responses). No test may touch the network or need a key.
- Specifically write deterministic tests for:
  1. SoM bounding-box rendering & coordinate projection accuracy, including a window at negative x and a 2x Retina image.
  2. Skill Compiler trace compression (removing redundant hover/undo steps) and text parameterization.
  3. Self-Healer trigger when an `ax_selector` is deliberately mutated ("simulated UI drift") and verifying the patched skill succeeds on replay with 0 VLM calls.
  4. Selector resolution under each `selector_signals` subset.
  5. Every example in `shared/schemas/fixtures/` validates and round-trips through the pydantic models; every message the core emits validates against `ipc.schema.json`.
  6. An end-to-end test with an in-process fake daemon (a WebSocket client that answers `observe_request` from a scripted UI model and acknowledges `execute_step`): all three arms of `/api/run` complete with the mock provider, and arm C's second run makes 0 model calls.
  7. Destructive steps are never auto-confirmed.
- Run with `make test-core` from the repo root (`uv sync`, `uv run pytest -q`, `uv run ruff check`).
