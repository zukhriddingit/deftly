# Security

Handiwork moves your pointer and types on your Mac. Security problems in it matter, and reports are welcome.

## Reporting a vulnerability

Please report privately through GitHub: on this repository's **Security** tab, choose **Report a vulnerability**. Do not open a public issue for a security problem.

Include what you did, what happened, and the macOS version. A screen recording helps.

## What Handiwork protects, and how

| Threat | What stops it |
|---|---|
| **A web page or another host calls the local API** (cross-site requests, WebSocket hijacking, DNS rebinding) | The core listens on `127.0.0.1` (unless you set `HANDIWORK_HOST`, as the VM benchmark does). Every request needs the token in the `x-handiwork-token` header; a token in a URL is refused. The `Host` header must be a loopback name, or that configured address. WebSocket connections that carry a browser `Origin` are refused, and so is a cross-origin `Origin` on HTTP. Only `GET /health` (status, no personal data) and `GET /dashboard` (a static page) are open; `handiwork dashboard` passes the token in the URL fragment, which the browser never sends, and the page removes it from the address bar. |
| **An agent, a model or a script approves a plan** | Approval is a bare Space press on the plan in front of you. The Mac app checks that a keyboard Space (a hardware event, no modifier keys) arrived after the plan began waiting and within 250 ms of the press it received, so a Space sent by `osascript`, System Events or a program posting key events in the usual way is ignored. No API approves a plan. This raises the bar for scripts; it is not a wall against malware running as you (see below). |
| **A destructive step runs unattended** | A step that sends, pays, deletes, overwrites or runs `rm` always waits for Space, even with Autopilot on. The app also judges the live target itself, for example a Return that would press a default "Delete" button. |
| **An agent turns on Autopilot** | Autopilot is a setting of the Mac app, changed in its menu or with `handiwork autopilot` in a terminal. A request can only *ask* for it; without the setting every plan waits for Space. |
| **Acting in an app where a mistake is costly** | Plans wait for Space, Autopilot or not, in terminals (Terminal, iTerm2, Warp, Ghostty, kitty, Alacritty, WezTerm), password managers (1Password, Bitwarden, KeePassXC, Passwords, Keychain Access), System Settings, Disk Utility and Activity Monitor, and when the front app cannot be read. Add your own with `handiwork sensitive add "App Name"`; it takes effect at once. |
| **A skill learned on one website replays on another** | Browser skills store the site they were learned on, read from the page itself: `scheme://host[:port]` of the top-level page (iframes do not count), or a browser's own page such as `chrome://settings` or `about:preferences`, which no website can open. Replaying one anywhere else waits for Space and says why. A skill with no known site (learned on two sites, or where the page could not be read) waits on every web page, and anywhere in a browser: a page with no site, such as an `about:blank` popup or a `data:` page, may be one a website filled with lookalike controls. |
| **An agent records you without your knowledge** | A recording started through the API (by a coding agent or `handiwork record start`) shows a bar on the Mac first: Space starts it, Esc or 60 seconds declines. The Mac app enforces this itself, whatever the request says, and declines when it cannot check the key press. While recording, the menu bar shows REC and a label at the top of the main screen says so. |
| **The pointer does something you did not expect** | The plan is drawn before the pointer moves. Moving your mouse more than 18 points or pressing Esc aborts it, inside the app, without waiting for the core. |
| **Screen text tries to instruct a coding agent** (prompt injection through `observe`) | `observe` returns a bounded, filtered summary. It leaves out text fields, tables, lists and browser chrome, and strips invisible and bidirectional control characters. Treat everything it returns as untrusted data. |
| **Secrets in recordings** | Characters are never recorded while the focus is in a password field or anywhere Handiwork cannot read. |

## What Handiwork does not protect against

- **Malware already running as you.** A program running as your user can read the token file and Handiwork's database, just as it can read your other files. It could also drive your Mac itself. Handiwork adds no boundary between processes of the same user, and the physical-key check is not one either: a program that controls a trusted input device, or the Handiwork app itself, is beyond it.
- **A model choosing a wrong but "safe" step.** The risk check is a filter, not a proof. It reads control names in **English** only. Keep Autopilot off where a wrong click is costly, and on non-English apps and sites.
- **Another site in the same window.** A window's site is its largest http or https page. A second site shown beside it, in split view or a sidebar you opened, is not checked, and a replay could match a lookalike control there. Close it before replaying on Autopilot.
- **Instructions hidden on the screen.** When Handiwork learns or repairs a task with a model, the model reads the screen, and text on a page can try to steer it. Every plan is still shown first and waits for Space unless Autopilot allows it, and destructive steps always wait. Watch plans on pages you do not trust.
- **Poisoned skills or memory.** A skill replays what it learned. If a page misled the model while it learned, or someone with access to your user account edited `handiwork.db`, a replay repeats that. Review a skill with `handiwork skills show ID`, and delete it with `handiwork skills rm ID`.
- **What a coding agent does itself.** Handiwork's checks cover what Handiwork does on screen. An agent with a shell can run commands, change files or call other tools without Handiwork; use that agent's own permission settings.
- **Data sent to your model provider.** When learning or repairing with a cloud model, Handiwork sends that provider screenshots of the front window and its accessibility tree. Use a local model server, or none (replay only), if that is not acceptable.

## Where Handiwork keeps data

| What | Where | Access |
|---|---|---|
| API token | `~/.config/handiwork/token` | yours only (0600) |
| Settings and model keys | `~/.config/handiwork/core.env` | yours only (0600) |
| Skills and memory | `~/Library/Application Support/Handiwork/handiwork.db` | yours only (0600); not encrypted, and included in your backups |
| Logs | `~/Library/Logs/Handiwork/` | they never contain the token or keys |

`handiwork uninstall --purge` removes all of it, and the app's settings. Then `uv tool uninstall handiwork-core` removes the `handiwork` command, and System Settings > Privacy & Security is where you remove Handiwork's permissions.

## Supported versions

Only the latest release gets security fixes while Handiwork is in alpha.
