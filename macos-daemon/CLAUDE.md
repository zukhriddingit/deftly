# macos-daemon — Native Swift 6 Sensor, Overlay & Actuator

## Stack & Target
- macOS 15+ (Apple Silicon M-series), Swift 6 (`Package.swift` executable target `HandiworkDaemon`).
- Frameworks: `AppKit`, `SwiftUI`, `ApplicationServices` (AXUIElement), `ScreenCaptureKit`, `CoreGraphics`, `Carbon` (global hotkeys), `Combine`.
- Menu-bar only agent (`NSApplication.shared.setActivationPolicy(.accessory)` / `LSUIElement = YES`).
- **No third-party packages.** WebSocket uses `URLSessionWebSocketTask`.

## Package Layout
- Library target `HandiworkKit` (`Sources/HandiworkKit/`): everything testable. IPC models, coordinate mapping, kill-switch decision logic, frustration scoring, AX-to-JSON conversion, selector building, tree hashing.
- Executable target `HandiworkDaemon` (`Sources/HandiworkDaemon/`): AppKit bootstrap, panels, event taps, hotkeys. Keep it thin.
- Test target `HandiworkKitTests` (`Tests/HandiworkKitTests/`): Swift Testing (`import Testing`). XCTest is not installed on this machine.

## Module Architecture
1. `App/DaemonApp.swift`: Bootstraps menu bar status icon (showing live mode + connection state), permission onboarding checks (`AXIsProcessTrusted`, `CGPreflightScreenCaptureAccess`), and WebSocket client to `ws://127.0.0.1:18420/ws`.
2. `Sensors/AXInspector.swift`:
   - Uses `AXUIElementCreateSystemWide()` + `AXUIElementCopyElementAtPosition` to read the exact UI node under `(x, y)` in < 5ms.
   - Extracts: `kAXRoleAttribute`, `kAXSubroleAttribute`, `kAXTitleAttribute`, `kAXDescriptionAttribute`, `kAXIdentifierAttribute`, `kAXValueAttribute`, `kAXPositionAttribute`, `kAXSizeAttribute`, and a 5-level ancestor path (used to build stable `ax_selector` paths for compiled skills).
   - Also provides `dumpFocusedWindowTree(maxDepth:maxNodes:)` filtering out zero-size/invisible nodes to keep payloads compact.
3. `Sensors/ScreenCropper.swift`:
   - Uses `ScreenCaptureKit` (`SCScreenshotManager.captureImage`) on-demand ONLY (never continuous video streaming).
   - Produces two base64 JPEG images on invoke:
     - `crop_b64`: 512x512 px crop centered on cursor `(x, y)` with a subtle red crosshair rendered at cursor center.
     - `window_b64`: Full active window downscaled to max width 1280px.
4. `Sensors/FrustrationMonitor.swift`:
   - Passive local `CGEventTap` listener (0 tokens, 0 screenshots).
   - Sliding 12-second ring buffer tracking: rapid `Cmd+Z` bursts (>= 3), aimless menu/toolbar hovering across >= 3 distinct AX containers without clicking, and rapid app-switching ping-pong (>= 4 switches in 10s).
   - Emits `frustration_score` (0.0 to 1.0). When >= 0.75, smoothly shifts the cursor halo to amber pulse—NEVER pops up unsolicited dialogs.
5. `Overlay/OverlayWindowController.swift`:
   - Manages borderless `NSPanel` windows across all Spaces and Full-Screen apps:
     - `FlightPathPanel`: Full-screen transparent overlay, **one per connected screen**. MUST configure:
       - `styleMask = [.borderless, .nonactivatingPanel]`
       - `level = .screenSaver` (floats above Dock, Menu Bar, and full-screen apps)
       - `collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]`
       - `ignoresMouseEvents = true`
       - `hidesOnDeactivate = false`
       - `backgroundColor = .clear`, `isOpaque = false`, `hasShadow = false`
     - `CursorHUDPanel`: Compact floating glassmorphic pill anchored +24px offset from cursor (clamped to screen bounds). Uses `.nonactivatingPanel` and toggles `ignoresMouseEvents = false` ONLY when the user opens the quick-prompt input (menu item or `Control+Option+Space` by default).
6. `Overlay/FlightPathCanvas.swift` (SwiftUI `Canvas`):
   - Renders glowing animated Bezier trajectories connecting `steps[0] -> steps[1] -> ... -> steps[n]`, numbered circular markers at each target’s top-left corner, action badges above or below its box, and a compact floating bottom-center confirmation bar: `[SPACE] Run 4 steps (about 1.2 s, compiled)  |  [ESC] Cancel`.
   - Renders pulsing translucent bounding box rings for **Ghost Guide** teach mode.
   - Renders subtle 28px animated halo ring around the live cursor reflecting `cursor_halo_state`.
7. `Actuator/InputActuator.swift`:
   - Executes `click`, `double_click`, `right_click`, `type`, `hotkey`, `scroll` via `CGEvent`.
   - Smooth cubic-bezier cursor interpolation (`120ms` glide) so the user can visually follow where the agent is moving.
   - **Kill Switch**: Before and during every 8ms interpolation tick, compares actual `NSEvent.mouseLocation` against expected synthetic position. If Euclidean drift > 18px OR `Esc` is pressed, immediately halts execution, clears `FlightPathPanel`, and sends `execution_result(ok: false, error_code: "USER_ABORT")`.
   - Supports **Watch-Once Recorder** (`CGEventTap` capturing user clicks + AX selectors + 128x128 template crops around clicked elements).

## Coordinate System Invariant (Critical — Do Not Violate)
- AppKit (`NSEvent.mouseLocation`, `NSWindow.frame`) uses **bottom-left origin**.
- CoreGraphics (`CGEvent`, `AXUIElement` positions, `ScreenCaptureKit`) uses **top-left origin** of the primary display.
- **Rule**: ALL IPC coordinates exchanged with Python are **top-left logical screen coordinates (points)** matching CoreGraphics/AX. Convert to/from AppKit ONLY inside `Overlay/CoordinateMapper.swift`, and unit-test multi-monitor + Retina scaling conversions.
- This Mac's real layout, which must be one of the test cases (AppKit frames): main display `(0, 0, 3440, 1440)` at scale 1; built-in display `(-1512, 458, 1512, 982)` at scale 2. The built-in display's top-left corner in CoreGraphics space is therefore `(-1512, 0)`.

## Integration Requirements (the contract with agent-core)
`shared/schemas/ipc.schema.json` defines every message. `shared/schemas/fixtures/ipc_examples.json` holds one valid example of each. Do not edit anything under `shared/`; if a field is missing, write it in `macos-daemon/SCHEMA_REQUESTS.md` and mention it in your report.

1. **Connect and say hello.** On connect, send `hello` with the daemon version, `AXIsProcessTrusted()`, `CGPreflightScreenCaptureAccess()`, and every screen's frame (in CoreGraphics points) and scale. Reconnect with backoff (0.5s doubling to 5s) forever. The URL comes from the `HANDIWORK_WS_URL` environment variable, defaulting to `ws://127.0.0.1:18420/ws`.
2. **Answer `observe_request`.** Reply with an `observation` whose `reply_to` is the request's `id`, including only what `include` asks for. Always fill `window_frame`, `window_image_size` and `crop_frame` when the matching image is present; the core cannot map pixels to points without them.
3. **AX tree contents.** `ax_tree_json.nodes` is a flat DFS pre-order list with `idx`, `parent`, `depth`. Roots are the focused window of the frontmost app **and** that app's menu bar (top-level items, plus the items of any menu that is currently open). Without the menu bar a skill can never click `File`.
4. **Web content.** Chromium browsers and Electron apps expose no web accessibility tree until asked. Before dumping, set the `AXManualAccessibility` attribute to true on the application element; if that fails, try `AXEnhancedUserInterface`. Use `AXDOMIdentifier` as `identifier` for web nodes when `kAXIdentifierAttribute` is empty. Safari exposes web content without this.
5. **`execute_step`.** Reply with exactly one `execution_result` per step, within 5 seconds. After acting, wait for the UI to settle (about 150 ms) and compute `post_ax_hash` over the focused window's tree (role, title, identifier, frame rounded to whole points).
6. **Destructive gate (hard rule 3).** An `execute_step` with `risk_level: "destructive"` and `confirmed != true` is refused with `error_code: "DESTRUCTIVE_NOT_CONFIRMED"`. No exceptions for autopilot.
7. **`flight_path_preview` and confirmation.** Draw the path, then wait for Space or Esc and send `user_confirm_plan`. When `auto_confirm` is true and no step is destructive, show the path for about 400 ms and send `approved: true, reason: "autopilot"` without waiting. A plan containing any destructive step always waits for Space.
8. **Space and Esc are only hotkeys while a plan is on screen.** Register them when a preview appears and unregister them the moment it is confirmed, cancelled or cleared. Registering Space globally would break typing in every app.
9. **No permission, no crash.** With Accessibility missing, the daemon still runs, reports `ax_trusted: false`, returns observations with `ax_tree_json: null`, and answers `execute_step` with `NOT_TRUSTED`. Ask for permission once at launch via `AXIsProcessTrustedWithOptions`, never in a loop.
10. **Hotkeys.** Set `HANDIWORK_PROMPT_HOTKEY` (default `ctrl+alt+space`) or `HANDIWORK_RECORD_HOTKEY` (default `alt+shift+r`) to a chord or `none`. Both menu commands remain available. Set `HANDIWORK_DOUBLE_TAP_OPTION=1` to enable the optional quick-prompt gesture. **Recorder.** `record_control start/stop` (from the core) and the record toggle (from the user, which sends `user_invoke` with `record_start` / `record_stop`) both drive the recorder. Emit one `recorded_action` per user action, merging consecutive typed characters into a single `type` action.
11. **Kill switch is local (hard rule 2).** The abort decision never waits on the WebSocket. Put the decision in a pure function in `HandiworkKit` (`expected position, actual position, threshold -> abort?`) and test it.

## Command-Line Modes (for verification without a human)
- `HandiworkDaemon --selftest`: print one JSON object with permission status, screens and configured hotkeys, then exit 0.
- `HandiworkDaemon --emit-fixtures <dir>`: write one example JSON file per outgoing message type (`hello`, `cursor_context_tick`, `user_invoke`, `observation`, `execution_result`, `user_confirm_plan`, `recorded_action`), built with the real encoders, then exit. `make test-swift` validates these files against the schema.
- `HandiworkDaemon --dump-observation`: print one `observation` envelope for the frontmost window to stdout, then exit.
- `HandiworkDaemon --no-overlay`: run headless (no panels, no status item) for benchmark runs.
- No flags: run as the menu-bar agent.

## Testing Requirements
Swift Testing tests in `HandiworkKitTests` for at least:
1. `CoordinateMapper`: AppKit <-> CoreGraphics round trips on a single display, on this Mac's two-display layout, and for a point on the Retina display.
2. `FrustrationMonitor` scoring: undo bursts, container hovering, app ping-pong, and decay back to 0.
3. IPC: every example in `shared/schemas/fixtures/ipc_examples.json` whose direction is Python -> Swift decodes into the typed model; every Swift -> Python model encodes to JSON with exactly the schema's key names.
4. Kill-switch decision function, including the 18 px boundary.
5. Selector building and tree hashing from a fixture AX tree.
6. Destructive gate: `destructive` + `confirmed == false` is refused.

Run with `make build-swift` and `make test-swift` from the repo root. Zero warnings in new code.
