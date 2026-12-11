import CoreGraphics
import Foundation
@testable import HandiworkKit
import Testing

@Suite("Kill switch")
struct KillSwitchTests {
    @Test("abort only beyond 18 pt; exactly 18 pt does not abort")
    func boundary() {
        let e = CGPoint(x: 100, y: 100)
        #expect(KillSwitch.thresholdPoints == 18)
        #expect(!KillSwitch.shouldAbort(expected: e, actual: e))
        #expect(!KillSwitch.shouldAbort(expected: e, actual: CGPoint(x: 118, y: 100)))
        #expect(KillSwitch.shouldAbort(expected: e, actual: CGPoint(x: 118.001, y: 100)))
        #expect(!KillSwitch.shouldAbort(expected: e, actual: CGPoint(x: 100, y: 82)))
        // Euclidean: (12.8, 12.8) is 18.1 pt away even though each axis is under 18.
        #expect(KillSwitch.shouldAbort(expected: e, actual: CGPoint(x: 112.8, y: 112.8)))
        #expect(!KillSwitch.shouldAbort(expected: e, actual: CGPoint(x: 112.7, y: 112.7)))
        // Negative coordinates (built-in display).
        #expect(KillSwitch.shouldAbort(expected: CGPoint(x: -1000, y: 10), actual: CGPoint(x: -1019, y: 10)))
        #expect(!KillSwitch.shouldAbort(expected: e, actual: CGPoint(x: 130, y: 100), threshold: 30))
    }

    @Test("segment form tolerates a cursor that lags one tick behind")
    func segment() {
        let a = CGPoint(x: 0, y: 0)
        let b = CGPoint(x: 100, y: 0)
        #expect(KillSwitch.distance(from: CGPoint(x: 50, y: 10), toSegment: a, b) == 10)
        #expect(KillSwitch.distance(from: CGPoint(x: -3, y: 4), toSegment: a, b) == 5)
        #expect(!KillSwitch.shouldAbort(actual: CGPoint(x: 40, y: 0), segmentFrom: a, to: b))
        #expect(KillSwitch.shouldAbort(actual: CGPoint(x: 140, y: 18), segmentFrom: b, to: b))
        #expect(KillSwitch.shouldAbort(actual: CGPoint(x: 50, y: 18.5), segmentFrom: a, to: b))
        #expect(!KillSwitch.shouldAbort(actual: CGPoint(x: 50, y: 18), segmentFrom: a, to: b))
    }
}

@Suite("Menu matching")
struct MenuMatchTests {
    @Test("a menu item is pressed only when its title is the approved step's target")
    func titles() {
        #expect(MenuMatch.matches(title: "New Folder", label: "New Folder"))
        #expect(MenuMatch.matches(title: "New Folder", label: "click New Folder"))
        #expect(MenuMatch.matches(title: "New Folder", label: "File > New Folder"))
        #expect(MenuMatch.matches(title: "Save As…", label: "Save As..."))
        #expect(!MenuMatch.matches(title: "New Smart Folder", label: "New Folder"))
        #expect(!MenuMatch.matches(title: "Redo", label: "New Folder"))
        #expect(!MenuMatch.matches(title: "", label: "File"))
        #expect(!MenuMatch.matches(title: "New Folder with Selection", label: "New Folder"))
    }
}

@Suite("Destructive gate")
struct DestructiveGateTests {
    func step(_ risk: RiskLevel, confirmed: Bool, plan: String = "p") -> ExecuteStepPayload {
        ExecuteStepPayload(planID: plan, stepID: "s", action: .click, x: 1, y: 1, riskLevel: risk, confirmed: confirmed)
    }

    @Test("destructive + confirmed == false is refused")
    func refused() {
        #expect(DestructiveGate.isRefused(riskLevel: .destructive, confirmed: false))
        #expect(!DestructiveGate.isRefused(riskLevel: .destructive, confirmed: true))
        #expect(!DestructiveGate.isRefused(riskLevel: .caution, confirmed: false))
        #expect(DestructiveGate.refusal(for: step(.destructive, confirmed: false), spaceApprovedPlans: ["p"]) == .destructiveNotConfirmed)
    }

    @Test("confirmed: true is not enough unless the daemon saw Space for that plan")
    func needsLocalSpace() {
        #expect(DestructiveGate.refusal(for: step(.destructive, confirmed: true), spaceApprovedPlans: []) == .destructiveNotConfirmed)
        #expect(DestructiveGate.refusal(for: step(.destructive, confirmed: true), spaceApprovedPlans: ["other"]) == .destructiveNotConfirmed)
        #expect(DestructiveGate.refusal(for: step(.destructive, confirmed: true), spaceApprovedPlans: ["p"]) == nil)
    }

    @Test("a step the preview called destructive cannot be downgraded by execute_step")
    func noDowngrade() {
        #expect(DestructiveGate.refusal(for: step(.safe, confirmed: false), previewRisk: .destructive, spaceApprovedPlans: []) == .destructiveNotConfirmed)
        #expect(DestructiveGate.refusal(for: step(.safe, confirmed: false), previewRisk: .caution, spaceApprovedPlans: []) == nil)
        #expect(DestructiveGate.refusal(for: step(.safe, confirmed: false), spaceApprovedPlans: []) == nil)
    }

    @Test("Return needs Space in web pages, message boxes and unknown focus; not in a native name field")
    func returnDependsOnWhereItLands() {
        func field(_ name: String = "", web: Bool = false) -> InputFocus {
            InputFocus(pid: 1, window: "w" as CFString, field: "f" as CFString, recordable: true, name: name, inWebArea: web)
        }
        #expect(DestructiveGate.consequential(label: "hotkey", text: nil, key: "return"))  // focus unknown
        #expect(!DestructiveGate.consequential(label: "hotkey", text: nil, key: "return", judgeReturn: false))
        #expect(DestructiveGate.consequential(label: "hotkey", text: nil, key: "delete"))  // focus unknown
        #expect(!DestructiveGate.consequential(label: "hotkey", text: nil, key: "return", keyTarget: field()))
        #expect(!DestructiveGate.consequential(label: "hotkey", text: nil, key: "enter", keyTarget: field("File name")))
        #expect(DestructiveGate.consequential(label: "hotkey", text: nil, key: "return", keyTarget: field(web: true)))
        for name in ["Message", "Reply to thread", "Add a comment", "Chat input", "Compose email"] {
            #expect(DestructiveGate.consequential(label: "hotkey", text: nil, key: "return", keyTarget: field(name)))
        }
        #expect(DestructiveGate.consequential(label: "Send", text: nil, key: nil, keyTarget: field()))
    }

    @Test("every spelling of the Delete keys is consequential (review of full-haiku-38 fixes)")
    func deleteKeyAliases() {
        // Cmd+Backspace in Finder is Move to Trash; "backspace" is the same physical key as "delete".
        for key in ["delete", "backspace", "Backspace", "forward_delete", "forwarddelete"] {
            #expect(DestructiveGate.isDeleteKey(key))
            #expect(DestructiveGate.consequential(label: "hotkey", text: nil, key: key))  // focus unknown
        }
        for key in ["escape", "tab", "s", "left"] {
            #expect(!DestructiveGate.isDeleteKey(key))
            #expect(!DestructiveGate.consequential(label: "hotkey", text: nil, key: key))
        }
    }

    @Test("a plain Delete in a focused text field edits text; anywhere else, or with a modifier, it deletes")
    func deleteDependsOnWhereItLands() {
        // fix40-check-1, VS Code: a Backspace removed two stray characters and waited for Space.
        let editor = InputFocus(pid: 1, window: "w" as CFString, field: "f" as CFString, recordable: true,
                                role: "AXTextArea", editable: true)
        let list = InputFocus(pid: 1, window: "w" as CFString, field: "f" as CFString, recordable: true,
                              role: "AXOutline", editable: false)
        #expect(!DestructiveGate.consequential(label: "hotkey", text: nil, key: "backspace", modifiers: [], keyTarget: editor))
        #expect(DestructiveGate.consequential(label: "hotkey", text: nil, key: "backspace", modifiers: [.cmd], keyTarget: editor))
        #expect(DestructiveGate.consequential(label: "hotkey", text: nil, key: "delete", modifiers: [], keyTarget: list))
        #expect(DestructiveGate.consequential(label: "hotkey", text: nil, key: "backspace", modifiers: [.cmd], keyTarget: list))
        #expect(DestructiveGate.consequential(label: "hotkey", text: nil, key: "delete", modifiers: [], keyTarget: nil))
        // A later step in a plan is judged where it lands, when it runs.
        #expect(!DestructiveGate.consequential(label: "hotkey", text: nil, key: "delete", keyTarget: list, judgeReturn: false))
        #expect(DestructiveGate.deleteEditsText(editor, modifiers: nil) && !DestructiveGate.deleteEditsText(list, modifiers: nil))
        // Codex, tenth review: "editable" alone also covers combo boxes and settable values.
        let picker = InputFocus(pid: 1, window: "w" as CFString, field: "f" as CFString, recordable: true,
                                role: "AXComboBox", editable: true)
        #expect(!DestructiveGate.deleteEditsText(picker, modifiers: nil))
        #expect(DestructiveGate.consequential(label: "hotkey", text: nil, key: "backspace", modifiers: [], keyTarget: picker))
    }

    @Test("Return in VS Code's editor and pickers runs on autopilot; its terminal, chat and webviews need Space")
    func returnInACodeEditor() {
        func vscode(_ name: String, nested: Bool = false, bundle: String = "com.microsoft.VSCode") -> InputFocus {
            InputFocus(pid: 1, window: "w" as CFString, field: "f" as CFString, recordable: true, name: name,
                       inWebArea: true, nestedWebArea: nested, bundleID: bundle)
        }
        for name in ["ports.txt", "Type the name of a command to run.", "Search files by name"] {
            #expect(!DestructiveGate.returnNeedsConfirmation(vscode(name)))
        }
        #expect(!DestructiveGate.returnNeedsConfirmation(vscode("ports.txt", bundle: "com.todesktop.230313mzl4w4u92")))
        #expect(DestructiveGate.returnNeedsConfirmation(vscode("Terminal 1, zsh")))
        #expect(DestructiveGate.returnNeedsConfirmation(vscode("Debug Console")))
        #expect(DestructiveGate.returnNeedsConfirmation(vscode("Chat input")))
        #expect(DestructiveGate.returnNeedsConfirmation(vscode("Search", nested: true)))  // a webview's page
        #expect(DestructiveGate.returnNeedsConfirmation(vscode("Search", bundle: "com.google.Chrome")))
        #expect(DestructiveGate.returnNeedsConfirmation(vscode("Search", bundle: "")))
    }

    @Test("autopilot never auto-confirms a plan with a destructive step")
    func confirmationPolicy() {
        let safe = PlanStep(stepID: "a", index: 1, action: .click, label: "a", riskLevel: .safe)
        let bad = PlanStep(stepID: "b", index: 2, action: .click, label: "Delete", riskLevel: .destructive)
        #expect(ConfirmationPolicy.decide(FlightPathPreviewPayload(planID: "p", source: .compiledSkill, autoConfirm: true, steps: [safe]), autopilotAllowed: true, frontmostBundleID: "com.example.editor") == .autoConfirm(delay: 0.4))
        #expect(ConfirmationPolicy.decide(FlightPathPreviewPayload(planID: "p", source: .compiledSkill, autoConfirm: true, steps: [safe, bad]), autopilotAllowed: true, frontmostBundleID: "com.example.editor") == .awaitUser(.destructive))
        #expect(ConfirmationPolicy.decide(FlightPathPreviewPayload(planID: "p", source: .compiledSkill, autoConfirm: false, steps: [safe]), autopilotAllowed: true, frontmostBundleID: "com.example.editor") == .awaitUser(.autopilotOff))
        #expect(ConfirmationPolicy.awaitUser(.notice).hotkeys == [.space, .escape])
        #expect(ConfirmationPolicy.autoConfirm(delay: 0.4).hotkeys == [.escape])
    }
}

@Suite("Step validation, halo, backoff, keys")
struct SmallLogicTests {
    @Test("execute_step field validation")
    func validation() {
        #expect(StepValidator.problem(with: ExecuteStepPayload(planID: "p", stepID: "s", action: .click)) != nil)
        #expect(StepValidator.problem(with: ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: -5, y: 3)) == nil)
        #expect(StepValidator.problem(with: ExecuteStepPayload(planID: "p", stepID: "s", action: .type)) != nil)
        #expect(StepValidator.problem(with: ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: "hi")) == nil)
        #expect(StepValidator.problem(with: ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey, key: "s", modifiers: [.cmd])) == nil)
        #expect(StepValidator.problem(with: ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey, key: "f12")) == nil)
        #expect(StepValidator.problem(with: ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey, key: "hyper")) != nil)
        #expect(StepValidator.problem(with: ExecuteStepPayload(planID: "p", stepID: "s", action: .scroll, x: 1, y: 1)) != nil)
        #expect(StepValidator.problem(with: ExecuteStepPayload(planID: "p", stepID: "s", action: .scroll, x: 1, y: 1, dy: 120)) == nil)
    }

    @Test("halo: frustration colours idle only, with hysteresis; local execution wins")
    func halo() {
        #expect(HaloResolver.resolve(coreState: .idle, frustration: 0.8, wasFrustrated: false, locallyExecuting: false) == .frustrated)
        #expect(HaloResolver.resolve(coreState: .idle, frustration: 0.7, wasFrustrated: false, locallyExecuting: false) == .idle)
        #expect(HaloResolver.resolve(coreState: .idle, frustration: 0.7, wasFrustrated: true, locallyExecuting: false) == .frustrated)
        #expect(HaloResolver.resolve(coreState: .idle, frustration: 0.5, wasFrustrated: true, locallyExecuting: false) == .idle)
        #expect(HaloResolver.resolve(coreState: .thinking, frustration: 0.9, wasFrustrated: false, locallyExecuting: false) == .thinking)
        #expect(HaloResolver.resolve(coreState: .healing, frustration: 0, wasFrustrated: false, locallyExecuting: true) == .executing)
    }

    @Test("reconnect backoff: 0.5 s doubling to 5 s, reset after connect")
    func backoff() {
        var b = Backoff()
        #expect((0..<7).map { _ in b.next() } == [0.5, 1, 2, 4, 5, 5, 5])
        b.reset()
        #expect(b.next() == 0.5)
    }

    @Test("key names map to virtual keys and back")
    func keys() {
        #expect(KeyCodes.virtualKey(for: "return") == 0x24)
        #expect(KeyCodes.virtualKey(for: "S") == 0x01)
        #expect(KeyCodes.virtualKey(for: "f5") == 0x60)
        #expect(KeyCodes.virtualKey(for: "escape") == 0x35)
        #expect(KeyCodes.name(for: 0x7E, characters: nil) == "up")
        #expect(KeyCodes.name(for: 0x01, characters: "S") == "s")
        #expect(KeyCodes.modifiers(from: KeyCodes.flags(for: [.cmd, .shift, .alt, .ctrl, .fn])) == [.cmd, .shift, .alt, .ctrl, .fn])
        // Every named key the schema documents is known.
        for k in ["return", "tab", "escape", "space", "delete", "up", "down", "left", "right"] + (1...12).map({ "f\($0)" }) {
            #expect(KeyCodes.virtualKey(for: k) != nil, "\(k)")
        }
    }
}

@Suite("Input actuator (fake poster, no real events)")
struct ActuatorTests {
    @Test("glide is eased, ends exactly on target, one sample per 8 ms tick")
    func glide() {
        let s = GlidePath.samples(from: .zero, to: CGPoint(x: 150, y: -30))
        #expect(s.count == 15)
        #expect(s.last == CGPoint(x: 150, y: -30))
        #expect(GlidePath.ease(0) == 0 && abs(GlidePath.ease(1) - 1) < 1e-6 && abs(GlidePath.ease(0.5) - 0.5) < 1e-3)
        #expect(GlidePath.ease(0.1) < 0.1)  // ease-in
        let xs = s.map(\.x)
        #expect(zip(xs, xs.dropFirst()).allSatisfy { $0 <= $1 })
    }

    @Test("click glides then presses and releases at the target")
    func click() async {
        let probe = FakeProbe(cursor: CGPoint(x: 10, y: 10))
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe)
        let r = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: -700, y: 300))
        #expect(r == .completed(cursor: CGPoint(x: -700, y: 300)))
        let ev = poster.events
        #expect(ev.filter { if case .mouseMove = $0 { true } else { false } }.count == 15)
        #expect(Array(ev.suffix(2)) == [.mouseDown(.left, CGPoint(x: -700, y: 300), clickState: 1), .mouseUp(.left, CGPoint(x: -700, y: 300), clickState: 1)])
    }

    @Test("double click posts click states 1 and 2; right click uses the right button")
    func clicks() async {
        let probe = FakeProbe(cursor: CGPoint(x: 5, y: 5))
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe)
        _ = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .doubleClick, x: 5, y: 5))
        let p = CGPoint(x: 5, y: 5)
        #expect(Array(poster.events.suffix(4)) == [.mouseDown(.left, p, clickState: 1), .mouseUp(.left, p, clickState: 1),
                                                   .mouseDown(.left, p, clickState: 2), .mouseUp(.left, p, clickState: 2)])
        _ = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .rightClick, x: 5, y: 5))
        #expect(Array(poster.events.suffix(2)) == [.mouseDown(.right, p, clickState: 1), .mouseUp(.right, p, clickState: 1)])
    }

    @Test("physical mouse movement mid-glide aborts before the click is posted")
    func abortsOnDrift() async {
        let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        let poster = RecordingPoster(probe: probe)
        // On the 6th cursor read the user yanks the mouse 40 pt off the path.
        probe.onRead = { n in n == 6 ? CGPoint(x: 0, y: 400) : nil }
        let act = InputActuator(poster: poster, probe: probe)
        let r = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0))
        guard case .aborted(.mouseDrift(let d)) = r else {
            Issue.record("expected drift abort, got \(r)")
            return
        }
        #expect(d > 18)
        #expect(!poster.events.contains { if case .mouseDown = $0 { true } else { false } })
        #expect(poster.events.count < 15)
    }

    @Test("a cursor that applies the glide late, staying on the path, still clicks the target")
    func lagOnThePath() async {
        let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        let poster = RecordingPoster(probe: probe)
        // The window server reports the start for the first 12 reads, then catches up at once
        // (nil: the reading is the newest posted point again).
        probe.onRead = { n in n <= 12 ? CGPoint(x: 0, y: 0) : nil }
        let act = InputActuator(poster: poster, probe: probe)
        let r = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0))
        #expect(r == .completed(cursor: CGPoint(x: 600, y: 0)))
        #expect(poster.events.contains(.mouseDown(.left, CGPoint(x: 600, y: 0), clickState: 1)))

        // A reading off the path is a drift.
        let off = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        let offPoster = RecordingPoster(probe: off)
        off.onRead = { n in n == 4 ? CGPoint(x: 100, y: 60) : nil }
        let drift = await InputActuator(poster: offPoster, probe: off)
            .perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0))
        guard case .aborted(.mouseDrift) = drift else {
            Issue.record("expected a drift abort, got \(drift)")
            return
        }
        #expect(!offPoster.events.contains { if case .mouseDown = $0 { true } else { false } })

        // One that stays on the path and never arrives clicks nothing either, and says so: no hand
        // moved it (full-haiku-48 read this as a takeover).
        let stuck = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        let stuckPoster = RecordingPoster(probe: stuck)
        stuck.onRead = { _ in CGPoint(x: 0, y: 0) }
        var quick = InputActuator.Config()
        quick.arrivalWait = 0.1
        let never = await InputActuator(poster: stuckPoster, probe: stuck, config: quick)
            .perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0))
        #expect(never == .failed("the cursor did not reach the target"))
        #expect(!stuckPoster.events.contains { if case .mouseDown = $0 { true } else { false } })
    }

    @Test("what came under the target during the glide is judged again before the press (Codex, round 31)")
    func pressJudgedAgain() async {
        func element(_ name: String, role: String = "AXButton", pid: pid_t = 1) -> InputFocus {
            var f = InputFocus(pid: pid, window: "window" as CFString, field: name as CFString, recordable: false)
            f.name = name
            f.role = role
            return f
        }
        let ok = element("OK")
        let cases: [(InputFocus, Bool, Bool)] = [
            (ok, false, true),                    // the same element: pressed
            (element("Replace"), false, false),   // a sheet's Replace came up: not without Space
            (element("Replace"), true, false),    // with Space, still another element than judged
            (element("Cancel"), false, false),    // another element
            (element("OK", pid: 2), false, false) // another app's window over it
        ]
        for (later, approved, pressed) in cases {
            let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
            probe.simulatedPointFocus = ok
            let poster = RecordingPoster(probe: probe)
            poster.afterPost = { event in if case .mouseMove = event { probe.simulatedPointFocus = later } }
            let r = await InputActuator(poster: poster, probe: probe).perform(
                ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0),
                press: PressJudgement(judged: ok, approved: approved, pid: 1))
            let down = poster.events.contains { if case .mouseDown = $0 { true } else { false } }
            #expect(down == pressed, "\(later.name) approved \(approved)")
            // A consequential element without Space is reported as such, anything else as a change.
            let why: AbortReason = later.name == "Replace" && !approved ? .consequential : .focusChanged
            #expect((r == .aborted(why)) == !pressed)
        }
        // Nothing readable was judged: what comes up is still held to the app and to Space.
        for (later, pressed) in [(element("Replace"), false), (element("OK"), true)] {
            let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
            probe.simulatedPointFocus = later
            let poster = RecordingPoster(probe: probe)
            _ = await InputActuator(poster: poster, probe: probe).perform(
                ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0),
                press: PressJudgement(judged: nil, approved: false, pid: 1))
            #expect(poster.events.contains { if case .mouseDown = $0 { true } else { false } } == pressed)
        }
        // The same role and name in another window.
        var here = ok
        here.ownWindow = "window A" as CFString
        var there = ok
        there.ownWindow = "window B" as CFString
        let probe2 = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        probe2.simulatedPointFocus = there
        let poster2 = RecordingPoster(probe: probe2)
        let moved = await InputActuator(poster: poster2, probe: probe2).perform(
            ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0),
            press: PressJudgement(judged: here, approved: false, pid: 1))
        #expect(moved == .aborted(.focusChanged))

        // A hit test that reads nothing for a moment is read again, as before the glide.
        let flaky = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        flaky.simulatedPointFocus = ok
        let flakyPoster = RecordingPoster(probe: flaky)
        flakyPoster.afterPost = { event in if case .mouseMove = event { flaky.unreadablePointReads = 3 } }
        let reread = await InputActuator(poster: flakyPoster, probe: flaky).perform(
            ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0),
            press: PressJudgement(judged: ok, approved: false, pid: 1))
        #expect(reread == .completed(cursor: CGPoint(x: 600, y: 0)))

        // In a page, the hit test answers at another depth from one moment to the next
        // (fix49-check-1): the item, then a blank group at the same point. Not refused; a
        // consequential element that came up still is.
        var item = element("Downloads", role: "AXMenuItem")
        item.inWebArea = true
        for (laterName, laterRole, pressed) in [("", "AXGroup", true), ("Delete", "AXButton", false)] {
            var shown = element(laterName, role: laterRole)
            shown.inWebArea = true
            let later = shown
            let probe3 = FakeProbe(cursor: CGPoint(x: 0, y: 0))
            probe3.simulatedPointFocus = item
            let poster3 = RecordingPoster(probe: probe3)
            poster3.afterPost = { event in if case .mouseMove = event { probe3.simulatedPointFocus = later } }
            _ = await InputActuator(poster: poster3, probe: probe3).perform(
                ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0),
                press: PressJudgement(judged: item, approved: false, pid: 1))
            #expect(poster3.events.contains { if case .mouseDown = $0 { true } else { false } } == pressed)
        }

        // A consequential element judged with Space before the glide is still pressed.
        let approvedReplace = element("Replace")
        let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        probe.simulatedPointFocus = approvedReplace
        let poster = RecordingPoster(probe: probe)
        let r = await InputActuator(poster: poster, probe: probe).perform(
            ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0),
            press: PressJudgement(judged: approvedReplace, approved: true, pid: 1))
        #expect(r == .completed(cursor: CGPoint(x: 600, y: 0)))
    }

    @Test("a cursor still on its way after 0.15 s is waited for, not taken for a hand (full-haiku-48)")
    func slowArrivalOnThePath() async {
        let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        let poster = RecordingPoster(probe: probe)
        // The reading follows the glide's posts (the first read is the start); once they are all
        // out it stays 125 points back, on the path, for about 0.4 s (two reads per 8 ms wait),
        // then arrives.
        let posts = GlidePath.samples(from: .zero, to: CGPoint(x: 600, y: 0)).count
        probe.onRead = { n in
            n <= posts + 1 ? nil : n <= posts + 101 ? CGPoint(x: 475, y: 0) : CGPoint(x: 600, y: 0)
        }
        let r = await InputActuator(poster: poster, probe: probe)
            .perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 600, y: 0))
        #expect(r == .completed(cursor: CGPoint(x: 600, y: 0)))
        #expect(poster.events.contains(.mouseDown(.left, CGPoint(x: 600, y: 0), clickState: 1)))
    }

    @Test("Esc aborts typing between chunks")
    func abortsOnEscape() async {
        let probe = FakeProbe(cursor: CGPoint(x: 0, y: 0))
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.typeChunk = 2; return c }())
        Task {
            try? await Task.sleep(for: .milliseconds(12))
            probe.escape = true
        }
        let r = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: String(repeating: "x", count: 200)), focus: probe.focus(at: nil))
        #expect(r == .aborted(.escape))
        #expect(poster.events.count < 200)
    }

    @Test("type sends the text as unicode key events without splitting surrogate pairs")
    func typing() async {
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.typeChunk = 3; c.tick = 0.001; return c }())
        let text = "ab😀cd"
        #expect(await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: text), focus: probe.focus(at: nil)) == .completed(cursor: .zero))
        let chunks = poster.events.compactMap { e -> String? in
            if case .key(_, true, _, let u) = e { return u }
            return nil
        }
        #expect(chunks.joined() == text)
        #expect(chunks.allSatisfy { !$0.isEmpty })
    }

    /// shotcut-trim-sonnet-6: "00:00:04.000\n" typed into Shotcut's position field never moved
    /// the playhead, because Qt ignores a line-feed character. A line break is the Return key.
    @Test("a line break in typed text is the Return key, and \\r\\n is one Return")
    func typedLineBreakIsReturn() async {
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.typeChunk = 16; c.tick = 0.001; return c }())
        let text = "ab\ncd\r\nx\r"
        #expect(await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: text), focus: probe.focus(at: nil)) == .completed(cursor: .zero))
        let downs = poster.events.compactMap { e -> String? in
            guard case .key(let code, true, let flags, let u) = e else { return nil }
            #expect(flags.isEmpty)
            return code == KeyCodes.returnKey && u == nil ? "⏎" : u
        }
        #expect(downs == ["ab", "⏎", "cd", "⏎", "x", "⏎"])
        let ups = poster.events.filter { if case .key(_, false, _, nil) = $0 { true } else { false } }
        #expect(ups.count == downs.count)
        #expect(DestructiveGate.typesReturn("00:00:04.000\n") && DestructiveGate.typesReturn("a\rb"))
        #expect(!DestructiveGate.typesReturn("00:00:04.000") && !DestructiveGate.typesReturn(nil))
    }

    @Test("a step that presses Escape is not stopped by its own key; a physical Esc still stops it")
    func ownEscapeKeyDoesNotAbort() async {
        let probe = FakeProbe(cursor: CGPoint(x: 50, y: 50))
        let poster = RecordingPoster(probe: probe)
        // The window server reports Esc as down while our synthetic key-down is in flight.
        poster.afterPost = { event in
            if case .key(let code, let down, _, _) = event, code == KeyCodes.escape { probe.escape = down }
        }
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        let outcome = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey, key: "escape"))
        #expect(outcome == .completed(cursor: CGPoint(x: 50, y: 50)))
        #expect(poster.events.count == 2)

        // Right after our Escape the polled key state can still read down (fix40-check-2): the next
        // step is not stopped by it (Codex, eleventh review).
        probe.escape = true
        poster.afterPost = nil
        let next = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey, key: "s", modifiers: [.cmd]))
        #expect(next == .completed(cursor: CGPoint(x: 50, y: 50)))
        // After that grace, a held Esc read from the key state still aborts.
        try? await Task.sleep(for: .milliseconds(550))
        let held = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey, key: "s", modifiers: [.cmd]))
        #expect(held == .aborted(.escape))
        // And a physical Esc arriving through the takeover tap stops even an Escape step.
        probe.escape = false
        probe.latch.escape()
        let latched = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey, key: "escape"))
        #expect(latched == .aborted(.escape))
    }

    @Test("a glide out of an open menu drops straight down before crossing other menu titles")
    func menuBarExitIsVertical() async {
        #expect(InputActuator.menuExit(from: CGPoint(x: 127, y: 12), to: CGPoint(x: 238, y: 72), barBottom: 38) == CGPoint(x: 127, y: 44))
        #expect(InputActuator.menuExit(from: CGPoint(x: 127, y: 12), to: CGPoint(x: 300, y: 40), barBottom: 38) == CGPoint(x: 127, y: 40))
        #expect(InputActuator.menuExit(from: CGPoint(x: 127, y: 12), to: CGPoint(x: 180, y: 12), barBottom: 38) == nil)  // another title
        #expect(InputActuator.menuExit(from: CGPoint(x: 400, y: 300), to: CGPoint(x: 238, y: 72), barBottom: 38) == nil)  // not in the bar
        #expect(InputActuator.menuExit(from: CGPoint(x: 127, y: 12), to: CGPoint(x: 238, y: 72), barBottom: nil) == nil)

        let probe = FakeProbe(cursor: CGPoint(x: 127, y: 12))
        let poster = RecordingPoster(probe: probe)
        var config = InputActuator.Config()
        config.tick = 0.001
        config.menuBarBottom = { _ in 38 }
        let act = InputActuator(poster: poster, probe: probe, config: config)
        let outcome = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 238, y: 72))
        #expect(outcome == .completed(cursor: CGPoint(x: 238, y: 72)))
        let moves = poster.events.compactMap { e -> CGPoint? in
            if case .mouseMove(let p) = e { return p }
            return nil
        }
        // Every point still inside the menu bar is in the File title's column.
        #expect(moves.filter { $0.y < 38 }.allSatisfy { abs($0.x - 127) < 0.5 })
        #expect(moves.last == CGPoint(x: 238, y: 72))
    }

    @Test("hotkey presses its modifier keys, the key, then releases the modifiers; scroll is chunked")
    func hotkeyAndScroll() async {
        let probe = FakeProbe(cursor: CGPoint(x: 50, y: 50))
        let poster = RecordingPoster(probe: probe)
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        _ = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey, key: "s", modifiers: [.cmd, .shift]))
        let cmd = KeyCodes.flags(for: [.cmd])
        let flags = KeyCodes.flags(for: [.cmd, .shift])
        #expect(poster.events == [
            .key(code: 0x37, down: true, flags: cmd, unicode: nil),
            .key(code: 0x38, down: true, flags: flags, unicode: nil),
            .key(code: 0x01, down: true, flags: flags, unicode: nil),
            .key(code: 0x01, down: false, flags: flags, unicode: nil),
            .key(code: 0x38, down: false, flags: cmd, unicode: nil),
            .key(code: 0x37, down: false, flags: [], unicode: nil),
        ])
        poster.clear()
        _ = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .hotkey, key: "return"))
        #expect(poster.events == [.key(code: 0x24, down: true, flags: [], unicode: nil), .key(code: 0x24, down: false, flags: [], unicode: nil)])
        poster.clear()
        _ = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .scroll, x: 50, y: 50, dx: 0, dy: 100))
        let scrolls = poster.events.compactMap { e -> Int32? in
            if case .scroll(_, let dy, _) = e { return dy }
            return nil
        }
        #expect(scrolls == [40, 40, 20])
    }

    @Test("a failed post is reported as a failure, not success")
    func failure() async {
        let probe = FakeProbe()
        let poster = RecordingPoster(probe: probe)
        poster.failAll = true
        let act = InputActuator(poster: poster, probe: probe)
        guard case .failed = await act.perform(ExecuteStepPayload(planID: "p", stepID: "s", action: .click, x: 100, y: 100)) else {
            Issue.record("expected failure")
            return
        }
    }
}


@Suite("Eleventh review")
struct EleventhReviewTests {
    func focus(_ name: String, role: String, inferred: Bool = false) -> InputFocus {
        InputFocus(pid: 1, window: "w" as CFString, field: "f" as CFString, recordable: true, name: name, role: role,
                   editable: true, inferredOwner: inferred)
    }

    @Test("a live Replace control is destructive; the toggle, a dialog opener and the field are not")
    func liveReplace() {
        #expect(DestructiveGate.replacesSomething(focus("Replace All (⌘Enter)", role: "AXButton")))
        #expect(DestructiveGate.replacesSomething(focus("Replace", role: "AXButton")))
        #expect(!DestructiveGate.replacesSomething(focus("Toggle Replace", role: "AXButton")))
        #expect(!DestructiveGate.replacesSomething(focus("Find and Replace…", role: "AXMenuItem")))
        #expect(!DestructiveGate.replacesSomething(focus("Replace", role: "AXTextField")))
        #expect(!DestructiveGate.replacesSomething(focus("Export", role: "AXButton")))
    }

    @Test("a Delete key in a text box inferred for a focused option is not a text edit")
    func inferredOwner() {
        #expect(DestructiveGate.deleteEditsText(focus("To", role: "AXTextField"), modifiers: []))
        #expect(!DestructiveGate.deleteEditsText(focus("To", role: "AXTextField", inferred: true), modifiers: []))
    }
}
