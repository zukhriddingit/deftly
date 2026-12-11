# Deftly plugin for coding agents

This plugin lets Claude Code, Codex and other MCP-capable agents use Deftly: they can do tasks in
native macOS apps, replay learned tasks with zero model calls, and teach Deftly a task by recording
the user once.

It has three parts:

- `server/`: the `deftly-mcp` stdio MCP server (Python, `uv`). It talks to Deftly's core over its
  local REST API.
- `skills/deftly/SKILL.md`: when and how an agent should use Deftly. It follows the Agent Skills format,
  so Claude Code, Codex and other harnesses can read it.
- Manifests: `.claude-plugin/plugin.json` and `.mcp.json` for Claude Code, `plugin.json` and `mcp.json`
  for Codex. The marketplaces are at the repo root (`.claude-plugin/marketplace.json`,
  `.agents/plugins/marketplace.json`).

## Before you start

- Deftly's core and its menu-bar daemon run on the Mac (`make dev` in this repo). The daemon needs
  Accessibility and Screen Recording permission.
- `uv` is on your `PATH`. The first start of the MCP server creates its virtual environment.
- If the core has `DEFTLY_API_TOKEN` set (in `agent-core/.env`), point the server at this repo; see
  Settings below.

## Claude Code

```bash
claude plugin marketplace add zukhriddingit/deftly
claude plugin install deftly@deftly
```

`claude plugin marketplace add /path/to/deftly` (your clone) works too.
When Claude Code asks for the plugin's options, give the repo folder. Change them later with
`claude plugin configure deftly`.

To try it for one session without installing anything:

```bash
claude --plugin-dir /path/to/deftly/plugins/deftly
```

## Codex

```bash
codex plugin marketplace add /path/to/deftly
codex plugin add deftly@deftly
```

A Codex plugin cannot ask for settings, and Codex does not pass your shell environment to MCP servers by
default. So put the settings in `~/.config/deftly/mcp.env`:

```bash
mkdir -p ~/.config/deftly && echo "DEFTLY_HOME=/path/to/deftly" > ~/.config/deftly/mcp.env
```

Without the plugin, add the server and the skill by hand:

```bash
codex mcp add deftly -- uv run --quiet --frozen --no-dev --project /path/to/deftly/plugins/deftly/server deftly-mcp
```

```bash
mkdir -p ~/.agents/skills && ln -s /path/to/deftly/plugins/deftly/skills/deftly ~/.agents/skills/deftly
```

Codex cancels a tool call after 60 seconds by default. Every tool call returns within 55 seconds: a
longer run returns `status: "running"`, and the agent follows it with `wait_run`.

Codex asks you before each call of a tool marked destructive: `run_task` (a task may click anything,
deletes included), `start_recording` (it watches what you do) and `stop_recording` (it may replace a
learned skill of the same name). The reads, `abort_run` and `open_app` do not ask. `codex exec` cannot
ask, so it refuses those calls. For a non-interactive run, approve the ones it needs up front. This
approves `run_task` for the server added by hand as above:

```bash
codex exec -c 'approval_policy="never"' -c 'mcp_servers.deftly.tools.run_task.approval_mode="approve"' "..."
```

Add the same setting for `start_recording` and `stop_recording` to learn a task by demonstration. These
settings were checked only for the server added by hand, not for the plugin's.

Deftly's own gates still apply: the flight path, the mouse kill-switch, and Space on the Mac for
destructive steps.

## Other MCP clients (Cursor, Gemini CLI, Antigravity, …)

Use the same stdio command:

```json
{
  "mcpServers": {
    "deftly": {
      "command": "uv",
      "args": ["run", "--quiet", "--frozen", "--no-dev", "--project", "/path/to/deftly/plugins/deftly/server", "deftly-mcp"],
      "env": { "DEFTLY_HOME": "/path/to/deftly" }
    }
  }
}
```

## Settings

Each setting comes whole from the first place that has it:

1. The server's environment.
2. `~/.config/deftly/mcp.env`, or the file named by `DEFTLY_CONFIG`.
3. The core's `agent-core/.env` (only the port and the token).

So a `DEFTLY_TOKEN_FILE` in the environment beats a token saved in `mcp.env`.

| Setting | Meaning |
|---|---|
| `DEFTLY_HOME` | The deftly folder. The port and token are read from `agent-core/.env` there. No other line of that file is read. |
| `DEFTLY_ENV_FILE` | A different dotenv file to read the port and token from. |
| `DEFTLY_API_TOKEN` / `DEFTLY_TOKEN_FILE` | The token itself, or a file that holds only the token. |
| `DEFTLY_URL` / `DEFTLY_PORT` | Where the core is. The default is `http://127.0.0.1:18420`. |

The token is sent only in the `x-deftly-token` header. It never appears in a tool's input or output.

## Tools

`status`, `list_skills`, `get_skill`, `observe`, `open_app`, `run_task`, `wait_run`, `abort_run`,
`start_recording`, `stop_recording`. `SKILL.md` explains when to use each one.

## Safety

The brakes live on the Mac, not in the agent:

- The flight path is drawn before the cursor moves.
- Moving the mouse aborts a run.
- A step that sends, pays or deletes waits for the user to press Space, even in autopilot. No tool can
  approve it.
- `get_skill` never returns text the user typed during a recording; it shows only the `{{parameter}}`
  names.

## Development

```bash
cd plugins/deftly/server && uv run pytest -q && uv run ruff check .
```

The tests check every reply of the fake core against `shared/schemas/run.schema.json`.
