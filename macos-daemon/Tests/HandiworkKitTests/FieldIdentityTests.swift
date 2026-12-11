import CoreGraphics
import Foundation
import Testing
@testable import HandiworkKit

/// Typing into the exact element the core verified (`execute_step.field`).
///
/// Without it the daemon accepts a field by window and frame: any editable field of the window
/// when its expected focus was not a text field, and the same kind of field at the same place
/// otherwise, so a replacement field there passes. Its expected focus is also read before the
/// tree the core accepted is built, so it can be older than that look. With `field`, only the
/// element that has the verified identifier, role, subrole, title, description and frame takes
/// the keys, at dispatch and before every chunk.
@MainActor
@Suite struct FieldIdentityTests {
    nonisolated static let place = CGRect(x: 812, y: 96, width: 220, height: 28)

    /// A text field as the probe reads it, with the identity the tree would list for it.
    nonisolated static func field(_ ref: String, identifier: String? = "searchField", description: String? = "Search",
                                  window: String = "window", frame: CGRect = place) -> InputFocus {
        InputFocus(pid: 1, window: window as CFString, field: ref as CFString, recordable: true,
                   name: description ?? "", role: "AXTextField", editable: true, frame: frame,
                   ownWindow: window as CFString,
                   node: AXNode(role: "AXTextField", subrole: "AXSearchField", description: description,
                                identifier: identifier, frame: IPCRect(frame)))
    }

    /// What the core verified in its last look: the search field.
    nonisolated static let verified = FieldIdentity(identifier: "searchField", role: "AXTextField", subrole: "AXSearchField",
                                                    title: nil, description: "Search", frame: IPCRect(place))

    /// The same kind of field at the same place, with another identifier (a filter box that
    /// replaced the search box).
    nonisolated static let replacement = field("filter", identifier: "filterField")

    /// A web page's area (not editable), the focus before the page focused its search box.
    nonisolated static let page = InputFocus(pid: 1, window: "window" as CFString, field: "page" as CFString, recordable: true,
                                             role: "AXWebArea", editable: false)

    static func json(_ f: FieldIdentity) -> String { String(decoding: try! JSONEncoder().encode(f), as: UTF8.self) }

    static let typePlan = #"{"id":"prev-t","ts":1,"type":"flight_path_preview","payload":{"plan_id":"t1","source":"compiled_skill","estimated_ms":300,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"type","label":"Search","risk_level":"safe","text":"report"}]}}"#

    static func typeStep(_ field: FieldIdentity?) -> String {
        let named = field.map { #","field":\#(json($0))"# } ?? ""
        return stepJSON(plan: "t1", step: "s1", action: "type", confirmed: false, extra: #","text":"report""# + named)
    }

    struct Outcome {
        var result: ExecutionResultPayload?
        var confirm: UserConfirmPlanPayload?
        var typed: Bool
        var field: FieldIdentity?
    }

    /// The core looks (the daemon reads `lookFocus` as it builds the observation), approves a plan
    /// with one type step, and then the keys would go to `keystrokeFocus`.
    func type(look lookFocus: InputFocus, keystroke keystrokeFocus: InputFocus, field: FieldIdentity?,
              wait: TimeInterval = 0.05, beforeStep: (Harness) -> Void = { _ in }) async -> Outcome {
        let h = Harness { $0.editableWait = wait }
        h.probe.simulatedFocus = lookFocus
        h.deliver(#"{"id":"obs","ts":1,"type":"observe_request","payload":{"include":["ax_tree"],"max_depth":3,"max_nodes":50}}"#)
        #expect(await h.waitUntil { h.sink.messages("observation").count == 1 })
        h.deliver(Self.typePlan)
        #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
        h.probe.simulatedFocus = keystrokeFocus
        beforeStep(h)
        h.deliver(Self.typeStep(field))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        return Outcome(result: h.sink.results.first, confirm: h.sink.confirms.last, typed: !h.actuator.performed.isEmpty,
                       field: h.actuator.performed.first?.field)
    }

    /// A refusal names focus_changed to the core and types nothing.
    func refused(_ o: Outcome) -> Bool {
        o.result?.ok == false && o.result?.errorCode == .userAbort && o.confirm?.approved == false
            && o.confirm?.reason == .focusChanged && !o.typed
    }

    // MARK: The message

    @Test func theFixtureCarriesTheFieldAndAMissingKeyOrAFieldOnAClickIsMalformed() async throws {
        let examples = try Repo.json(Repo.ipcExamples) as! [[String: Any]]
        let typed = examples.compactMap { e -> ExecuteStepPayload? in
            let data = try! JSONSerialization.data(withJSONObject: e["envelope"]!)
            guard case .executeStep(let s)? = try? IPCCodec.decodeInbound(data).message else { return nil }
            return s.action == .type ? s : nil
        }
        #expect(typed.count == 1 && typed[0].field == Self.verified)
        // Encoded, it is the schema's shape: every key present, null where the node had none.
        let schema = try MiniSchema(url: Repo.ipcSchema)
        let encoded = try JSONSerialization.jsonObject(with: JSONEncoder().encode(Self.verified)) as! [String: Any]
        #expect(schema.errors(encoded, schema.def("field_identity")).isEmpty && encoded["title"] is NSNull)

        let h = Harness()
        // No subrole key: the step is malformed (null is a value; absence is not).
        h.deliver(stepJSON(plan: "t1", step: "s1", action: "type", extra:
            #","text":"report","field":{"identifier":"searchField","role":"AXTextField","title":null,"description":"Search","frame":null}"#))
        h.deliver(stepJSON(id: "e2", plan: "t1", step: "s2", extra: #","x":428,"y":318,"field":\#(Self.json(Self.verified))"#))
        #expect(h.sink.results.count == 1)
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results.allSatisfy { $0.errorCode == .badRequest } && h.actuator.performed.isEmpty)
    }

    // MARK: The rule

    @Test func everyNameAndTheFrameMustMatchNotTheFrameAlone() {
        let node = AXNode(role: "AXTextField", subrole: "AXSearchField", description: "Search", identifier: "searchField",
                          frame: IPCRect(Self.place))
        let id = Self.verified
        #expect(id.matches(node))
        func changed(_ edit: (inout AXNode) -> Void) -> Bool {
            var n = node
            edit(&n)
            return id.matches(n)
        }
        #expect(!changed { $0.identifier = "filterField" })
        #expect(!changed { $0.identifier = nil })
        #expect(!changed { $0.role = "AXComboBox" })
        #expect(!changed { $0.subrole = nil })
        #expect(!changed { $0.title = "Search" })
        #expect(!changed { $0.description = "Filter" })
        #expect(changed { $0.frame = IPCRect(x: 812.4, y: 96.6, w: 220.9, h: 27.2) })  // under a point apart
        #expect(!changed { $0.frame = IPCRect(x: 813, y: 96, w: 220, h: 28) })
        #expect(!changed { $0.frame = IPCRect(x: 812, y: 96, w: 220, h: 56) })
        #expect(!changed { $0.frame = nil })
        #expect(!id.matches(nil))
        var frameless = id
        frameless.frame = nil
        #expect(frameless.matches(AXNode(role: "AXTextField", subrole: "AXSearchField", description: "Search", identifier: "searchField")))
        // A value the node carries (what was typed) is not part of the identity.
        #expect(changed { $0.value = "report" })
    }

    @Test func aSpinBoxIsReachedThroughItsOneTextField() {
        let line = AXNode(role: "AXTextField", description: "Current position", frame: IPCRect(x: 23, y: 63, w: 97, h: 21))
        let id = FieldIdentity(line)
        var box = InputFocus(pid: 1, window: "window" as CFString, field: "box" as CFString, recordable: true,
                             name: "Current position", role: "AXIncrementor", editable: true,
                             node: AXNode(role: "AXIncrementor", title: "Current position", frame: IPCRect(x: 20, y: 60, w: 120, h: 27)))
        #expect(!id.reaches(box))  // no text field read inside it
        box.spinBoxField = line
        #expect(id.reaches(box))
        var duration = line
        duration.description = "Duration"
        box.spinBoxField = duration
        #expect(!id.reaches(box))
        // Only a spin box is reached through a child.
        var group = box
        group.role = "AXGroup"
        group.spinBoxField = line
        #expect(!id.reaches(group))
    }

    // MARK: At dispatch

    @Test func theVerifiedFieldTakesTheTypingAndTheActuatorGetsItsIdentity() async {
        let o = await type(look: Self.field("search"), keystroke: Self.field("search"), field: Self.verified)
        #expect(o.result?.ok == true && o.typed && o.field == Self.verified)
    }

    /// The case `sameField` lets through: the same kind of field at the same place, another element.
    @Test func aReplacementFieldAtTheSameFrameWithAnotherIdentifierIsRefused() async {
        #expect(Self.replacement.sameField(as: Self.field("search")))  // why the frame is not enough
        let named = await type(look: Self.field("search"), keystroke: Self.replacement, field: Self.verified)
        #expect(refused(named))
        // Without the identity the daemon's own rule types into it.
        let unnamed = await type(look: Self.field("search"), keystroke: Self.replacement, field: nil)
        #expect(unnamed.result?.ok == true && unnamed.typed)
        // Another name at the same place, the same identifier: refused too.
        let renamed = await type(look: Self.field("search"), keystroke: Self.field("search", description: "Filter"),
                                 field: Self.verified)
        #expect(refused(renamed))
    }

    /// full-haiku-42's shape: the daemon read the page as focused while it built the look, the
    /// look the core accepted showed the search box focused, and by the keystroke another field of
    /// the same window had the focus.
    @Test func focusThatMovesBetweenTheCoresLookAndTheKeystrokeIsRefused() async {
        let other = Self.field("email", identifier: "email", description: "Email", frame: CGRect(x: 812, y: 300, width: 220, height: 28))
        let named = await type(look: Self.page, keystroke: other, field: Self.verified)
        #expect(refused(named))
        // The daemon's own rule took any editable field of the window after a look at a non-field.
        let unnamed = await type(look: Self.page, keystroke: other, field: nil)
        #expect(unnamed.result?.ok == true && unnamed.typed)
        // Still the verified field at the keystroke: typed.
        let kept = await type(look: Self.page, keystroke: Self.field("search"), field: Self.verified)
        #expect(kept.result?.ok == true && kept.typed)
    }

    /// The look the core accepted is newer than the daemon's expected focus: when that was another
    /// text field, the verified field still takes the typing (the identity decides which field),
    /// but only in the expected window and app.
    @Test func theVerifiedIdentityDecidesTheFieldTheExpectedFocusDecidesTheWindow() async {
        let older = Self.field("email", identifier: "email", description: "Email", frame: CGRect(x: 812, y: 300, width: 220, height: 28))
        let named = await type(look: older, keystroke: Self.field("search"), field: Self.verified)
        #expect(named.result?.ok == true && named.typed)
        let unnamed = await type(look: older, keystroke: Self.field("search"), field: nil)
        #expect(unnamed.result?.errorCode == .userAbort && !unnamed.typed)
        // The same identity in another window of the app (a second window stacked exactly on it).
        let stacked = await type(look: Self.field("search"), keystroke: Self.field("search 2", window: "window 2"),
                                 field: Self.verified)
        #expect(refused(stacked))
    }

    /// The daemon still waits for the verified field to take focus (an app may focus it a moment
    /// late), reading the focus again; the third read after the step arrives finds it.
    @Test func focusThatReachesTheVerifiedFieldWithinTheWaitIsTyped() async {
        final class Countdown: @unchecked Sendable {
            private let lock = NSLock()
            private var left = 3
            func tick() -> Bool { lock.withLock { left -= 1; return left <= 0 } }
        }
        let o = await type(look: Self.page, keystroke: Self.page, field: Self.verified, wait: 2) { h in
            let probe = h.probe, countdown = Countdown()
            probe.onFocusRead = { _ in if countdown.tick() { probe.simulatedFocus = Self.field("search") } }
        }
        #expect(o.result?.ok == true && o.typed)
    }

    @Test func aFocusedSpinBoxTakesTheTypingOnlyWhenItsFieldIsTheVerifiedOne() async {
        let line = AXNode(role: "AXTextField", description: "Current position", frame: IPCRect(x: 23, y: 63, w: 97, h: 21))
        func box(holding child: AXNode) -> InputFocus {
            InputFocus(pid: 1, window: "window" as CFString, field: "box" as CFString, recordable: true,
                       name: "Current position", role: "AXIncrementor", editable: true,
                       frame: CGRect(x: 20, y: 60, width: 120, height: 27),
                       node: AXNode(role: "AXIncrementor", title: "Current position", frame: IPCRect(x: 20, y: 60, w: 120, h: 27)),
                       spinBoxField: child)
        }
        var duration = line
        duration.description = "Duration"
        let own = await type(look: box(holding: line), keystroke: box(holding: line), field: FieldIdentity(line))
        #expect(own.result?.ok == true && own.typed)
        let other = await type(look: box(holding: line), keystroke: box(holding: duration), field: FieldIdentity(line))
        #expect(refused(other))
        // Codex, round 27: with no field from the core, the same spin box holding another field at
        // dispatch is refused too; holding the same one, it types.
        let unnamed = await type(look: box(holding: line), keystroke: box(holding: duration), field: nil)
        #expect(refused(unnamed))
        let unnamedOwn = await type(look: box(holding: line), keystroke: box(holding: line), field: nil)
        #expect(unnamedOwn.result?.ok == true && unnamedOwn.typed)
    }

    /// Qt Quick: the app reports only its window as focused, and the keys go to the field the last
    /// click landed on. That field, read under the click now, must be the verified one too.
    @Test func aClickedFieldTheAppNeverReportsMustBeTheVerifiedOne() async {
        let window = InputFocus(pid: 1, window: "window" as CFString, field: "window" as CFString, recordable: true,
                                name: "Untitled - Shotcut", role: "AXWindow", editable: false,
                                frame: CGRect(x: 0, y: 30, width: 1024, height: 678))
        // Qt Quick identifiers are generated and dropped, so these fields have none.
        let search = Self.field("search", identifier: nil, description: "search")
        // Same name, same place, another element (its title differs): UnreportedFieldFocus.sameField takes it.
        var swapped = Self.field("other", identifier: nil, description: "search")
        swapped.node?.title = "Filters"
        #expect(UnreportedFieldFocus.sameField(swapped, as: search))
        func typeAfterClick(under: InputFocus, field: FieldIdentity?) async -> Outcome {
            let h = Harness { $0.editableWait = 0.05 }
            h.probe.simulatedFocus = window
            h.probe.simulatedPointFocus = search
            let observe = #"{"id":"obs","ts":1,"type":"observe_request","payload":{"include":["ax_tree"],"max_depth":3,"max_nodes":50}}"#
            h.deliver(observe)
            #expect(await h.waitUntil { h.sink.messages("observation").count == 1 })
            let click = #"{"id":"prev-c","ts":1,"type":"flight_path_preview","payload":{"plan_id":"c1","source":"hybrid_vlm","estimated_ms":300,"auto_confirm":true,"steps":[{"step_id":"s1","index":1,"x":920,"y":110,"bbox":null,"action":"click","label":"search","risk_level":"safe"}]}}"#
            h.deliver(click)
            #expect(await h.waitUntil { h.sink.confirms.last?.reason == .autopilot })
            h.deliver(stepJSON(plan: "c1", step: "s1", confirmed: false, extra: #","x":920,"y":110"#))
            #expect(await h.waitUntil { h.sink.results.count == 1 })
            h.deliver(observe.replacingOccurrences(of: #""id":"obs""#, with: #""id":"obs2""#))
            #expect(await h.waitUntil { h.sink.messages("observation").count == 2 })
            h.deliver(Self.typePlan)
            #expect(await h.waitUntil { h.sink.confirms.count == 2 && h.sink.confirms.last?.reason == .autopilot })
            h.probe.simulatedPointFocus = under
            h.deliver(Self.typeStep(field))
            #expect(await h.waitUntil { h.sink.results.count == 2 })
            return Outcome(result: h.sink.results.last, confirm: h.sink.confirms.last,
                           typed: h.actuator.performed.contains { $0.action == .type }, field: nil)
        }
        let id = FieldIdentity(search.node!)
        let kept = await typeAfterClick(under: search, field: id)
        #expect(kept.result?.ok == true && kept.typed)
        #expect(refused(await typeAfterClick(under: swapped, field: id)))
        let unnamed = await typeAfterClick(under: swapped, field: nil)
        #expect(unnamed.result?.ok == true && unnamed.typed)
    }

    // MARK: Before every chunk

    /// Forty characters go in three chunks of 16; after the first, the focus becomes `next`.
    func typeInChunks(from first: InputFocus, then next: InputFocus, field: FieldIdentity?,
                      caret: ClickedCaret? = nil, pointThen: InputFocus? = nil) async -> (ActuationOutcome, Int) {
        let probe = FakeProbe()
        probe.simulatedFocus = first
        probe.simulatedPointFocus = caret?.field
        let poster = RecordingPoster(probe: probe)
        poster.afterPost = { event in
            if case .key(_, false, _, _) = event {
                probe.simulatedFocus = next
                if let pointThen { probe.simulatedPointFocus = pointThen }
            }
        }
        let act = InputActuator(poster: poster, probe: probe, config: { var c = InputActuator.Config(); c.tick = 0.001; return c }())
        var focus = first
        focus.caret = caret
        let step = ExecuteStepPayload(planID: "p", stepID: "s", action: .type, text: String(repeating: "a", count: 40), field: field)
        let outcome = await act.perform(step, focus: focus)
        let downs = poster.events.filter { if case .key(_, true, _, _) = $0 { return true } else { return false } }.count
        return (outcome, downs)
    }

    @Test func aReplacementAfterTheFirstChunkStopsTheRest() async {
        let (named, sent) = await typeInChunks(from: Self.field("search"), then: Self.replacement, field: Self.verified)
        #expect(named == .aborted(.focusChanged) && sent == 1)
        // The daemon's own per-chunk rule (sameField) let the replacement take the rest.
        let (unnamed, all) = await typeInChunks(from: Self.field("search"), then: Self.replacement, field: nil)
        #expect(unnamed == .completed(cursor: .zero) && all == 3)
    }

    @Test func theVeryElementMayGrowAndAnInPlaceEditorMayAnswerAsANewObject() async {
        // The same element, taller after a line wrapped: its frame no longer matches, it still counts.
        let taller = Self.field("search", frame: CGRect(x: 812, y: 96, width: 220, height: 44))
        let (grown, all) = await typeInChunks(from: Self.field("search"), then: taller, field: Self.verified)
        #expect(grown == .completed(cursor: .zero) && all == 3)
        // A new object with the verified identity at the same place (Finder's rename field).
        let (again, every) = await typeInChunks(from: Self.field("search"), then: Self.field("search, read again"), field: Self.verified)
        #expect(again == .completed(cursor: .zero) && every == 3)
        // A new object with the verified identity in another window is another field.
        let (elsewhere, one) = await typeInChunks(from: Self.field("search"), then: Self.field("search 2", window: "window 2"),
                                                  field: Self.verified)
        #expect(elsewhere == .aborted(.focusChanged) && one == 1)
        // A grown new object is not the same place.
        let (moved, first) = await typeInChunks(from: Self.field("search"), then: Self.field("search, read again",
                                                frame: CGRect(x: 812, y: 96, width: 220, height: 44)), field: Self.verified)
        #expect(moved == .aborted(.focusChanged) && first == 1)
    }

    @Test func anInPlaceEditorThatWidensAboutItsCentreKeepsTheKeys() async {
        // fix47-check-2, Finder: the rename field is centred under the icon and is a new object on
        // every read; holding "handiwork_reports" it was 18 points wider and 9 points further left.
        let narrow = CGRect(x: 414, y: 257, width: 82, height: 15)
        let id = FieldIdentity(identifier: "searchField", role: "AXTextField", subrole: "AXSearchField",
                               title: nil, description: "Search", frame: IPCRect(narrow))
        let start = Self.field("rename", frame: narrow)
        for frame in [CGRect(x: 405, y: 257, width: 100, height: 15),   // the centre kept
                      CGRect(x: 414, y: 257, width: 100, height: 15),   // the left edge kept
                      CGRect(x: 396, y: 257, width: 100, height: 15)] { // the right edge kept
            let (outcome, sent) = await typeInChunks(from: start, then: Self.field("rename, read again", frame: frame), field: id)
            #expect(outcome == .completed(cursor: .zero) && sent == 3)
        }
        for frame in [CGRect(x: 405, y: 290, width: 100, height: 15),   // moved down
                      CGRect(x: 405, y: 257, width: 100, height: 30),   // taller
                      CGRect(x: 380, y: 257, width: 100, height: 15)] { // no edge or centre kept
            let (outcome, sent) = await typeInChunks(from: start, then: Self.field("rename, read again", frame: frame), field: id)
            #expect(outcome == .aborted(.focusChanged) && sent == 1)
        }
        // Another identity at the kept centre, or in another window, is another field.
        var other = Self.field("filter", frame: CGRect(x: 405, y: 257, width: 100, height: 15))
        other.node?.title = "Filter"
        let (renamed, one) = await typeInChunks(from: start, then: other, field: id)
        #expect(renamed == .aborted(.focusChanged) && one == 1)
        let (elsewhere, first) = await typeInChunks(from: start, then: Self.field("rename 2", window: "window 2",
                                                    frame: CGRect(x: 405, y: 257, width: 100, height: 15)), field: id)
        #expect(elsewhere == .aborted(.focusChanged) && first == 1)
        #expect(!FieldIdentity.grewInPlace(nil, from: start.node) && !FieldIdentity.grewInPlace(start.node, from: nil))
    }

    @Test func aSpinBoxNeverPassesByItsOwnFrame() {
        // Codex: a replacement spin box at the same place, holding a Duration field, passed the
        // widening rule on the spin boxes' own frames and took the rest of the Current position.
        let line = AXNode(role: "AXTextField", description: "Current position", frame: IPCRect(x: 23, y: 63, w: 97, h: 21))
        var duration = line
        duration.description = "Duration"
        func box(_ ref: String, holding child: AXNode, x: Double, width: Double) -> InputFocus {
            InputFocus(pid: 1, window: "window" as CFString, field: ref as CFString, recordable: true,
                       name: "Current position", role: "AXIncrementor", editable: true,
                       frame: CGRect(x: x, y: 60, width: width, height: 27),
                       node: AXNode(role: "AXIncrementor", title: "Current position", frame: IPCRect(x: x, y: 60, w: width, h: 27)),
                       spinBoxField: child)
        }
        let id = FieldIdentity(line)
        let accepted = box("box", holding: line, x: 20, width: 120)
        #expect(!id.stillReached(box("box 2", holding: duration, x: 10, width: 140), accepted: accepted))  // centre kept
        #expect(!id.stillReached(box("box 2", holding: line, x: 10, width: 140), accepted: accepted))
        #expect(id.stillReached(accepted, accepted: accepted))
        // Codex, round 25: the very same spin box object, its child swapped for Duration.
        #expect(!id.stillReached(box("box", holding: duration, x: 20, width: 120), accepted: accepted))
        #expect(id.stillReached(box("box", holding: line, x: 20, width: 120), accepted: accepted))
        // Round 26: typing that names no field checks the child too.
        #expect(!box("box", holding: duration, x: 20, width: 120).sameSpinBoxChild(as: accepted))
        #expect(box("box", holding: line, x: 20, width: 120).sameSpinBoxChild(as: accepted))
        #expect(Self.field("search").sameSpinBoxChild(as: Self.field("search")))
        var empty = accepted
        empty.spinBoxField = nil
        #expect(!empty.sameSpinBoxChild(as: accepted) && !accepted.sameSpinBoxChild(as: empty))
        #expect(empty.sameSpinBoxChild(as: empty))  // no child to read on either side
    }

    @Test func typingThatNamesNoFieldStopsWhenTheSpinBoxSwapsItsChild() async {
        // Codex, round 26: with no `field` from the core, the per-chunk check passed the very same
        // spin box object after Qt swapped Current position for Duration.
        let line = AXNode(role: "AXTextField", description: "Current position", frame: IPCRect(x: 23, y: 63, w: 97, h: 21))
        var duration = line
        duration.description = "Duration"
        func box(holding child: AXNode) -> InputFocus {
            InputFocus(pid: 1, window: "window" as CFString, field: "box" as CFString, recordable: true,
                       name: "Current position", role: "AXIncrementor", editable: true,
                       frame: CGRect(x: 20, y: 60, width: 120, height: 27),
                       node: AXNode(role: "AXIncrementor", title: "Current position", frame: IPCRect(x: 20, y: 60, w: 120, h: 27)),
                       spinBoxField: child)
        }
        let (swapped, one) = await typeInChunks(from: box(holding: line), then: box(holding: duration), field: nil)
        #expect(swapped == .aborted(.focusChanged) && one == 1)
        let (kept, all) = await typeInChunks(from: box(holding: line), then: box(holding: line), field: nil)
        #expect(kept == .completed(cursor: .zero) && all == 3)
    }

    @Test func theWindowNumberIsTheWalkedWindowsThroughoutTheRead() {
        let frame = CGRect(x: 0, y: 30, width: 1024, height: 678)
        func entry(_ id: UInt32, _ title: String?, _ rect: CGRect = frame) -> WindowListEntry {
            WindowListEntry(windowID: id, pid: 1, title: title, frame: rect)
        }
        let settings = entry(3301, "Appearance")
        let suggestions = entry(3296, nil, CGRect(x: 20, y: 120, width: 240, height: 300))
        // full-haiku-49: the search suggestions came first in the app's list; the number stays the
        // walked window's.
        #expect(WindowList.walkedNumber(before: ([settings], []), after: ([suggestions, settings], []),
                                        axFrame: frame, axTitle: "Appearance") == 3301)
        // Two windows at one frame: the walked one by its title.
        let issueA = entry(41, "Issue A"), issueB = entry(42, "Issue B")
        #expect(WindowList.walkedNumber(before: ([issueB, issueA], []), after: ([issueB, issueA], []),
                                        axFrame: frame, axTitle: "Issue A") == 41)
        // Codex, round 29: two windows alike swapping while the tree was read give two answers.
        let twinA = entry(41, "Issue"), twinB = entry(42, "Issue")
        #expect(WindowList.walkedNumber(before: ([twinA, twinB], []), after: ([twinB, twinA], []),
                                        axFrame: frame, axTitle: "Issue") == nil)
        // No usable frame, or no window at it: none.
        #expect(WindowList.walkedNumber(before: ([settings], []), after: ([settings], []),
                                        axFrame: nil, axTitle: "Appearance") == nil)
        #expect(WindowList.walkedNumber(before: ([suggestions], []), after: ([suggestions], []),
                                        axFrame: frame, axTitle: nil) == nil)
    }

    @Test func aWindowThatCannotBeReadLeavesTheOwnerUnknown() {
        // Codex, round 25: a floating window whose subrole read failed dropped out, and another
        // window looked like the field's only owner.
        let center = CGPoint(x: 100, y: 100)
        let holds = CGRect(x: 0, y: 0, width: 200, height: 200), away = CGRect(x: 500, y: 0, width: 200, height: 200)
        #expect(WindowOwnership.judge(frame: holds, subrole: "AXStandardWindow", subroleKnown: true, center: center) == .owns)
        #expect(WindowOwnership.judge(frame: holds, subrole: "AXFloatingWindow", subroleKnown: true, center: center) == .owns)
        #expect(WindowOwnership.judge(frame: holds, subrole: "AXSystemFloatingWindow", subroleKnown: true, center: center) == .owns)
        #expect(WindowOwnership.judge(frame: holds, subrole: nil, subroleKnown: false, center: center) == .unknown)
        #expect(WindowOwnership.judge(frame: nil, subrole: "AXStandardWindow", subroleKnown: true, center: center) == .unknown)
        #expect(WindowOwnership.judge(frame: away, subrole: nil, subroleKnown: false, center: center) == .not)
        #expect(WindowOwnership.judge(frame: holds, subrole: "AXUnknown", subroleKnown: true, center: center) == .not)  // a desktop
        // Round 26: a window that holds it with no subrole at all may be a floating panel.
        #expect(WindowOwnership.judge(frame: holds, subrole: nil, subroleKnown: true, center: center) == .unknown)
        #expect(WindowOwnership.judge(frame: holds, subrole: "", subroleKnown: true, center: center) == .unknown)
    }

    @Test func aClickedFieldSwappedUnderItsPointStopsTheRest() async {
        let window = InputFocus(pid: 1, window: "window" as CFString, field: "window" as CFString, recordable: true,
                                role: "AXWindow", editable: false)
        let search = Self.field("search", identifier: nil, description: "search")
        var swapped = Self.field("other", identifier: nil, description: "search")
        swapped.node?.title = "Filters"
        let probe = FakeProbe()
        let caret = ClickedCaret(point: CGPoint(x: 920, y: 110), field: search, inputs: probe.latch.inputs)
        let (named, sent) = await typeInChunks(from: window, then: window, field: FieldIdentity(search.node!),
                                               caret: caret, pointThen: swapped)
        #expect(named == .aborted(.focusChanged) && sent == 1)
        let (unnamed, all) = await typeInChunks(from: window, then: window, field: nil, caret: caret, pointThen: swapped)
        #expect(unnamed == .completed(cursor: .zero) && all == 3)
        let (kept, every) = await typeInChunks(from: window, then: window, field: FieldIdentity(search.node!),
                                               caret: caret, pointThen: search)
        #expect(kept == .completed(cursor: .zero) && every == 3)
    }
}
