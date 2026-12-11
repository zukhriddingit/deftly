import CoreGraphics
import Foundation
@testable import HandiworkKit

enum Repo {
    /// …/handiwork
    static let root: URL = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent()  // HandiworkKitTests
        .deletingLastPathComponent()  // Tests
        .deletingLastPathComponent()  // macos-daemon
        .deletingLastPathComponent()  // handiwork

    static let ipcSchema = root.appendingPathComponent("shared/schemas/ipc.schema.json")
    static let ipcExamples = root.appendingPathComponent("shared/schemas/fixtures/ipc_examples.json")

    static func json(_ url: URL) throws -> Any {
        try JSONSerialization.jsonObject(with: Data(contentsOf: url))
    }
}

/// A small JSON Schema (draft 2020-12) checker covering every keyword ipc.schema.json uses:
/// $ref (local), type, enum, const, required, properties, additionalProperties: false, items,
/// anyOf, oneOf, minimum, maximum, minItems, maxItems, minLength, uniqueItems.
struct MiniSchema {
    let root: [String: Any]

    init(url: URL) throws {
        root = try Repo.json(url) as! [String: Any]
    }

    func resolve(_ ref: String) -> [String: Any] {
        precondition(ref.hasPrefix("#/"), "only local refs")
        var cur: Any = root
        for part in ref.dropFirst(2).split(separator: "/") {
            cur = (cur as! [String: Any])[String(part)]!
        }
        return cur as! [String: Any]
    }

    func def(_ name: String) -> [String: Any] { resolve("#/$defs/\(name)") }

    static func isBool(_ v: Any) -> Bool {
        guard let n = v as? NSNumber else { return false }
        return CFGetTypeID(n) == CFBooleanGetTypeID()
    }

    static func typeMatches(_ v: Any, _ t: String) -> Bool {
        switch t {
        case "null": return v is NSNull
        case "boolean": return isBool(v)
        case "integer":
            guard let n = v as? NSNumber, !isBool(v) else { return false }
            return n.doubleValue.rounded() == n.doubleValue
        case "number": return (v as? NSNumber).map { _ in !isBool(v) } ?? false
        case "string": return v is String
        case "array": return v is [Any]
        case "object": return v is [String: Any]
        default: return false
        }
    }

    static func equal(_ a: Any, _ b: Any) -> Bool {
        if a is NSNull && b is NSNull { return true }
        if let x = a as? String, let y = b as? String { return x == y }
        if let x = a as? NSNumber, let y = b as? NSNumber { return isBool(x) == isBool(y) && x == y }
        return false
    }

    /// Returns a list of problems; empty means valid.
    func errors(_ v: Any, _ schema: [String: Any], path: String = "$") -> [String] {
        var out: [String] = []
        if let ref = schema["$ref"] as? String { out += errors(v, resolve(ref), path: path) }
        if let t = schema["type"] {
            let types = (t as? [String]) ?? [t as! String]
            if !types.contains(where: { Self.typeMatches(v, $0) }) { out.append("\(path): expected \(types), got \(type(of: v))") }
        }
        if let e = schema["enum"] as? [Any], !e.contains(where: { Self.equal($0, v) }) { out.append("\(path): \(v) not in enum") }
        if let c = schema["const"], !Self.equal(c, v) { out.append("\(path): expected const \(c)") }
        if let anyOf = schema["anyOf"] as? [[String: Any]], !anyOf.contains(where: { errors(v, $0, path: path).isEmpty }) {
            out.append("\(path): matches no anyOf branch")
        }
        if let oneOf = schema["oneOf"] as? [[String: Any]] {
            let n = oneOf.filter { errors(v, $0, path: path).isEmpty }.count
            if n != 1 { out.append("\(path): matches \(n) oneOf branches") }
        }
        if let n = v as? NSNumber, !Self.isBool(v) {
            if let m = schema["minimum"] as? NSNumber, n.doubleValue < m.doubleValue { out.append("\(path): below minimum") }
            if let m = schema["maximum"] as? NSNumber, n.doubleValue > m.doubleValue { out.append("\(path): above maximum") }
        }
        if let s = v as? String, let m = schema["minLength"] as? Int, s.count < m { out.append("\(path): too short") }
        if let arr = v as? [Any] {
            if let m = schema["maxItems"] as? Int, arr.count > m { out.append("\(path): more than \(m) items") }
            if let m = schema["minItems"] as? Int, arr.count < m { out.append("\(path): fewer than \(m) items") }
            if schema["uniqueItems"] as? Bool == true {
                for i in arr.indices { for j in arr.indices where j > i && Self.equal(arr[i], arr[j]) { out.append("\(path): duplicate items") } }
            }
            if let items = schema["items"] as? [String: Any] {
                for (i, x) in arr.enumerated() { out += errors(x, items, path: "\(path)[\(i)]") }
            }
        }
        if let obj = v as? [String: Any] {
            let props = schema["properties"] as? [String: Any] ?? [:]
            for r in schema["required"] as? [String] ?? [] where obj[r] == nil { out.append("\(path): missing required '\(r)'") }
            if let ap = schema["additionalProperties"] as? Bool, ap == false {
                for k in obj.keys where props[k] == nil { out.append("\(path): unexpected key '\(k)'") }
            }
            for (k, sub) in props {
                if let x = obj[k], let s = sub as? [String: Any] { out += errors(x, s, path: "\(path).\(k)") }
            }
        }
        return out
    }

    func validateEnvelope(_ data: Data) throws -> [String] {
        errors(try JSONSerialization.jsonObject(with: data), root)
    }
}

/// Recursively drops nulls so "omitted" and "null" compare equal.
func stripNulls(_ v: Any) -> Any {
    if let d = v as? [String: Any] {
        var out: [String: Any] = [:]
        for (k, x) in d where !(x is NSNull) { out[k] = stripNulls(x) }
        return out
    }
    if let a = v as? [Any] { return a.map(stripNulls) }
    return v
}

// MARK: - Fakes

/// Thread-safe scripted probe: cursor position and Esc state can change while the actuator runs.
final class FakeProbe: PhysicalInputProbe, @unchecked Sendable {
    private let lock = NSLock()
    private var _cursor: CGPoint
    let latch = TakeoverLatch(available: true)
    var simulatedFocus: InputFocus? = InputFocus(pid: 1, window: "window" as CFString, field: "field" as CFString, recordable: true)
    /// What a hit test at a point finds, when it differs from the focused field (nil: the same).
    var simulatedPointFocus: InputFocus?
    /// The next this many hit tests at a point read nothing, as AX does for a moment after a scroll.
    var unreadablePointReads: Int {
        get { lock.withLock { _unreadable } }
        set { lock.withLock { _unreadable = newValue } }
    }
    private var _unreadable = 0
    /// The default button `returnTarget` reports (what the real probe reads from AX only for a
    /// Return decision); nil leaves the focus as it is.
    var defaultButtonOnReturn: String?
    /// Runs on every `returnTarget` read (to simulate input arriving during those AX calls).
    var onReturnTarget: (@Sendable () -> Void)?
    func returnTarget(_ focus: InputFocus?) -> InputFocus? {
        onReturnTarget?()
        guard var focus, let button = defaultButtonOnReturn else { return focus }
        focus.defaultButton = button
        return focus
    }
    /// Runs on every read of the focused element (not hit tests), with the read's count.
    var onFocusRead: (@Sendable (Int) -> Void)?
    private var focusReads = 0
    /// Runs on every hit test at a point, with its count; what it returns, if anything, is found.
    var onPointRead: (@Sendable (Int) -> InputFocus?)?
    private var pointReads = 0
    var pointReadCount: Int { lock.withLock { pointReads } }
    func focus(at point: CGPoint?) -> InputFocus? {
        if point == nil, let hook = onFocusRead {
            hook(lock.withLock { () -> Int in
                focusReads += 1
                return focusReads
            })
        }
        if point != nil {
            let n = lock.withLock { () -> Int in
                pointReads += 1
                return pointReads
            }
            if let found = onPointRead?(n) { return found }
        }
        if point != nil, lock.withLock({ () -> Bool in
            guard _unreadable > 0 else { return false }
            _unreadable -= 1
            return true
        }) { return nil }
        return point == nil ? simulatedFocus : simulatedPointFocus ?? simulatedFocus
    }
    private var _esc = false
    /// Optional hook run on every cursor read (to simulate the user moving the mouse mid-glide).
    var onRead: (@Sendable (Int) -> CGPoint?)?
    private var reads = 0

    init(cursor: CGPoint = .zero) {
        _cursor = cursor
    }

    var cursor: CGPoint {
        get { lock.withLock { _cursor } }
        set { lock.withLock { _cursor = newValue } }
    }

    var escape: Bool {
        get { lock.withLock { _esc } }
        set { lock.withLock { _esc = newValue } }
    }

    func cursorLocation() -> CGPoint {
        let (n, hook) = lock.withLock { () -> (Int, (@Sendable (Int) -> CGPoint?)?) in
            reads += 1
            return (reads, onRead)
        }
        if let hook, let p = hook(n) { cursor = p }
        return cursor
    }

    func isEscapeDown() -> Bool { escape }

    /// Menu titles the fake screen shows under any point; pressed ones are recorded.
    var menuTitles: [String] = []
    private(set) var pressedMenus: [String] = []
    func pressMenuItem(at point: CGPoint, label: String) -> Bool {
        guard let title = menuTitles.first(where: { MenuMatch.matches(title: $0, label: label) }) else { return false }
        lock.withLock { pressedMenus.append(title) }
        return true
    }
}

/// Records posted events; a mouse move "moves" the fake cursor like the window server would.
final class RecordingPoster: EventPosting, @unchecked Sendable {
    private let lock = NSLock()
    private var _events: [SyntheticEvent] = []
    let probe: FakeProbe
    var failAll = false
    var afterPost: (@Sendable (SyntheticEvent) -> Void)?

    init(probe: FakeProbe) {
        self.probe = probe
    }

    var events: [SyntheticEvent] { lock.withLock { _events } }
    func clear() { lock.withLock { _events.removeAll() } }

    func post(_ event: SyntheticEvent) -> Bool {
        if failAll { return false }
        lock.withLock { _events.append(event) }
        afterPost?(event)
        if case .mouseMove(let p) = event { probe.cursor = p }
        return true
    }
}

@MainActor
final class FakeSink: MessageSink {
    var sent: [OutboundEnvelope] = []
    func send(_ envelope: OutboundEnvelope) { sent.append(envelope) }

    func messages(_ type: String) -> [OutboundEnvelope] { sent.filter { $0.message.type == type } }

    var results: [ExecutionResultPayload] {
        sent.compactMap { if case .executionResult(let r) = $0.message { return r } else { return nil } }
    }

    var confirms: [UserConfirmPlanPayload] {
        sent.compactMap { if case .userConfirmPlan(let r) = $0.message { return r } else { return nil } }
    }
}

@MainActor
final class FakeObserver: ObservationProviding {
    var frontmostApp: (bundleID: String, name: String?)? = ("com.example.editor", "Editor")
    var observeCalls: [(Set<ObserveInclude>, Int, Int)] = []
    var hash: String? = "abcdef0123456789"
    var snapshot = CursorSnapshot(bundleID: "com.example.app", appName: "Example", windowTitle: "Doc", hit: nil)

    func observe(include: Set<ObserveInclude>, maxDepth: Int, maxNodes: Int) async -> ObservationPayload {
        observeCalls.append((include, maxDepth, maxNodes))
        return ObservationPayload(
            bundleID: "com.example.app", appName: "Example", windowTitle: "Doc",
            windowFrame: IPCRect(x: 0, y: 0, w: 100, h: 100),
            axTreeJSON: include.contains(.axTree) ? FixtureFactory.tree() : nil,
            windowB64: include.contains(.window) ? "AAAA" : nil,
            windowImageSize: include.contains(.window) ? IPCSize(w: 100, h: 100) : nil,
            cropB64: include.contains(.crop) ? "AAAA" : nil,
            cropFrame: include.contains(.crop) ? IPCRect(x: 0, y: 0, w: 512, h: 512) : nil,
            imageMediaType: include.isDisjoint(with: [.window, .crop]) ? nil : .jpeg,
            screenScale: 1, cursor: IPCPoint(x: 1, y: 2)
        )
    }

    func cursorSnapshot(at p: CGPoint) async -> CursorSnapshot { snapshot }
    func focusedWindowHash() async -> String? { hash }

    var recordingPage = TargetPage.outside
    var windowPage: String?
    func recordingContext(for capture: RecorderCore.Capture) async -> RecordingContext {
        RecordingContext(node: AXNode(role: "AXButton", title: "OK"), selector: AXSelector(role: "AXButton", title: "OK"),
                         anchorCropB64: nil, bundleID: "com.example.app", windowTitle: "Doc", windowFrame: nil,
                         pageOrigin: recordingPage.origin(window: windowPage))
    }
}

@MainActor
final class FakeActuator: StepActuating {
    var performed: [ExecuteStepPayload] = []
    /// The focus each step was performed with (what typing is held to).
    var focuses: [InputFocus?] = []
    /// What each click's point was judged to hold, for the check before the press.
    var presses: [PressJudgement?] = []
    var outcome: ActuationOutcome = .completed(cursor: CGPoint(x: 428, y: 318))
    var delay: TimeInterval = 0
    /// Runs as the step is performed (what the step itself changes on screen, such as focus).
    var onPerform: (@MainActor (ExecuteStepPayload) -> Void)?
    let probe: FakeProbe?

    init(probe: FakeProbe? = nil) {
        self.probe = probe
    }

    func perform(_ step: ExecuteStepPayload, focus: InputFocus?, press: PressJudgement?) async -> ActuationOutcome {
        performed.append(step)
        focuses.append(focus)
        presses.append(press)
        onPerform?(step)
        if delay > 0 { try? await Task.sleep(for: .milliseconds(Int(delay * 1000))) }
        if Task.isCancelled { return .aborted(.cancelled) }
        if case .completed(let p) = outcome { probe?.cursor = p }
        return outcome
    }
}

@MainActor
final class FakeOverlay: OverlayPresenting {
    var flightPath: FlightPathPreviewPayload?
    var confirmBar: ConfirmBar?
    var recordingDisplay: RecordingDisplay = .hidden
    func setRecordingDisplay(_ display: RecordingDisplay) { recordingDisplay = display }
    var clearedFlightPath = 0
    var halo: HaloState = .idle
    var ghost: GhostGuideStepPayload?
    var tooltip: HUDTooltipPayload?

    func showFlightPath(_ preview: FlightPathPreviewPayload, confirmBar: ConfirmBar?) {
        flightPath = preview
        self.confirmBar = confirmBar
    }
    func setActiveStep(_ stepID: String?) {}
    func clearFlightPath() {
        flightPath = nil
        clearedFlightPath += 1
    }
    func showGhostGuide(_ step: GhostGuideStepPayload) { ghost = step }
    func clearGhostGuide() { ghost = nil }
    func showTooltip(_ tooltip: HUDTooltipPayload) { self.tooltip = tooltip }
    func clearTooltip() { tooltip = nil }
    func setHalo(_ state: HaloState) { halo = state }
}

@MainActor
final class FakeHotkeys: PlanHotkeyRegistering {
    var registered: Set<PlanHotkey> = []
    var history: [Set<PlanHotkey>] = []
    var beforeRegistration: ((Set<PlanHotkey>) -> Void)?
    func setPlanHotkeys(_ keys: Set<PlanHotkey>) {
        beforeRegistration?(keys)
        registered = keys
        history.append(keys)
    }
}

@MainActor
final class FakePreference: AutopilotPreference {
    var autopilotAllowed = true
}

@MainActor
final class FakePermissions: PermissionChecking {
    var axTrusted: Bool
    var screenCaptureOK = true
    init(axTrusted: Bool) {
        self.axTrusted = axTrusted
    }
}

@MainActor
final class FakeScreens: ScreensProviding {
    func screens() -> [ScreenDescriptor] { Layouts.thisMac }
}

enum Layouts {
    static let main = ScreenDescriptor(appKitFrame: CGRect(x: 0, y: 0, width: 3440, height: 1440), scale: 1, isPrimary: true)
    static let builtIn = ScreenDescriptor(appKitFrame: CGRect(x: -1512, y: 458, width: 1512, height: 982), scale: 2, isPrimary: false)
    static let thisMac = [main, builtIn]
}

/// Builds a DaemonCore wired to fakes, with fast timings.
@MainActor
struct Harness {
    let sink = FakeSink()
    let observer = FakeObserver()
    let actuator: FakeActuator
    let overlay = FakeOverlay()
    let hotkeys = FakeHotkeys()
    let preference = FakePreference()
    let permissions: FakePermissions
    let probe: FakeProbe
    let core: DaemonCore
    let clock: any DaemonClock

    func pressSpace() {
        probe.latch.spaceKeyDown(pid: 0, state: 1, at: clock.now())
        core.hotkeyPressed(.space)
    }

    init(trusted: Bool = true, screenRecording: Bool = true, headless: Bool = false, clock: any DaemonClock = SystemClock(), configure: (inout DaemonCore.Config) -> Void = { _ in }) {
        self.clock = clock
        probe = FakeProbe(cursor: CGPoint(x: 100, y: 100))
        actuator = FakeActuator(probe: probe)
        permissions = FakePermissions(axTrusted: trusted)
        permissions.screenCaptureOK = screenRecording
        var config = DaemonCore.Config()
        config.autoConfirmDelay = 0.05
        config.pollInterval = 0.005
        config.settleDelay = 0.01
        configure(&config)
        core = DaemonCore(dependencies: .init(
            sink: sink, observer: observer, actuator: actuator, overlay: headless ? NullOverlay() as any OverlayPresenting : overlay, hotkeys: hotkeys,
            permissions: permissions, screens: FakeScreens(), probe: probe, clock: clock
        ), config: config, preference: preference)
        core.connectionDidOpen()
        sink.sent.removeAll()
    }

    func deliver(_ json: String) {
        core.receive(Data(json.utf8))
    }

    /// Waits until `condition` holds or `timeout` passes.
    func waitUntil(timeout: TimeInterval = 2, _ condition: @MainActor () -> Bool) async -> Bool {
        let deadline = Date().addingTimeInterval(timeout)
        while Date() < deadline {
            if condition() { return true }
            try? await Task.sleep(for: .milliseconds(5))
        }
        return condition()
    }
}

func previewJSON(plan: String = "p1", autoConfirm: Bool = false, risks: [RiskLevel] = [.safe, .safe]) -> String {
    let steps = risks.enumerated().map { i, r in
        #"{"step_id":"s\#(i + 1)","index":\#(i + 1),"x":428,"y":318,"bbox":null,"action":"click","label":"Step \#(i + 1)","risk_level":"\#(r.rawValue)"}"#
    }.joined(separator: ",")
    return #"{"id":"prev-\#(plan)","ts":1,"type":"flight_path_preview","payload":{"plan_id":"\#(plan)","source":"compiled_skill","estimated_ms":280,"auto_confirm":\#(autoConfirm),"steps":[\#(steps)]}}"#
}

func stepJSON(id: String = "e1", plan: String = "p1", step: String = "s1", action: String = "click", risk: RiskLevel = .safe,
              confirmed: Bool? = true, extra: String = #","x":428,"y":318"#) -> String {
    let c = confirmed.map { #","confirmed":\#($0)"# } ?? ""
    return #"{"id":"\#(id)","ts":2,"type":"execute_step","payload":{"plan_id":"\#(plan)","step_id":"\#(step)","action":"\#(action)","risk_level":"\#(risk.rawValue)"\#(c)\#(extra)}}"#
}

/// `AXInspector.readSettledTree` without the live reads and the sleep.
func settleAfterWake(justEnabled: Bool = true, originOnly: Bool = false, read: () -> AXTree) -> AXTree {
    var tree = read()
    var wait = WebAccessibilityPolicy.WakeWait(justEnabled: justEnabled, originOnly: originOnly)
    while wait.wantsAnotherRead(after: tree) { tree = read() }
    return tree
}

/// Counts calls to a callback that may run off the test's actor.
final class CallCount: @unchecked Sendable {
    private let lock = NSLock()
    private var count = 0
    func record() { lock.withLock { count += 1 } }
    var value: Int { lock.withLock { count } }
}
