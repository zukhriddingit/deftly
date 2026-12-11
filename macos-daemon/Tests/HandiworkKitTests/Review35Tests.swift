import CoreGraphics
import Foundation
@testable import HandiworkKit
import Testing

/// Regression tests for the daemon findings of the 35-finding code review (9, 12, 13, 18, 19, 20, 21).
@MainActor
@Suite("Code review 35: daemon fixes", .serialized)
struct Review35Tests {
    private func focus(pid: pid_t = 1, window: String = "window", field: String = "field") -> InputFocus {
        InputFocus(pid: pid, window: window as CFString, field: field as CFString, recordable: true)
    }

    private let savePlan = #"{"id":"prev-k","ts":1,"type":"flight_path_preview","payload":{"plan_id":"k1","source":"hybrid_vlm","estimated_ms":200,"auto_confirm":false,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"Save","risk_level":"safe","key":"s","modifiers":["cmd"]}]}}"#
    private let saveStep = stepJSON(plan: "k1", step: "s1", action: "hotkey", extra: #","key":"s","modifiers":["cmd"]"#)

    // MARK: 9. An approved shortcut goes only to the window that had focus at approval

    @Test("finding 9: a shortcut is refused when another window or app took focus after approval")
    func shortcutRefusedInAnotherWindow() async {
        for (now, allowed) in [(focus(field: "other field"), true), (focus(window: "other document"), false), (focus(pid: 2), false)] {
            let h = Harness()
            h.probe.simulatedFocus = focus()
            h.deliver(savePlan)
            h.pressSpace()
            // Another document becomes active before dispatch; the pointer never moves.
            h.probe.simulatedFocus = now
            h.deliver(saveStep)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            #expect(h.sink.results[0].ok == allowed)
            #expect(h.actuator.performed.count == (allowed ? 1 : 0))
            if !allowed {
                #expect(h.sink.results[0].errorCode == .userAbort)
                #expect(h.sink.confirms.last == UserConfirmPlanPayload(planID: "k1", approved: false, reason: .focusChanged))
            }
        }
    }

    @Test("finding 9: after a completed step, another window of the same app may take the shortcut")
    func shortcutAfterAStepThatOpenedAWindow() {
        let approval = focus()
        #expect(HotkeyTarget.allows(anchor: approval, current: focus(field: "x"), afterCompletedStep: false))
        #expect(!HotkeyTarget.allows(anchor: approval, current: focus(window: "new"), afterCompletedStep: false))
        #expect(HotkeyTarget.allows(anchor: approval, current: focus(window: "new"), afterCompletedStep: true))
        #expect(!HotkeyTarget.allows(anchor: approval, current: focus(pid: 2), afterCompletedStep: true))
        // Unreadable focus is not evidence of a change.
        #expect(HotkeyTarget.allows(anchor: nil, current: focus(pid: 2), afterCompletedStep: false))
        #expect(HotkeyTarget.allows(anchor: approval, current: nil, afterCompletedStep: false))
    }

    @Test("finding 9: File > New then Cmd+S in the new window still runs")
    func clickThenShortcutInANewWindow() async {
        let plan = #"{"id":"prev-n","ts":1,"type":"flight_path_preview","payload":{"plan_id":"n1","source":"compiled_skill","estimated_ms":400,"auto_confirm":false,"steps":[{"step_id":"s1","index":1,"x":428,"y":318,"bbox":null,"action":"click","label":"New Document","risk_level":"safe"},{"step_id":"s2","index":2,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"Save","risk_level":"safe","key":"s","modifiers":["cmd"]}]}}"#
        let h = Harness()
        h.probe.simulatedFocus = focus()
        h.deliver(plan)
        h.pressSpace()
        let probe = h.probe
        let newWindow = focus(window: "Untitled")
        h.actuator.onPerform = { step in if step.stepID == "s1" { probe.simulatedFocus = newWindow } }
        h.deliver(stepJSON(plan: "n1", step: "s1"))
        h.deliver(stepJSON(id: "e2", plan: "n1", step: "s2", action: "hotkey", extra: #","key":"s","modifiers":["cmd"]"#))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results.map(\.ok) == [true, true])
    }

    // MARK: 12. The core may skip approved steps that are already done (interface rule 4)

    @Test("finding 12: a later remaining step runs; skipped steps can never run afterwards")
    func skippedStepsAreDropped() async {
        let h = Harness()
        h.deliver(previewJSON(plan: "c", risks: [.safe, .safe, .safe]))
        h.pressSpace()
        h.deliver(stepJSON(id: "e1", plan: "c", step: "s1"))
        // s2 (the checkbox already set) was skipped by the core.
        h.deliver(stepJSON(id: "e3", plan: "c", step: "s3"))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results.map(\.ok) == [true, true])
        #expect(h.actuator.performed.map(\.stepID) == ["s1", "s3"])
        // The skipped step is refused later.
        h.deliver(stepJSON(id: "e2", plan: "c", step: "s2"))
        #expect(await h.waitUntil { h.sink.results.count == 3 })
        #expect(h.sink.results[2].errorCode == .badRequest && h.actuator.performed.count == 2)
    }

    @Test("finding 12: still refused: a step already run, an unknown step, mismatched fields")
    func stepOrderRule() {
        func planned(_ id: String, x: Double = 10) -> PlanStep {
            PlanStep(stepID: id, index: Int(id.dropFirst()) ?? 0, x: x, y: 20, action: .click, label: id, riskLevel: .safe)
        }
        func step(_ id: String, x: Double = 10) -> ExecuteStepPayload {
            ExecuteStepPayload(planID: "p", stepID: id, action: .click, x: x, y: 20)
        }
        let remaining = [planned("s2"), planned("s3"), planned("s4")]
        #expect(StepOrder.admit(step("s2"), remaining: remaining) == 0)
        #expect(StepOrder.admit(step("s4"), remaining: remaining) == 2)
        #expect(StepOrder.admit(step("s1"), remaining: remaining) == nil)       // already run or skipped
        #expect(StepOrder.admit(step("s9"), remaining: remaining) == nil)       // unknown
        #expect(StepOrder.admit(step("s3", x: 99), remaining: remaining) == nil) // fields differ from the preview
        #expect(StepOrder.admit(step("s2"), remaining: []) == nil)
    }

    // MARK: 13. A recorded Shift-click keeps its modifiers on replay

    @Test("finding 13: a Shift-click holds Shift around presses that carry the Shift flag")
    func shiftClickKeepsItsModifier() async {
        let probe = FakeProbe(cursor: CGPoint(x: 5, y: 5))
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe)
        let p = CGPoint(x: 5, y: 5)
        let r = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 5, y: 5, modifiers: [.shift]))
        #expect(r == .completed(cursor: p))
        let shift = KeyCodes.modifierKey(.shift)
        #expect(Array(poster.events.suffix(4)) == [
            .key(code: shift, down: true, flags: .maskShift, unicode: nil),
            .mouseDown(.left, p, clickState: 1, flags: .maskShift),
            .mouseUp(.left, p, clickState: 1, flags: .maskShift),
            .key(code: shift, down: false, flags: [], unicode: nil),
        ])

        // A plain click carries no flags and presses no modifier.
        poster.clear()
        _ = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 5, y: 5))
        #expect(poster.events == [.mouseDown(.left, p, clickState: 1), .mouseUp(.left, p, clickState: 1)])
    }

    @Test("finding 13: the modifier is released when the kill switch fires mid-click")
    func modifierReleasedOnAbort() async {
        let probe = FakeProbe(cursor: CGPoint(x: 5, y: 5))
        let poster = RecordingPoster(probe: probe)
        poster.afterPost = { event in
            if case .mouseDown = event { probe.latch.move(dx: 19, dy: 0) }
        }
        let act = InputActuator(poster: poster, probe: probe)
        let r = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .doubleClick, x: 5, y: 5, modifiers: [.cmd]))
        guard case .aborted = r else {
            Issue.record("expected an abort, got \(r)")
            return
        }
        #expect(poster.events.last == .key(code: KeyCodes.modifierKey(.cmd), down: false, flags: [], unicode: nil))
        #expect(poster.events.filter { if case .mouseDown = $0 { true } else { false } }.count == 1)
    }

    // MARK: 18. A refused recording start stops the local recorder and says so

    @Test("finding 18: BUSY in reply to record_start stops the recorder and shows the refusal")
    func refusedRecordingStops() async throws {
        let h = Harness()
        h.core.toggleRecordingFromUser()
        #expect(h.core.isRecording)
        let start = try #require(h.sink.messages("user_invoke").last)
        // An unrelated error leaves the recording alone.
        h.deliver(#"{"id":"x0","ts":1,"type":"error","reply_to":"something-else","payload":{"code":"BUSY","message":"Invocation stopped."}}"#)
        #expect(h.core.isRecording)
        h.deliver(#"{"id":"x1","ts":1,"type":"error","reply_to":"\#(start.id)","payload":{"code":"BUSY","message":"Invocation stopped."}}"#)
        #expect(!h.core.isRecording)
        #expect(h.overlay.tooltip?.title == "Recording not started")
        #expect(h.core.recordingRefusal?.contains("busy") == true)
        // Input after the refusal is not captured.
        h.core.noteTapEvent(TapEvent(id: 1, kind: .rightDown, location: CGPoint(x: 5, y: 5), timestamp: 1))
        try? await Task.sleep(for: .milliseconds(150))
        #expect(h.sink.messages("recorded_action").isEmpty)
        // The next toggle starts a new recording (not a stop).
        h.core.toggleRecordingFromUser()
        #expect(h.core.isRecording && h.core.recordingRefusal == nil)
        let modes = h.sink.sent.compactMap { if case .userInvoke(let u) = $0.message { return u.mode } else { return nil } }
        #expect(modes == [.recordStart, .recordStart])
    }

    @Test("finding 18: once the core accepts the recording, a later error does not stop it")
    func acceptedRecordingKeepsRunning() throws {
        let h = Harness()
        h.core.toggleRecordingFromUser()
        let start = try #require(h.sink.messages("user_invoke").last)
        h.deliver(#"{"id":"r","ts":1,"type":"record_control","payload":{"command":"start"}}"#)
        h.deliver(#"{"id":"x1","ts":1,"type":"error","reply_to":"\#(start.id)","payload":{"code":"BUSY","message":"late"}}"#)
        #expect(h.core.isRecording && h.core.recordingRefusal == nil)
        #expect(h.overlay.recordingDisplay == .recording && h.hotkeys.registered.isEmpty)
        #expect(h.sink.messages("record_consent").isEmpty)
    }

    // MARK: 19. The takeover latch recovers after macOS disables its tap

    @Test("finding 19: a tap timeout aborts the armed plan; later plans arm again once the tap is back")
    func takeoverTapRecovers() {
        let latch = TakeoverLatch(available: true)
        latch.arm()
        #expect(latch.abort == nil)
        latch.tapInterrupted(recovered: true)
        #expect(latch.abort == .cancelled)  // the current plan aborts safely
        latch.arm()
        #expect(latch.abort == nil)         // the next plan works
        latch.move(dx: 19, dy: 0)
        #expect(latch.abort == .mouseDrift(19))

        // A tap that could not be enabled again keeps cancelling, as before.
        let broken = TakeoverLatch(available: true)
        broken.tapInterrupted(recovered: false)
        broken.arm()
        #expect(broken.abort == .cancelled)
    }

    // MARK: 20. Keyboard and scroll guide steps advance on the first key press or scroll

    @Test("finding 20: a non-click guide step reports its first key press once, at the pointer")
    func keyboardGuideStepAdvances() {
        let h = Harness()
        h.probe.cursor = CGPoint(x: 640, y: 220)
        h.deliver(#"{"id":"g","ts":1,"type":"ghost_guide_step","payload":{"step_id":"g1","bbox":{"x":380,"y":300,"w":96,"h":36},"instruction":"Type the name","advance_on_click":false}}"#)
        h.core.noteTapEvent(TapEvent(id: 1, kind: .keyDown, keyCode: 0, characters: "a", timestamp: 1))
        h.core.noteTapEvent(TapEvent(id: 2, kind: .keyDown, keyCode: 0, characters: "b", timestamp: 2))
        h.core.noteTapEvent(TapEvent(id: 3, kind: .scroll, location: CGPoint(x: 1, y: 1), scrollDY: 40, timestamp: 3))
        func advanced() -> [GhostGuideAdvancedPayload] {
            h.sink.sent.compactMap { if case .ghostGuideAdvanced(let g) = $0.message { return g } else { return nil } }
        }
        #expect(advanced() == [GhostGuideAdvancedPayload(stepID: "g1", clickedInside: false, x: 640, y: 220)])

        // The next step (a scroll) reports its own first scroll.
        h.deliver(#"{"id":"g2","ts":1,"type":"ghost_guide_step","payload":{"step_id":"g2","bbox":{"x":0,"y":0,"w":500,"h":500},"instruction":"Scroll down","advance_on_click":false}}"#)
        h.core.noteTapEvent(TapEvent(id: 4, kind: .scroll, location: CGPoint(x: 640, y: 220), scrollDY: 40, timestamp: 4))
        #expect(advanced().map(\.stepID) == ["g1", "g2"])

        // A click step ignores keys and still reports clicks.
        h.deliver(#"{"id":"g3","ts":1,"type":"ghost_guide_step","payload":{"step_id":"g3","bbox":{"x":380,"y":300,"w":96,"h":36},"instruction":"Click Export","advance_on_click":true}}"#)
        h.core.noteTapEvent(TapEvent(id: 5, kind: .keyDown, keyCode: 0, characters: "c", timestamp: 5))
        #expect(advanced().count == 2)
        h.core.noteTapEvent(TapEvent(id: 6, kind: .leftDown, location: CGPoint(x: 400, y: 310), timestamp: 6))
        #expect(advanced().last == GhostGuideAdvancedPayload(stepID: "g3", clickedInside: true, x: 400, y: 310))
    }

    @Test("finding 20: the report rule")
    func ghostAdvanceRule() {
        let click = GhostGuideStepPayload(stepID: "c", bbox: IPCRect(x: 0, y: 0, w: 10, h: 10), instruction: "Click", advanceOnClick: true)
        let keys = GhostGuideStepPayload(stepID: "k", bbox: IPCRect(x: 0, y: 0, w: 10, h: 10), instruction: "Type", advanceOnClick: false)
        let inside = CGPoint(x: 5, y: 5), outside = CGPoint(x: 50, y: 5)
        #expect(GhostGuideAdvance.report(for: .leftDown, location: inside, step: click, inputReported: false) == .click(inside: true))
        #expect(GhostGuideAdvance.report(for: .rightDown, location: outside, step: click, inputReported: false) == .click(inside: false))
        #expect(GhostGuideAdvance.report(for: .keyDown, location: inside, step: click, inputReported: false) == .none)
        #expect(GhostGuideAdvance.report(for: .leftDown, location: inside, step: keys, inputReported: false) == .none)
        #expect(GhostGuideAdvance.report(for: .keyDown, location: outside, step: keys, inputReported: false) == .input)
        #expect(GhostGuideAdvance.report(for: .scroll, location: outside, step: keys, inputReported: false) == .input)
        #expect(GhostGuideAdvance.report(for: .scroll, location: outside, step: keys, inputReported: true) == .none)
        #expect(GhostGuideAdvance.report(for: .flagsChanged, location: outside, step: keys, inputReported: false) == .none)
    }

    // MARK: 21. The preview marks the point that will be clicked

    @Test("finding 21: the marker uses the explicit point, not the center of a large box")
    func markerUsesExplicitPoint() {
        let mapper = CoordinateMapper(screens: Layouts.thisMac)
        // A word near the bottom-left of a large text area.
        let box = IPCRect(x: 100, y: 100, w: 800, h: 600)
        let preview = FlightPathPreviewPayload(planID: "p", source: .hybridVLM, steps: [
            PlanStep(stepID: "s1", index: 1, x: 140, y: 660, bbox: box, action: .doubleClick, label: "word", riskLevel: .safe),
            PlanStep(stepID: "s2", index: 2, bbox: box, action: .click, label: "area", riskLevel: .safe),
        ])
        let markers = FlightPathLayout.markers(for: preview, mapper: mapper, screenIndex: 0)
        #expect(markers[0].point == CGPoint(x: 140, y: 660))
        #expect(markers[0].bbox == CGRect(x: 100, y: 100, width: 800, height: 600))
        // Without an explicit point, the box center is still used.
        #expect(markers[1].point == CGPoint(x: 500, y: 400))

        // The confirmation bar follows the clicked point's screen.
        let split = FlightPathPreviewPayload(planID: "q", source: .hybridVLM, steps: [
            PlanStep(stepID: "s1", index: 1, x: -20, y: 300, bbox: IPCRect(x: -100, y: 200, w: 1000, h: 200), action: .click, label: "x", riskLevel: .safe),
        ])
        #expect(FlightPathLayout.confirmBarScreen(for: split, mapper: mapper) == 1)
    }

    @Test("finding 23: the awaiting-Space line names a shortcut's modifiers for the stand-in")
    func awaitingSummaryNamesModifiers() {
        var plain = PlanStep(stepID: "s1", index: 1, action: .hotkey, label: "Confirm", riskLevel: .destructive)
        plain.key = "return"
        var modified = PlanStep(stepID: "s2", index: 2, action: .hotkey, label: "Send", riskLevel: .destructive)
        modified.key = "return"
        modified.modifiers = [.cmd, .shift]
        let click = PlanStep(stepID: "s3", index: 3, x: 1, y: 2, action: .click, label: "Replace", riskLevel: .destructive)
        #expect(plain.awaitingSummary == "s1 hotkey key=return 'Confirm'")
        #expect(modified.awaitingSummary == "s2 hotkey key=return mods=cmd+shift 'Send'")
        #expect(click.awaitingSummary == "s3 click 'Replace'")
    }

    @Test("the core URL is logged without its API token")
    func coreURLIsRedactedForLogs() {
        let url = URL(string: "ws://192.168.64.1:18420/ws?token=s3cr3t-value&x=1")!
        let shown = IPCClient.redacted(url)
        #expect(!shown.contains("s3cr3t"))
        #expect(shown == "ws://192.168.64.1:18420/ws?token=redacted&x=1")
        #expect(IPCClient.redacted(IPCClient.defaultURL) == "ws://127.0.0.1:18420/ws")
        #expect(!IPCClient.redacted(URL(string: "ws://h:1/ws?TOKEN=abc")!).contains("abc"))
    }
}
