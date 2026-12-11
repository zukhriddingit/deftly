import AppKit
import HandiworkKit

/// Command-line modes used for verification without a human. None of them shows a window, posts
/// input, installs an event tap or triggers a permission prompt.
@MainActor
enum CLI {
    typealias Mode = DaemonArguments.Mode

    static func parse(_ args: [String]) -> Mode { DaemonArguments.parse(args) }

    static var usage: String { DaemonArguments.usage }

    static func printJSON(_ data: Data) {
        FileHandle.standardOutput.write(data)
        FileHandle.standardOutput.write(Data("\n".utf8))
    }

    struct SelftestReport: Encodable {
        let daemonVersion: String
        let axTrusted: Bool
        let screenCaptureOK: Bool
        let screens: [ScreenInfo]
        let wsURL: String
        let promptHotkey: String
        let recordHotkey: String
        let doubleTapOption: Bool
        let pid: Int32

        enum CodingKeys: String, CodingKey {
            case daemonVersion = "daemon_version"
            case axTrusted = "ax_trusted"
            case screenCaptureOK = "screen_capture_ok"
            case screens
            case wsURL = "ws_url"
            case promptHotkey = "prompt_hotkey"
            case recordHotkey = "record_hotkey"
            case doubleTapOption = "double_tap_option"
            case pid
        }
    }

    /// `--selftest`: non-prompting permission checks only (`AXIsProcessTrusted`, `CGPreflightScreenCaptureAccess`).
    static func selftest() -> Int32 {
        let mapper = CoordinateMapper(screens: SystemScreens.current())
        let screens = zip(mapper.screens, mapper.cgScreenFrames).map {
            ScreenInfo(frame: IPCRect($1), scale: Double($0.scale), isMain: $0.isPrimary)
        }
        let shortcuts = HotkeySettings.fromEnvironment()
        let report = SelftestReport(daemonVersion: DaemonInfo.version, axTrusted: AXIsProcessTrusted(),
                                    screenCaptureOK: CGPreflightScreenCaptureAccess(), screens: screens,
                                    wsURL: IPCClient.redacted(IPCClient.urlFromEnvironment()),
                                    promptHotkey: shortcuts.prompt?.label ?? "none", recordHotkey: shortcuts.record?.label ?? "none",
                                    doubleTapOption: shortcuts.doubleTapOption, pid: ProcessInfo.processInfo.processIdentifier)
        do {
            printJSON(try IPCCodec.makeEncoder(pretty: false).encode(report))
            return 0
        } catch {
            HandiworkLog.error("selftest: \(error)")
            return 1
        }
    }

    /// `--emit-fixtures DIR`.
    static func emitFixtures(to dir: String) -> Int32 {
        let url = URL(fileURLWithPath: dir, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
            for (name, env) in FixtureFactory.envelopes() {
                try IPCCodec.encode(env, pretty: true).write(to: url.appendingPathComponent("\(name).json"))
            }
            HandiworkLog.info("wrote \(FixtureFactory.envelopes().count) fixtures to \(url.path)")
            return 0
        } catch {
            HandiworkLog.error("emit-fixtures: \(error)")
            return 1
        }
    }

    struct CLIError: Error {
        let message: String
    }

    /// Resolves `--bundle` / `--pid` to a running app. Nil target means frontmost.
    static func resolve(_ target: DumpOptions.Target) -> Result<NSRunningApplication?, CLIError> {
        switch target {
        case .frontmost:
            return .success(nil)
        case .bundle(let id):
            guard let app = NSRunningApplication.runningApplications(withBundleIdentifier: id).first(where: { !$0.isTerminated }) else {
                return .failure(CLIError(message: "no running app with bundle id \(id)"))
            }
            return .success(app)
        case .pid(let pid):
            guard let app = NSRunningApplication(processIdentifier: pid_t(pid)) else {
                return .failure(CLIError(message: "no running app with pid \(pid)"))
            }
            return .success(app)
        }
    }

    /// `--dump-observation`: read-only unless `--enable-web-ax`. Without Accessibility the AX tree is null.
    static func dumpObservation(_ options: DumpOptions) async -> Int32 {
        let app: NSRunningApplication?
        switch resolve(options.target) {
        case .success(let a): app = a
        case .failure(let why):
            HandiworkLog.error(why.message)
            return 1
        }
        let inspector = AXInspector(enablesWebAccessibility: options.enableWebAX)
        for i in 0..<options.repeatCount {
            if i > 0 { try? await Task.sleep(for: .milliseconds(options.intervalMs)) }
            let code = options.summary
                ? await printSummary(options, app: app, inspector: inspector)
                : await printEnvelope(options, app: app, inspector: inspector)
            if code != 0 { return code }
        }
        return 0
    }

    private static func printEnvelope(_ options: DumpOptions, app: NSRunningApplication?, inspector: AXInspector) async -> Int32 {
        let service = SystemObservationService(inspector: inspector)
        let obs = await service.observe(include: options.include, maxDepth: options.maxDepth, maxNodes: options.maxNodes,
                                        pid: app?.processIdentifier)
        do {
            printJSON(try IPCCodec.encode(OutboundEnvelope(message: .observation(obs))))
            return 0
        } catch {
            HandiworkLog.error("dump-observation: \(error)")
            return 1
        }
    }

    /// Counts only: no titles, values, descriptions or images are printed.
    private static func printSummary(_ options: DumpOptions, app explicit: NSRunningApplication?, inspector: AXInspector) async -> Int32 {
        guard let app = explicit ?? NSWorkspace.shared.frontmostApplication else {
            HandiworkLog.error("no frontmost app")
            return 1
        }
        let bundleID = app.bundleIdentifier ?? ""
        let pid = app.processIdentifier
        let start = ContinuousClock.now
        let tree = await inspector.dumpFocusedWindowTree(pid: pid, bundleID: bundleID, appName: app.localizedName,
                                                         maxDepth: options.maxDepth, maxNodes: options.maxNodes)
        let elapsed = ContinuousClock.now - start
        let ms = Double(elapsed.components.seconds) * 1000 + Double(elapsed.components.attoseconds) / 1e15
        let summary = TreeSummary.make(tree: tree, bundleID: bundleID, pid: Int(pid), axTrusted: AXIsProcessTrusted(),
                                       webAXRequested: options.enableWebAX, maxDepth: options.maxDepth,
                                       maxNodes: options.maxNodes, treeMs: ms)
        do {
            printJSON(try IPCCodec.makeEncoder().encode(summary))
            return 0
        } catch {
            HandiworkLog.error("summary: \(error)")
            return 1
        }
    }
}
