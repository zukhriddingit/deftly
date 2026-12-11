# Changelog

All notable changes to Handiwork. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [0.1.0] - unreleased

The first public release, after PHANTOM, the course project it began as.

The repository first went public on 2026-12-11 as "Deftly" and was renamed to Handiwork the same day, before any release; GitHub redirects the old URLs. If you installed it under the old name, run `deftly uninstall --purge` and `uv tool uninstall deftly-core` first, then install Handiwork and replace the `deftly@deftly` plugin with `handiwork@handiwork`.

### Added
- **Learn, compile, replay, repair.** A successful run is learned as a skill: a model's run, or your demonstration recorded from the menu bar or with `handiwork record`. The skill replays with no model call, and a broken step is repaired with one call.
- **Plugin for coding agents** (`plugins/handiwork`): an MCP server and a skill for Claude Code, Codex and any MCP client.
- **One-command install** from source (`./install.sh`), and the `handiwork` command: `setup`, `status`, `doctor`, `run`, `record`, `start`, `stop`, `restart`, `autopilot`, `sensitive`, `model`, `skills`, `memory`, `connect`, `logs`, `dashboard`, `uninstall`.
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
