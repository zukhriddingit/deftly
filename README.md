# Deftly

**Teach your Mac a task once. Deftly replays it with no AI calls, and fixes it with one when the app changes.**

![Deftly showing a one-step plan on a web page: the Export button is numbered and outlined, and a bar at the bottom reads "[SPACE] Run 1 step (compiled) | [ESC] Cancel"](docs/img/flight-path-markers-v2.png)

Most computer-use agents look at a screenshot and ask a model what to do before every click, every time. Deftly pays that cost once. After a task succeeds, whether a model did it or you showed it, Deftly saves the steps as a *skill*: each click is bound to the control's accessibility name and role plus a small image fingerprint. Next time it replays the skill locally, in seconds, with no model in the loop. When a button has moved, been renamed, or is hidden behind a dialog, it asks the model about that one step, updates the skill, and carries on.

Deftly is also a tool for coding agents. Its plugin lets **Claude Code, Codex or any MCP client** operate the Mac apps that have no API: change a setting, export a file, click through a native dialog.

It always shows its plan on screen before it moves the pointer, and you keep the brakes:
- moving your mouse stops it at once;
- **Esc** cancels a plan;
- a step Deftly recognizes as sending, paying or deleting waits for you to press **Space**.

> **Alpha.** Deftly runs on macOS 15 or later on Apple silicon, and you build it from source with one command. Read [Limits](#limits) before you let it near anything important.

## Install

```bash
git clone https://github.com/zukhriddingit/deftly.git
cd deftly
./install.sh
```

`install.sh` checks your Mac, builds the menu-bar app into `~/Applications/Deftly.app`, and installs the `deftly` command. Then `deftly setup` walks you through the rest. It first creates the private API token, then:
1. **Model.** Deftly needs a vision model to *learn* a new task or *repair* a step. Choose one of:
   - Anthropic (Claude Haiku 5.5, recommended);
   - OpenAI;
   - a model server on your Mac;
   - none: Deftly then only replays tasks you teach it by showing.
2. **Autopilot**, off by default. Off, every plan waits for Space. On, safe steps run by themselves.
3. **Start at login**.
4. **Permissions.** Turn on Deftly under System Settings > Privacy & Security > **Accessibility** and **Screen Recording**.
5. **Coding agents.** Install the plugin in Claude Code and Codex if they are on your Mac.

You need:
- **Apple's Command Line Tools** (free): the installer asks macOS to install them if they are missing.
- **[uv](https://docs.astral.sh/uv/)**: the installer offers to install it.
- Nothing needs `sudo`.

To update, `git pull` and run `./install.sh` again. If the app changed, macOS asks for the permissions again; a free local signing certificate avoids that (see [CONTRIBUTING.md](CONTRIBUTING.md#keeping-permissions-across-rebuilds)).

> Deftly is built and signed on your own Mac, not downloaded as an app, so Gatekeeper has nothing to block. The catch: a rebuild that changes the app makes macOS ask for the permissions again.

## Use it

### From Claude Code, Codex or another agent

Ask in plain words, and the agent decides when Deftly is the right tool:

> Use Deftly to turn on Dark Mode in System Settings.

> With Deftly, rotate the image open in Preview and export it as PNG.

The agent sees whether a learned skill exists, runs it, and reads the result. If a step needs your approval, Deftly waits for Space on your Mac, and the agent tells you so. To connect an agent later:
- `deftly connect claude`;
- `deftly connect codex`;
- `deftly connect print` prints the MCP settings for any other client (Cursor, Gemini CLI, …).

### From Terminal

```bash
deftly run "Turn on Dark Mode" --app "System Settings"
```

`--app` brings the app to the front first. Deftly replays a learned task if one matches; otherwise the model learns it, and the next run replays it. `deftly skills` lists what it has learned, and `deftly run --skill ID` replays one by its ID.

### Teach it by showing

1. Run `deftly record start "Export the report as PDF"` and press Space on the bar that appears on your Mac. Or choose **Start Recording** in Deftly's menu-bar menu (**⌥⇧R**), which starts at once.
2. Do the task once, by hand.
3. Run `deftly record stop`, or choose **Stop Recording** (**⌥⇧R**).

From then on, the task replays with no model call, even with no model set up. Typed values become parameters you can change: `deftly run --skill ID --param file=Q3.pdf`. A recording started from the menu gets a dated name. A coding agent can record for you too (`start_recording`); it asks on your Mac first, the same way.

### From the menu bar

**Quick Prompt** (**⌃⌥Space**) asks Deftly to do something in the app in front of you.

### The `deftly` command

| Command | What it does |
|---|---|
| `deftly setup` | First-run setup; safe to run again |
| `deftly run "TASK" [--app APP]` | Does a task: replays a learned skill, or learns it |
| `deftly record start "NAME"` / `stop` | Learns a task by watching you do it once |
| `deftly status` | What is running, permissions, model, Autopilot |
| `deftly doctor` | Checks everything and says how to fix what isn't right |
| `deftly start` / `stop` / `restart` `[core\|app]` | Controls the background core and the menu-bar app |
| `deftly autopilot on\|off` | Lets safe steps run without Space, or not |
| `deftly sensitive [add\|rm APP]` | Lists, or changes, the apps where every plan waits for Space |
| `deftly model` | Changes the model or its key |
| `deftly connect [claude\|codex\|print]` | Installs the plugin in a coding agent, or prints the MCP settings |
| `deftly skills` / `show ID` / `rm ID` | Lists learned tasks, shows one's steps, or deletes one |
| `deftly memory clear` | Forgets what Deftly noted about how you use your apps |
| `deftly logs [core\|app] [-f]` | Shows the logs |
| `deftly dashboard` | Opens a local page with the live accessibility tree, skills and recent runs |
| `deftly uninstall [--purge]` | Removes the app and its background services |

## Safety

Deftly acts with your mouse and keyboard, so its brakes run inside the app on your Mac, not in the model:

- **It shows the plan first.** Numbered targets and a path appear before the pointer moves.
- **You can always stop it.** Move your mouse more than 18 points, or press Esc, and it stops at once. The check runs inside the app and waits for nothing else.
- **Only your keyboard approves.** Space counts only when it comes from the keyboard; a Space sent by a script is ignored. No API approves a plan.
- **Destructive steps wait for Space.** Deftly labels a step destructive when its control or keys mean delete, send, pay, overwrite or `rm`. Autopilot never runs such a step by itself. The labels come from English words, so treat this as a safety net rather than a guarantee: keep Autopilot off where a wrong click is costly.
- **Autopilot is your choice, on your Mac.** It is off until you turn it on, in the menu bar or with `deftly autopilot on` in your own terminal. A request from an agent or a model can ask for Autopilot but cannot turn it on. (A coding agent that runs shell commands on your Mac could change this setting like any other, so keep your agent asking before it runs commands.)
- **Sensitive apps always wait for Space:**
  - Terminal, iTerm2, Warp, Ghostty, kitty, Alacritty and WezTerm;
  - 1Password, Bitwarden, KeePassXC, Passwords and Keychain Access;
  - System Settings, Disk Utility and Activity Monitor.

  A terminal inside an editor (VS Code, Cursor) is not on the list, and neither are password managers in a browser. Add any app with `deftly sensitive add "App Name"`.
- **Skills learned in a browser remember their site** (a website, or a browser page such as `chrome://settings`). Replaying one anywhere else waits for Space and says why. In a browser, a skill with no known site always waits.
- **An agent cannot record you quietly.** When an agent (or `deftly record start`) asks to record, a bar on your Mac asks first: Space starts, Esc declines. While recording, the menu bar shows REC.
- **The local API is locked down.**
  - It listens on `127.0.0.1` only.
  - Every request needs a private token (in `~/.config/deftly/token`, readable only by you). The exceptions are `/health` and the dashboard's static page.
  - Requests from web pages and other hosts are refused.

[SECURITY.md](SECURITY.md) has the threat model and how to report a vulnerability.

## Privacy: what leaves your Mac

- **When Deftly learns or repairs with a cloud model,** it sends that model's provider (Anthropic or OpenAI) the following, under your own API key:
  - a screenshot of the front window;
  - a close-up around the pointer;
  - the window's accessibility tree (control names and visible text);
  - your request.
- **A replay that needs no repair sends nothing anywhere and costs nothing.** If a step broke because the app changed, the repair is a model call like the ones above. Choose a local model server, or none, if a replay must never leave your Mac.
- **With a local model server, nothing leaves your Mac at all.**
- **On your Mac,** skills and memory live in `~/Library/Application Support/Deftly/`.
  - A skill keeps the text you typed while teaching it, except in password fields. Other secrets you type, such as a one-time code or an API key in a normal field, are kept.
  - `deftly skills show ID` lists exactly what a skill holds.
  - While it runs, the app reads the control under your pointer a few times a second for its hover help. That stays on your Mac, between the app and the core.
- **Settings and keys** are in `~/.config/deftly/`, readable only by you. These files are not encrypted, and backups such as Time Machine include them.
- **Deftly has no telemetry** and talks to no server of its own.

## How it works

```
 Deftly.app (Swift, menu bar)          deftly core (Python, local)            your coding agent
 reads the accessibility tree   <-->   plans, compiles and replays    <-->    deftly MCP server
 captures the front window             skills; repairs a broken step          (Claude Code, Codex,
 draws the plan, posts clicks/keys     with one model call                     any MCP client)
 kill switch, Space gate               remembers per-app habits
            WebSocket, 127.0.0.1                     REST, 127.0.0.1, token
```

- To find a step's target on replay, Deftly tries three things in order:
  1. the accessibility selector (role, identifier, name, ancestors);
  2. the image fingerprint near where the target should be;
  3. its stored position in the window.

  Only when all three fail, or the step's expected result does not appear, does it ask the model. It then saves the fix into the skill.
- Every message between the parts is defined once in [`shared/schemas/`](shared/schemas/).
- [docs/architecture.md](docs/architecture.md) has more.

## Results

The benchmark in [`eval-bench/`](eval-bench/) runs **31 tasks in 12 apps**: System Settings, Finder, Preview, TextEdit, Notes, Calendar, Automator, Safari, Chrome, VS Code, Cursor and Shotcut, plus five local web apps. Each task runs three ways:
- **A:** the model sees only a screenshot;
- **B:** the model sees the accessibility tree and a marked screenshot;
- **C:** Deftly: learn once, then replay.

Replays run against changed interfaces: controls moved, renamed, ids renamed, an unexpected popup, a different appearance or data, or all at once.

On the final run (Claude Haiku 5.5, in a macOS VM: 327 measured runs and 19 verification runs, $1.15 in all):

| | Passed | Median time when it passed |
|---|---|---|
| A: screenshot only | 90 / 109 | 20.4 s |
| B: accessibility tree + marked screenshot | 107 / 109 | 19.2 s |
| **C: Deftly** | **109 / 109** | **8.8 s** |

Of arm C's 78 replays, 59 made **no model call**, and the other 19 were repaired after a drift. Arm B's two failures were the destructive gate working: the model clicked a delete button, and nobody pressed Space. During that run, a test harness pressed Space for the confirmations a task itself asks for. The method and every run are in [`docs/benchmark.md`](docs/benchmark.md).

## Limits

- **macOS 15+ on Apple silicon only.** Built from source; there is no signed download yet.
- **Tested mostly in a macOS VM** on one display. Multiple displays, Stage Manager and full-screen Spaces have had little real use.
- **Deciding what counts as destructive is English-only.** On a Mac or a website in another language, a "Löschen" button is not recognized as delete. Keep Autopilot off there.
- **Apps with poor accessibility support** are harder: canvases, games, some Electron apps. Deftly falls back to the image fingerprint and stored position, and repairs with the model more often.
- **A skill replays what it learned,** so check what it did the first few times. `deftly skills rm ID` deletes one that learned the wrong thing.
- **Model calls cost money.** On the benchmark, Claude Haiku 5.5 cost about a third of a cent per run. A replay that needs no repair is free; `deftly run --no-repair` makes a replay fail instead of calling the model.

## Development

```bash
make test        # every suite: schemas, Swift daemon, core, benchmark, MCP server
make dev         # run the core and the daemon from the checkout
make eval-sim    # the benchmark against a simulated Mac and a scripted model
```

- [CONTRIBUTING.md](CONTRIBUTING.md) has the layout and the rules (schemas first, every safety change gets a test).
- [`CLAUDE.md`](CLAUDE.md) (also `AGENTS.md`) is the contract for coding agents working on the repo.

## Origin

Deftly began as **PHANTOM**, the final project of Team 7 in BU CAS CS 598 A1, "Agentic AI for Everything" (Fall 2026). Most of the code was written by AI coding agents (Claude, Codex) working to contracts the team wrote, and every change was reviewed and tested.

Related work:
- SkillDroid (Android) and ContractSkill also compile agent runs into reusable skills.
- Stagehand caches browser actions.
- agent-desktop and OpenClicky drive macOS through the accessibility tree.

Deftly's contribution is the full loop on the Mac desktop (learn, compile, replay, repair, with on-device brakes) and the benchmark of which selector signal survives which kind of change.

## License

[Apache-2.0](LICENSE). See [NOTICE](NOTICE).
