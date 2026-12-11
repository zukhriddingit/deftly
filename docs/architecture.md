# How Handiwork works

Handiwork has three parts. Each talks to the next over localhost, and every message is defined once in [`shared/schemas/`](../shared/schemas/).

```
 Handiwork.app (macos-daemon/)  <--- WebSocket --->  core (agent-core/)  <--- REST --->  handiwork-mcp (plugins/handiwork/)
 Swift, menu bar                    127.0.0.1:18420  Python, FastAPI        token        stdio MCP server for
                                                                                         Claude Code, Codex, …
```

## The Mac app (`macos-daemon/`)

A menu-bar app with no Dock icon. It holds the two macOS permissions and every brake.

**It sees.** It reads the accessibility tree of the front window and the menu bar, captures the window and a close-up around the pointer with ScreenCaptureKit, and reads the page's origin in browsers. It captures only when the core asks.

**It shows.** It draws the plan (numbered targets, a path, a confirmation bar) in click-through panels that never take focus.

**It acts.** It posts clicks, keys and scrolls with `CGEvent`. The pointer glides so you can follow it.

**It brakes, without waiting for the core:**
- A listen-only event tap aborts a running plan when you move the mouse more than 18 points or press Esc.
- A step marked destructive, or any plan in a sensitive app, waits for a real Space press on that plan.
- Autopilot is a setting of the app (`autopilotAllowed`), off by default. A request can ask for it but cannot turn it on.
- Before each press, the app checks what is under the pointer again. It refuses if a different control is there, or if it is a password field.

**It records.** In Watch-Once mode it captures your clicks and keys with their accessibility context and image crops, so the core can compile them. It never keeps characters typed near a password field.

All the testable logic lives in `HandiworkKit`. `HandiworkDaemon` is a thin AppKit shell.

## The core (`agent-core/`)

**Plans with a model.** For a new task it sends the model:
- the pruned accessibility tree, as a numbered list of controls;
- the window screenshot with those numbers drawn on it;
- the close-up.

The model answers with a control number, or a point for canvases. Each step is labeled safe, caution or destructive.

**Compiles skills.** A successful run or a recording becomes a skill (`shared/schemas/skill.schema.json`). It is a list of steps, each with:
- an accessibility selector (role, identifier, name, ancestors, index);
- a perceptual hash of the target's surroundings;
- its position relative to the window;
- a postcondition (what should appear afterwards).

Typed text that looks like a value becomes a parameter.

**Replays and repairs.** On replay each step is resolved with no model call:
1. by selector;
2. else by image hash near where it should be;
3. else by stored position.

If none works, or the postcondition fails, one model call repairs that step: it relocates the target or dismisses a dialog that got in the way. The fix is saved into the skill.

**Remembers.** Per-app notes ("episodes" and "habits") in SQLite are fed back into prompts. The store is capped, and you clear it with `handiwork memory clear`.

**Serves.**
- The WebSocket for the app.
- The REST API (`shared/schemas/run.schema.json`) for the MCP server, the CLI and the benchmark.
- A debug dashboard.

Every request needs the private token, and only loopback `Host` names are accepted.

**Routes models.** Anthropic, OpenAI, a local OpenAI-compatible server, or none (replay only). Every call has a timeout and reports tokens, cost and latency.

## The MCP server (`plugins/handiwork/`)

A small stdio server that only calls the core's REST API. Its tools:
- `status`;
- `list_skills`;
- `run_task`, which starts a run and polls it;
- `abort_run`;
- `start_recording` / `stop_recording`;
- `observe`, a filtered summary of the front window;
- `open_app`.

The `handiwork` skill tells the agent when Handiwork is the right tool, and how to relay a "press Space" to you. Tools that act are marked as such, so clients that ask before acting will ask.

## Coordinates

Everything that crosses a boundary is in global top-left points: the CoreGraphics and accessibility space, where a display to the left of the main one has negative x. Images carry their own frames, so pixels map back to points. Only `CoordinateMapper.swift` converts to AppKit's bottom-left space.

## Files on your Mac

| Path | What |
|---|---|
| `~/Applications/Handiwork.app` | the app |
| `~/.config/handiwork/` | `token`, `core.env` (model and keys), `source` (your checkout) |
| `~/Library/Application Support/Handiwork/handiwork.db` | skills, memory, run history |
| `~/Library/Logs/Handiwork/` | `core.log`, `app.log` |
| `~/Library/LaunchAgents/<bundle id>.core.plist` | keeps the core running |
| `~/Library/LaunchAgents/<bundle id>.app.plist` | opens the app at login, if you chose that |
