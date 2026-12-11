import CoreGraphics
import Foundation
@testable import HandiworkKit
import Testing

private final class TestClock: DaemonClock, @unchecked Sendable {
    private let lock = NSLock()
    private var time = 0.0
    func now() -> TimeInterval { lock.withLock { time } }
    func advance(_ seconds: Double) { lock.withLock { time += seconds } }
    func sleep(_ seconds: TimeInterval) async {
        let until = now() + seconds
        while now() < until && !Task.isCancelled { try? await Task.sleep(for: .milliseconds(1)) }
    }
}

@MainActor
@Suite struct ApprovalTests {
    @Test func unavailableTapRetriesAfterFiveSecondsAndRestartsAfterRegrant() {
        let clock = TestClock()
        let h = Harness(clock: clock)
        var starts = 0
        h.probe.latch.setAvailable(false)
        h.core.startInputTaps = {
            starts += 1
            if starts >= 2 { h.probe.latch.setAvailable(true) }
        }
        h.core.refreshLocalState()
        clock.advance(4.99)
        h.core.refreshLocalState()
        #expect(starts == 1)
        h.probe.latch.arm()
        #expect(h.probe.latch.abort != nil)
        clock.advance(0.02)
        h.core.refreshLocalState()
        clock.advance(6)
        h.core.refreshLocalState()
        #expect(starts == 2 && h.probe.latch.isAvailable)
        h.permissions.axTrusted = false
        h.core.refreshLocalState()
        #expect(!h.probe.latch.isAvailable)
        h.permissions.axTrusted = true
        h.core.refreshLocalState()
        #expect(starts == 3 && h.probe.latch.isAvailable)
    }

    @Test func substitutedAndDuplicateSteps() async {
        for bad in [stepJSON(step: "other"), stepJSON(action: "right_click"), stepJSON(extra: #","x":2,"y":3"#)] {
            let h = Harness()
            h.deliver(previewJSON())
            h.pressSpace()
            h.deliver(bad)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            #expect(!h.sink.results[0].ok && h.actuator.performed.isEmpty)
        }
        let h = Harness()
        h.deliver(previewJSON())
        h.pressSpace()
        h.deliver(stepJSON())
        h.deliver(stepJSON())
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.actuator.performed.count == 1 && !h.sink.results[1].ok)
    }

    @Test func clearWhileActuating() async {
        let h = Harness()
        h.actuator.delay = 5
        h.deliver(previewJSON())
        h.pressSpace()
        h.deliver(stepJSON())
        h.deliver(stepJSON(step: "s2"))
        #expect(await h.waitUntil { h.actuator.performed.count == 1 })
        h.deliver(#"{"id":"clear","ts":0,"type":"clear_overlay","payload":{"what":"all"}}"#)
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results.allSatisfy { $0.errorCode == .userAbort })
        #expect(h.core.spaceApprovedPlans.isEmpty && h.actuator.performed.count == 1)
    }

    @Test func headlessDisconnectAndTimeout() async {
        let h = Harness(headless: true)
        h.deliver(previewJSON())
        h.pressSpace()
        #expect(h.sink.confirms.last?.reason == .timeout && h.hotkeys.registered.isEmpty)
        let clock = TestClock()
        let visible = Harness(clock: clock) { $0.previewTimeout = 1 }
        visible.deliver(previewJSON())
        #expect(await visible.waitUntil {
            clock.advance(0.5)
            return visible.sink.confirms.last?.reason == .timeout
        })
        visible.deliver(previewJSON(plan: "again"))
        visible.core.startRecording()
        visible.core.connectionDidClose()
        #expect(visible.hotkeys.registered.isEmpty && visible.overlay.flightPath == nil && !visible.core.isRecording)
    }

    @Test func singlePhysicalDeltaCanCrossThresholdAfterDirectionChange() {
        let latch = TakeoverLatch(available: true)
        latch.arm()
        latch.move(dx: -10, dy: 0)
        latch.move(dx: 21, dy: 0)
        #expect(latch.abort == .mouseDrift(21))
    }

    /// The tap logs the one move that tripped the kill switch (full-haiku-43 and -47: a 41 and a 69
    /// point move at the first Safari click, with nobody at the VM), not every move after it.
    @Test func onlyTheMoveThatTripsTheLatchSaysSo() {
        let latch = TakeoverLatch(available: true)
        latch.arm()
        #expect(!latch.move(dx: 10, dy: 0))
        #expect(latch.move(dx: 10, dy: 0))
        #expect(!latch.move(dx: 40, dy: 0))
        #expect(latch.abort == .mouseDrift(20))
        latch.arm()
        #expect(latch.move(dx: 0, dy: 19))
    }

    @Test func takeoverBeforeSecondDownAndBeforeStationaryGlide() async {
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe)
        poster.afterPost = { event in
            if case .mouseDown = event { probe.latch.move(dx: 19, dy: 0) }
        }
        let click = ExecuteStepPayload(planID: "p", stepID: "s", action: .doubleClick, x: 0, y: 0)
        #expect(await act.perform(click) == .aborted(.mouseDrift(19)))
        #expect(poster.events == [.mouseDown(.left, .zero, clickState: 1), .mouseUp(.left, .zero, clickState: 1)])
        #expect(await act.perform(click) == .aborted(.mouseDrift(19)))
        #expect(poster.events.count == 2)
    }

    @Test func focusChangeBetweenChunksAndSecureRecording() async {
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        poster.afterPost = { _ in probe.simulatedFocus = nil }
        let act = InputActuator(poster: poster, probe: probe)
        let typed = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: String(repeating: "a", count: 40))
        #expect(await act.perform(typed, focus: probe.simulatedFocus) == .aborted(.focusChanged))
        #expect(poster.events.count == 2)
        let h = Harness()
        h.core.startRecording()
        h.core.noteTapEvent(TapEvent(id: 1, kind: .keyDown, characters: "a", timestamp: 1))
        h.probe.simulatedFocus = InputFocus(pid: 1, window: "w" as CFString, field: "password" as CFString, recordable: false)
        #expect(!h.core.canReadRecordingCharacters())
        h.core.noteTapEvent(TapEvent(id: 2, kind: .keyDown, characters: "secret", timestamp: 2))
        h.core.stopRecording()
        await Task.yield()
        #expect(h.sink.messages("recorded_action").isEmpty)
    }
}

@MainActor
@Suite struct ShortcutFocusTests {
    /// Cmd+Shift+N in Finder opens a name field in the same app; typing should go there.
    /// A shortcut that lands focus in another app must still make the next type step refuse.
    @Test func shortcutMovingFocusInsideTheAppAllowsTyping() async {
        let plan = #"{"id":"prev-k","ts":1,"type":"flight_path_preview","payload":{"plan_id":"k1","source":"compiled_skill","estimated_ms":280,"auto_confirm":false,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"New folder","risk_level":"safe","key":"n","modifiers":["cmd","shift"]},{"step_id":"s2","index":2,"x":null,"y":null,"bbox":null,"action":"type","label":"Name","risk_level":"safe","text":"handiwork_reports"}]}}"#
        let hotkey = stepJSON(plan: "k1", step: "s1", action: "hotkey", extra: #","key":"n","modifiers":["cmd","shift"]"#)
        let typing = stepJSON(id: "e2", plan: "k1", step: "s2", action: "type", extra: #","text":"handiwork_reports""#)
        for (pid, allowed) in [(pid_t(1), true), (pid_t(2), false)] {
            let h = Harness()
            h.deliver(plan)
            h.pressSpace()
            // The shortcut itself moves the focus (the focus is checked before it is pressed).
            let probe = h.probe
            h.actuator.onPerform = { _ in
                probe.simulatedFocus = InputFocus(pid: pid, window: "window" as CFString, field: "name field" as CFString, recordable: true)
            }
            h.deliver(hotkey)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            #expect(h.sink.results[0].ok)
            h.deliver(typing)
            #expect(await h.waitUntil { h.sink.results.count == 2 })
            #expect(h.sink.results[1].ok == allowed)
        }
    }

    /// Focus that settles on another field of the same window after the last look is fine;
    /// focus in another window or app is not.
    @Test func typingFollowsAFieldThatAppearsLateInTheSameWindow() async {
        let plan = #"{"id":"prev-t","ts":1,"type":"flight_path_preview","payload":{"plan_id":"t1","source":"hybrid_vlm","estimated_ms":280,"auto_confirm":false,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"type","label":"Name","risk_level":"safe","text":"q3"}]}}"#
        let typing = stepJSON(plan: "t1", step: "s1", action: "type", extra: #","text":"q3""#)
        let cases: [(InputFocus, Bool)] = [
            (InputFocus(pid: 1, window: "window" as CFString, field: "late name field" as CFString, recordable: true), true),
            (InputFocus(pid: 1, window: "other window" as CFString, field: "field" as CFString, recordable: true), false),
            (InputFocus(pid: 9, window: "window" as CFString, field: "field" as CFString, recordable: true), false),
        ]
        // Finder: the look before the step saw the file list (not editable), then the name field opened.
        let list = InputFocus(pid: 1, window: "window" as CFString, field: "list" as CFString, recordable: true, editable: false)
        for (late, allowed) in cases {
            let h = Harness()
            h.probe.simulatedFocus = list
            h.deliver(plan)
            h.pressSpace()
            h.probe.simulatedFocus = late
            h.deliver(typing)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            #expect(h.sink.results[0].ok == allowed)
        }
    }

    /// Autopilot presses Return in a native field; in a web page it waits for Space, and if focus
    /// moves into a web page after an autopilot preview, the step itself is refused.
    @Test func returnOnAutopilotFollowsTheFocusedField() async {
        let plan = #"{"id":"prev-r","ts":1,"type":"flight_path_preview","payload":{"plan_id":"r1","source":"hybrid_vlm","estimated_ms":280,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"hotkey","risk_level":"caution","key":"return"}]}}"#
        let press = stepJSON(plan: "r1", step: "s1", action: "hotkey", risk: .caution, confirmed: false, extra: #","key":"return""#)
        let native = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true)
        let web = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true, inWebArea: true)

        let h = Harness()
        h.probe.simulatedFocus = native
        h.deliver(plan)
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(press)
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.sink.results[0].ok)

        let w = Harness()
        w.probe.simulatedFocus = web
        w.deliver(plan)
        #expect(w.hotkeys.registered == [.space, .escape])  // waits for a person

        let moved = Harness()
        moved.probe.simulatedFocus = native
        moved.deliver(plan)
        #expect(await moved.waitUntil { moved.sink.confirms.last?.reason == .autopilot })
        moved.probe.simulatedFocus = web
        moved.deliver(press)
        #expect(await moved.waitUntil { moved.sink.results.count == 1 })
        #expect(moved.sink.results[0].errorCode == .destructiveNotConfirmed && moved.actuator.performed.isEmpty)
    }

    /// A line break in typed text presses Return (the actuator sends the key), so it is judged like
    /// Return: on autopilot into a native field, held for Space in a web page or a message box, and
    /// refused when it runs if focus has moved into a web page since the autopilot preview.
    @Test func typedTextWithALineBreakIsJudgedLikeReturn() async {
        func plan(_ text: String) -> String {
            #"{"id":"prev-n","ts":1,"type":"flight_path_preview","payload":{"plan_id":"n1","source":"hybrid_vlm","estimated_ms":280,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"type","label":"type","risk_level":"caution","text":"\#(text)"}]}}"#
        }
        let typing = stepJSON(plan: "n1", step: "s1", action: "type", risk: .caution, confirmed: false, extra: #","text":"00:00:04.000\n""#)
        let native = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true)
        let web = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true, inWebArea: true)
        let chat = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true, name: "Message")

        let h = Harness()
        h.probe.simulatedFocus = native
        h.deliver(plan(#"00:00:04.000\n"#))
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.deliver(typing)
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.sink.results[0].ok)

        for held in [web, chat] {
            let w = Harness()
            w.probe.simulatedFocus = held
            w.deliver(plan(#"hi\n"#))
            #expect(await w.waitUntil { w.hotkeys.registered == [.space, .escape] })  // waits for a person
            #expect(w.sink.confirms.isEmpty)
        }
        // The same text without a line break types on autopilot into the message box.
        let plain = Harness()
        plain.probe.simulatedFocus = chat
        plain.deliver(plan("hi"))
        #expect(await plain.waitUntil { plain.sink.confirms.last?.reason == .autopilot })

        let moved = Harness()
        moved.probe.simulatedFocus = native
        moved.deliver(plan(#"00:00:04.000\n"#))
        #expect(await moved.waitUntil { moved.sink.confirms.last?.reason == .autopilot })
        moved.probe.simulatedFocus = web
        moved.deliver(typing)
        #expect(await moved.waitUntil { moved.sink.results.count == 1 })
        #expect(moved.sink.results[0].errorCode == .destructiveNotConfirmed && moved.actuator.performed.isEmpty)
    }

    /// full-haiku-39, Chrome download prompt (arm A): a scroll down Chrome's open menu began over
    /// "Delete browsing data…" and waited for Space until the run timed out. A scroll never
    /// activates what it passes over; a click on that item still waits.
    /// Codex, eleventh review: a click approved for "Toggle Replace" that finds "Replace All" under
    /// its point when it runs (the find widget moved) is refused without Space.
    @Test func aClickThatLandsOnReplaceAllIsRefused() async {
        let toggle = InputFocus(pid: 1, window: "window" as CFString, field: "toggle" as CFString, recordable: true,
                                name: "Toggle Replace", role: "AXButton", editable: false)
        let replaceAll = InputFocus(pid: 1, window: "window" as CFString, field: "all" as CFString, recordable: true,
                                    name: "Replace All (⌘Enter)", role: "AXButton", editable: false)
        let plan = #"{"id":"prev-t","ts":1,"type":"flight_path_preview","payload":{"plan_id":"t1","source":"hybrid_vlm","estimated_ms":280,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":251,"y":140,"bbox":null,"action":"click","label":"Toggle Replace","risk_level":"safe"}]}}"#
        let click = stepJSON(plan: "t1", step: "s1", confirmed: false, extra: #","x":251,"y":140"#)
        for (under, allowed) in [(toggle, true), (replaceAll, false)] {
            let h = Harness()
            h.probe.simulatedPointFocus = toggle
            h.deliver(plan)
            #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
            h.probe.simulatedPointFocus = under
            h.deliver(click)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            #expect(h.sink.results[0].ok == allowed)
            if !allowed { #expect(h.sink.results[0].errorCode == .destructiveNotConfirmed && h.actuator.performed.isEmpty) }
        }
    }

    @Test func aScrollOverADestructiveItemIsNotHeldForSpace() async {
        let item = InputFocus(pid: 1, window: "window" as CFString, field: "item" as CFString, recordable: true,
                              name: "Delete browsing data… ⇧⌘⌫", role: "AXMenuItem", editable: false)
        for (action, waits) in [("scroll", false), ("click", true)] {
            let plan = #"{"id":"prev-\#(action)","ts":1,"type":"flight_path_preview","payload":{"plan_id":"m1","source":"hybrid_vlm","estimated_ms":300,"auto_confirm":true,"steps":[{"step_id":"s2","index":1,"x":870.4,"y":436.8,"bbox":null,"action":"\#(action)","label":"Chrome menu","risk_level":"safe"}]}}"#
            let h = Harness()
            h.probe.simulatedPointFocus = item
            h.deliver(plan)
            if waits {
                #expect(await h.waitUntil { h.hotkeys.registered == [.space, .escape] })
                #expect(h.sink.confirms.isEmpty)
            } else {
                #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
            }
        }
    }

    /// fix40-check-1, VS Code: a plain Backspace in the editor edits text and runs on autopilot; the
    /// same key over a list deletes the item and waits. A later Delete in a plan is judged where it
    /// lands, when it runs.
    @Test func aDeleteKeyIsJudgedByWhereItLands() async {
        let editor = InputFocus(pid: 1, window: "window" as CFString, field: "editor" as CFString, recordable: true,
                                role: "AXTextArea", editable: true)
        let list = InputFocus(pid: 1, window: "window" as CFString, field: "list" as CFString, recordable: true,
                              role: "AXOutline", editable: false)
        let single = #"{"id":"prev-d","ts":1,"type":"flight_path_preview","payload":{"plan_id":"d1","source":"hybrid_vlm","estimated_ms":280,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"hotkey","risk_level":"caution","key":"backspace"}]}}"#
        let typing = Harness()
        typing.probe.simulatedFocus = editor
        typing.deliver(single)
        #expect(await typing.waitUntil { typing.sink.confirms.last?.reason == .autopilot })
        let files = Harness()
        files.probe.simulatedFocus = list
        files.deliver(single)
        #expect(await files.waitUntil { files.hotkeys.registered == [.space, .escape] })  // waits for a person

        let plan = #"{"id":"prev-e","ts":1,"type":"flight_path_preview","payload":{"plan_id":"e1","source":"compiled_skill","estimated_ms":600,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":238,"y":72,"bbox":null,"action":"click","label":"Editor","risk_level":"safe"},{"step_id":"s2","index":2,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"hotkey","risk_level":"caution","key":"backspace"}]}}"#
        let click = stepJSON(plan: "e1", step: "s1", confirmed: false, extra: #","x":238,"y":72"#)
        let press = stepJSON(id: "e3", plan: "e1", step: "s2", action: "hotkey", risk: .caution, confirmed: false, extra: #","key":"backspace""#)
        for (atDelete, allowed) in [(editor, true), (list, false)] {
            let h = Harness()
            h.probe.simulatedFocus = editor
            h.deliver(plan)
            #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
            h.deliver(click)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            h.probe.simulatedFocus = atDelete
            h.deliver(press)
            #expect(await h.waitUntil { h.sink.results.count == 2 })
            #expect(h.sink.results.map(\.ok) == [true, allowed])
            if !allowed { #expect(h.sink.results[1].errorCode == .destructiveNotConfirmed && h.actuator.performed.count == 1) }
        }
    }

    /// A compiled plan (New Folder, type the name, Return) is previewed while a menu is open and
    /// no field can be read. Its later Return is judged when it runs: allowed into the native name
    /// field, refused without Space if it would land in a web page.
    @Test func aLaterReturnInAPlanIsJudgedWhenItRuns() async {
        let plan = #"{"id":"prev-p","ts":1,"type":"flight_path_preview","payload":{"plan_id":"p1","source":"compiled_skill","estimated_ms":600,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":238,"y":72,"bbox":null,"action":"click","label":"New Folder","risk_level":"safe"},{"step_id":"s2","index":2,"x":null,"y":null,"bbox":null,"action":"type","label":"Name","risk_level":"caution","text":"q3"},{"step_id":"s3","index":3,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"hotkey","risk_level":"caution","key":"return"}]}}"#
        let click = stepJSON(plan: "p1", step: "s1", confirmed: false, extra: #","x":238,"y":72"#)
        let typing = stepJSON(id: "e2", plan: "p1", step: "s2", action: "type", risk: .caution, confirmed: false, extra: #","text":"q3""#)
        let press = stepJSON(id: "e3", plan: "p1", step: "s3", action: "hotkey", risk: .caution, confirmed: false, extra: #","key":"return""#)
        let menuItem = InputFocus(pid: 1, window: "window" as CFString, field: "menu" as CFString, recordable: true, editable: false)
        let nameField = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true)
        let webField = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true, inWebArea: true)

        for (atReturn, allowed) in [(nameField, true), (webField, false)] {
            let h = Harness()
            h.probe.simulatedFocus = nil  // the File menu is open: no focused field can be read
            h.probe.simulatedPointFocus = menuItem
            h.deliver(plan)
            #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
            h.deliver(click)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            h.probe.simulatedFocus = nameField  // Finder opens the new folder's name field
            h.deliver(typing)
            #expect(await h.waitUntil { h.sink.results.count == 2 })
            h.probe.simulatedFocus = atReturn
            h.deliver(press)
            #expect(await h.waitUntil { h.sink.results.count == 3 })
            #expect(h.sink.results.map(\.ok) == [true, true, allowed])
            if !allowed { #expect(h.sink.results[2].errorCode == .destructiveNotConfirmed && h.actuator.performed.count == 2) }
        }
    }

    /// fixes-haiku-28, Dock autohide: right after a scroll, AX read nothing at the checkbox, and the
    /// click was refused as if another window covered it. A brief blank is read again; a lasting
    /// one is still refused.
    @Test func aClickReadsAnUnreadableTargetAgainBeforeRefusing() async {
        let plan = #"{"id":"prev-u","ts":1,"type":"flight_path_preview","payload":{"plan_id":"u1","source":"hybrid_vlm","estimated_ms":300,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":825,"y":397,"bbox":null,"action":"click","label":"Automatically hide and show the Dock","risk_level":"safe"}]}}"#
        let click = stepJSON(plan: "u1", step: "s1", confirmed: false, extra: #","x":825,"y":397"#)
        let observe = #"{"id":"obs-u","ts":1,"type":"observe_request","payload":{"include":["ax_tree"],"max_depth":3,"max_nodes":50}}"#
        for (blank, ok) in [(3, true), (1_000, false)] {
            let h = Harness()
            h.deliver(observe)
            #expect(await h.waitUntil { !h.sink.messages("observation").isEmpty })
            h.deliver(plan)
            #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
            h.probe.unreadablePointReads = blank
            h.deliver(click)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            #expect(h.sink.results[0].ok == ok && h.actuator.performed.count == (ok ? 1 : 0))
        }
    }

    /// After a click on an item inside an open menu, the reply (and so the next observation) waits
    /// for the menu to fade and the command to show its result; other clicks do not wait.
    @Test func aMenuItemClickWaitsForTheMenuToClose() async {
        let plan = #"{"id":"prev-m","ts":1,"type":"flight_path_preview","payload":{"plan_id":"m1","source":"hybrid_vlm","estimated_ms":300,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":238,"y":72,"bbox":null,"action":"click","label":"New Folder","risk_level":"safe"}]}}"#
        let click = stepJSON(plan: "m1", step: "s1", confirmed: false, extra: #","x":238,"y":72"#)
        var elapsed: [String: TimeInterval] = [:]
        for role in ["AXMenuItem", "AXButton"] {
            let h = Harness { $0.menuItemSettleDelay = 0.4 }
            let target = InputFocus(pid: 1, window: "window" as CFString, field: "item" as CFString, recordable: true, role: role, editable: false)
            h.probe.simulatedFocus = target
            h.deliver(plan)
            #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
            let start = Date()
            h.deliver(click)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            elapsed[role] = Date().timeIntervalSince(start)
            #expect(h.sink.results.first?.ok == true)
        }
        #expect((elapsed["AXMenuItem"] ?? 0) >= 0.4)
        #expect((elapsed["AXButton"] ?? 1) < 0.4)
    }

    /// A Command shortcut runs a menu command as well; its reply waits too. A plain key does not.
    @Test func aCommandShortcutWaitsForItsResult() async {
        var elapsed: [String: TimeInterval] = [:]
        for (name, modifiers) in [("cmd", #"["cmd","shift"]"#), ("plain", "[]")] {
            let plan = #"{"id":"prev-k","ts":1,"type":"flight_path_preview","payload":{"plan_id":"k1","source":"hybrid_vlm","estimated_ms":300,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"New Folder","risk_level":"safe","key":"n","modifiers":\#(modifiers)}]}}"#
            let press = stepJSON(plan: "k1", step: "s1", action: "hotkey", confirmed: false, extra: #","key":"n","modifiers":\#(modifiers)"#)
            let h = Harness { $0.shortcutSettleDelay = 0.4 }
            h.probe.simulatedFocus = InputFocus(pid: 1, window: "window" as CFString, field: "list" as CFString, recordable: true, editable: false)
            h.deliver(plan)
            #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
            let start = Date()
            h.deliver(press)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            elapsed[name] = Date().timeIntervalSince(start)
            #expect(h.sink.results.first?.ok == true)
        }
        #expect((elapsed["cmd"] ?? 0) >= 0.4)
        #expect((elapsed["plain"] ?? 1) < 0.4)
    }

    /// A replay can reach a typing step before the app opens its text field. The daemon waits a
    /// moment for an editable field; if focus stays on a list, nothing is typed.
    @Test func typingWaitsForAnEditableFieldAndNeverTypesIntoAList() async {
        let plan = #"{"id":"prev-e","ts":1,"type":"flight_path_preview","payload":{"plan_id":"e1","source":"compiled_skill","estimated_ms":280,"auto_confirm":false,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"type","label":"Name","risk_level":"safe","text":"q3"}]}}"#
        let typing = stepJSON(plan: "e1", step: "s1", action: "type", extra: #","text":"q3""#)
        let list = InputFocus(pid: 1, window: "window" as CFString, field: "list" as CFString, recordable: true, editable: false)
        let nameField = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true)

        let late = Harness()
        late.probe.simulatedFocus = list
        late.deliver(plan)
        late.pressSpace()
        late.deliver(typing)
        try? await Task.sleep(for: .milliseconds(200))
        #expect(late.sink.results.isEmpty && late.actuator.performed.isEmpty)  // still waiting, nothing typed
        late.probe.simulatedFocus = nameField
        #expect(await late.waitUntil { late.sink.results.count == 1 })
        #expect(late.sink.results[0].ok && late.actuator.performed.count == 1)

        let never = Harness()
        never.probe.simulatedFocus = list
        never.deliver(plan)
        never.pressSpace()
        never.deliver(typing)
        #expect(await never.waitUntil(timeout: 4) { never.sink.results.count == 1 })
        #expect(!never.sink.results[0].ok && never.actuator.performed.isEmpty)
    }

    /// Finder moves focus back to the file list the moment Return commits a new name. The typed
    /// name must be kept; only a move into a secure or unreadable field discards it.
    @Test func recordingKeepsTextWhenFocusMovesToAnotherReadableField() async {
        let nameField = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true,
                                   role: "AXTextField")
        let list = InputFocus(pid: 1, window: "window" as CFString, field: "list" as CFString, recordable: true,
                              role: "AXList", editable: false)
        let password = InputFocus(pid: 1, window: "window" as CFString, field: "pw" as CFString, recordable: false,
                                  role: "AXSecureTextField")
        for (after, kept) in [(list, true), (password, false)] {
            let h = Harness()
            h.core.startRecording()
            h.probe.simulatedFocus = nameField
            h.core.noteTapEvent(TapEvent(id: 1, kind: .keyDown, keyCode: 0x0C, characters: "q", timestamp: 1))
            h.core.noteTapEvent(TapEvent(id: 2, kind: .keyDown, keyCode: 0x14, characters: "3", timestamp: 1.1))
            h.probe.simulatedFocus = after
            h.core.noteTapEvent(TapEvent(id: 3, kind: .keyDown, keyCode: 0x24, timestamp: 1.2))
            h.core.stopRecording()
            #expect(await h.waitUntil { !h.sink.messages("recorded_action").isEmpty || !kept })
            try? await Task.sleep(for: .milliseconds(100))
            let texts = h.sink.messages("recorded_action").compactMap { env -> String? in
                if case .recordedAction(let a) = env.message { return a.text }
                return nil
            }
            #expect(texts.contains("q3") == kept)
        }
    }

    /// A click on the approved menu-bar title goes through accessibility, with no glide or mouse click.
    @Test func approvedMenuTitleIsPressedNotClicked() async {
        let plan = #"{"id":"prev-m","ts":1,"type":"flight_path_preview","payload":{"plan_id":"m1","source":"hybrid_vlm","estimated_ms":280,"auto_confirm":false,"steps":[{"step_id":"s1","index":1,"x":238,"y":72,"bbox":null,"action":"click","label":"File","risk_level":"safe"}]}}"#
        let click = stepJSON(plan: "m1", step: "s1", extra: #","x":238,"y":72"#)
        for (titles, pressed) in [(["File"], true), (["Edit"], false)] {
            let h = Harness { $0.pressMenusThroughAccessibility = true }
            h.probe.menuTitles = titles
            h.deliver(plan)
            h.pressSpace()
            h.deliver(click)
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            #expect(h.sink.results[0].ok)
            #expect(h.actuator.performed.isEmpty == pressed)  // pressed: no physical click
            #expect(h.probe.pressedMenus == (pressed ? ["File"] : []))
        }
    }

    /// File > Save… left the focus on the menu item at preview time; the Save sheet's name field,
    /// in another AX window of the same app, then takes it. Another app's field is still refused,
    /// and so is a field of another window when the step started on a plain button.
    @Test func typingFollowsTheFocusIntoADialogThatAMenuCommandOpened() async {
        let plan = #"{"id":"prev-s","ts":1,"type":"flight_path_preview","payload":{"plan_id":"s1p","source":"compiled_skill","estimated_ms":280,"auto_confirm":false,"steps":[{"step_id":"s4","index":1,"x":null,"y":null,"bbox":null,"action":"type","label":"saveAsNameTextField","risk_level":"safe","text":"tide.txt"}]}}"#
        let typing = stepJSON(plan: "s1p", step: "s4", action: "type", extra: #","text":"tide.txt""#)
        let menuItem = InputFocus(pid: 7, window: "document" as CFString, field: "save-item" as CFString, recordable: true,
                                  role: "AXMenuItem", editable: false)
        let button = InputFocus(pid: 7, window: "document" as CFString, field: "button" as CFString, recordable: true,
                                role: "AXButton", editable: false)
        let sheetField = InputFocus(pid: 7, window: "save-panel" as CFString, field: "name" as CFString, recordable: true,
                                    role: "AXTextField", inDialog: true)
        let otherWindowField = InputFocus(pid: 7, window: "inspector" as CFString, field: "note" as CFString, recordable: true,
                                          role: "AXTextField")
        let otherApp = InputFocus(pid: 9, window: "save-panel" as CFString, field: "name" as CFString, recordable: true,
                                  role: "AXTextField", inDialog: true)
        for (before, after, allowed) in [(menuItem, sheetField, true), (menuItem, otherWindowField, true),
                                         (button, sheetField, true), (button, otherWindowField, false),
                                         (menuItem, otherApp, false)] {
            let h = Harness()
            h.probe.simulatedFocus = before
            h.deliver(plan)
            h.pressSpace()
            h.probe.simulatedFocus = after
            h.deliver(typing)
            #expect(await h.waitUntil(timeout: 4) { h.sink.results.count == 1 })
            #expect(h.sink.results[0].ok == allowed)
            #expect(h.actuator.performed.isEmpty != allowed)
        }
    }

    /// When the caret was already in a text field, a different field that grabs focus is refused.
    @Test func typingRefusesADecoyFieldWhenTheIntendedOneWasKnown() async {
        let plan = #"{"id":"prev-d","ts":1,"type":"flight_path_preview","payload":{"plan_id":"d1","source":"hybrid_vlm","estimated_ms":280,"auto_confirm":false,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"type","label":"Name","risk_level":"safe","text":"q3"}]}}"#
        let typing = stepJSON(plan: "d1", step: "s1", action: "type", extra: #","text":"q3""#)
        let intended = InputFocus(pid: 1, window: "window" as CFString, field: "name" as CFString, recordable: true,
                                  role: "AXTextField", frame: CGRect(x: 10, y: 10, width: 200, height: 20))
        let decoy = InputFocus(pid: 1, window: "window" as CFString, field: "search" as CFString, recordable: true,
                               role: "AXTextField", frame: CGRect(x: 10, y: 300, width: 200, height: 20))
        for (atStep, allowed) in [(intended, true), (decoy, false)] {
            let h = Harness()
            h.probe.simulatedFocus = intended
            h.deliver(plan)
            h.pressSpace()
            h.probe.simulatedFocus = atStep
            h.deliver(typing)
            #expect(await h.waitUntil(timeout: 4) { h.sink.results.count == 1 })
            #expect(h.sink.results[0].ok == allowed)
            #expect(h.actuator.performed.isEmpty != allowed)
        }
    }
}

@MainActor
@Suite struct RecordingConsentTests {
    private let ask = #"{"id":"consent","ts":1,"type":"record_control","payload":{"command":"start","ask_consent":true}}"#

    @Test func spaceRequiresRecentHardwareEvidence() {
        let clock = TestClock()
        let h = Harness(clock: clock)
        h.deliver(previewJSON())
        clock.advance(0.125)
        for (pid, state) in [(123, 1), (0, 0), (0, -1)] {
            h.probe.latch.spaceKeyDown(pid: Int64(pid), state: Int64(state), at: clock.now())
            h.core.hotkeyPressed(.space)
            #expect(h.core.isPreviewing && h.sink.confirms.isEmpty)
        }
        h.probe.latch.spaceKeyDown(pid: 0, state: 1, at: clock.now())
        clock.advance(0.251)
        h.core.hotkeyPressed(.space)
        #expect(h.core.isPreviewing)
        h.probe.latch.spaceKeyDown(pid: 0, state: 1, at: clock.now())
        clock.advance(0.250)
        h.core.hotkeyPressed(.space)
        #expect(h.sink.confirms.last?.approved == true)
        h.core.connectionDidClose()
    }

    @Test func physicalSpaceThatLandsJustAfterTheHotkeyStillApproves() async {
        // Real clock: the grace is measured in real time. It is widened here so a busy machine (the
        // suite runs in parallel, CI runners are slower) cannot stretch the 40 ms below past it.
        // The defaults are checked by spaceRequiresRecentHardwareEvidence and the test after this one.
        let h = Harness { $0.physicalSpaceGrace = 1; $0.physicalSpaceWindow = 1 }
        h.deliver(previewJSON())
        h.core.hotkeyPressed(.space)  // the tap's thread has not reported the key yet
        #expect(h.core.isPreviewing && h.sink.confirms.isEmpty)
        try? await Task.sleep(for: .milliseconds(40))
        h.probe.latch.spaceKeyDown(pid: 0, state: 1, at: h.clock.now())
        #expect(await h.waitUntil(timeout: 2) { h.sink.confirms.last?.approved == true })
        h.core.connectionDidClose()
    }

    @Test func spaceWithNoEvidenceIsIgnoredAfterTheGrace() async {
        let h = Harness()
        h.deliver(previewJSON())
        h.core.hotkeyPressed(.space)
        try? await Task.sleep(for: .milliseconds(300))  // longer than the 150 ms grace
        h.probe.latch.spaceKeyDown(pid: 0, state: 1, at: h.clock.now())  // no hot key goes with this one
        try? await Task.sleep(for: .milliseconds(100))
        #expect(h.core.isPreviewing && h.sink.confirms.isEmpty)
        h.core.connectionDidClose()
    }

    @Test func benchmarkAndCancel() {
        let h = Harness { $0.benchmarkAutopilot = true }
        h.deliver(previewJSON())
        h.core.hotkeyPressed(.space)
        #expect(h.sink.confirms.last?.approved == true)
        h.probe.latch.setAvailable(false)
        h.deliver(previewJSON(plan: "no-tap"))
        h.core.hotkeyPressed(.space)
        #expect(h.sink.confirms.last?.approved != true || h.sink.confirms.last?.planID != "no-tap")
        h.core.hotkeyPressed(.escape)
        #expect(h.sink.confirms.last?.approved == false)
        h.core.connectionDidClose()
    }

    @Test func onlyBareSpaceCanSupplyEvidence() {
        #expect(TakeoverLatch.allowsSpaceModifiers([]))
        #expect(TakeoverLatch.allowsSpaceModifiers([.maskAlphaShift]))
        for flag: CGEventFlags in [.maskCommand, .maskControl, .maskAlternate, .maskShift, [.maskCommand, .maskShift]] {
            #expect(!TakeoverLatch.allowsSpaceModifiers(flag))
        }
    }

    @Test func keyDownTimeIsReadInWhicheverUnitTheEventUses() {
        let uptime = 400_000.0
        let ticks = 125.0 / 3.0  // Apple silicon: 24 MHz ticks, so 0.024 ticks per nanosecond
        let pressed = uptime - 0.08
        // Nanoseconds, as documented.
        #expect(abs(TakeoverLatch.keyDownUptime(timestamp: UInt64(pressed * 1e9), receivedAt: uptime,
                                                ticksPerNanosecond: 1 / ticks) - pressed) < 1e-6)
        // Mach ticks, as seen on Apple silicon.
        #expect(abs(TakeoverLatch.keyDownUptime(timestamp: UInt64(pressed * 1e9 / ticks), receivedAt: uptime,
                                                ticksPerNanosecond: 1 / ticks) - pressed) < 1e-6)
        // Anything else (zero, from the future, far in the past): the time the tap received it.
        for odd: UInt64 in [0, UInt64((uptime + 1) * 1e9), UInt64((uptime - 60) * 1e9)] {
            #expect(TakeoverLatch.keyDownUptime(timestamp: odd, receivedAt: uptime, ticksPerNanosecond: 1 / ticks) == uptime)
        }
        #expect(TakeoverLatch.ticksPerNanosecond > 0)
    }

    @Test(arguments: [true, false])
    func spaceMustFollowRegistration(forConsent: Bool) {
        let clock = TestClock()
        let h = Harness(clock: clock)
        let latch = h.probe.latch
        h.hotkeys.beforeRegistration = { keys in
            guard keys.contains(.space) else { return }
            clock.advance(0.03125)
            latch.spaceKeyDown(pid: 0, state: 1, at: clock.now())
            clock.advance(0.03125)
        }
        h.deliver(forConsent ? ask : previewJSON())
        h.core.hotkeyPressed(.space)
        #expect(h.hotkeys.registered.contains(.space))
        #expect(h.sink.messages("record_consent").isEmpty && h.sink.confirms.isEmpty)
        clock.advance(0.03125)
        h.pressSpace()
        if forConsent { check(h, .space) }
        else { #expect(h.sink.confirms.last?.reason == .space) }
        h.core.connectionDidClose()
    }

    @Test func unavailableTapDeclinesConsentImmediately() {
        let h = Harness()
        h.probe.latch.setAvailable(false)
        h.deliver(ask)
        check(h, .unavailable)
        #expect(!h.core.isRecording && h.hotkeys.registered.isEmpty && h.overlay.recordingDisplay == .hidden)
    }

    @Test func consentAndIndicator() {
        let h = Harness()
        h.deliver(ask)
        #expect(h.overlay.recordingDisplay == .consent && !h.core.canReadRecordingCharacters())
        h.core.hotkeyPressed(.space)
        #expect(!h.core.isRecording && h.sink.messages("record_consent").isEmpty)
        h.pressSpace()
        check(h, .space)
        #expect(h.core.isRecording && h.overlay.recordingDisplay == .recording && h.hotkeys.registered.isEmpty)
        h.deliver(ask)
        check(h, .busy)
        h.core.toggleRecordingFromUser()
        #expect(!h.core.isRecording && h.overlay.recordingDisplay == .hidden)
        h.core.connectionDidClose()
    }

    @Test func declines() async {
        let h = Harness { $0.consentTimeout = 0.05 }
        h.deliver(ask)
        h.core.hotkeyPressed(.escape)
        check(h, .esc)
        h.deliver(ask)
        #expect(await h.waitUntil { h.sink.messages("record_consent").count == 2 })
        check(h, .timeout)
        #expect(!h.core.isRecording && h.hotkeys.registered.isEmpty && h.overlay.recordingDisplay == .hidden)
        h.deliver(previewJSON())
        h.deliver(ask)
        check(h, .busy)
        h.core.hotkeyPressed(.escape)
        #expect(h.sink.confirms.last?.reason == .esc)
        let headless = Harness(headless: true)
        headless.deliver(ask)
        check(headless, .headless)
        h.core.connectionDidClose()
    }

    private func check(_ h: Harness, _ reason: RecordConsentPayload.Reason) {
        let reply = h.sink.messages("record_consent").last
        #expect(reply?.replyTo == "consent")
        #expect(reply?.message == .recordConsent(.init(reason)))
    }

    @Test func extraSensitiveAppsAreReadAtDecisionTime() throws {
        let suite = UUID().uuidString
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let bundle = "com.apple.SystemPreferences"
        #expect(!ConfirmationPolicy.isSensitive(bundle, benchmark: true, defaults: defaults))
        defaults.set([13, bundle.uppercased()], forKey: "extraSensitiveApps")
        #expect(ConfirmationPolicy.isSensitive(bundle, benchmark: true, defaults: defaults))
        defaults.removeObject(forKey: "extraSensitiveApps")
        #expect(!ConfirmationPolicy.isSensitive(bundle, benchmark: true, defaults: defaults))
    }
}
