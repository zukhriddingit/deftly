import AppKit
import ApplicationServices
import CoreGraphics
import Foundation

/// The connected screens, read from NSScreen.
@MainActor
public final class SystemScreens: ScreensProviding {
    public init() {}

    public func screens() -> [ScreenDescriptor] { Self.current() }

    public static func current() -> [ScreenDescriptor] {
        let all = NSScreen.screens
        return all.enumerated().map { i, s in
            let id = (s.deviceDescription[NSDeviceDescriptionKey("NSScreenNumber")] as? NSNumber)?.uint32Value
            // NSScreen.screens[0] is always the primary display (menu bar, AppKit origin).
            return ScreenDescriptor(appKitFrame: s.frame, scale: s.backingScaleFactor, isPrimary: i == 0, displayID: id)
        }
    }
}

/// Live permission state. Uses the non-prompting checks only.
@MainActor
public final class SystemPermissions: PermissionChecking {
    public init() {}
    public var axTrusted: Bool { AXIsProcessTrusted() }
    public var screenCaptureOK: Bool { CGPreflightScreenCaptureAccess() }

    /// Shows the system Accessibility prompt. Call once at launch, never in a loop.
    @discardableResult
    public static func requestAccessibilityOnce() -> Bool {
        let key = "AXTrustedCheckOptionPrompt" as CFString
        return AXIsProcessTrustedWithOptions([key: true] as CFDictionary)
    }
}

/// Bridges DaemonCore to the InputActuator actor.
@MainActor
public final class SystemActuator: StepActuating {
    let actuator: InputActuator

    public init(actuator: InputActuator = InputActuator(poster: CGEventPoster(), probe: SystemInputProbe())) {
        self.actuator = actuator
    }

    public func perform(_ step: ExecuteStepPayload, focus: InputFocus?, press: PressJudgement?) async -> ActuationOutcome {
        await actuator.perform(step, focus: focus, press: press)
    }
}

/// Builds observations from the AX tree, the window list and ScreenCaptureKit.
@MainActor
public final class SystemObservationService: ObservationProviding {
    let inspector: AXInspector
    let cropper: ScreenCropper
    let probe: any PhysicalInputProbe
    private let ownPID = ProcessInfo.processInfo.processIdentifier

    public init(inspector: AXInspector = AXInspector(), cropper: ScreenCropper = ScreenCropper(), probe: any PhysicalInputProbe = SystemInputProbe()) {
        self.inspector = inspector
        self.cropper = cropper
        self.probe = probe
    }

    struct FrontApp {
        var pid: pid_t
        var bundleID: String
        var name: String?
    }

    func frontApp() -> FrontApp? {
        guard let app = NSWorkspace.shared.frontmostApplication else { return nil }
        return FrontApp(pid: app.processIdentifier, bundleID: app.bundleIdentifier ?? "", name: app.localizedName)
    }

    public var frontmostApp: (bundleID: String, name: String?)? {
        frontApp().map { ($0.bundleID, $0.name) }
    }

    public func observe(include: Set<ObserveInclude>, maxDepth: Int, maxNodes: Int) async -> ObservationPayload {
        await observe(include: include, maxDepth: maxDepth, maxNodes: maxNodes, pid: nil)
    }

    /// The running app with this pid, if any.
    func app(pid: pid_t) -> FrontApp? {
        guard let app = NSRunningApplication(processIdentifier: pid) else { return nil }
        return FrontApp(pid: pid, bundleID: app.bundleIdentifier ?? "", name: app.localizedName)
    }

    /// Observation of a specific app (`pid`), or of the frontmost app when `pid` is nil. The target
    /// app is not brought to the front.
    public func observe(include: Set<ObserveInclude>, maxDepth: Int, maxNodes: Int, pid: pid_t?) async -> ObservationPayload {
        let cursor = probe.cursorLocation()
        let mapper = CoordinateMapper(screens: SystemScreens.current())
        guard let app = pid.map({ self.app(pid: $0) }) ?? frontApp() else {
            return ObservationPayload(bundleID: "", screenScale: Double(mapper.scale(atCG: cursor)), cursor: IPCPoint(cursor))
        }
        return await observationWithImages(include: include, cursor: cursor) {
            await self.windowContext(app: app, cursor: cursor, mapper: mapper, includeTree: include.contains(.axTree),
                                     wantsImage: include.contains(.window), maxDepth: maxDepth, maxNodes: maxNodes)
        }
    }

    /// The observation without images, the window to capture, and whether it waited for a dialog.
    private func windowContext(app: FrontApp, cursor: CGPoint, mapper: CoordinateMapper, includeTree: Bool,
                               wantsImage: Bool, maxDepth: Int,
                               maxNodes: Int) async -> (ObservationPayload, WindowListEntry?, Bool) {
        // The app's windows before the tree is read: the walked window's number must be the same
        // in them and after (`WindowList.walkedNumber`; Codex, round 29).
        let listsBefore = WindowList.windowsAndPanels(of: Int(app.pid))
        let tree = await inspector.dumpFocusedWindowTree(pid: app.pid, bundleID: app.bundleID, appName: app.name,
                                                         maxDepth: maxDepth, maxNodes: maxNodes, originOnly: !includeTree)
        let axFrame = WindowCapture.usable(tree?.windowFrame?.cgRect).map { IPCRect($0) }
        let axTitle = tree?.windowTitle
        var (windows, panels) = WindowList.windowsAndPanels(of: Int(app.pid))
        let role = tree.flatMap(WindowCapture.windowRole(in:))
        let subrole = tree.flatMap(WindowCapture.windowSubrole(in:))
        // Only an image needs the dialog on screen; a tree-only read never waits.
        let deadline = ContinuousClock.now + .milliseconds(1200)
        var waited = false
        while wantsImage, WindowCapture.shouldLookAgain(windows: windows, panels: panels, axFrame: axFrame?.cgRect,
                                                        axTitle: axTitle, role: role, subrole: subrole),
              ContinuousClock.now < deadline {
            waited = true
            try? await Task.sleep(for: .milliseconds(100))
            (windows, panels) = WindowList.windowsAndPanels(of: Int(app.pid))
        }
        let entry = WindowCapture.settledSource(windows: windows, panels: panels, axFrame: axFrame?.cgRect,
                                                axTitle: axTitle, role: role, subrole: subrole, pid: Int(app.pid))
        let windowFrame = axFrame ?? entry.map { IPCRect($0.frame) }
        let title = axTitle ?? entry?.title
        let center = windowFrame?.center.cgPoint ?? cursor
        let scale = mapper.scale(atCG: center)

        // The walked window's own number, not the app's front entry (full-haiku-49): another window
        // with the same frame and title changes it (Codex, round 28).
        let number = WindowList.walkedNumber(before: listsBefore, after: (windows, panels),
                                             axFrame: axFrame?.cgRect, axTitle: axTitle)
        let observation = ObservationPayload(bundleID: app.bundleID, appName: app.name, windowTitle: title,
                                             windowFrame: windowFrame, axTreeJSON: includeTree ? tree : nil, screenScale: Double(scale),
                                             cursor: IPCPoint(cursor), windowNumber: number, pageOrigin: tree?.pageOrigin)
        return (observation, entry, waited)
    }

    func observationWithImages(include: Set<ObserveInclude>, cursor: CGPoint,
                               context: () async -> (ObservationPayload, WindowListEntry?, Bool)) async -> ObservationPayload {
        async let early = include.contains(.crop) ? cropper.captureCrop(center: cursor) : nil
        let (base, entry, waited) = await context()
        // A crop taken while a dialog was still appearing shows what was behind it: take it again.
        let first = await early
        let crop = waited && include.contains(.crop) ? await cropper.captureCrop(center: cursor) : first
        var observation = base
        if include.contains(.window) {
            // full-haiku-39: one observation came back without a window image and nothing said
            // why. Say which step failed; the core takes the picture again when it needs one.
            if let entry,
               let image = await cropper.captureWindow(windowID: entry.windowID, frame: entry.frame,
                                                       scale: observation.screenScale, byRegion: entry.byRegion) {
                observation.windowB64 = image.base64
                observation.windowImageSize = image.pixelSize
                observation.windowFrame = image.frame
                observation.imageMediaType = .jpeg
            } else if let entry {
                HandiworkLog.info("window image missing: capture of window \(entry.windowID) failed (by region: \(entry.byRegion), "
                                + "frame \(entry.frame))")
            } else {
                HandiworkLog.info("window image missing: no window of \(base.bundleID) in the window list")
            }
        }
        if let image = crop {
            observation.cropB64 = image.base64
            observation.cropFrame = image.frame
            observation.imageMediaType = .jpeg
        }
        return observation
    }

    public func cursorSnapshot(at p: CGPoint) async -> CursorSnapshot {
        let app = frontApp()
        let hit = await inspector.hit(at: p)
        var title: String?
        if let app {
            title = await inspector.focusedWindowInfo(pid: app.pid)?.title
                ?? WindowList.frontWindow(of: Int(app.pid))?.title
        }
        return CursorSnapshot(bundleID: app?.bundleID ?? "", appName: app?.name, windowTitle: title, hit: hit)
    }

    public func focusedWindowHash() async -> String? {
        guard let app = frontApp() else { return nil }
        return await inspector.focusedWindowHash(pid: app.pid)
    }

    public func recordingContext(for capture: RecorderCore.Capture) async -> RecordingContext {
        let app = frontApp()
        let bundleID = app?.bundleID ?? ""
        let inspector = self.inspector
        let cropper = self.cropper
        var hit: AXHit?
        var cropAt: CGPoint?
        switch capture {
        case .pointer(let p), .scroll(let p):
            hit = await inspector.hit(at: p, includePage: true)
            if let hit, !([hit.node] + hit.ancestors).contains(where: { $0.role == "AXSecureTextField" || $0.subrole == "AXSecureTextField" }),
               probe.focus(at: p)?.recordable == true, probe.focus(at: nil)?.recordable == true {
                cropAt = p
            }
        case .focused, .hotkey:
            if let app { hit = await inspector.focusedElement(pid: app.pid, includePage: capture == .focused) }
        }
        // The crop is taken while the window tree is read, not before it: the page can change once
        // the click lands, and a clicked group's control is found in this tree (RecordedTarget).
        let anchorAt = cropAt
        async let cropped = Self.anchorCrop(cropper, at: anchorAt)
        var window: AXInspector.WindowInfo?
        var tree: AXTree?
        if let app {
            tree = await inspector.dumpFocusedWindowTree(pid: app.pid, bundleID: bundleID, appName: app.name,
                                                         maxDepth: ObserveRequestPayload.defaultMaxDepth,
                                                         maxNodes: ObserveRequestPayload.defaultMaxNodes, originOnly: hit == nil)
            window = await inspector.focusedWindowInfo(pid: app.pid)
            if window == nil, let e = WindowList.frontWindow(of: Int(app.pid)) {
                window = AXInspector.WindowInfo(title: e.title, frame: IPCRect(e.frame))
            }
        }
        let pageOrigin = (hit?.targetPage ?? .outside).origin(window: tree?.pageOrigin)
        let crop = await cropped
        if case .pointer(let p) = capture, let h = hit {
            // Bind the click to the control, not to the text or group hit-testing returned.
            let target = RecordedTarget.refine(h, at: p, tree: tree?.nodes)
            hit = AXHit(node: target.node, ancestors: target.ancestors, pid: h.pid)
        }
        let selector = hit.map { AXSelectorBuilder.selector(for: $0.node, ancestors: $0.ancestors, tree: tree?.nodes) }
        return RecordingContext(node: hit?.node, selector: selector, anchorCropB64: crop?.base64, bundleID: bundleID,
                                windowTitle: window?.title, windowFrame: window?.frame, pageOrigin: pageOrigin)
    }

    private static func anchorCrop(_ cropper: ScreenCropper, at point: CGPoint?) async -> CapturedImage? {
        guard let point else { return nil }
        return await cropper.captureCrop(center: point, sizePx: CaptureGeometry.anchorSizePx, crosshair: false)
    }
}
