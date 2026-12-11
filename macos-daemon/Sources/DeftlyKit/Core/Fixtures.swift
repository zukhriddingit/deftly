import CoreGraphics
import Foundation

/// An in-memory accessibility element, for fixtures and tests.
public struct FixtureElement: AXTreeElement, Sendable {
    public var snap: AXElementSnapshot
    public var kids: [FixtureElement]

    public init(_ snap: AXElementSnapshot, _ kids: [FixtureElement] = []) {
        self.snap = snap
        self.kids = kids
    }

    public func snapshot() -> AXElementSnapshot { snap }
    public func children() -> [FixtureElement] { kids }
}

/// Example outgoing messages built with the real models, tree builder, selector builder, hasher and
/// encoders. `--emit-fixtures` writes these; `make test-swift` validates them against the schema.
public enum FixtureFactory {
    static func el(_ role: String, _ title: String? = nil, _ frame: CGRect?, subrole: String? = nil, identifier: String? = nil,
                   dom: String? = nil, value: String? = nil, actions: [String] = [], focused: Bool = false,
                   selected: Bool? = nil, hidden: Bool? = nil, menuKey: String? = nil, menuModifiers: Int? = nil,
                   _ kids: [FixtureElement] = []) -> FixtureElement {
        FixtureElement(AXElementSnapshot(role: role, subrole: subrole, title: title, identifier: identifier, domIdentifier: dom,
                                         value: value, frame: frame, enabled: true, focused: focused, hidden: hidden,
                                         selected: selected, actions: actions, menuKey: menuKey, menuModifiers: menuModifiers), kids)
    }

    /// A Chromium-like window on the built-in (left, Retina) display: negative x, web nodes with
    /// AXDOMIdentifier, a zero-size spacer and a hidden node that must be dropped.
    public static var window: FixtureElement {
        el("AXWindow", "Settings sandbox", CGRect(x: -1400, y: 40, width: 1200, height: 880), subrole: "AXStandardWindow", actions: ["AXRaise"], [
            el("AXGroup", nil, CGRect(x: -1400, y: 40, width: 0, height: 0), [  // zero-size wrapper: dropped, children kept
                el("AXWebArea", "Settings sandbox", CGRect(x: -1400, y: 120, width: 1200, height: 800), [
                    el("AXGroup", "Toolbar", CGRect(x: -1300, y: 130, width: 900, height: 56), [
                        el("AXButton", "Export", CGRect(x: -1120, y: 140, width: 96, height: 36), dom: "btn-export", actions: ["AXPress"]),
                        el("AXButton", "Export", CGRect(x: -1000, y: 140, width: 96, height: 36), dom: "btn-export-2", actions: ["AXPress"]),
                        el("AXButton", "Hidden", CGRect(x: -900, y: 140, width: 96, height: 36), hidden: true),
                    ]),
                    el("AXTextField", "File name", CGRect(x: -1120, y: 200, width: 240, height: 32), dom: "input-filename", value: "", actions: ["AXConfirm"]),
                    el("AXTextField", "Password", CGRect(x: -1120, y: 240, width: 240, height: 32), subrole: "AXSecureTextField", value: "hunter2"),
                    el("AXStaticText", nil, CGRect(x: -1120, y: 290, width: 300, height: 18), value: "3 rows selected"),
                ]),
            ]),
        ])
    }

    public static var menuBar: FixtureElement {
        el("AXMenuBar", nil, CGRect(x: 0, y: 0, width: 3440, height: 25), [
            el("AXMenuBarItem", "Apple", CGRect(x: 8, y: 0, width: 30, height: 25), actions: ["AXPress"], selected: false, [
                el("AXMenu", nil, CGRect(x: 8, y: 25, width: 200, height: 300), [el("AXMenuItem", "About This Mac", CGRect(x: 8, y: 30, width: 200, height: 22))]),
            ]),
            el("AXMenuBarItem", "File", CGRect(x: 150, y: 0, width: 38, height: 25), actions: ["AXPress"], selected: true, [
                el("AXMenu", nil, CGRect(x: 150, y: 25, width: 220, height: 120), [
                    el("AXMenuItem", "New Window", CGRect(x: 150, y: 30, width: 220, height: 22), actions: ["AXPress"]),
                    el("AXMenuItem", "Export…", CGRect(x: 150, y: 52, width: 220, height: 22), actions: ["AXPress"],
                       menuKey: "E", menuModifiers: 1),
                ]),
            ]),
            el("AXMenuBarItem", "Edit", CGRect(x: 190, y: 0, width: 38, height: 25), actions: ["AXPress"], selected: false),
        ])
    }

    public static func tree(maxDepth: Int = 12, maxNodes: Int = 400) -> AXTree {
        let win = AXTreeBuilder.build(roots: [(window, .window)], maxDepth: maxDepth, maxNodes: maxNodes)
        let mb = AXTreeBuilder.build(roots: [(menuBar, .menuBar)], maxDepth: maxDepth, maxNodes: maxNodes)
        let all = AXTreeBuilder.concatenate([win, mb])
        return AXTree(bundleID: "com.google.Chrome", appName: "Google Chrome", pid: 4242, windowTitle: "Settings sandbox",
                      windowFrame: IPCRect(x: -1400, y: 40, w: 1200, h: 880), nodes: all.nodes, truncated: all.truncated)
    }

    static let tinyJPEG = "/9j/4AAQSkZJRgABAQ=="

    public static var observation: ObservationPayload {
        ObservationPayload(
            bundleID: "com.google.Chrome", appName: "Google Chrome", windowTitle: "Settings sandbox",
            windowFrame: IPCRect(x: -1400, y: 40, w: 1200, h: 880), axTreeJSON: tree(),
            windowB64: tinyJPEG, windowImageSize: IPCSize(w: 1280, h: 939),
            cropB64: tinyJPEG, cropFrame: IPCRect(CaptureGeometry.cropFrame(center: CGPoint(x: -1072, y: 158), scale: 2)),
            imageMediaType: .jpeg, screenScale: 2, cursor: IPCPoint(x: -1072, y: 158), windowNumber: 4127,
            pageOrigin: "https://example.com"
        )
    }

    public static var exportButtonIndex: Int {
        tree().nodes.firstIndex { $0.identifier == "btn-export" } ?? 0
    }

    public static func envelopes() -> [(name: String, envelope: OutboundEnvelope)] {
        let t = tree()
        let i = exportButtonIndex
        let node = t.nodes[i]
        let ancestors = AXTreeBuilder.ancestors(of: i, in: t.nodes)
        let selector = AXSelectorBuilder.selector(forNodeAt: i, in: t.nodes)
        let hash = AXTreeHasher.hash(AXTreeBuilder.build(roots: [(window, .window)], maxDepth: 12, maxNodes: 1000).nodes)
        let mapper = CoordinateMapper(screens: [
            ScreenDescriptor(appKitFrame: CGRect(x: 0, y: 0, width: 3440, height: 1440), scale: 1, isPrimary: true),
            ScreenDescriptor(appKitFrame: CGRect(x: -1512, y: 458, width: 1512, height: 982), scale: 2, isPrimary: false),
        ])
        let screens = zip(mapper.screens, mapper.cgScreenFrames).map {
            ScreenInfo(frame: IPCRect($1), scale: Double($0.scale), isMain: $0.isPrimary)
        }
        var n = 0
        func env(_ m: OutboundMessage, replyTo: String? = nil) -> OutboundEnvelope {
            n += 1
            return OutboundEnvelope(id: String(format: "5f0e7a10-%04x-4000-8000-%012x", n, n), ts: 1_795_000_000_000 + Int64(n) * 250,
                                    replyTo: replyTo, message: m)
        }
        let noAX = ObservationPayload(bundleID: "com.apple.Terminal", appName: "Terminal", windowTitle: nil,
                                      windowFrame: IPCRect(x: 100, y: 100, w: 900, h: 600), screenScale: 1, cursor: IPCPoint(x: 400, y: 300))
        return [
            ("hello", env(.hello(HelloPayload(daemonVersion: DaemonInfo.version, axTrusted: false, screenCaptureOK: true, screens: screens)))),
            ("cursor_context_tick", env(.cursorContextTick(CursorContextTickPayload(
                x: -1072, y: 158, bundleID: "com.google.Chrome", appName: "Google Chrome", windowTitle: "Settings sandbox",
                axNodeUnderCursor: node, axAncestors: ancestors, frustrationScore: 0.12,
                frustrationSignals: FrustrationSignalsPayload(FrustrationScorer.Signals(undo: 0, hover: 0.15, appSwitch: 0)),
                pressedNode: node)))),
            ("cursor_context_tick_untrusted", env(.cursorContextTick(CursorContextTickPayload(
                x: 400, y: 300, bundleID: "com.apple.Terminal", appName: "Terminal", windowTitle: nil,
                axNodeUnderCursor: nil, axAncestors: [], frustrationScore: 0)))),
            ("user_invoke", env(.userInvoke(UserInvokePayload(mode: .act, prompt: "export the table as csv named report",
                                                               cursor: IPCPoint(x: -1072, y: 158), autopilot: false, observation: observation)))),
            ("user_invoke_record_start", env(.userInvoke(UserInvokePayload(mode: .recordStart, prompt: "", cursor: IPCPoint(x: 10, y: 10))))),
            ("observation", env(.observation(observation), replyTo: "0b6f1c1e-000d-4000-8000-00000000000d")),
            ("observation_no_ax", env(.observation(noAX), replyTo: "0b6f1c1e-000d-4000-8000-00000000000d")),
            ("execution_result", env(.executionResult(ExecutionResultPayload(planID: "plan-7f3a", stepID: "s1", ok: true, errorCode: nil,
                                                                             postAXHash: hash, elapsedMs: 182.4)),
                                     replyTo: "0b6f1c1e-000a-4000-8000-00000000000a")),
            ("execution_result_refused", env(.executionResult(ExecutionResultPayload(planID: "plan-7f3a", stepID: "s9", ok: false,
                                                                                     errorCode: .destructiveNotConfirmed, postAXHash: nil, elapsedMs: 0.2)),
                                             replyTo: "0b6f1c1e-000b-4000-8000-00000000000b")),
            ("user_confirm_plan", env(.userConfirmPlan(UserConfirmPlanPayload(planID: "plan-7f3a", approved: true, reason: .space, heldFor: .autopilotOff)))),
            ("user_confirm_plan_jiggle", env(.userConfirmPlan(UserConfirmPlanPayload(planID: "plan-7f3a", approved: false, reason: .mouseJiggle)))),
            ("record_consent", env(.recordConsent(.init(.space)), replyTo: "00000000-0000-4000-8000-000000000001")),
            ("recorded_action", env(.recordedAction(RecordedActionPayload(
                seq: 0, actionType: .click, x: -1072, y: 158, modifiers: [], axSelector: selector, axNode: node,
                anchorCropB64: tinyJPEG, bundleID: "com.google.Chrome", windowTitle: "Settings sandbox",
                windowFrame: IPCRect(x: -1400, y: 40, w: 1200, h: 880), pageOrigin: "https://example.com")))),
            ("recorded_action_type", env(.recordedAction(RecordedActionPayload(
                seq: 1, actionType: .type, text: "report", bundleID: "com.google.Chrome", windowTitle: "Settings sandbox")))),
            ("recorded_action_hotkey", env(.recordedAction(RecordedActionPayload(
                seq: 2, actionType: .hotkey, key: "s", modifiers: [.shift, .cmd], bundleID: "com.google.Chrome")))),
            ("ghost_guide_advanced", env(.ghostGuideAdvanced(GhostGuideAdvancedPayload(stepID: "g1", clickedInside: true, x: -1072, y: 158)))),
            ("ghost_guide_advanced_outside", env(.ghostGuideAdvanced(GhostGuideAdvancedPayload(stepID: "g1", clickedInside: false, x: 2000, y: 700)))),
            ("user_confirm_plan_superseded", env(.userConfirmPlan(UserConfirmPlanPayload(planID: "plan-old", approved: false, reason: .superseded)))),
            ("user_confirm_plan_cleared", env(.userConfirmPlan(UserConfirmPlanPayload(planID: "plan-old", approved: false, reason: .cleared)))),
            ("user_confirm_plan_takeover_esc", env(.userConfirmPlan(UserConfirmPlanPayload(planID: "plan-7f3a", approved: false, reason: .esc)))),
            ("error", env(.error(ErrorPayload(code: "BAD_REQUEST", message: "unknown message type 'drag'")),
                          replyTo: "0b6f1c1e-0011-4000-8000-000000000011")),
        ]
    }
}
