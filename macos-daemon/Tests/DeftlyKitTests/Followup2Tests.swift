import CoreGraphics
import Foundation
@testable import DeftlyKit
import Testing

@Suite("Live-screen regressions")
struct Followup2Tests {
    @Test func hotkeyConfiguration() {
        let defaults = HotkeySettings()
        #expect(defaults.prompt?.label == "⌃⌥Space")
        #expect(defaults.record?.label == "⌥⇧R")
        #expect(!defaults.doubleTapOption && defaults.invalidVariables.isEmpty)
        let custom = HotkeySettings(environment: [
            "DEFTLY_PROMPT_HOTKEY": " CTRL + alt + space ", "DEFTLY_RECORD_HOTKEY": "cmd+shift+F12",
            "DEFTLY_DOUBLE_TAP_OPTION": "1",
        ])
        #expect(custom.prompt == defaults.prompt && custom.doubleTapOption)
        #expect(custom.record?.keyCode == KeyCodes.named["f12"])
        #expect(custom.record?.modifiers == [.cmd, .shift])
        let disabled = HotkeySettings(environment: ["DEFTLY_PROMPT_HOTKEY": "none", "DEFTLY_RECORD_HOTKEY": "none"])
        #expect(disabled.prompt == nil && disabled.record == nil && disabled.invalidVariables.isEmpty)
        for bad in ["", "alt+", "cmd++x", "ctrl+ctrl+r", "fn+r", "a+b", "cmd+unknown", "space", "esc"] {
            let parsed = HotkeySettings(environment: ["DEFTLY_PROMPT_HOTKEY": bad, "DEFTLY_RECORD_HOTKEY": bad])
            #expect(parsed.prompt == defaults.prompt && parsed.record == defaults.record)
            #expect(parsed.invalidVariables == ["DEFTLY_PROMPT_HOTKEY", "DEFTLY_RECORD_HOTKEY"])
        }
    }

    @Test func recorderUsesEffectiveChords() {
        let settings = HotkeySettings(environment: ["DEFTLY_PROMPT_HOTKEY": "cmd+j", "DEFTLY_RECORD_HOTKEY": "none"])
        var recorder = RecorderCore(shortcuts: settings)
        recorder.start()
        func key(_ name: String, _ modifiers: [Modifier]) -> TapEvent {
            TapEvent(id: 1, kind: .keyDown, keyCode: KeyCodes.virtualKey(for: name)!, modifiers: modifiers, timestamp: 1)
        }
        #expect(recorder.handle(key("j", [.cmd])).finalized.isEmpty)
        #expect(recorder.handle(key("r", [.shift, .alt])).finalized.first?.actionType == .hotkey)
        #expect(recorder.handle(key("space", [.alt])).finalized.first?.actionType == .hotkey)
    }

    private func marker(_ index: Int, box: CGRect, inherited: Bool = false) -> FlightPathLayout.Marker {
        FlightPathLayout.Marker(stepID: String(index), index: index, point: CGPoint(x: box.midX, y: box.midY),
                                bbox: inherited ? nil : box, action: inherited ? .type : .click,
                                label: "step", risk: .safe, inherited: inherited)
    }

    @Test func fourAdjacentTargets() throws {
        let screen = CGRect(x: 0, y: 0, width: 480, height: 300)
        let boxes = (0..<4).map { CGRect(x: 24 + $0 * 72, y: 100, width: 60, height: 34) }
        var markers = boxes.enumerated().map { marker($0.offset, box: $0.element) }
        markers.append(marker(4, box: boxes[3], inherited: true))
        let sizes = Array(repeating: CGSize(width: 120, height: 20), count: markers.count)
        let placements = FlightPathLayout.annotations(markers: markers, badgeSizes: sizes, screen: screen).compactMap { $0 }
        try #require(placements.count == markers.count)
        #expect(placements[0].badge.maxY < boxes[0].minY)
        #expect(placements[1].badge.minY > boxes[1].maxY)
        for (i, placement) in placements.enumerated() {
            if i < boxes.count {
                #expect(placement.center == boxes[i].origin)
                #expect(!boxes[i].insetBy(dx: 14, dy: 8).contains(placement.center))
                #expect(placement.badge.minX == boxes[i].minX)
            } else {
                #expect(placement.center.y - FlightPathLayout.markerRadius > boxes[3].maxY)
                #expect(placement.badge.minY > boxes[3].maxY)
            }
            #expect(screen.contains(placement.badge))
            #expect(!boxes.contains { $0.intersects(placement.badge) })
            #expect(!placements.prefix(i).contains { $0.badge.intersects(placement.badge) })
        }
    }

    @Test func annotationsAtScreenEdges() throws {
        let screen = CGRect(x: 0, y: 0, width: 400, height: 240)
        for x in [0, 366] {
            for y in [0, 215] {
                let box = CGRect(x: x, y: y, width: 34, height: 25)
                let layout = FlightPathLayout.annotations(markers: [marker(1, box: box)], badgeSizes: [CGSize(width: 90, height: 24)], screen: screen)
                let annotation = try #require(layout[0])
                let r = FlightPathLayout.markerRadius
                let circle = CGRect(x: annotation.center.x - r, y: annotation.center.y - r, width: 2 * r, height: 2 * r)
                #expect(screen.contains(circle) && screen.contains(annotation.badge))
                #expect(!annotation.badge.intersects(box))
                if y == 0 { #expect(annotation.badge.minY > box.maxY) }
            }
        }
    }

    @Test func estimates() {
        let step = PlanStep(stepID: "a", index: 1, action: .click, label: "a", riskLevel: .safe)
        var plan = FlightPathPreviewPayload(planID: "p", source: .compiledSkill, steps: Array(repeating: step, count: 4))
        for estimate in [nil, 80, 99.9] as [Double?] {
            plan.estimatedMs = estimate
            #expect(ConfirmBar.text(for: plan) == "[SPACE] Run 4 steps (compiled)  |  [ESC] Cancel")
        }
        plan.estimatedMs = 100
        #expect(ConfirmBar.text(for: plan).contains("about 0.1 s"))
        plan.estimatedMs = 1234
        #expect(ConfirmBar.text(for: plan) == "[SPACE] Run 4 steps (about 1.2 s, compiled)  |  [ESC] Cancel")
    }

    @Test func webTreeWarmup() async {
        var reads = 0
        func readTree() -> AXTree {
            reads += 1
            let button = FixtureElement(.init(role: "AXButton"))
            let area = FixtureElement(.init(role: "AXWebArea"), reads >= 3 ? [button] : [])
            let window = FixtureElement(.init(role: "AXWindow"), reads >= 2 ? [area] : [])
            let part = AXTreeBuilder.build(roots: [(window, .window)], maxDepth: 40, maxNodes: 600)
            return AXTree(bundleID: "test", appName: nil, pid: 1, windowTitle: nil, windowFrame: nil,
                          nodes: part.nodes, truncated: part.truncated)
        }
        let tree = await WebAccessibilityPolicy.dump(justEnabled: true, delay: .zero, read: readTree)
        #expect(reads == 3 && tree.nodes.last?.role == "AXButton")
        reads = 0
        _ = await WebAccessibilityPolicy.dump(justEnabled: false, delay: .zero, read: readTree)
        #expect(reads == 1)
        var attempts = 0
        let empty = AXTree(bundleID: "test", appName: nil, pid: 1, windowTitle: nil, windowFrame: nil,
                           nodes: [], truncated: false)
        _ = await WebAccessibilityPolicy.dump(justEnabled: true, delay: .zero) {
            attempts += 1
            return empty
        }
        #expect(attempts == 9)
    }

    /// Every benchmark run relaunches Chrome; a wake sent before its page existed left the page
    /// unexposed and the core saw only the toolbar. An empty web area marks the tree for a re-wake.
    @Test func emptyWebAreaAsksForAnotherWake() {
        func tree(pageChildren: Int, webArea: Bool = true) -> AXTree {
            let kids = (0..<pageChildren).map { _ in FixtureElement(.init(role: "AXButton")) }
            let area = FixtureElement(.init(role: "AXWebArea"), kids)
            let toolbar = FixtureElement(.init(role: "AXToolbar"), [FixtureElement(.init(role: "AXButton"))])
            let window = FixtureElement(.init(role: "AXWindow"), webArea ? [toolbar, area] : [toolbar])
            let part = AXTreeBuilder.build(roots: [(window, .window)], maxDepth: 40, maxNodes: 600)
            return AXTree(bundleID: "com.google.Chrome", appName: nil, pid: 1, windowTitle: nil, windowFrame: nil,
                          nodes: part.nodes, truncated: part.truncated)
        }
        #expect(WebAccessibilityPolicy.lacksPageContent(tree(pageChildren: 0)))
        #expect(!WebAccessibilityPolicy.lacksPageContent(tree(pageChildren: 3)))
        // The VM's case: the window holds Chrome's toolbar and tabs and no web area at all.
        #expect(WebAccessibilityPolicy.lacksPageContent(tree(pageChildren: 0, webArea: false)))
        let noWindow = AXTree(bundleID: "com.google.Chrome", appName: nil, pid: 1, windowTitle: nil, windowFrame: nil,
                              nodes: [], truncated: false)
        #expect(!WebAccessibilityPolicy.lacksPageContent(noWindow))  // nothing to wake for
        #expect(WebAccessibilityPolicy.rewakeInterval == .seconds(2))
    }

    @Test func lateAndDuplicateCaptureCallbacks() async {
        let (callbacks, saved) = AsyncStream.makeStream(of: (@Sendable (Int?, Error?) -> Void).self)
        let result = await ScreenCropper.result(until: .now + .milliseconds(25)) { saved.yield($0) }
        #expect(result == nil)
        saved.finish()
        for await callback in callbacks {
            callback(1, nil)
            callback(2, nil)
        }
        let first: Int? = await ScreenCropper.result(until: .now + .seconds(1)) { callback in
            callback(3, nil)
            callback(4, nil)
        }
        #expect(first == 3)
    }

    @MainActor
    @Test func observationSurvivesMissingCaptureCallbacks() async {
        await confirmation("both image captures requested", expectedCount: 2) { requested in
            var cropper = ScreenCropper()
            cropper.timeout = .milliseconds(25)
            cropper.permission = { true }
            cropper.requestContent = { _ in requested() }
            let service = SystemObservationService(cropper: cropper)
            let base = ObservationPayload(bundleID: "test", screenScale: 1, cursor: IPCPoint(.zero))
            let entry = WindowListEntry(windowID: 1, pid: 1, title: nil, frame: CGRect(x: 0, y: 0, width: 100, height: 100))
            let start = ContinuousClock.now
            let payload = await service.observationWithImages(include: [.window, .crop], cursor: .zero) { (base, entry, false) }
            let elapsed = ContinuousClock.now - start
            #expect(elapsed >= cropper.timeout && elapsed < .seconds(1))
            #expect(payload == base && payload.windowB64 == nil && payload.cropB64 == nil)
        }
    }
}
