import CoreGraphics
import Foundation
import Testing
@testable import HandiworkKit

/// Qt Quick text fields (Shotcut's filter search box) take the caret on a click while the app
/// names its window as the focused element. Typing may go to the field the last click landed on.
@MainActor
@Suite struct UnreportedFocusTests {
    static let window = InputFocus(pid: 1, window: "window" as CFString, field: "window" as CFString, recordable: true,
                                   name: "Untitled - Shotcut", role: "AXWindow", editable: false,
                                   frame: CGRect(x: 0, y: 30, width: 1024, height: 678))
    static let search = InputFocus(pid: 1, window: "window" as CFString, field: "search" as CFString, recordable: true,
                                   name: "search", role: "AXTextField", editable: true,
                                   frame: CGRect(x: 8, y: 170, width: 337, height: 24), ownWindow: "window" as CFString)
    static let button = InputFocus(pid: 1, window: "window" as CFString, field: "add" as CFString, recordable: true,
                                   role: "AXButton", editable: false, frame: CGRect(x: 10, y: 311, width: 24, height: 24),
                                   ownWindow: "window" as CFString)

    @Test func theRuleNeedsTheWindowAsFocusAFreshClickOnAFieldAndTheFieldStillThere() {
        let w = Self.window, f = Self.search
        #expect(UnreportedFieldFocus.allows(current: w, clicked: f, clickedAt: 10, now: 12, stillThere: f))
        // A new AX object for the same field (same role, frame and name) is still that field...
        let again = InputFocus(pid: 1, window: "window" as CFString, field: "search again" as CFString, recordable: true,
                               name: "search", role: "AXTextField", editable: true, frame: f.frame, ownWindow: "window" as CFString)
        #expect(UnreportedFieldFocus.allows(current: w, clicked: f, clickedAt: 10, now: 12, stillThere: again))
        // ...but two unnamed fields in the same place are not taken for each other.
        func unnamed(_ id: String) -> InputFocus {
            InputFocus(pid: 1, window: "window" as CFString, field: id as CFString, recordable: true,
                       role: "AXTextField", editable: true, frame: f.frame, ownWindow: "window" as CFString)
        }
        #expect(UnreportedFieldFocus.allows(current: w, clicked: unnamed("a"), clickedAt: 10, now: 12, stillThere: unnamed("a")))
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: unnamed("a"), clickedAt: 10, now: 12, stillThere: unnamed("b")))
        // The field sits in another window of the app than the focused one, or its window is unreadable.
        var elsewhere = f
        elsewhere.ownWindow = "floating panel" as CFString
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: elsewhere, clickedAt: 10, now: 12, stillThere: elsewhere))
        var unknown = f
        unknown.ownWindow = nil
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: unknown, clickedAt: 10, now: 12, stillThere: unknown))
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: f, clickedAt: 10, now: 12, stillThere: elsewhere))
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: elsewhere, clickedAt: 10, now: 12, stillThere: f))
        // The app names a field (any reported focus goes through the ordinary rule instead), or a
        // control that is not a field: letters typed at a list or a button are shortcuts.
        #expect(!UnreportedFieldFocus.allows(current: f, clicked: f, clickedAt: 10, now: 12, stillThere: f))
        #expect(!UnreportedFieldFocus.allows(current: Self.button, clicked: f, clickedAt: 10, now: 12, stillThere: f))
        // Another field now sits where the clicked one was.
        let duration = InputFocus(pid: 1, window: "window" as CFString, field: "duration" as CFString, recordable: true,
                                  role: "AXTextField", editable: true, frame: CGRect(x: 65, y: 343, width: 120, height: 24))
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: f, clickedAt: 10, now: 12, stillThere: duration))
        // The click was on a button, not a field.
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: Self.button, clickedAt: 10, now: 12, stillThere: Self.button))
        // Too long ago, or a clock that went backwards.
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: f, clickedAt: 10, now: 10 + UnreportedFieldFocus.maxAge + 1, stillThere: f))
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: f, clickedAt: 10, now: 9, stillThere: f))
        // The field is gone from that point (the panel closed or moved).
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: f, clickedAt: 10, now: 12, stillThere: Self.button))
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: f, clickedAt: 10, now: 12, stillThere: nil))
        // Another window or another app.
        let other = InputFocus(pid: 1, window: "other" as CFString, field: "other" as CFString, recordable: true,
                               role: "AXWindow", editable: false)
        let app = InputFocus(pid: 2, window: "window" as CFString, field: "window" as CFString, recordable: true,
                             role: "AXWindow", editable: false)
        #expect(!UnreportedFieldFocus.allows(current: other, clicked: f, clickedAt: 10, now: 12, stillThere: f))
        #expect(!UnreportedFieldFocus.allows(current: app, clicked: f, clickedAt: 10, now: 12, stillThere: f))
        #expect(!UnreportedFieldFocus.allows(current: w, clicked: nil, clickedAt: nil, now: 12, stillThere: f))
    }

    @Test func onlyAPlainClickOnATextBoxSetsACaret() {
        let f = Self.search
        #expect(UnreportedFieldFocus.setsCaret(action: .click, modifiers: [], target: f))
        #expect(UnreportedFieldFocus.setsCaret(action: .doubleClick, modifiers: [], target: f))
        #expect(!UnreportedFieldFocus.setsCaret(action: .rightClick, modifiers: [], target: f))
        #expect(!UnreportedFieldFocus.setsCaret(action: .click, modifiers: [.cmd], target: f))
        #expect(!UnreportedFieldFocus.setsCaret(action: .click, modifiers: [], target: nil))
        // A slider's value is settable (editable), but a click puts no caret in it.
        let slider = InputFocus(pid: 1, window: "window" as CFString, field: "zoom" as CFString, recordable: true,
                                role: "AXSlider", editable: true, ownWindow: "window" as CFString)
        #expect(!UnreportedFieldFocus.setsCaret(action: .click, modifiers: [], target: slider))
        var password = f
        password.role = "AXSecureTextField"
        #expect(!UnreportedFieldFocus.setsCaret(action: .click, modifiers: [], target: password))
    }

    /// The field disappears after the first chunk (the panel closed): typing stops there.
    @Test func typingStopsWhenTheClickedFieldGoes() async {
        let probe = FakeProbe()
        probe.simulatedFocus = Self.window
        probe.simulatedPointFocus = Self.search
        let poster = RecordingPoster(probe: probe)
        let gone = Self.button
        poster.afterPost = { _ in probe.simulatedPointFocus = gone }
        let act = InputActuator(poster: poster, probe: probe)
        var focus = Self.window
        focus.caret = ClickedCaret(point: CGPoint(x: 176, y: 182), field: Self.search, inputs: probe.latch.inputs)
        let typed = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: String(repeating: "a", count: 40))
        #expect(await act.perform(typed, focus: focus) == .aborted(.focusChanged))
        #expect(poster.events.count == 2)  // one chunk (key down and up), then it stopped
        probe.simulatedPointFocus = Self.search
        poster.afterPost = nil
        poster.clear()
        #expect(await act.perform(typed, focus: focus) == .completed(cursor: probe.cursor))
    }

    @Test func aPasswordOrDisabledFieldSetsNoCaretAndAnotherWindowsFieldDoesNotHoldIt() {
        let password = InputFocus(pid: 1, window: "window" as CFString, field: "pw" as CFString, recordable: false,
                              role: "AXTextField", editable: true, frame: Self.search.frame, ownWindow: "window" as CFString)
        #expect(!UnreportedFieldFocus.setsCaret(action: .click, modifiers: [], target: password))  // secure subrole
        var disabled = Self.search
        disabled.enabled = false
        #expect(!UnreportedFieldFocus.setsCaret(action: .click, modifiers: [], target: disabled))
        let caret = ClickedCaret(point: CGPoint(x: 176, y: 182), field: Self.search, inputs: 0)
        #expect(caret.holds(Self.search))
        var covered = Self.search
        covered.ownWindow = "floating panel" as CFString  // same name and frame, another window
        #expect(!caret.holds(covered))
        #expect(!caret.holds(disabled))
        #expect(!caret.holds(nil))
    }

    /// A key pressed or a click made by a person stops typing into the remembered field.
    @Test func physicalInputStopsTypingIntoTheClickedField() async {
        let probe = FakeProbe()
        probe.simulatedFocus = Self.window
        probe.simulatedPointFocus = Self.search
        let poster = RecordingPoster(probe: probe)
        let latch = probe.latch
        poster.afterPost = { _ in latch.input() }
        let act = InputActuator(poster: poster, probe: probe)
        var focus = Self.window
        focus.caret = ClickedCaret(point: CGPoint(x: 176, y: 182), field: Self.search, inputs: latch.inputs)
        let typed = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: String(repeating: "a", count: 40))
        #expect(await act.perform(typed, focus: focus) == .aborted(.focusChanged))
        #expect(poster.events.count == 2)
    }

    @Test func onlySelectAllKeepsTheCaret() {
        #expect(UnreportedFieldFocus.keepsCaret(key: "a", modifiers: [.cmd]))
        #expect(UnreportedFieldFocus.keepsCaret(key: "A", modifiers: [.cmd]))
        #expect(!UnreportedFieldFocus.keepsCaret(key: "a", modifiers: []))
        #expect(!UnreportedFieldFocus.keepsCaret(key: "tab", modifiers: []))
        #expect(!UnreportedFieldFocus.keepsCaret(key: "return", modifiers: []))
        #expect(!UnreportedFieldFocus.keepsCaret(key: "a", modifiers: [.cmd, .shift]))
    }

    enum Between { case nothing, selectAll, tab, clickOnButton, fieldGone, scroll, abortedPlan, physicalKey, rejectedPreview, taskEnded }

    /// The hybrid loop: a click on the field, a new look at the screen, then the type step. Every
    /// step before the type step must do what it should (else the test fails here), so a refused
    /// type step is the only way the result can be false.
    func typeAfterClickCaret(_ between: Between) async -> (ok: Bool, caret: ClickedCaret?) {
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.probe.simulatedPointFocus = Self.search
        let observe = #"{"id":"obs","ts":1,"type":"observe_request","payload":{"include":["ax_tree"],"max_depth":3,"max_nodes":50}}"#
        func plan(_ id: String, _ step: String, auto: Bool = true) -> String {
            #"{"id":"prev-\#(id)","ts":1,"type":"flight_path_preview","payload":{"plan_id":"\#(id)","source":"hybrid_vlm","estimated_ms":300,"auto_confirm":\#(auto),"steps":[\#(step)]}}"#
        }
        func look() async {
            let before = h.sink.messages("observation").count
            h.deliver(observe)
            #expect(await h.waitUntil { h.sink.messages("observation").count > before })
        }
        /// Look, preview, confirm, execute; the step's own result.
        func run(_ id: String, _ step: String, _ exec: String) async -> ExecutionResultPayload? {
            await look()
            let confirms = h.sink.confirms.count, results = h.sink.results.count
            h.deliver(plan(id, step))
            #expect(await h.waitUntil { h.sink.confirms.count > confirms && h.sink.confirms.last?.reason == .autopilot })
            h.deliver(exec)
            #expect(await h.waitUntil { h.sink.results.count == results + 1 })
            return h.sink.results.last
        }
        let click = #"{"step_id":"s1","index":1,"x":176,"y":182,"bbox":null,"action":"click","label":"search","risk_level":"safe"}"#
        #expect(await run("c1", click, stepJSON(plan: "c1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))?.ok == true)
        switch between {
        case .nothing: break
        case .selectAll, .tab:
            let (key, mods) = between == .selectAll ? ("a", #"["cmd"]"#) : ("tab", "[]")
            let step = #"{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"key","risk_level":"safe","key":"\#(key)","modifiers":\#(mods)}"#
            #expect(await run("k1", step, stepJSON(plan: "k1", step: "s1", action: "hotkey", confirmed: false,
                                                  extra: #","key":"\#(key)","modifiers":\#(mods)"#))?.ok == true)
        case .clickOnButton:
            h.probe.simulatedPointFocus = Self.button
            let step = #"{"step_id":"s1","index":1,"x":22,"y":323,"bbox":null,"action":"click","label":"add","risk_level":"safe"}"#
            #expect(await run("b1", step, stepJSON(plan: "b1", step: "s1", confirmed: false, extra: #","x":22,"y":323"#))?.ok == true)
            h.probe.simulatedPointFocus = Self.search
        case .fieldGone:
            h.probe.simulatedPointFocus = Self.button
        case .scroll:
            let step = #"{"step_id":"s1","index":1,"x":200,"y":300,"bbox":null,"action":"scroll","label":"list","risk_level":"safe","dx":0,"dy":-3}"#
            #expect(await run("r1", step, stepJSON(plan: "r1", step: "s1", action: "scroll", confirmed: false,
                                                  extra: #","x":200,"y":300,"dx":0,"dy":-3"#))?.ok == true)
        case .abortedPlan:
            // The user moved the mouse during a later plan (a select-all): that plan is aborted.
            let step = #"{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"select all","risk_level":"safe","key":"a","modifiers":["cmd"]}"#
            await look()
            let confirms = h.sink.confirms.count, results = h.sink.results.count
            h.deliver(plan("x1", step))
            #expect(await h.waitUntil { h.sink.confirms.count > confirms && h.sink.confirms.last?.reason == .autopilot })
            h.probe.latch.move(dx: 40, dy: 0)
            h.deliver(stepJSON(plan: "x1", step: "s1", action: "hotkey", confirmed: false, extra: #","key":"a","modifiers":["cmd"]"#))
            #expect(await h.waitUntil { h.sink.results.count == results + 1 })
            #expect(h.sink.results.last?.ok == false)  // refused: the takeover latch fired
        case .physicalKey:
            h.probe.latch.input()  // a person pressed Tab (or anything) between the click and the type step
        case .rejectedPreview:
            // A later plan the user cancelled with Esc before it ran.
            let step = #"{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"select all","risk_level":"safe","key":"a","modifiers":["cmd"]}"#
            await look()
            let confirms = h.sink.confirms.count
            h.deliver(plan("x2", step, auto: false))
            #expect(await h.waitUntil { h.overlay.flightPath?.planID == "x2" })
            h.core.hotkeyPressed(.escape)
            #expect(await h.waitUntil { h.sink.confirms.count > confirms && h.sink.confirms.last?.approved == false })
        case .taskEnded:
            h.deliver(#"{"id":"clr","ts":1,"type":"clear_overlay","payload":{"what":"flight_path"}}"#)
            #expect(await h.waitUntil { h.overlay.clearedFlightPath > 0 })
        }
        let performed = h.actuator.performed.count
        let type = #"{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"type","label":"search","risk_level":"safe","text":"fade out"}"#
        let result = await run("t1", type, stepJSON(plan: "t1", step: "s1", action: "type", confirmed: false, extra: #","text":"fade out""#))
        let typed = result?.ok == true
        // A refusal is the focus check's: nothing was typed.
        if !typed { #expect(result?.errorCode == .userAbort && h.actuator.performed.count == performed) }
        return (typed, typed ? h.actuator.focuses.last??.caret : nil)
    }

    func typeAfterClick(_ between: Between) async -> Bool {
        await typeAfterClickCaret(between).ok
    }

    @Test func typingGoesToAClickedFieldTheAppNeverReportsAsFocused() async {
        let typed = await typeAfterClickCaret(.nothing)
        // Typing is held to the clicked field, checked at the clicked point before every chunk.
        #expect(typed.ok && typed.caret?.point == CGPoint(x: 176, y: 182) && typed.caret?.field == Self.search)
        #expect(await typeAfterClick(.selectAll))
        #expect(!(await typeAfterClick(.tab)))
        #expect(!(await typeAfterClick(.clickOnButton)))
        #expect(!(await typeAfterClick(.fieldGone)))
        #expect(!(await typeAfterClick(.scroll)))
        #expect(!(await typeAfterClick(.abortedPlan)))
        #expect(!(await typeAfterClick(.physicalKey)))
        #expect(!(await typeAfterClick(.rejectedPreview)))
        #expect(!(await typeAfterClick(.taskEnded)))
    }
}
