import AppKit
import HandiworkKit

/// Forwards outbound envelopes to the WebSocket in order (one consumer loop, so recorded actions
/// and their record_stop never reorder).
@MainActor
final class SocketSink: MessageSink {
    private let continuation: AsyncStream<(UUID, Data)>.Continuation
    private let client: IPCClient
    var generation: UUID?
    var onFailure: (() -> Void)?
    private let pump: Task<Void, Never>

    init(client: IPCClient) {
        self.client = client
        let (stream, cont) = AsyncStream.makeStream(of: (UUID, Data).self, bufferingPolicy: .bufferingOldest(256))
        continuation = cont
        pump = Task.detached {
            for await (ticket, data) in stream { await client.send(data, generation: ticket) }
        }
    }

    func send(_ envelope: OutboundEnvelope) {
        guard let generation else { return }
        do {
            if case .enqueued = continuation.yield((generation, try IPCCodec.encode(envelope))) { return }
            if case .cursorContextTick = envelope.message { return }
            fail(generation)
        } catch {
            fail(generation)
            HandiworkLog.error("encode \(envelope.message.type): \(error)")
        }
    }
    private func fail(_ ticket: UUID) {
        generation = nil
        onFailure?()
        Task { await client.failConnection(ticket) }
    }
}

/// Menu-bar status item: live mode + connection state, and a few controls.
@MainActor
final class StatusItemController: NSObject, NSMenuDelegate {
    private let button: NSButton
    private let menu: NSMenu
    private weak var core: DaemonCore?
    var onQuickPrompt: (() -> Void)?

    private let shortcuts: HotkeySettings

    init(core: DaemonCore, shortcuts: HotkeySettings, button: NSButton, menu: NSMenu) {
        self.button = button
        self.menu = menu
        self.core = core
        self.shortcuts = shortcuts
        super.init()
        menu.delegate = self
        refresh()
    }

    func refresh() {
        guard let core else { return }
        let symbol: String
        let mode: String
        if !core.isConnected {
            symbol = "circle.dashed"
            mode = "core offline"
        } else if core.isRecording {
            symbol = "record.circle.fill"
            mode = "recording"
        } else if core.isPreviewing {
            symbol = "scope"
            mode = "plan preview"
        } else if core.executingPlanID != nil {
            symbol = "bolt.circle.fill"
            mode = "executing"
        } else if core.shownHalo == .frustrated {
            symbol = "exclamationmark.circle"
            mode = "idle (frustration)"
        } else {
            symbol = "circle.circle"
            mode = "idle"
        }
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: "Handiwork \(mode)")
        button.title = core.isRecording ? " REC" : ""
        button.imagePosition = .imageLeading
        button.image?.isTemplate = true
        button.setAccessibilityLabel("Handiwork — \(mode)")
        button.toolTip = "Handiwork — \(mode)"
        rebuildMenu(mode: mode)
    }

    func menuWillOpen(_ menu: NSMenu) {
        refresh()
    }

    private func rebuildMenu(mode: String) {
        guard let core else { return }
        menu.removeAllItems()
        func info(_ s: String) {
            let i = NSMenuItem(title: s, action: nil, keyEquivalent: "")
            i.isEnabled = false
            menu.addItem(i)
        }
        info("Handiwork \(DaemonInfo.version) — \(mode)")
        info("Core: \(core.isConnected ? "connected" : "disconnected")")
        info("Accessibility: \(core.accessibilityGranted ? "granted" : "missing")")
        info("Screen Recording: \(core.screenRecordingGranted ? "granted" : "missing")")
        if let refusal = core.recordingRefusal { info("Recording not started: \(refusal)") }
        menu.addItem(.separator())
        let auto = NSMenuItem(title: "Autopilot: run safe steps without Space", action: #selector(toggleAutopilot), keyEquivalent: "")
        auto.state = core.autopilotAllowed ? .on : .off
        auto.target = self
        menu.addItem(auto)
        let recordTitle = core.isRecording ? "Stop Recording" : "Start Recording"
        let rec = NSMenuItem(title: recordTitle + (shortcuts.record.map { " (\($0.label))" } ?? ""), action: #selector(toggleRecording), keyEquivalent: "")
        rec.target = self
        menu.addItem(rec)
        let prompt = NSMenuItem(title: "Quick Prompt" + (shortcuts.prompt.map { " (\($0.label))" } ?? ""), action: #selector(quickPrompt), keyEquivalent: "")
        prompt.target = self
        menu.addItem(prompt)
        menu.addItem(.separator())
        let ax = NSMenuItem(title: "Open Accessibility Settings…", action: #selector(openAccessibility), keyEquivalent: "")
        ax.target = self
        menu.addItem(ax)
        let screen = NSMenuItem(title: "Open Screen Recording Settings…", action: #selector(openScreenRecording), keyEquivalent: "")
        screen.target = self
        menu.addItem(screen)
        if core.needsScreenRecordingRelaunch {
            let relaunch = NSMenuItem(title: "Relaunch Handiwork to finish setup", action: #selector(relaunch), keyEquivalent: "")
            relaunch.target = self
            menu.addItem(relaunch)
        }
        let quit = NSMenuItem(title: "Quit Handiwork", action: #selector(quit), keyEquivalent: "q")
        quit.target = self
        menu.addItem(quit)
    }

    @objc private func toggleAutopilot() {
        core?.autopilotAllowed.toggle()
    }

    @objc private func toggleRecording() {
        core?.toggleRecordingFromUser()
    }

    @objc private func quickPrompt() {
        onQuickPrompt?()
    }

    @objc private func openAccessibility() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func openScreenRecording() {
        if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture") {
            NSWorkspace.shared.open(url)
        }
    }

    @objc private func relaunch() {
        let bundleURL = Bundle.main.bundleURL
        Task {
            do {
                try await Self.openNewInstance(at: bundleURL)
                NSApp.terminate(nil)
            } catch {
                HandiworkLog.error("Could not relaunch Handiwork")
            }
        }
    }

    /// Starts another copy of the app at `url`, in the background. Off the main actor because the
    /// `NSRunningApplication` it gets back is not Sendable, and Swift 6.0 refuses to bring it onto
    /// the main actor even unused.
    private nonisolated static func openNewInstance(at url: URL) async throws {
        let configuration = NSWorkspace.OpenConfiguration()
        configuration.createsNewApplicationInstance = true
        configuration.activates = false
        _ = try await NSWorkspace.shared.openApplication(at: url, configuration: configuration)
    }

    @objc private func quit() {
        NSApp.terminate(nil)
    }
}

/// Bootstraps the menu-bar agent (or the headless agent with `--no-overlay`).
@MainActor
final class DaemonApp: NSObject, NSApplicationDelegate {
    private let headless: Bool
    private var client: IPCClient?
    private var core: DaemonCore?
    private var overlay: OverlayWindowController?
    private var statusItem: NSStatusItem?
    private var statusController: StatusItemController?
    private let hotkeys = GlobalHotkeys()
    private let tap = PassiveEventTap()
    private var stateMonitor: Task<Void, Never>?
    private var eventLoop: Task<Void, Never>?
    private var workspaceObserver: NSObjectProtocol?

    init(headless: Bool) {
        self.headless = headless
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)

        let url = IPCClient.urlFromEnvironment()
        let client = IPCClient(url: url)
        self.client = client

        let overlayPresenter: any OverlayPresenting
        if headless {
            overlayPresenter = NullOverlay()
        } else {
            let o = OverlayWindowController()
            overlay = o
            overlayPresenter = o
        }

        let probe = SystemInputProbe()
        let tuning = RuntimeTuning(environment: ProcessInfo.processInfo.environment)
        HandiworkLog.info("timing: \(tuning.summary)")
        #if HANDIWORK_BENCHMARK
        HandiworkLog.info("benchmark build")
        if ProcessInfo.processInfo.environment["HANDIWORK_BENCHMARK_AUTOPILOT"] == "1" && !tuning.benchmarkAutopilot {
            HandiworkLog.info("HANDIWORK_BENCHMARK_AUTOPILOT is ignored inside Handiwork.app")
        }
        #endif
        var shortcuts = hotkeys.settings
        if !hotkeys.register(.recordToggle) { shortcuts.record = nil }
        if headless || !hotkeys.register(.quickPrompt) { shortcuts.prompt = nil }
        let sink = SocketSink(client: client)
        let core = DaemonCore(dependencies: .init(
            sink: sink,
            observer: SystemObservationService(probe: probe),
            actuator: SystemActuator(actuator: InputActuator(poster: CGEventPoster(), probe: probe, config: tuning.actuatorConfig)),
            overlay: overlayPresenter,
            hotkeys: hotkeys,
            permissions: SystemPermissions(),
            screens: SystemScreens(),
            probe: probe
        ), config: tuning.coreConfig, shortcuts: shortcuts)
        self.core = core

        if !headless {
            let item = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
            statusItem = item
            if let button = item.button {
                let menu = NSMenu()
                item.menu = menu
                let controller = StatusItemController(core: core, shortcuts: shortcuts, button: button, menu: menu)
                controller.onQuickPrompt = { [weak self] in self?.overlay?.openPrompt() }
                statusController = controller
                core.onStatusChange = { [weak controller] in controller?.refresh() }
            }
        }
        overlay?.onPromptSubmit = { [weak core] mode, text in
            Task { await core?.invoke(mode: mode, prompt: text) }
        }
        if shortcuts.doubleTapOption && !headless {
            core.onQuickPromptRequested = { [weak self] in self?.overlay?.openPrompt() }
        }

        hotkeys.onHotkey = { [weak self, weak core] key in
            switch key {
            case .recordToggle: core?.toggleRecordingFromUser()
            case .quickPrompt: self?.overlay?.openPrompt()
            case .planSpace: core?.hotkeyPressed(.space)
            case .planEscape: core?.hotkeyPressed(.escape)
            }
        }

        sink.onFailure = { [weak core] in core?.connectionDidClose() }
        tap.mayReadCharacters = { [weak core] in core?.canReadRecordingCharacters() == true }
        tap.onEvent = { [weak core] e in core?.noteTapEvent(e) }
        let takeover = TakeoverTap(probe.latch)
        core.startInputTaps = { [tap] in
            takeover.start()
            tap.start()
        }
        core.stopInputTaps = { [tap] in
            takeover.stop()
            tap.stop()
        }
        // Permission onboarding: ask once at launch, never in a loop.
        if !AXIsProcessTrusted() { SystemPermissions.requestAccessibilityOnce() }
        if !CGPreflightScreenCaptureAccess() { _ = CGRequestScreenCaptureAccess() }

        core.refreshLocalState()
        stateMonitor = Task { [weak core] in
            while !Task.isCancelled {
                do { try await Task.sleep(for: .seconds(1)) } catch { return }
                core?.refreshLocalState()
            }
        }

        workspaceObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak core] note in
            let bundleID = (note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication)?.bundleIdentifier ?? ""
            MainActor.assumeIsolated { core?.noteAppActivated(bundleID: bundleID) }
        }

        eventLoop = Task { [weak core] in
            await client.start { event in
                guard let core else { return }
                switch event {
                case .connected(let ticket):
                    sink.generation = ticket
                    core.connectionDidOpen()
                case .disconnected(let reason):
                    HandiworkLog.info("disconnected from core: \(reason)")
                    sink.generation = nil
                    core.connectionDidClose()
                case .message(let data): core.receive(data)
                }
            }
        }
        core.start()
        HandiworkLog.info("Handiwork \(DaemonInfo.version) running (\(headless ? "headless" : "menu bar")), core at \(IPCClient.redacted(url))")
    }

    func applicationWillTerminate(_ notification: Notification) {
        stateMonitor?.cancel()
        tap.stop()
        hotkeys.setPlanHotkeys([])
    }
}
