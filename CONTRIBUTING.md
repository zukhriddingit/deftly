# Contributing to Handiwork

Thanks for helping. Bug reports, app-compatibility notes and pull requests are all welcome.

## Getting set up

You need macOS 15 or later on Apple silicon, Apple's Command Line Tools (Swift 6), and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/zukhriddingit/handiwork.git && cd handiwork
make test      # every suite; run it before you open a pull request
make dev       # the core and the daemon from the checkout (Ctrl-C stops both)
```

- `make app-run` builds `build/Handiwork.app` and starts it, so macOS files its permissions under Handiwork.
- `./install.sh` installs a release build the way a user gets it.

### Keeping permissions across rebuilds

macOS ties Accessibility and Screen Recording to the app's signature. The default ad hoc signature changes whenever the code does, so each rebuild asks for the permissions again. A local signing certificate avoids that, and it costs nothing:
1. In Keychain Access, choose **Keychain Access > Certificate Assistant > Create a Certificate…**.
2. Name it `Handiwork Local`, with Identity Type **Self Signed Root** and Certificate Type **Code Signing**.
3. Build with `HANDIWORK_SIGN_IDENTITY="Handiwork Local" ./install.sh` (or `make app-run`). The first time, allow `codesign` to use the key.

Grant the permissions once more after the first signed build; later builds keep them.

## Layout

| Path | What it is |
|---|---|
| `macos-daemon/` | Swift 6 menu-bar app. `HandiworkKit` holds the testable logic; `HandiworkDaemon` is a thin AppKit shell. Accessibility reads, capture, overlay, input, kill switch, Space gate. |
| `agent-core/` | Python core (FastAPI and WebSocket): grounding, skill compiler, replay and repair, memory, model router, the `handiwork` CLI. |
| `plugins/handiwork/` | The plugin for coding agents: the `handiwork-mcp` server and the `handiwork` skill. It only calls the core's REST API. |
| `shared/schemas/` | JSON schemas for every message between the parts, with example fixtures. |
| `eval-bench/` | The benchmark: drift sandboxes, tasks, a simulated Mac, the VM runner, analysis. |

## Rules that keep it working

1. **Schemas first.** A new field goes into `shared/schemas/` and its fixtures before code on either side uses it. Each side has a test that checks its messages against the schemas.
2. **Every safety change gets a test that fails without it.** This covers anything touching the kill switch, the Space gate, Autopilot, risk labels, the local API's checks, or what `observe` returns.
3. **No compiler warnings** in Swift (`make build-swift` fails on one). `ruff check` must pass in Python.
4. **Coordinates** that cross a boundary are global top-left points, never pixels or AppKit bottom-left. See `CLAUDE.md`.
5. **Timeouts on every wait:** model calls, IPC acks, confirmations.
6. **No secrets in the repo.** Keys live in `~/.config/handiwork/core.env` or `agent-core/.env`, both outside version control. Never log a key or the API token.

[`CLAUDE.md`](CLAUDE.md) and the `CLAUDE.md` in each folder have the full contract. They are written for coding agents but read well for people too.

## Reporting a bug

Open an issue with:
- the macOS version and Mac model;
- the app you were automating (and its version);
- what you asked Handiwork to do;
- the output of `handiwork doctor`.

`handiwork logs core` and `handiwork logs app` help too. They never contain your token or keys, but they can contain window titles and control names, so look before you paste.

For security problems, see [SECURITY.md](SECURITY.md) instead.

## Pull requests

- Keep them focused: one change, with its tests.
- Say what you ran (`make test`), and what you could not check (for example, anything that needs Accessibility permission on a real screen).
- By contributing you agree that your contribution is licensed under the [Apache License 2.0](LICENSE).
