# Handiwork — Self-Compiling Living-Cursor OS Agent

## Mission
Handiwork is a macOS cursor agent that learns a task once and replays it locally:
1. **Sees structurally first**: Reads the live macOS Accessibility Tree (`AXUIElement`) under `(x, y)` continuously at 0 token cost, escalating to cropped + full-window `ScreenCaptureKit` vision only on trigger.
2. **Previews before acting ("Flight Path")**: Draws a numbered, click-through neon trajectory (`1 -> 2 -> 3`) over target UI elements before moving the cursor. `Space` executes; `Esc` or any physical mouse movement > 18 points immediately aborts.
3. **Compiles skills ("Watch Once, Compile Forever")**: Converts successful VLM traces into deterministic local DAG macros bound to AX selectors + visual anchor hashes. Replays with 0 tokens; wakes the VLM only as a self-healing fallback on UI drift, one step at a time.
4. **Remembers per-app habits**: Maintains a local SQLite episodic memory graph indexed by `(bundle_id, window_context, task_signature)`.

## Monorepo Layout (Strict Boundaries)
- `/macos-daemon` — Native Swift 6 (SwiftPM) menu bar agent (`LSUIElement`), AX observer, `ScreenCaptureKit` capture, click-through `NSPanel` Flight Path & Hover HUD, `CGEvent` executor, hardware kill-switch, frustration detector.
- `/agent-core` — Python 3.12 (`uv`), FastAPI + WebSocket IPC server, Hybrid Grounder, Skill Compiler & Executor, Episodic Memory (`sqlite3` + FTS5), VLM Router (cloud Anthropic or OpenAI, a local OpenAI-compatible server such as `mlx-vlm` or Ollama, or none for replay only), and the `handiwork` CLI.
- `/eval-bench` — Controlled Agentic AI ablation harness comparing (A) Pure VLM, (B) Hybrid AX+VLM, and (C) Compiled Skill + VLM Self-Healing across latency, token cost, success rate, and UI-drift recovery.
- `/plugins/handiwork` — Plugin for coding agents (Claude Code, Codex, any MCP client): the `handiwork-mcp` stdio server (Python 3.12, `uv`), which only calls the core's REST API, plus the `handiwork` skill and the plugin manifests. It never talks to the daemon directly.
- `/shared/schemas` — Canonical JSON schemas for IPC messages, Compiled Skill DAGs, and the run API. NEVER duplicate schema definitions manually across Swift and Python without updating `/shared/schemas` first.

## Cross-Plane IPC Contract (Localhost WebSocket `ws://127.0.0.1:18420/ws`)
The Python core is the server; the Swift daemon is the client and reconnects with backoff.

All messages are JSON envelopes: `{"id": "<uuid>", "ts": <epoch_ms>, "type": "<event_type>", "reply_to": "<id>|null", "payload": {...}}`.

**`shared/schemas/ipc.schema.json` is the source of truth for every field name and type.** The lists below are a map, not the definition.

- **Swift -> Python**:
  - `hello`: daemon version, screens, permission status. Sent once on connect.
  - `cursor_context_tick`: `{x, y, bundle_id, app_name, window_title, ax_node_under_cursor, ax_ancestors, frustration_score}` (throttled to 4 Hz when idle, immediate on trigger).
  - `user_invoke`: `{mode: "explain" | "guide" | "act" | "record_start" | "record_stop", prompt, cursor: {x, y}, autopilot, observation}`.
  - `observation`: reply to `observe_request`. `{bundle_id, app_name, window_title, window_frame, ax_tree_json, window_b64, window_image_size, crop_b64, crop_frame, screen_scale, cursor}`.
  - `execution_result`: `{plan_id, step_id, ok, error_code, post_ax_hash, elapsed_ms}`.
  - `user_confirm_plan`: `{plan_id, approved, reason}` (triggered by `Space` / `Esc` / mouse jiggle / autopilot).
  - `recorded_action`: `{seq, action_type, x, y, key, text, modifiers, ax_selector, ax_node, anchor_crop_b64, ...}` (during Watch-Once recording).
  - `ghost_guide_advanced`: `{step_id, clicked_inside, x, y}` when the user clicks during a ghost-guide step.
- **Python -> Swift**:
  - `hud_tooltip`: `{x, y, title, markdown_body, confidence, memory_hint}` (Hover-Ask).
  - `flight_path_preview`: `{plan_id, source: "compiled_skill" | "hybrid_vlm", estimated_ms, auto_confirm, steps: [{step_id, index, x, y, bbox, action, label, risk_level}]}`.
  - `execute_step`: `{plan_id, step_id, action: "click" | "double_click" | "right_click" | "type" | "hotkey" | "scroll", x, y, text, key, modifiers, dx, dy, risk_level, confirmed}`.
  - `ghost_guide_step`: `{step_id, bbox, instruction, advance_on_click}`.
  - `cursor_halo_state`: `{state: "idle" | "frustrated" | "thinking" | "compiled_ready" | "executing" | "healing"}`.
  - `observe_request`: `{include, max_depth, max_nodes}`. The daemon answers with `observation` whose `reply_to` is this message's `id`.
  - `clear_overlay`, `record_control`.
- **Either direction**: `error`: `{code, message}`.

Rules that are easy to miss:
- A plan ends when the core sends `clear_overlay {"what": "flight_path"}`. There is no separate plan-finished message.
- After approval, the daemon may send `user_confirm_plan` again with `approved: false` (reason `mouse_jiggle` or `esc`). That aborts the plan.
- Every `execute_step` gets exactly one `execution_result`, including a malformed one (`BAD_REQUEST`). `error` is only for messages whose ids cannot be read.
- Browsers often put a control's name in `description` and leave `title` empty. The core treats `description` as the name when `title` is empty.

The Python core also serves a small REST API, defined in `shared/schemas/run.schema.json`: `POST /api/run` (blocking, for the eval harness), and for agent harnesses `POST /api/runs` (202, then poll `GET /api/runs/{id}`), `POST /api/runs/{id}/abort`, and `POST /api/record/start|stop`. One run or recording at a time; a second gets 409 `BUSY`. Every request needs the API token (`~/.config/handiwork/token`, or `HANDIWORK_API_TOKEN`), sent only in the `x-handiwork-token` header; only loopback `Host` names are accepted, and browser origins are refused.

## Coordinates (one rule, everywhere)
Every coordinate that crosses IPC or is stored in a skill is in **global top-left logical points** (the CoreGraphics / Accessibility space: origin at the top-left of the primary display, y grows downward, secondary displays may have negative x or y). Never pixels, never AppKit bottom-left. Images carry their own frame (`window_frame`, `crop_frame`) so pixels can be mapped back to points.

## Hard Rules (Falsifiable — Enforced)
1. **Zero focus theft**: Overlay panels MUST use `NSPanel` with `.nonactivatingPanel` and `ignoresMouseEvents = true` by default; activating Handiwork must never deactivate the user's foreground app.
2. **Hardware kill-switch is sacred**: Any physical mouse movement > 18 points during `executing` state MUST abort execution within 50ms inside `macos-daemon` without waiting for Python IPC.
3. **Destructive action gate**: Any step labeled `risk_level: "destructive"` (delete, send, pay, overwrite, terminal `rm`) MUST require explicit `Space` confirmation even in autopilot mode.
4. **All async network/VLM calls require explicit timeouts**: Local VLM timeout = 8s; cloud VLM timeout = 15s; IPC step ACK timeout = 5s.
5. **No secrets in repo**: API keys are read from the environment, `~/.config/handiwork/core.env` or the gitignored `agent-core/.env` (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `LOCAL_VLM_URL`). Never print or log a key or the API token.
6. **Sub-directory specs rule**: Before editing files in `/macos-daemon`, `/agent-core`, or `/eval-bench`, read that directory's local `CLAUDE.md`.
7. **Schemas first**: a change to a message or the run API starts in `shared/schemas/` (with a fixture), in the same pull request as the code on both sides. If you work on one subsystem and need a field you cannot add yourself, write the request in `<subsystem>/SCHEMA_REQUESTS.md`.
8. **Keep changes focused**: a change to one subsystem touches that subsystem's directory, plus the schemas and docs it needs.

## Build & Verification Commands
Run from the repo root. With the Command Line Tools and no Xcode, `swift test` needs extra flags; the Makefile supplies them. Always use the Makefile targets.
- Swift daemon: `make build-swift && make test-swift`
- Python core: `make test-core` (runs `uv sync`, `uv run pytest -q`, `uv run ruff check`)
- Eval benchmark: `make test-eval`
- MCP server for coding agents: `make test-mcp`
- Everything: `make test`

Swift tests use the Swift Testing library (`import Testing`), not XCTest, which the Command Line Tools do not include.

## Definition of Done
A task is NOT complete until:
1. Relevant build and unit test commands exit 0.
2. Shared IPC payloads match `/shared/schemas/` (each side has a test that validates its fixtures against the schema files).
3. No compiler warnings in new Swift code and `ruff check` passes in Python.
4. The report says plainly what was run and what was not verified (anything needing Accessibility permission or a real model call counts as not verified unless it was actually exercised).
