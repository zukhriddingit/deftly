import CoreGraphics
import Foundation
@testable import HandiworkKit
import Testing

@MainActor
@Suite("Follow-up 1: plan takeover, superseded/cleared previews", .serialized)
struct PlanLifecycleTests {
    @Test("a waiting preview replaced by a newer one is answered superseded; its steps are refused")
    func superseded() async {
        let h = Harness()
        h.deliver(previewJSON(plan: "old"))
        h.deliver(previewJSON(plan: "new"))
        #expect(h.sink.confirms == [UserConfirmPlanPayload(planID: "old", approved: false, reason: .superseded)])
        #expect(h.hotkeys.registered == [.space, .escape])
        #expect(h.overlay.flightPath?.planID == "new")
        h.pressSpace()
        #expect(h.sink.confirms.last == UserConfirmPlanPayload(planID: "new", approved: true, reason: .space, heldFor: .autopilotOff))
        h.deliver(stepJSON(id: "e1", plan: "old"))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.sink.results[0].errorCode == .userAbort)
    }

    @Test("an approved plan gets nothing when superseded or cleared")
    func approvedGetsNothing() {
        let h = Harness()
        h.deliver(previewJSON(plan: "a"))
        h.pressSpace()
        h.deliver(previewJSON(plan: "b"))
        h.deliver(#"{"id":"c","ts":1,"type":"clear_overlay","payload":{"what":"all"}}"#)
        #expect(h.sink.confirms == [
            UserConfirmPlanPayload(planID: "a", approved: true, reason: .space, heldFor: .autopilotOff),
            UserConfirmPlanPayload(planID: "b", approved: false, reason: .cleared),
        ])
        // clear_overlay ends the approved plan's session: no takeover is reported afterwards.
        h.deliver(previewJSON(plan: "d"))
        h.pressSpace()
        h.deliver(#"{"id":"c2","ts":1,"type":"clear_overlay","payload":{"what":"flight_path"}}"#)
        #expect(h.sink.confirms.count == 3)
        #expect(h.core.executingPlanID == nil)
    }

    @Test("clearing only the ghost guide or tooltip leaves a waiting preview alone")
    func partialClear() {
        let h = Harness()
        h.deliver(previewJSON(plan: "a"))
        h.deliver(#"{"id":"c","ts":1,"type":"clear_overlay","payload":{"what":"ghost_guide"}}"#)
        h.deliver(#"{"id":"c","ts":1,"type":"clear_overlay","payload":{"what":"tooltip"}}"#)
        #expect(h.sink.confirms.isEmpty && h.core.isPreviewing)
    }

    @Test("between-steps mouse movement sends user_confirm_plan(approved: false, mouse_jiggle) once")
    func takeoverJiggle() async {
        let h = Harness()
        h.deliver(previewJSON(plan: "k"))
        h.pressSpace()
        h.deliver(stepJSON(id: "e1", plan: "k", step: "s1"))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        h.probe.cursor = CGPoint(x: 428, y: 360)
        #expect(await h.waitUntil { h.sink.confirms.count == 2 })
        #expect(h.sink.confirms.last == UserConfirmPlanPayload(planID: "k", approved: false, reason: .mouseJiggle))
        // Later steps are refused, without another takeover message.
        h.deliver(stepJSON(id: "e2", plan: "k", step: "s2"))
        h.deliver(stepJSON(id: "e3", plan: "k", step: "s1"))
        #expect(await h.waitUntil { h.sink.results.count == 3 })
        #expect(h.sink.results.dropFirst().allSatisfy { $0.errorCode == .userAbort })
        try? await Task.sleep(for: .milliseconds(30))
        #expect(h.sink.confirms.count == 2)
    }

    @Test("Esc between steps sends reason esc")
    func takeoverEsc() async {
        let h = Harness()
        h.deliver(previewJSON(plan: "e"))
        h.pressSpace()
        h.probe.escape = true
        #expect(await h.waitUntil { h.sink.confirms.count == 2 })
        #expect(h.sink.confirms.last == UserConfirmPlanPayload(planID: "e", approved: false, reason: .esc))
        #expect(h.core.abortedPlans.contains("e") && h.overlay.flightPath == nil)
    }

    @Test("Handiwork's own Escape step does not end its plan as esc (fix40-check-2)")
    func ownEscapeIsNotATakeover() async {
        let plan = #"{"id":"prev-x","ts":1,"type":"flight_path_preview","payload":{"plan_id":"x","source":"hybrid_vlm","estimated_ms":280,"auto_confirm":false,"steps":[{"step_id":"s1","index":1,"x":null,"y":null,"bbox":null,"action":"hotkey","label":"hotkey","risk_level":"caution","key":"escape"},{"step_id":"s2","index":2,"x":428,"y":318,"bbox":null,"action":"click","label":"Step 2","risk_level":"safe"}]}}"#
        let h = Harness()
        h.deliver(plan)
        h.pressSpace()
        h.deliver(stepJSON(id: "e1", plan: "x", step: "s1", action: "hotkey", risk: .caution, extra: #","key":"escape""#))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        h.probe.escape = true  // the system key state still shows our Escape for a moment
        try? await Task.sleep(for: .milliseconds(150))
        h.probe.escape = false
        #expect(h.sink.confirms.allSatisfy { $0.reason != .esc })
        h.deliver(stepJSON(id: "e2", plan: "x", step: "s2"))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results.map(\.ok) == [true, true])
    }

    @Test("a mid-glide abort sends execution_result(USER_ABORT) and then the takeover, once")
    func takeoverMidGlide() async {
        let h = Harness()
        h.actuator.outcome = .aborted(.escape)
        h.deliver(previewJSON(plan: "g"))
        h.pressSpace()
        h.deliver(stepJSON(id: "e1", plan: "g"))
        #expect(await h.waitUntil { h.sink.confirms.count == 2 })
        let order = h.sink.sent.map(\.message.type).filter { $0 == "execution_result" || $0 == "user_confirm_plan" }
        #expect(order == ["user_confirm_plan", "execution_result", "user_confirm_plan"])
        #expect(h.sink.results.map(\.errorCode) == [.userAbort])
        #expect(h.sink.confirms.last == UserConfirmPlanPayload(planID: "g", approved: false, reason: .esc))
        try? await Task.sleep(for: .milliseconds(30))
        #expect(h.sink.confirms.count == 2)
    }

    @Test("a drift abort mid-glide reports mouse_jiggle")
    func takeoverDrift() async {
        let h = Harness()
        h.actuator.outcome = .aborted(.mouseDrift(30))
        h.deliver(previewJSON(plan: "d"))
        h.pressSpace()
        h.deliver(stepJSON(id: "e1", plan: "d"))
        #expect(await h.waitUntil { h.sink.confirms.count == 2 })
        #expect(h.sink.confirms.last?.reason == .mouseJiggle)
    }

    @Test("the plan can be previewed again under the same id after an abort")
    func reusePlanID() async {
        let h = Harness()
        h.deliver(previewJSON(plan: "r"))
        h.core.hotkeyPressed(.escape)
        h.deliver(previewJSON(plan: "r").replacingOccurrences(of: "prev-r", with: "new-r"))
        h.pressSpace()
        h.deliver(stepJSON(id: "e1", plan: "r", extra: #","preview_id":"new-r","x":428,"y":318"#))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.sink.results[0].ok)
    }

    @Test("ghost guide hit test includes the edges")
    func ghostHit() {
        let box = IPCRect(x: -10, y: 5, w: 20, h: 10)
        #expect(GhostGuideHit.isInside(CGPoint(x: -10, y: 5), box))
        #expect(GhostGuideHit.isInside(CGPoint(x: 10, y: 15), box))
        #expect(!GhostGuideHit.isInside(CGPoint(x: 10.5, y: 15), box))
        #expect(!GhostGuideHit.isInside(CGPoint(x: 0, y: 4.9), box))
    }
}

@Suite("Follow-up 1: tree budget for deep pages")
struct DeepTreeTests {
    typealias F = FixtureElement

    static func node(_ role: String, title: String? = nil, desc: String? = nil, frame: CGRect = CGRect(x: 0, y: 0, width: 10, height: 10),
                     hidden: Bool? = nil, _ kids: [F] = []) -> F {
        F(AXElementSnapshot(role: role, title: title, description: desc, frame: frame, hidden: hidden), kids)
    }

    /// `depth` unlabeled single-child groups wrapping `leaf`.
    static func wrappers(_ depth: Int, around leaf: F) -> F {
        var cur = leaf
        for _ in 0..<depth { cur = node("AXGroup", [cur]) }
        return cur
    }

    static func checkConsistent(_ nodes: [AXNode]) {
        for (i, n) in nodes.enumerated() {
            #expect(n.idx == i)
            if let p = n.parent, p >= 0 {
                #expect(p < i)
                #expect(n.depth == (nodes[p].depth ?? 0) + 1)
            } else {
                #expect(n.depth == 0)
            }
        }
    }

    @Test("pass-through wrappers do not count against max_depth")
    func passThrough() {
        let window = Self.node("AXWindow", title: "W", [Self.node("AXWebArea", title: "Page", [
            Self.wrappers(30, around: Self.node("AXButton", title: "Deep")),
        ])])
        let r = AXTreeBuilder.build(roots: [(window, .window)], maxDepth: 12, maxNodes: 400)
        #expect(r.nodes.contains { $0.title == "Deep" })
        #expect(!r.truncated)
        #expect(r.nodes.count == 33)
        Self.checkConsistent(r.nodes)
    }

    @Test("labeled or branching groups still count, and truncation is reported")
    func labeledCounts() {
        var cur = Self.node("AXButton", title: "Deep")
        for i in 0..<30 { cur = Self.node("AXGroup", desc: "section \(i)", [cur]) }
        let r = AXTreeBuilder.build(roots: [(Self.node("AXWindow", title: "W", [cur]), .window)], maxDepth: 12, maxNodes: 400)
        #expect(!r.nodes.contains { $0.title == "Deep" })
        #expect(r.truncated)
        #expect(r.nodes.count == 12)

        // Two visible children: not a pass-through.
        let branching = Self.node("AXWindow", title: "W", [
            Self.node("AXGroup", [Self.node("AXGroup", [Self.node("AXButton", title: "A")]), Self.node("AXStaticText")]),
        ])
        // The outer group has two visible children, so it counts; the inner one is a pass-through.
        #expect(AXTreeBuilder.build(roots: [(branching, .window)], maxDepth: 2, maxNodes: 50).truncated)
        #expect(!AXTreeBuilder.build(roots: [(branching, .window)], maxDepth: 3, maxNodes: 50).truncated)
    }

    @Test("hidden or zero-size siblings do not stop a wrapper from being a pass-through")
    func invisibleSiblings() {
        var cur = Self.node("AXButton", title: "Deep")
        for _ in 0..<20 {
            cur = Self.node("AXGroup", [cur, Self.node("AXGroup", hidden: true), Self.node("AXStaticText", frame: .zero)])
        }
        let r = AXTreeBuilder.build(roots: [(Self.node("AXWindow", title: "W", [cur]), .window)], maxDepth: 6, maxNodes: 400)
        #expect(r.nodes.contains { $0.title == "Deep" })
        #expect(!r.truncated)
    }

    @Test("a hard raw-depth cap still stops pathological wrapper chains")
    func rawCap() {
        let window = Self.node("AXWindow", title: "W", [Self.wrappers(200, around: Self.node("AXButton", title: "Deep"))])
        let r = AXTreeBuilder.build(roots: [(window, .window)], maxDepth: 12, maxNodes: 1000)
        #expect(!r.nodes.contains { $0.title == "Deep" })
        #expect(r.truncated)
    }

    /// A page: lots of leaf static text first in DFS order, a few buttons nested deeper later.
    static var wordyPage: F {
        let prose = (0..<200).map { i in Self.node("AXStaticText", title: "line \(i)") }
        let buttons = (0..<5).map { i in
            Self.node("AXGroup", desc: "card \(i)", [Self.node("AXGroup", desc: "actions", [Self.node("AXButton", title: "Buy \(i)")])])
        }
        return Self.node("AXWindow", title: "W", [Self.node("AXWebArea", title: "Page", [Self.node("AXGroup", desc: "article", prose)] + buttons)])
    }

    @Test("when the node budget runs out, interactive nodes and their ancestors beat leaf static text")
    func budgetPriority() {
        let r = AXTreeBuilder.build(roots: [(Self.wordyPage, .window)], maxDepth: 12, maxNodes: 40, maxVisits: 1000)
        #expect(r.truncated)
        #expect(r.nodes.count == 40)
        let buttons = r.nodes.filter { $0.role == "AXButton" }
        #expect(buttons.count == 5)
        // Every kept button has its full ancestor chain up to the window.
        for b in buttons {
            #expect(AXTreeBuilder.ancestors(of: b.idx!, in: r.nodes, limit: 10).map(\.role) == ["AXGroup", "AXGroup", "AXWebArea", "AXWindow"])
        }
        // The rest of the budget went to static text in document order.
        let text = r.nodes.filter { $0.role == "AXStaticText" }
        #expect(text.count == 40 - 1 - 1 - 1 - 15)
        #expect(text.first?.title == "line 0")
        Self.checkConsistent(r.nodes)

        // Under the old behaviour (first 40 in DFS order) no button would survive.
        let all = AXTreeBuilder.build(roots: [(Self.wordyPage, .window)], maxDepth: 12, maxNodes: 1000)
        #expect(!all.truncated && all.nodes.count == 218)
        #expect(all.nodes.prefix(40).allSatisfy { $0.role != "AXButton" })
    }

    @Test("with a budget too small for every chain, roots and the earliest chains win, never orphans")
    func tinyBudget() {
        let r = AXTreeBuilder.build(roots: [(Self.wordyPage, .window)], maxDepth: 12, maxNodes: 7, maxVisits: 1000)
        #expect(r.nodes.count == 7 && r.truncated)
        // Root (1) + Buy 0 with its chain (4) leaves 2: not enough for Buy 1's chain of 3.
        #expect(r.nodes.filter { $0.role == "AXButton" }.map(\.title) == ["Buy 0"])
        Self.checkConsistent(r.nodes)
    }

    @Test("the default visit budget (3 x max_nodes) bounds work on huge trees and counts as truncation")
    func visitBudget() {
        // 218 elements but only 200 visits allowed for max_nodes 40: the cards are never reached.
        let short = AXTreeBuilder.build(roots: [(Self.wordyPage, .window)], maxDepth: 12, maxNodes: 40)
        #expect(short.truncated && short.nodes.count == 40)
        let wide = Self.node("AXWindow", title: "W", (0..<5000).map { _ in Self.node("AXStaticText") })
        let r = AXTreeBuilder.build(roots: [(wide, .window)], maxDepth: 12, maxNodes: 100)
        #expect(r.truncated && r.nodes.count == 100)
        let fits = AXTreeBuilder.build(roots: [(Self.node("AXWindow", title: "W", [Self.node("AXButton")]), .window)], maxDepth: 12, maxNodes: 100)
        #expect(!fits.truncated && fits.nodes.count == 2)
    }

    @Test("the fixture tree is unchanged by the new builder")
    func fixtureStable() {
        let t = FixtureFactory.tree()
        #expect(!t.truncated)
        #expect(t.nodes.map(\.role) == [
            "AXWindow", "AXWebArea", "AXGroup", "AXButton", "AXButton", "AXTextField", "AXTextField", "AXStaticText",
            "AXMenuBar", "AXMenuBarItem", "AXMenuBarItem", "AXMenu", "AXMenuItem", "AXMenuItem", "AXMenuBarItem",
        ])
        #expect(t.nodes.map(\.depth) == [0, 1, 2, 3, 3, 2, 2, 2, 0, 1, 1, 2, 3, 3, 1])
        #expect(t.nodes.filter { $0.parent == -1 }.map(\.role) == ["AXWindow", "AXMenuBar"])
    }
}

@Suite("Follow-up 1: diagnostics")
struct DiagnosticsTests {
    @Test("summary counts roles and interactive naming without exposing any text")
    func summary() throws {
        let tree = AXTree(bundleID: "com.example", appName: "Secret App", pid: 7, windowTitle: "Private title",
                          windowFrame: IPCRect(x: 1, y: 2, w: 3, h: 4), nodes: [
                              AXNode(idx: 0, parent: -1, depth: 0, role: "AXWindow", title: "Private title"),
                              AXNode(idx: 1, parent: 0, depth: 1, role: "AXButton", title: "Pay now", identifier: "pay"),
                              AXNode(idx: 2, parent: 0, depth: 1, role: "AXLink", description: "Account"),
                              AXNode(idx: 3, parent: 0, depth: 1, role: "AXTextField", value: "my password?"),
                              AXNode(idx: 4, parent: 3, depth: 2, role: "AXStaticText", value: "hello"),
                          ], truncated: true)
        let s = TreeSummary.make(tree: tree, bundleID: "com.example", pid: 7, axTrusted: true, webAXRequested: false,
                                 maxDepth: 12, maxNodes: 400, treeMs: 12.345)
        #expect(s.nodeCount == 5 && s.truncated && s.deepestDepth == 2 && s.windowTitleLength == 13)
        #expect(s.roleHistogram == ["AXWindow": 1, "AXButton": 1, "AXLink": 1, "AXTextField": 1, "AXStaticText": 1])
        #expect(s.interactive == .init(count: 3, withTitle: 1, descriptionOnly: 1, withIdentifier: 1))
        let json = String(decoding: try JSONEncoder().encode(s), as: UTF8.self)
        for secret in ["Private", "Pay now", "Account", "password", "hello", "Secret App"] {
            #expect(!json.contains(secret), "\(secret) leaked")
        }
        #expect(json.contains(#""tree_ms":12.3"#))

        let empty = TreeSummary.make(tree: nil, bundleID: "b", pid: nil, axTrusted: false, webAXRequested: false,
                                     maxDepth: 12, maxNodes: 400, treeMs: 0)
        #expect(empty.nodeCount == 0 && empty.deepestDepth == nil && empty.windowTitleLength == nil)
    }

    @Test("--dump-observation options parse; dump-only flags need --dump-observation")
    func arguments() {
        #expect(DaemonArguments.parse(["d"]) == .agent(headless: false))
        #expect(DaemonArguments.parse(["d", "--no-overlay"]) == .agent(headless: true))
        #expect(DaemonArguments.parse(["d", "--selftest"]) == .selftest)
        #expect(DaemonArguments.parse(["d", "--emit-fixtures", "x"]) == .emitFixtures("x"))
        guard case .dumpObservation(let o) = DaemonArguments.parse([
            "d", "--dump-observation", "--bundle", "com.google.Chrome", "--enable-web-ax", "--summary",
            "--max-depth", "40", "--max-nodes", "600", "--repeat", "2", "--interval-ms", "1000", "--include", "ax_tree",
        ]) else {
            Issue.record("not a dump")
            return
        }
        #expect(o.target == .bundle("com.google.Chrome") && o.enableWebAX && o.summary)
        #expect(o.maxDepth == 40 && o.maxNodes == 600 && o.repeatCount == 2 && o.intervalMs == 1000 && o.include == [.axTree])
        guard case .dumpObservation(let d) = DaemonArguments.parse(["d", "--dump-observation"]) else { return }
        #expect(d == DumpOptions())
        #expect(d.maxDepth == 40 && d.maxNodes == 600 && !d.summary && !d.enableWebAX && d.target == .frontmost)
        guard case .dumpObservation(let p) = DaemonArguments.parse(["d", "--dump-observation", "--pid", "42"]) else { return }
        #expect(p.target == .pid(42))

        func invalid(_ args: [String]) -> Bool {
            if case .invalid = DaemonArguments.parse(["d"] + args) { return true }
            return false
        }
        #expect(DaemonArguments.parse(["d", "--probe-focus"]) == .probeFocus(points: [], enableWebAX: false))
        #expect(DaemonArguments.parse(["d", "--probe-focus", "--at", "10,20.5", "--enable-web-ax"])
            == .probeFocus(points: [CGPoint(x: 10, y: 20.5)], enableWebAX: true))
        #expect(invalid(["--at", "1,2"]))
        #expect(invalid(["--probe-focus", "--at", "1"]))
        #expect(invalid(["--probe-focus", "--summary"]))
        #expect(invalid(["--summary"]))
        #expect(invalid(["--dump-observation", "--bundle", "a", "--pid", "3"]))
        #expect(invalid(["--dump-observation", "--max-depth", "0"]))
        #expect(invalid(["--dump-observation", "--max-nodes", "lots"]))
        #expect(invalid(["--dump-observation", "--pid"]))
        #expect(invalid(["--dump-observation", "--include", "everything"]))
        #expect(invalid(["--bogus"]))
        #expect(DaemonArguments.parse(["d", "--help"]) == .help)
    }
}
