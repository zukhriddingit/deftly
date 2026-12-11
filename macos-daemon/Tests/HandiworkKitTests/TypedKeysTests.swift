import CoreGraphics
import Foundation
import Testing
@testable import HandiworkKit

/// Codex's review of the typed line-break work (review-typed-keys.md): Return spelled as a control
/// character, a Return into a clicked field the app never reports as focused, a Return in the middle
/// of typed text, a destructive default button, the preview chip, and a replayed click and type into
/// a Qt spin box.
@MainActor
@Suite struct TypedKeysTests {
    nonisolated static let window = InputFocus(pid: 1, window: "window" as CFString, field: "window" as CFString, recordable: true,
                                   name: "Untitled - Qt", role: "AXWindow", editable: false,
                                   frame: CGRect(x: 0, y: 30, width: 1024, height: 678))
    nonisolated static func field(_ name: String) -> InputFocus {
        InputFocus(pid: 1, window: "window" as CFString, field: name as CFString, recordable: true,
                   name: name, role: "AXTextField", editable: true,
                   frame: CGRect(x: 8, y: 170, width: 337, height: 24), ownWindow: "window" as CFString)
    }

    static func plan(_ id: String, _ steps: String, auto: Bool = true) -> String {
        #"{"id":"prev-\#(id)","ts":1,"type":"flight_path_preview","payload":{"plan_id":"\#(id)","source":"hybrid_vlm","estimated_ms":300,"auto_confirm":\#(auto),"steps":[\#(steps)]}}"#
    }

    static func typeStep(_ text: String, id: String = "s1", index: Int = 1) -> String {
        #"{"step_id":"\#(id)","index":\#(index),"x":null,"y":null,"bbox":null,"action":"type","label":"type","risk_level":"caution","text":"\#(text)"}"#
    }

    // MARK: Return spelled as a control character

    @Test func everySpellingOfReturnIsReturn() {
        for key in ["return", "Enter", "\r", "\n", "\r\n", "\u{03}"] { #expect(KeyCodes.isReturn(key), "\(key.debugDescription)") }
        for key in ["r", "tab", "\t", "space", "", "\u{1B}"] { #expect(!KeyCodes.isReturn(key), "\(key.debugDescription)") }
        #expect(!KeyCodes.isReturn(nil))
        #expect(KeyCodes.isEscape("esc") && KeyCodes.isEscape("\u{1B}") && !KeyCodes.isEscape("e"))
        #expect(KeyCodes.virtualKey(for: "\t") == 0x30)
        // Text may carry Tab and line breaks, never another control character.
        #expect(!KeyCodes.isUntypable(0x09) && !KeyCodes.isUntypable(0x0A) && !KeyCodes.isUntypable(0x41))
        #expect(KeyCodes.isUntypable(0x1B) && KeyCodes.isUntypable(0x7F) && KeyCodes.isUntypable(0x08) && KeyCodes.isUntypable(0x85))
    }

    @Test func aControlCharacterIsPressedAsItsKeyOrNotAtAll() async {
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        func hotkey(_ key: String) -> ExecuteStepPayload {
            var step = ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey)
            step.key = key
            return step
        }
        #expect(await act.perform(hotkey("\r"), focus: probe.focus(at: nil)) == .completed(cursor: .zero))
        let downs = poster.events.compactMap { e -> (CGKeyCode, String?)? in
            guard case .key(let code, true, _, let u) = e else { return nil }
            return (code, u)
        }
        #expect(downs.count == 1 && downs[0].0 == KeyCodes.returnKey && downs[0].1 == nil)
        poster.clear()
        #expect(await act.perform(hotkey("\u{08}"), focus: probe.focus(at: nil)) == .failed("unknown key"))
        let typed = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: "ok\u{1B}rest")
        #expect(await act.perform(typed, focus: probe.focus(at: nil)) == .failed("control character in typed text"))
        #expect(poster.events.isEmpty)
    }

    @Test func aHotkeySpelledAsACarriageReturnIsJudgedAsReturn() async {
        let web = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true, inWebArea: true)
        let press = #"{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"key","risk_level":"caution","key":"\r","modifiers":[]}"#
        let h = Harness()
        h.probe.simulatedFocus = web
        h.deliver(Self.plan("r1", press))
        #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })  // waits for a person
        #expect(h.sink.confirms.isEmpty)
        // Judged again where it lands: approved over a native field, it is refused once focus is a page.
        let moved = Harness()
        moved.deliver(Self.plan("r2", press))
        #expect(await moved.waitUntil { moved.sink.confirms.last?.reason == .autopilot })
        moved.probe.simulatedFocus = web
        moved.deliver(stepJSON(plan: "r2", step: "s1", action: "hotkey", risk: .caution, confirmed: false, extra: #","key":"\r","modifiers":[]"#))
        #expect(await moved.waitUntil { moved.sink.results.count == 1 })
        #expect(moved.sink.results[0].errorCode == .destructiveNotConfirmed && moved.actuator.performed.isEmpty)
    }

    // MARK: A Return into a clicked field the app never reports as focused

    /// A plan of a click on the field, then typed text: the type step is the plan's second, so the
    /// preview leaves its Return to the check just before it runs.
    func clickThenType(into name: String, _ text: String) async -> [ExecutionResultPayload] {
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.probe.simulatedPointFocus = Self.field(name)
        let click = #"{"step_id":"s1","index":1,"x":176,"y":182,"bbox":null,"action":"click","label":"field","risk_level":"safe"}"#
        h.deliver(Self.plan("q1", click + "," + Self.typeStep(text, id: "s2", index: 2)))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(id: "e1", plan: "q1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        h.deliver(stepJSON(id: "e2", plan: "q1", step: "s2", action: "type", risk: .caution, confirmed: false,
                           extra: #","text":"\#(text)""#))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        return h.sink.results
    }

    @Test func aReturnIntoAClickedMessageFieldTheAppNeverReportsNeedsSpace() async {
        let message = await clickThenType(into: "Message", #"hi\n"#)
        #expect(message[0].ok && message[1].errorCode == .destructiveNotConfirmed)
        let search = await clickThenType(into: "search", #"hi\n"#)
        #expect(search[0].ok && search[1].ok)
        let plain = await clickThenType(into: "Message", "hi")
        #expect(plain[1].ok)
    }

    @Test func aReturnIntoAClickedMessageFieldIsHeldAtPreviewToo() async {
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.probe.simulatedPointFocus = Self.field("Message")
        let click = #"{"step_id":"s1","index":1,"x":176,"y":182,"bbox":null,"action":"click","label":"field","risk_level":"safe"}"#
        h.deliver(Self.plan("c1", click))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(plan: "c1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 && h.sink.results[0].ok })
        let confirms = h.sink.confirms.count
        h.deliver(Self.plan("t1", Self.typeStep(#"hi\n"#)))
        #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
        #expect(h.sink.confirms.count == confirms)
    }

    @Test func aTypedReturnForgetsTheClickedField() async {
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.probe.simulatedPointFocus = Self.field("search")
        let click = #"{"step_id":"s1","index":1,"x":176,"y":182,"bbox":null,"action":"click","label":"field","risk_level":"safe"}"#
        h.deliver(Self.plan("q1", click + "," + Self.typeStep(#"x\n"#, id: "s2", index: 2) + "," + Self.typeStep("y", id: "s3", index: 3)))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(id: "e1", plan: "q1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))
        h.deliver(stepJSON(id: "e2", plan: "q1", step: "s2", action: "type", risk: .caution, confirmed: false, extra: #","text":"x\n""#))
        h.deliver(stepJSON(id: "e3", plan: "q1", step: "s3", action: "type", risk: .caution, confirmed: false, extra: #","text":"y""#))
        #expect(await h.waitUntil { h.sink.results.count == 3 })
        #expect(h.sink.results[0].ok && h.sink.results[1].ok)
        #expect(h.sink.results[2].errorCode == .userAbort)  // the caret may have left the field
    }

    // MARK: A Return in the middle of typed text

    func typeWithSwap(_ text: String, confirmed: Bool = false, after: @escaping @Sendable (FakeProbe) -> Void) async -> (ActuationOutcome, [String]) {
        let probe = FakeProbe()
        probe.simulatedFocus = Self.field("Name")
        let poster = RecordingPoster(probe: probe)
        poster.afterPost = { event in
            if case .key(let code, false, _, _) = event, code == KeyCodes.returnKey { after(probe) }
        }
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        var step = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: text)
        step.confirmed = confirmed
        let outcome = await act.perform(step, focus: probe.focus(at: nil))
        let downs = poster.events.compactMap { e -> String? in
            guard case .key(let code, true, _, let u) = e else { return nil }
            return code == KeyCodes.returnKey && u == nil ? "⏎" : u
        }
        return (outcome, downs)
    }

    @Test func afterAReturnTypingGoesOnlyIntoTheVeryFieldThatWasJudged() async {
        // Return closed the field; another of the same kind and size took its place.
        let (swapped, sent) = await typeWithSwap("first\nsecond\n") { $0.simulatedFocus = Self.field("Message") }
        #expect(swapped == .aborted(.focusChanged) && sent == ["first", "⏎"])
        // The same field keeps focus: all of it is typed.
        let (kept, all) = await typeWithSwap("first\nsecond") { _ in }
        #expect(kept == .completed(cursor: .zero) && all == ["first", "⏎", "second"])
    }

    @Test func eachReturnIsJudgedWhereItLandsJustBeforeItIsPressed() async {
        // The same element, now in a web page (a chat opened in place): its Return needs Space.
        let page: @Sendable (FakeProbe) -> Void = { probe in
            var now = Self.field("Name")
            now.inWebArea = true
            probe.simulatedFocus = now
        }
        let (held, sent) = await typeWithSwap("a\nb\n", after: page)
        #expect(held == .aborted(.focusChanged) && sent == ["a", "⏎", "b"])
        // With the person's Space for the plan, it goes through.
        let (approved, all) = await typeWithSwap("a\nb\n", confirmed: true, after: page)
        #expect(approved == .completed(cursor: .zero) && all == ["a", "⏎", "b", "⏎"])
    }

    /// The actuator's own check before each Return trusts only the person's Space for the plan, not a
    /// core that says `confirmed: true` for an autopilot plan.
    @Test func theActuatorIsToldOnlyAboutTheSpaceThePersonPressed() async {
        for (auto, approved) in [(true, false), (false, true)] {
            let h = Harness()
            h.deliver(Self.plan("a1", Self.typeStep(#"a\nb\n"#), auto: auto))
            if auto {
                #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
            } else {
                #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
                h.pressSpace()
                #expect(await h.waitUntil { h.sink.confirms.last?.reason == .space })
            }
            h.deliver(stepJSON(plan: "a1", step: "s1", action: "type", risk: .caution, confirmed: true, extra: #","text":"a\nb\n""#))
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            #expect(h.actuator.performed.map(\.confirmed) == [approved])
        }
    }

    @Test func aTypedReturnIntoAFieldTheAppNeverReportsStopsTheRest() async {
        let probe = FakeProbe()
        probe.simulatedFocus = Self.window
        probe.simulatedPointFocus = Self.field("search")
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        var focus = Self.window
        focus.caret = ClickedCaret(point: CGPoint(x: 176, y: 182), field: Self.field("search"), inputs: probe.latch.inputs)
        let step = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: "a\nb")
        #expect(await act.perform(step, focus: focus) == .aborted(.focusChanged))
        let downs = poster.events.compactMap { e -> String? in
            guard case .key(let code, true, _, let u) = e else { return nil }
            return code == KeyCodes.returnKey && u == nil ? "⏎" : u
        }
        #expect(downs == ["a", "⏎"])
    }

    // MARK: Codex's second round

    @Test func aReturnIntoABareWindowWithNoKnownFieldNeedsSpace() async {
        // The app names only its window as focused and no click says where the caret is.
        #expect(DestructiveGate.returnNeedsConfirmation(Self.window, caret: nil))
        #expect(!DestructiveGate.returnNeedsConfirmation(Self.window, caret: Self.field("search")))
        let press = #"{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"key","risk_level":"caution","key":"return","modifiers":[]}"#
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.deliver(Self.plan("w1", press))
        #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
        #expect(h.sink.confirms.isEmpty)
    }

    @Test func controlMAndControlJAreReturn() async {
        #expect(KeyCodes.pressesReturn("m", modifiers: [.ctrl]) && KeyCodes.pressesReturn("J", modifiers: [.ctrl]))
        #expect(KeyCodes.pressesReturn("return", modifiers: [.cmd]))
        #expect(!KeyCodes.pressesReturn("m", modifiers: []) && !KeyCodes.pressesReturn("m", modifiers: [.ctrl, .cmd]))
        #expect(!KeyCodes.pressesReturn("k", modifiers: [.ctrl]))
        let web = InputFocus(pid: 1, window: "window" as CFString, field: "term" as CFString, recordable: true, inWebArea: true)
        let press = #"{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"key","risk_level":"caution","key":"m","modifiers":["ctrl"]}"#
        let h = Harness()
        h.probe.simulatedFocus = web
        h.deliver(Self.plan("m1", press))
        #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
        // Judged again where it lands.
        let moved = Harness()
        moved.deliver(Self.plan("m2", press))
        #expect(await moved.waitUntil { moved.sink.confirms.last?.reason == .autopilot })
        moved.probe.simulatedFocus = web
        moved.deliver(stepJSON(plan: "m2", step: "s1", action: "hotkey", risk: .caution, confirmed: false, extra: #","key":"m","modifiers":["ctrl"]"#))
        #expect(await moved.waitUntil { moved.sink.results.count == 1 })
        #expect(moved.sink.results[0].errorCode == .destructiveNotConfirmed && moved.actuator.performed.isEmpty)
    }

    @Test func appKitFunctionKeyCharactersAreNeverPosted() async {
        #expect(KeyCodes.isUntypable(0xF728) && KeyCodes.isUntypable(0xF700) && !KeyCodes.isUntypable(0xE000))
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        var step = ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey)
        step.key = "\u{F728}"
        #expect(await act.perform(step, focus: probe.focus(at: nil)) == .failed("unknown key"))
        let typed = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: "a\u{F728}")
        #expect(await act.perform(typed, focus: probe.focus(at: nil)) == .failed("control character in typed text"))
        #expect(poster.events.isEmpty)
    }

    @Test func anUnreadableDefaultButtonInADialogNeedsSpace() {
        var f = InputFocus(pid: 1, window: "sheet" as CFString, field: "name" as CFString, recordable: true, name: "Name", inDialog: true)
        #expect(!DestructiveGate.returnNeedsConfirmation(f))
        f.defaultButtonUnreadable = true
        #expect(DestructiveGate.returnNeedsConfirmation(f))
    }

    @Test func theKillSwitchIsCheckedRightBeforeAReturnGoesDown() async {
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        // Esc held during the focus read that precedes the Return.
        probe.onFocusRead = { n in if n == 3 { probe.escape = true } }
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        let focus = probe.focus(at: nil)  // read 1
        let step = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: "ab\n")
        #expect(await act.perform(step, focus: focus) == .aborted(.escape))
        let downs = poster.events.compactMap { e -> String? in
            guard case .key(let code, true, _, let u) = e else { return nil }
            return code == KeyCodes.returnKey && u == nil ? "⏎" : u
        }
        #expect(downs == ["ab"])
    }

    @Test func theSpaceThatApprovesATypedReturnKeepsTheClickedField() async {
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.probe.simulatedPointFocus = Self.field("Message")
        let click = #"{"step_id":"s1","index":1,"x":176,"y":182,"bbox":null,"action":"click","label":"field","risk_level":"safe"}"#
        h.deliver(Self.plan("c1", click))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(plan: "c1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 && h.sink.results[0].ok })
        h.deliver(Self.plan("t1", Self.typeStep(#"hi\n"#)))
        #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
        h.probe.latch.input()  // the takeover tap counts the Space key press
        h.pressSpace()
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .space })
        h.deliver(stepJSON(id: "e2", plan: "t1", step: "s1", action: "type", risk: .destructive, confirmed: true, extra: #","text":"hi\n""#))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results[1].ok)
        // The actuator counts physical input from here: the Space is behind it.
        #expect(h.actuator.focuses.last??.caret?.inputs == h.probe.latch.inputs)
        // Any other key press still voids the click.
        let other = Harness()
        other.probe.simulatedFocus = Self.window
        other.probe.simulatedPointFocus = Self.field("search")
        other.deliver(Self.plan("c1", click))
        #expect(await other.waitUntil { other.sink.confirms.last?.reason == .autopilot })
        other.deliver(stepJSON(plan: "c1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))
        #expect(await other.waitUntil { other.sink.results.count == 1 })
        other.probe.latch.input()
        let approvals = other.sink.confirms.count
        other.deliver(Self.plan("t1", Self.typeStep("hi")))
        #expect(await other.waitUntil { other.sink.confirms.count > approvals })
        other.deliver(stepJSON(id: "e2", plan: "t1", step: "s1", action: "type", risk: .caution, confirmed: false, extra: #","text":"hi""#))
        #expect(await other.waitUntil { other.sink.results.count == 2 })
        #expect(other.sink.results[1].errorCode == .userAbort)
    }

    @Test func theReturnGatesReadTheDefaultButtonWhereTheReturnLands() async {
        // The focus read itself carries no default button; the Return decision reads it.
        let h = Harness()
        h.probe.defaultButtonOnReturn = "Delete"
        h.deliver(Self.plan("g1", Self.typeStep(#"draft\n"#)))
        #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
        let moved = Harness()
        moved.deliver(Self.plan("g2", Self.typeStep(#"draft\n"#)))
        #expect(await moved.waitUntil { moved.sink.confirms.last?.reason == .autopilot })
        moved.probe.defaultButtonOnReturn = "Delete"
        moved.deliver(stepJSON(plan: "g2", step: "s1", action: "type", risk: .caution, confirmed: false, extra: #","text":"draft\n""#))
        #expect(await moved.waitUntil { moved.sink.results.count == 1 })
        #expect(moved.sink.results[0].errorCode == .destructiveNotConfirmed && moved.actuator.performed.isEmpty)
        // The actuator judges each Return the same way.
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        probe.defaultButtonOnReturn = "Delete"
        let step = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: "a\n")
        #expect(await act.perform(step, focus: probe.focus(at: nil)) == .aborted(.focusChanged))
    }

    @Test func aClickedFieldIsJudgedAsItIsNowNotAsItWasClicked() async {
        // The same element, renamed in place after the click (a search box turned message box).
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.probe.simulatedPointFocus = Self.field("search")
        let click = #"{"step_id":"s1","index":1,"x":176,"y":182,"bbox":null,"action":"click","label":"field","risk_level":"safe"}"#
        h.deliver(Self.plan("c1", click))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(plan: "c1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 && h.sink.results[0].ok })
        var renamed = Self.field("search")
        renamed.name = "Message"
        h.probe.simulatedPointFocus = renamed
        let confirms = h.sink.confirms.count
        h.deliver(Self.plan("t1", Self.typeStep(#"hi\n"#)))
        #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
        #expect(h.sink.confirms.count == confirms)
    }

    // MARK: Codex's third round

    @Test func shiftedControlMAndJAreReturnToo() {
        #expect(KeyCodes.pressesReturn("m", modifiers: [.ctrl, .shift]) && KeyCodes.pressesReturn("j", modifiers: [.shift, .ctrl]))
        #expect(!KeyCodes.pressesReturn("m", modifiers: [.ctrl, .alt]) && !KeyCodes.pressesReturn("m", modifiers: [.shift]))
    }

    @Test func aTakeoverWhileAModifierGoesDownStopsTheKeyItself() async {
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        // Esc held as Control goes down.
        poster.afterPost = { event in
            if case .key(let code, true, _, _) = event, code == KeyCodes.modifierKey(.ctrl) { probe.escape = true }
        }
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        var step = ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey)
        step.key = "m"
        step.modifiers = [.ctrl]
        #expect(await act.perform(step, focus: probe.focus(at: nil)) == .aborted(.escape))
        let keys = poster.events.compactMap { e -> (CGKeyCode, Bool)? in
            if case .key(let code, let down, _, _) = e { return (code, down) }
            return nil
        }
        #expect(!keys.contains { $0.0 == KeyCodes.characters["m"]! })  // the M never went down
        #expect(keys.last.map { $0.0 == KeyCodes.modifierKey(.ctrl) && !$0.1 } == true)  // Control released
    }

    @Test func theActuatorJudgesAReturnOnTheClickedFieldAsItIsNow() async {
        let probe = FakeProbe()
        probe.simulatedFocus = Self.window
        var renamed = Self.field("search")
        renamed.name = "Message"
        probe.simulatedPointFocus = renamed  // the same element, renamed in place since the click
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        var focus = Self.window
        focus.caret = ClickedCaret(point: CGPoint(x: 176, y: 182), field: Self.field("search"), inputs: probe.latch.inputs)
        let step = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: "a\n")
        #expect(await act.perform(step, focus: focus) == .aborted(.focusChanged))
        let returns = poster.events.filter { if case .key(KeyCodes.returnKey, true, _, nil) = $0 { true } else { false } }
        #expect(returns.isEmpty)
    }

    @Test func theDispatchGateJudgesTheClickedFieldAsItIsNow() async {
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.probe.simulatedPointFocus = Self.field("search")
        let click = #"{"step_id":"s1","index":1,"x":176,"y":182,"bbox":null,"action":"click","label":"field","risk_level":"safe"}"#
        h.deliver(Self.plan("q1", click + "," + Self.typeStep(#"hi\n"#, id: "s2", index: 2)))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(id: "e1", plan: "q1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        var renamed = Self.field("search")
        renamed.name = "Message"
        h.probe.simulatedPointFocus = renamed
        h.deliver(stepJSON(id: "e2", plan: "q1", step: "s2", action: "type", risk: .caution, confirmed: false, extra: #","text":"hi\n""#))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results[1].errorCode == .destructiveNotConfirmed)
    }

    @Test func aKeyPressedWhileTheClickLandsVoidsTheClick() async {
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.probe.simulatedPointFocus = Self.field("search")
        // A physical Tab while the click is under way (a Qt Quick caret may move).
        h.actuator.onPerform = { step in if step.action == .click { h.probe.latch.input() } }
        let click = #"{"step_id":"s1","index":1,"x":176,"y":182,"bbox":null,"action":"click","label":"field","risk_level":"safe"}"#
        h.deliver(Self.plan("q1", click + "," + Self.typeStep("hi", id: "s2", index: 2)))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(id: "e1", plan: "q1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))
        h.deliver(stepJSON(id: "e2", plan: "q1", step: "s2", action: "type", risk: .caution, confirmed: false, extra: #","text":"hi""#))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results[0].ok && h.sink.results[1].errorCode == .userAbort)
    }

    @Test func theCaretCountsTheApprovingSpaceEvenBeforeTheTapHasCountedIt() async {
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.probe.simulatedPointFocus = Self.field("Message")
        let click = #"{"step_id":"s1","index":1,"x":176,"y":182,"bbox":null,"action":"click","label":"field","risk_level":"safe"}"#
        h.deliver(Self.plan("c1", click))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(plan: "c1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 && h.sink.results[0].ok })
        let atClick = h.probe.latch.inputs
        h.deliver(Self.plan("t1", Self.typeStep(#"hi\n"#)))
        #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
        h.pressSpace()  // the tap has not counted this key press yet
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .space })
        h.deliver(stepJSON(id: "e2", plan: "t1", step: "s1", action: "type", risk: .destructive, confirmed: true, extra: #","text":"hi\n""#))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results[1].ok)
        #expect(h.actuator.focuses.last??.caret?.inputs == atClick + 1)
    }

    @Test func aLeadingKeyboardStepIsDrawnAtThePointer() {
        let mapper = CoordinateMapper(screens: Layouts.thisMac)
        let typed = FlightPathPreviewPayload(planID: "q", source: .hybridVLM, steps: [PlanStep(stepID: "a", index: 1, action: .type, label: "type", riskLevel: .destructive)])
        let markers = FlightPathLayout.markers(for: typed, mapper: mapper, screenIndex: 0, fallback: CGPoint(x: 400, y: 300))
        #expect(markers.count == 1 && markers[0].point == CGPoint(x: 400, y: 300) && markers[0].inherited)
    }

    // MARK: Codex's fourth round

    @Test func anUnreadableFocusAtDispatchNeedsSpaceForAReturn() async {
        let press = #"{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"key","risk_level":"caution","key":"return","modifiers":[]}"#
        let h = Harness()
        h.deliver(Self.plan("u1", press))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.probe.simulatedFocus = nil  // the read fails (an AX timeout) as the step is due
        h.deliver(stepJSON(plan: "u1", step: "s1", action: "hotkey", risk: .caution, confirmed: false, extra: #","key":"return","modifiers":[]"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.sink.results[0].errorCode == .destructiveNotConfirmed && h.actuator.performed.isEmpty)
        // Typed text is refused at an unreadable focus before that (no field to type into).
        let typed = Harness()
        typed.deliver(Self.plan("u2", Self.typeStep(#"hi\n"#)))
        #expect(await typed.waitUntil { typed.sink.confirms.last?.reason == .autopilot })
        typed.probe.simulatedFocus = nil
        typed.deliver(stepJSON(plan: "u2", step: "s1", action: "type", risk: .caution, confirmed: false, extra: #","text":"hi\n""#))
        #expect(await typed.waitUntil { typed.sink.results.count == 1 })
        #expect(typed.sink.results[0].ok == false && typed.actuator.performed.isEmpty)
    }

    @Test func aDisabledClickedFieldIsNoRecipient() {
        var disabled = Self.field("search")
        disabled.enabled = false
        #expect(!UnreportedFieldFocus.allows(current: Self.window, clicked: Self.field("search"), clickedAt: 0, now: 1, stillThere: disabled))
        #expect(UnreportedFieldFocus.allows(current: Self.window, clicked: Self.field("search"), clickedAt: 0, now: 1, stillThere: Self.field("search")))
    }

    @Test func aReturnHotkeyJudgedOnAClickedFieldStopsOnAnyPhysicalInput() async {
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        var focus = Self.window
        focus.caret = ClickedCaret(point: CGPoint(x: 176, y: 182), field: Self.field("search"), inputs: probe.latch.inputs)
        probe.latch.input()  // a Tab since the field was judged
        var step = ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey)
        step.key = "return"
        #expect(await act.perform(step, focus: focus) == .aborted(.focusChanged))
        #expect(!poster.events.contains { if case .key(KeyCodes.returnKey, true, _, _) = $0 { true } else { false } })
        // The daemon hands the actuator that evidence for a Return hotkey into a clicked field.
        let h = Harness()
        h.probe.simulatedFocus = Self.window
        h.probe.simulatedPointFocus = Self.field("search")
        let click = #"{"step_id":"s1","index":1,"x":176,"y":182,"bbox":null,"action":"click","label":"field","risk_level":"safe"}"#
        let press = #"{"step_id":"s2","index":2,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"key","risk_level":"caution","key":"return","modifiers":[]}"#
        h.deliver(Self.plan("q1", click + "," + press))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(id: "e1", plan: "q1", step: "s1", confirmed: false, extra: #","x":176,"y":182"#))
        h.deliver(stepJSON(id: "e2", plan: "q1", step: "s2", action: "hotkey", risk: .caution, confirmed: false, extra: #","key":"return","modifiers":[]"#))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.actuator.focuses.last??.caret != nil)
    }

    @Test func aKeyPressedWhileAReturnIsJudgedStopsIt() async {
        let probe = FakeProbe()
        probe.simulatedFocus = Self.window
        probe.simulatedPointFocus = Self.field("search")
        probe.onReturnTarget = { probe.latch.input() }  // a Tab during the default-button read
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        var focus = Self.window
        focus.caret = ClickedCaret(point: CGPoint(x: 176, y: 182), field: Self.field("search"), inputs: probe.latch.inputs)
        let step = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: "a\n")
        #expect(await act.perform(step, focus: focus) == .aborted(.focusChanged))
        #expect(!poster.events.contains { if case .key(KeyCodes.returnKey, true, _, nil) = $0 { true } else { false } })
    }

    // MARK: Codex's fifth round

    @Test func aKeyPressedWhileAReturnIsJudgedOnAnOrdinaryFieldStopsIt() async {
        // A typed Return: a Tab during the default-button read, no clicked field involved.
        let probe = FakeProbe()
        probe.onReturnTarget = { probe.latch.input() }
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        let typed = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: "a\n")
        #expect(await act.perform(typed, focus: probe.focus(at: nil)) == .aborted(.focusChanged))
        #expect(!poster.events.contains { if case .key(KeyCodes.returnKey, true, _, nil) = $0 { true } else { false } })
        // A Return hotkey: the count taken when the daemon judged it.
        let still = FakeProbe()
        let quiet = RecordingPoster(probe: still)
        let keys = InputActuator(poster: quiet, probe: still, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        var focus = still.focus(at: nil)
        focus?.inputsAtJudgement = still.latch.inputs
        still.latch.input()
        var press = ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey)
        press.key = "return"
        #expect(await keys.perform(press, focus: focus) == .aborted(.focusChanged))
        #expect(quiet.events.isEmpty)
    }

    @Test func theDaemonHandsTheActuatorTheCountItJudgedAReturnAt() async {
        let press = #"{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"key","risk_level":"caution","key":"return","modifiers":[]}"#
        let h = Harness()
        h.deliver(Self.plan("j1", press))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(plan: "j1", step: "s1", action: "hotkey", risk: .caution, confirmed: false, extra: #","key":"return","modifiers":[]"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.actuator.focuses.last??.inputsAtJudgement == h.probe.latch.inputs)
    }

    // MARK: Codex's sixth round

    @Test func aTabDuringTheDispatchReadIsCountedAgainstTheReturn() async {
        let press = #"{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"key","risk_level":"caution","key":"return","modifiers":[]}"#
        let h = Harness()
        h.deliver(Self.plan("t1", press))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        let before = h.probe.latch.inputs
        let probe = h.probe
        probe.onFocusRead = { _ in if probe.latch.inputs == before { probe.latch.input() } }  // a Tab mid-read
        h.deliver(stepJSON(plan: "t1", step: "s1", action: "hotkey", risk: .caution, confirmed: false, extra: #","key":"return","modifiers":[]"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.actuator.focuses.last??.inputsAtJudgement == before)  // counted from before the read
    }

    @Test func aDialogNamedForItsConsequenceNeedsSpaceForReturn() {
        var f = InputFocus(pid: 1, window: "w" as CFString, field: "ok" as CFString, recordable: true, name: "OK", role: "AXButton", editable: false)
        f.defaultButton = "OK"
        #expect(!DestructiveGate.returnNeedsConfirmation(f))
        f.dialogName = "Discard changes?"
        #expect(DestructiveGate.returnNeedsConfirmation(f))
    }

    @Test func aKeyboardOnlyPlanHasItsBarOnThePointersDisplay() {
        let mapper = CoordinateMapper(screens: Layouts.thisMac)
        let typed = FlightPathPreviewPayload(planID: "q", source: .hybridVLM, steps: [PlanStep(stepID: "a", index: 1, action: .type, label: "type", riskLevel: .destructive)])
        let onBuiltIn = CGPoint(x: -700, y: 300)  // the built-in display, left of the main one
        #expect(FlightPathLayout.confirmBarScreen(for: typed, mapper: mapper, cursor: onBuiltIn) == mapper.screenIndex(containingCG: onBuiltIn))
        #expect(FlightPathLayout.confirmBarScreen(for: typed, mapper: mapper) == mapper.screens.firstIndex(where: \.isPrimary))
    }

    // MARK: A destructive default button

    @Test func returnThatWouldPressADestructiveDefaultButtonNeedsSpace() async {
        func native(default button: String) -> InputFocus {
            var f = InputFocus(pid: 1, window: "sheet" as CFString, field: "name" as CFString, recordable: true, name: "Project name", inDialog: true)
            f.defaultButton = button
            return f
        }
        for button in ["Delete", "Move to Trash", "Replace", "Discard Changes", "Erase"] {
            #expect(DestructiveGate.returnNeedsConfirmation(native(default: button)), "\(button)")
        }
        for button in ["Save", "OK", "Export", "Rename", ""] {
            #expect(!DestructiveGate.returnNeedsConfirmation(native(default: button)), "\(button)")
        }
        let h = Harness()
        h.probe.simulatedFocus = native(default: "Delete")
        h.deliver(Self.plan("d1", Self.typeStep(#"draft\n"#)))
        #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
        #expect(h.sink.confirms.isEmpty)
        let plain = Harness()
        plain.probe.simulatedFocus = native(default: "Delete")
        plain.deliver(Self.plan("d2", Self.typeStep("draft")))  // typing alone presses no button
        #expect(await plain.waitUntil { plain.sink.confirms.last?.reason == .autopilot })
    }

    // MARK: The preview names the Return

    @Test func thePreviewChipNamesEachReturn() {
        func chip(_ text: String) -> String {
            var step = PlanStep(stepID: "s1", index: 1, action: .type, label: "Message", riskLevel: .caution)
            step.text = text
            return StepWording.chip(for: step)
        }
        #expect(chip("hi\n") == "Type “hi” ↩")
        #expect(chip("hi\r\n") == "Type “hi” ↩")
        #expect(chip("\n") == "Press ↩")
        #expect(chip("\n\n") == "Press ↩ ×2")
        // In the order they happen: the first Return may send "first" alone (Codex).
        #expect(chip("first\nsecond\n") == "Type “first” ↩ “second” ↩")
        #expect(chip("\nhi") == "Type ↩ “hi”")
        #expect(chip("hi") == "Type “hi”")
        let long = chip(String(repeating: "x", count: 60) + "\n")
        #expect(long.hasSuffix(" ↩") && long.contains("…"))
        #expect(chip("a\nb\nc\nd\ne") == "Type “a”… with ↩ ×4")
        var press = PlanStep(stepID: "s1", index: 1, action: .hotkey, label: "key", riskLevel: .caution)
        press.key = "\r"
        #expect(StepWording.chip(for: press) == "Press ↩")
    }

    // MARK: A replayed click and type into a Qt spin box

    func clickAndTypeIntoSpinBox(linked: Bool) async -> [ExecutionResultPayload] {
        let box = InputFocus(pid: 1, window: "window" as CFString, field: "box" as CFString, recordable: true,
                             name: "Current position", role: "AXIncrementor", editable: true,
                             frame: CGRect(x: 20, y: 60, width: 120, height: 27), ownWindow: "window" as CFString)
        var line = InputFocus(pid: 1, window: "window" as CFString, field: "line" as CFString, recordable: true,
                              role: "AXTextField", editable: true,
                              frame: CGRect(x: 23, y: 63, width: 97, height: 21), ownWindow: "window" as CFString)
        if linked { line.parent = "box" as CFString }
        let h = Harness()
        h.probe.simulatedFocus = box
        h.probe.simulatedPointFocus = line
        let click = #"{"step_id":"s1","index":1,"x":70,"y":73,"bbox":null,"action":"click","label":"position","risk_level":"safe"}"#
        h.deliver(Self.plan("v1", click + "," + Self.typeStep(#"00:00:04.000\n"#, id: "s2", index: 2)))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(stepJSON(id: "e1", plan: "v1", step: "s1", confirmed: false, extra: #","x":70,"y":73"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        h.deliver(stepJSON(id: "e2", plan: "v1", step: "s2", action: "type", risk: .caution, confirmed: false,
                           extra: #","text":"00:00:04.000\n""#))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        return h.sink.results
    }

    @Test func aClickOnASpinBoxFieldThenTypingInOnePlanReachesTheSpinBox() async {
        let linked = await clickAndTypeIntoSpinBox(linked: true)
        #expect(linked[0].ok && linked[1].ok)
        // Without the parent link, the spin box is another element: typing is refused.
        let unlinked = await clickAndTypeIntoSpinBox(linked: false)
        #expect(unlinked[0].ok && unlinked[1].errorCode == .userAbort)
        #expect(!Self.field("x").isSpinBox(holding: Self.field("y")))
    }

    @Test func aSpinBoxHoldsOnlyItsOwnTextField() {
        let box = InputFocus(pid: 1, window: "window" as CFString, field: "box" as CFString, recordable: true,
                             role: "AXIncrementor", editable: true)
        var own = InputFocus(pid: 1, window: "window" as CFString, field: "line" as CFString, recordable: true,
                             role: "AXTextField", editable: true)
        own.parent = "box" as CFString
        var other = own
        other.parent = "duration" as CFString  // the field of another spin box
        var elsewhere = InputFocus(pid: 2, window: "window" as CFString, field: "line" as CFString, recordable: true,
                                   role: "AXTextField", editable: true)
        elsewhere.parent = "box" as CFString  // another app's field under an equal parent reference
        #expect(box.isSpinBox(holding: own))
        #expect(!box.isSpinBox(holding: other) && !box.isSpinBox(holding: elsewhere))
    }

    @Test func aSpinBoxThatSwappedTheClickedFieldNoLongerHoldsIt() {
        // Codex, round 28: the box kept its object while Qt swapped the clicked Current position
        // for Duration before the typing.
        let position = AXNode(role: "AXTextField", description: "Current position", frame: IPCRect(x: 23, y: 63, w: 97, h: 21))
        var duration = position
        duration.description = "Duration"
        duration.frame = IPCRect(x: 23, y: 63, w: 60, h: 21)
        var clicked = InputFocus(pid: 1, window: "window" as CFString, field: "line" as CFString, recordable: true,
                                 role: "AXTextField", editable: true, node: position)
        clicked.parent = "box" as CFString
        func box(holding child: AXNode?) -> InputFocus {
            InputFocus(pid: 1, window: "window" as CFString, field: "box" as CFString, recordable: true,
                       role: "AXIncrementor", editable: true, spinBoxField: child)
        }
        #expect(box(holding: position).stillHolds(clicked))
        #expect(!box(holding: duration).stillHolds(clicked))
        #expect(box(holding: nil).stillHolds(clicked))  // no one child to read: as before
    }
}
