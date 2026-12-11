import CoreGraphics
import Foundation

// Seams between the daemon's logic (DaemonCore) and the system. Real implementations live next to
// the system code; tests supply fakes.

@MainActor
public protocol MessageSink: AnyObject, Sendable {
    func send(_ envelope: OutboundEnvelope)
}

/// What the tick loop needs about the cursor.
public struct CursorSnapshot: Sendable, Equatable {
    public var bundleID: String
    public var appName: String?
    public var windowTitle: String?
    public var hit: AXHit?

    public init(bundleID: String, appName: String?, windowTitle: String?, hit: AXHit?) {
        self.bundleID = bundleID
        self.appName = appName
        self.windowTitle = windowTitle
        self.hit = hit
    }
}

/// Context attached to a recorded action.
public struct RecordingContext: Sendable, Equatable {
    public var node: AXNode?
    public var selector: AXSelector?
    public var anchorCropB64: String?
    public var bundleID: String
    public var windowTitle: String?
    public var windowFrame: IPCRect?
    public var pageOrigin: String?

    public init(node: AXNode?, selector: AXSelector?, anchorCropB64: String?, bundleID: String, windowTitle: String?, windowFrame: IPCRect?, pageOrigin: String? = nil) {
        self.node = node
        self.selector = selector
        self.anchorCropB64 = anchorCropB64
        self.bundleID = bundleID
        self.windowTitle = windowTitle
        self.windowFrame = windowFrame
        self.pageOrigin = pageOrigin
    }
}

@MainActor
public protocol ObservationProviding: AnyObject, Sendable {
    var frontmostApp: (bundleID: String, name: String?)? { get }
    func observe(include: Set<ObserveInclude>, maxDepth: Int, maxNodes: Int) async -> ObservationPayload
    func cursorSnapshot(at p: CGPoint) async -> CursorSnapshot
    /// `post_ax_hash` of the frontmost app's focused window, nil without Accessibility.
    func focusedWindowHash() async -> String?
    func recordingContext(for capture: RecorderCore.Capture) async -> RecordingContext
}

@MainActor
public protocol StepActuating: AnyObject, Sendable {
    /// `press`: what was judged under a click's point, judged again just before the press.
    func perform(_ step: ExecuteStepPayload, focus: InputFocus?, press: PressJudgement?) async -> ActuationOutcome
}

public enum RecordingDisplay: Sendable { case hidden, consent, recording }

@MainActor
public protocol OverlayPresenting: AnyObject, Sendable {
    func setRecordingDisplay(_ display: RecordingDisplay)
    func showFlightPath(_ preview: FlightPathPreviewPayload, confirmBar: ConfirmBar?)
    /// Marks a step as running / done on the drawn path.
    func setActiveStep(_ stepID: String?)
    func clearFlightPath()
    func showGhostGuide(_ step: GhostGuideStepPayload)
    func clearGhostGuide()
    func showTooltip(_ tooltip: HUDTooltipPayload)
    func clearTooltip()
    func setHalo(_ state: HaloState)
}

/// Registers Space / Esc only while a plan preview is on screen.
@MainActor
public protocol PlanHotkeyRegistering: AnyObject, Sendable {
    func setPlanHotkeys(_ keys: Set<PlanHotkey>)
}

@MainActor
public protocol AutopilotPreference: AnyObject {
    var autopilotAllowed: Bool { get set }
}

extension UserDefaults: AutopilotPreference {
    public var autopilotAllowed: Bool {
        get { bool(forKey: "autopilotAllowed") }
        set { set(newValue, forKey: "autopilotAllowed") }
    }
}

@MainActor
public protocol PermissionChecking: AnyObject, Sendable {
    var axTrusted: Bool { get }
    var screenCaptureOK: Bool { get }
}

@MainActor
public protocol ScreensProviding: AnyObject, Sendable {
    func screens() -> [ScreenDescriptor]
}

/// Monotonic time and sleeping, injectable for tests.
public protocol DaemonClock: Sendable {
    /// Seconds, monotonic.
    func now() -> TimeInterval
    func sleep(_ seconds: TimeInterval) async
}

public struct SystemClock: DaemonClock {
    public init() {}
    public func now() -> TimeInterval { ProcessInfo.processInfo.systemUptime }
    public func sleep(_ seconds: TimeInterval) async {
        guard seconds > 0 else {
            await Task.yield()
            return
        }
        try? await Task.sleep(for: .milliseconds(Int((seconds * 1000).rounded())), tolerance: .milliseconds(2))
    }
}

/// No overlay (headless `--no-overlay` mode).
@MainActor
public final class NullOverlay: OverlayPresenting {
    public init() {}
    public func setRecordingDisplay(_ display: RecordingDisplay) {}
    public func showFlightPath(_ preview: FlightPathPreviewPayload, confirmBar: ConfirmBar?) {}
    public func setActiveStep(_ stepID: String?) {}
    public func clearFlightPath() {}
    public func showGhostGuide(_ step: GhostGuideStepPayload) {}
    public func clearGhostGuide() {}
    public func showTooltip(_ tooltip: HUDTooltipPayload) {}
    public func clearTooltip() {}
    public func setHalo(_ state: HaloState) {}
}

/// Stderr logging. Stdout is reserved for the JSON the command-line modes print.
public enum HandiworkLog {
    public static func info(_ message: @autoclosure () -> String) {
        write("info", message())
    }

    public static func error(_ message: @autoclosure () -> String) {
        write("error", message())
    }

    private static func write(_ level: String, _ message: String) {
        let line = "[handiwork \(level)] \(message)\n"
        FileHandle.standardError.write(Data(line.utf8))
    }
}
