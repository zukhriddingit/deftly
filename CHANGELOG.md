# Changelog

All notable changes to Deftly. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [0.1.0] - unreleased

The first public release, after PHANTOM, the course project it began as.

### Added
- **Learn, compile, replay, repair.** A successful run is learned as a skill: a model's run, or your demonstration recorded from the menu bar or with `deftly record`. The skill replays with no model call, and a broken step is repaired with one call.
- **Plugin for coding agents** (`plugins/deftly`): an MCP server and a skill for Claude Code, Codex and any MCP client.
- **One-command install** from source (`./install.sh`), and the `deftly` command: `setup`, `status`, `doctor`, `run`, `record`, `start`, `stop`, `restart`, `autopilot`, `sensitive`, `model`, `skills`, `memory`, `connect`, `logs`, `dashboard`, `uninstall`.
- **Works with no model.** Tasks you teach by showing replay with no model and no API key; Claude Haiku 5.5 is the default when you add one.
- **Brakes inside the Mac app:**
  - the plan is drawn before the pointer moves;
  - moving the mouse or pressing Esc aborts;
  - only a physical Space press approves a plan; a script's Space is ignored;
  - destructive steps wait for Space;
  - Autopilot is off by default, and only the user can turn it on;
  - sensitive apps always wait for Space, and you can add your own;
  - browser skills remember their site (a website or a page like `chrome://settings`), and wait for Space anywhere else; in a browser, a skill with no site always waits;
  - an agent must get your OK on the Mac before it can record you.
- **A locked-down local API:** a mandatory token in a private file, sent in a header only; loopback `Host` names only; browser origins refused.
- **Benchmark** (`eval-bench/`): 31 tasks in 12 apps and five drift types, three arms.
