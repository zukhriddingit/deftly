import AppKit
import CoreGraphics
import Foundation
@testable import HandiworkKit
import Testing

@MainActor
@Suite("DaemonCore message handling (fakes, no real input)", .serialized)
struct DaemonCoreTests {
    @Test("hello on connect carries version, permissions and CG screen frames")
    func hello() {
        let h = Harness(trusted: false)
        h.core.connectionDidOpen()
        guard case .hello(let p) = h.sink.sent.first?.message else {
            Issue.record("no hello")
            return
        }
        #expect(p.daemonVersion == DaemonInfo.version && !p.axTrusted && p.screenCaptureOK)
        #expect(p.screens.map(\.frame) == [IPCRect(x: 0, y: 0, w: 3440, h: 1440), IPCRect(x: -1512, y: 0, w: 1512, h: 982)])
        #expect(p.screens.map(\.isMain) == [true, false])
    }

    @Test("observe_request is answered with reply_to = request id and only what include asks for")
    func observe() async {
        let h = Harness()
        h.deliver(#"{"id":"req-1","ts":1,"type":"observe_request","payload":{"include":["window"],"max_depth":3,"max_nodes":50}}"#)
        #expect(await h.waitUntil { !h.sink.messages("observation").isEmpty })
        let env = h.sink.messages("observation")[0]
        #expect(env.replyTo == "req-1")
        #expect(h.observer.observeCalls.first?.0 == [.window])
        #expect(h.observer.observeCalls.first?.1 == 3 && h.observer.observeCalls.first?.2 == 50)
        guard case .observation(let o) = env.message else { return }
        #expect(o.axTreeJSON == nil && o.cropB64 == nil && o.windowB64 != nil && o.windowImageSize != nil && o.windowFrame != nil)
    }

    @Test("without Accessibility, execute_step is answered NOT_TRUSTED and nothing is actuated")
    func notTrusted() async {
        let h = Harness(trusted: false)
        h.deliver(stepJSON(id: "e1", confirmed: true))
        #expect(await h.waitUntil { !h.sink.results.isEmpty })
        #expect(h.sink.results == [ExecutionResultPayload(planID: "p1", stepID: "s1", ok: false, errorCode: .notTrusted,
                                                          postAXHash: nil, elapsedMs: h.sink.results[0].elapsedMs)])
        #expect(h.sink.messages("execution_result")[0].replyTo == "e1")
        #expect(h.actuator.performed.isEmpty)
    }

    @Test("destructive step with confirmed == false is refused, even after autopilot approval")
    func destructiveRefused() async {
        let h = Harness()
        h.deliver(stepJSON(id: "e1", risk: .destructive, confirmed: false))
        h.deliver(stepJSON(id: "e2", step: "s2", risk: .destructive, confirmed: nil))
        // confirmed: true but the user never pressed Space for this plan.
        h.deliver(stepJSON(id: "e3", step: "s3", risk: .destructive, confirmed: true))
        #expect(await h.waitUntil { h.sink.results.count == 3 })
        #expect(h.sink.results.map(\.errorCode) == [.destructiveNotConfirmed, .destructiveNotConfirmed, .destructiveNotConfirmed])
        #expect(h.actuator.performed.isEmpty)
    }

    @Test("a plan with a destructive step waits for Space even with auto_confirm; then the step runs")
    func destructiveWithSpace() async {
        let h = Harness()
        h.deliver(previewJSON(plan: "p1", autoConfirm: true, risks: [.safe, .destructive]))
        #expect(h.hotkeys.registered == [.space, .escape])
        try? await Task.sleep(for: .milliseconds(150))  // well past the 50 ms autopilot delay
        #expect(h.sink.confirms.isEmpty)
        h.pressSpace()
        #expect(h.sink.confirms == [UserConfirmPlanPayload(planID: "p1", approved: true, reason: .space, heldFor: .destructive)])
        #expect(h.hotkeys.registered.isEmpty)
        // The preview said s2 is destructive; execute_step claiming "safe" is still gated, and passes with Space.
        h.deliver(stepJSON(step: "s1"))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        h.deliver(stepJSON(id: "e2", step: "s2", risk: .safe, confirmed: true))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results[1].ok && h.sink.results[1].postAXHash == "abcdef0123456789")
        #expect(h.actuator.performed.map(\.stepID) == ["s1", "s2"])
        // Each click carries what its point was judged to hold, for the check before the press,
        // with the person's Space (Codex, round 31).
        #expect(h.actuator.presses.count == 2 && h.actuator.presses.allSatisfy { $0?.approved == true })
    }

    @Test("auto_confirm without destructive steps approves with reason autopilot after the delay")
    func autopilot() async {
        let h = Harness()
        h.deliver(previewJSON(plan: "p2", autoConfirm: true))
        #expect(h.hotkeys.registered == [.escape])  // Space is never taken for an autopilot preview
        #expect(h.overlay.flightPath?.planID == "p2")
        #expect(await h.waitUntil { !h.sink.confirms.isEmpty })
        #expect(h.sink.confirms == [UserConfirmPlanPayload(planID: "p2", approved: true, reason: .autopilot)])
        #expect(h.hotkeys.registered.isEmpty)
        #expect(!h.core.spaceApprovedPlans.contains("p2"))
    }

    @Test("Space and Esc are registered only while a preview is on screen")
    func hotkeyLifecycle() async {
        let h = Harness()
        #expect(h.hotkeys.registered.isEmpty)
        h.deliver(previewJSON(plan: "a"))
        #expect(h.hotkeys.registered == [.space, .escape])
        h.core.hotkeyPressed(.escape)
        #expect(h.hotkeys.registered.isEmpty)
        #expect(h.sink.confirms.last == UserConfirmPlanPayload(planID: "a", approved: false, reason: .esc))
        #expect(h.overlay.flightPath == nil)

        h.deliver(previewJSON(plan: "b"))
        #expect(h.hotkeys.registered == [.space, .escape])
        h.deliver(#"{"id":"c","ts":1,"type":"clear_overlay","payload":{"what":"flight_path"}}"#)
        #expect(h.hotkeys.registered.isEmpty)
        #expect(h.sink.confirms.last == UserConfirmPlanPayload(planID: "b", approved: false, reason: .cleared))

        h.deliver(previewJSON(plan: "c"))
        h.pressSpace()
        #expect(h.hotkeys.registered.isEmpty)
        // Space after the preview is gone does nothing.
        h.pressSpace()
        #expect(h.sink.confirms.count == 3)
        #expect(h.hotkeys.history.allSatisfy { $0.isEmpty || $0 == [.space, .escape] })
    }

    @Test("moving the mouse more than 18 pt during a preview cancels it with mouse_jiggle")
    func previewJiggle() async {
        let h = Harness()
        h.deliver(previewJSON(plan: "j"))
        h.probe.cursor = CGPoint(x: 110, y: 110)  // 14 pt: fine
        try? await Task.sleep(for: .milliseconds(40))
        #expect(h.sink.confirms.isEmpty)
        h.probe.cursor = CGPoint(x: 140, y: 100)
        #expect(await h.waitUntil { !h.sink.confirms.isEmpty })
        #expect(h.sink.confirms == [UserConfirmPlanPayload(planID: "j", approved: false, reason: .mouseJiggle)])
        #expect(h.hotkeys.registered.isEmpty && h.overlay.flightPath == nil)
    }

    @Test("physical mouse movement between steps aborts the plan locally; later steps get USER_ABORT")
    func betweenStepsAbort() async {
        let h = Harness()
        h.deliver(previewJSON(plan: "k"))
        h.pressSpace()
        h.deliver(stepJSON(id: "e1", plan: "k", step: "s1"))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.sink.results[0].ok)
        // The fake actuator left the cursor at (428, 318). The user grabs the mouse.
        h.probe.cursor = CGPoint(x: 428, y: 360)
        #expect(await h.waitUntil { h.core.abortedPlans.contains("k") })
        #expect(h.overlay.flightPath == nil)
        h.deliver(stepJSON(id: "e2", plan: "k", step: "s2"))
        #expect(await h.waitUntil { h.sink.results.count == 2 })
        #expect(h.sink.results[1].errorCode == .userAbort && !h.sink.results[1].ok)
        #expect(h.actuator.performed.count == 1)
    }

    @Test("an actuator abort (kill switch mid-glide) clears the path and reports USER_ABORT")
    func actuatorAbort() async {
        let h = Harness()
        h.actuator.outcome = .aborted(.mouseDrift(40))
        h.deliver(previewJSON(plan: "m"))
        h.pressSpace()
        h.deliver(stepJSON(id: "e1", plan: "m"))
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.sink.results[0].errorCode == .userAbort)
        #expect(h.overlay.flightPath == nil && h.core.abortedPlans.contains("m"))
    }

    @Test("a step that overruns the deadline is answered TIMEOUT within the 5 s budget")
    func timeout() async {
        let h = Harness { $0.stepTimeout = 0.3; $0.stepMargin = 0.05 }
        h.deliver(previewJSON(plan: "t"))
        h.pressSpace()
        h.actuator.delay = 2
        h.deliver(stepJSON(id: "e1", plan: "t"))
        #expect(await h.waitUntil(timeout: 1.5) { h.sink.results.count == 1 })
        #expect(h.sink.results[0].errorCode == .timeout)
        #expect(h.sink.results[0].elapsedMs < 1000)
    }

    @Test("bad requests: missing coordinates, unknown action, unknown type")
    func badRequests() async {
        let h = Harness()
        h.deliver(stepJSON(id: "e1", plan: "b", extra: ""))  // click without x/y
        #expect(await h.waitUntil { h.sink.results.count == 1 })
        #expect(h.sink.results[0].errorCode == .badRequest)

        // Malformed execute_step whose ids can be read: one execution_result, and no `error`.
        h.deliver(#"{"id":"e2","ts":1,"type":"execute_step","payload":{"plan_id":"b","step_id":"s9","action":"drag"}}"#)
        #expect(h.sink.results.count == 2 && h.sink.results[1].stepID == "s9" && h.sink.results[1].errorCode == .badRequest)
        #expect(h.sink.messages("execution_result")[1].replyTo == "e2")
        #expect(h.sink.messages("error").isEmpty)
        // Ids unreadable: `error` only.
        h.deliver(#"{"id":"e2b","ts":1,"type":"execute_step","payload":{"plan_id":"b","action":"click"}}"#)
        #expect(h.sink.results.count == 2)
        #expect(h.sink.messages("error").map(\.replyTo) == ["e2b"])

        h.deliver(#"{"id":"e3","ts":1,"type":"teleport","payload":{}}"#)
        guard case .error(let e) = h.sink.messages("error").last?.message else {
            Issue.record("no error")
            return
        }
        #expect(e.code == "BAD_REQUEST")
        h.deliver("garbage")
        #expect(h.sink.messages("error").count == 3 && h.sink.messages("error").last?.replyTo == nil)
        #expect(h.sink.results.count == 2)
    }

    @Test("exactly one execution_result per step, in order")
    func onePerStep() async {
        let h = Harness()
        h.deliver(previewJSON(plan: "o", risks: [.safe, .safe, .safe]))
        h.pressSpace()
        for i in 1...3 {
            h.deliver(stepJSON(id: "e\(i)", plan: "o", step: "s\(i)", extra: #","x":428,"y":318"#))
        }
        #expect(await h.waitUntil { h.sink.results.count == 3 })
        try? await Task.sleep(for: .milliseconds(50))
        #expect(h.sink.results.map(\.stepID) == ["s1", "s2", "s3"])
        #expect(h.sink.messages("execution_result").map(\.replyTo) == ["e1", "e2", "e3"])
    }

    @Test("record_control drives the recorder; Option+Shift+R sends record_start/stop around the actions")
    func recorder() async {
        let h = Harness()
        h.deliver(#"{"id":"r","ts":1,"type":"record_control","payload":{"command":"start"}}"#)
        #expect(!h.core.isRecording && h.overlay.recordingDisplay == .consent)
        h.pressSpace()
        #expect(h.core.isRecording)
        h.observer.windowPage = "https://sidebar.example"
        let target = FixtureElement(.init(role: "AXButton"))
        let containers = Array(repeating: FixtureElement(.init(role: "AXGroup")), count: 6)
        var path = (containers + [FixtureElement(.init(role: "AXWebArea", title: "about:srcdoc")),
                                  FixtureElement(.init(role: "AXWebArea", title: "https://outer.example"))]).makeIterator()
        let hit = AXHit.read(target, pid: 1, includePage: true, parent: { _ in path.next() })
        h.observer.recordingPage = hit.targetPage
        h.core.noteTapEvent(TapEvent(id: 1, kind: .rightDown, location: CGPoint(x: 5, y: 5), timestamp: 1))
        #expect(await h.waitUntil { h.sink.messages("recorded_action").count == 1 })
        if case .recordedAction(let click) = h.sink.messages("recorded_action").first?.message {
            #expect(click.pageOrigin == "https://outer.example")
        } else { Issue.record("missing recorded click") }
        h.deliver(#"{"id":"r2","ts":1,"type":"record_control","payload":{"command":"stop"}}"#)
        #expect(!h.core.isRecording)
        #expect(h.sink.messages("user_invoke").isEmpty)

        h.core.toggleRecordingFromUser()
        #expect(h.core.isRecording)
        h.core.noteTapEvent(TapEvent(id: 2, kind: .keyDown, keyCode: 0, characters: "a", timestamp: 2))
        h.core.toggleRecordingFromUser()
        #expect(await h.waitUntil { h.sink.messages("user_invoke").count == 2 })
        let types = h.sink.sent.map { $0.message.type }.filter { $0 == "user_invoke" || $0 == "recorded_action" }
        #expect(types == ["recorded_action", "user_invoke", "recorded_action", "user_invoke"])
        let modes = h.sink.sent.compactMap { if case .userInvoke(let u) = $0.message { return u.mode } else { return nil } }
        #expect(modes == [.recordStart, .recordStop])
        guard case .recordedAction(let typed) = h.sink.messages("recorded_action").last?.message else { return }
        #expect(typed.actionType == .type && typed.text == "a" && typed.seq == 0 && typed.bundleID == "com.example.app")
    }

    @Test("an iframe cannot supply the site when the outermost page has no HTTP origin",
          arguments: [nil, "about:blank"] as [String?])
    func unreadableOuterPage(url: String?) {
        let target = FixtureElement(.init(role: "AXButton"))
        let inner = FixtureElement(.init(role: "AXWebArea", title: "https://target.example"))
        let wrappers = Array(repeating: FixtureElement(.init(role: "AXGroup")), count: 7)
        let outer = FixtureElement(.init(role: "AXWebArea", title: url))
        var path = ([inner] + wrappers + [outer]).makeIterator()
        let hit = AXHit.read(target, pid: 1, includePage: true, parent: { _ in path.next() })
        #expect(hit.ancestors.count == 5)
        #expect(hit.targetPage.origin(window: "https://sidebar.example") == nil)
    }

    @Test("an incomplete ancestry cannot identify a recorded click's page")
    func truncatedTargetAncestry() {
        let inner = FixtureElement(.init(role: "AXWebArea", title: "https://iframe.example"))
        let outer = FixtureElement(.init(role: "AXWebArea", title: "https://page.example"))
        func read(depth: Int) -> String? {
            let wrappers = Array(repeating: FixtureElement(.init(role: "AXGroup")), count: depth)
            var path = (wrappers + [outer]).makeIterator()
            return AXHit.read(inner, pid: 1, includePage: true, parent: { _ in path.next() })
                .targetPage.origin(window: "https://sidebar.example")
        }
        // A deep web app (60 wrappers, as in Gmail) still finds its page; past the bound, no site.
        #expect(read(depth: 60) == "https://page.example")
        #expect(read(depth: AXHit.maxAncestry) == nil)
    }

    @Test("frustration from an undo burst turns an idle halo amber without any dialog")
    func frustrationHalo() {
        let h = Harness()
        let now = ProcessInfo.processInfo.systemUptime
        for i in 0..<3 {
            h.core.noteTapEvent(TapEvent(id: i, kind: .keyDown, keyCode: KeyCodes.z, modifiers: [.cmd], timestamp: now - 0.3 + Double(i) * 0.1))
        }
        #expect(h.overlay.halo == .frustrated)
        h.deliver(#"{"id":"h","ts":1,"type":"cursor_halo_state","payload":{"state":"thinking"}}"#)
        #expect(h.overlay.halo == .thinking)
    }

    @Test("a press lands on the element the last tick saw there; ticks carry the signals and that element")
    func pressedElementInTicks() async throws {
        let h = Harness()
        h.core.connectionDidOpen()
        let pay = AXNode(role: "AXButton", title: "Pay", enabled: false)
        h.observer.snapshot = CursorSnapshot(bundleID: "com.example.app", appName: "Example", windowTitle: "Checkout",
                                             hit: AXHit(node: pay, ancestors: [], pid: 7))
        h.probe.cursor = CGPoint(x: 100, y: 100)
        await h.core.tick()
        let now = ProcessInfo.processInfo.systemUptime
        h.core.noteTapEvent(TapEvent(id: 1, kind: .leftDown, location: CGPoint(x: 103, y: 101), timestamp: now - 0.6))
        h.core.noteTapEvent(TapEvent(id: 2, kind: .leftDown, location: CGPoint(x: 102, y: 99), timestamp: now - 0.1))
        h.probe.cursor = CGPoint(x: 104, y: 100)
        await h.core.tick()
        let tick = try #require(h.sink.sent.compactMap { e -> CursorContextTickPayload? in
            if case .cursorContextTick(let t) = e.message { return t } else { return nil }
        }.last)
        #expect(tick.pressedNode?.title == "Pay")
        #expect((tick.frustrationSignals?.blockedPress ?? 0) > 0.9 && tick.frustrationScore >= 0.75)
        #expect(h.overlay.halo == .frustrated)

        // A press far from where the last tick looked is not attributed to that element.
        let far = Harness()
        far.core.connectionDidOpen()
        far.observer.snapshot = h.observer.snapshot
        far.probe.cursor = CGPoint(x: 100, y: 100)
        await far.core.tick()
        far.core.noteTapEvent(TapEvent(id: 1, kind: .leftDown, location: CGPoint(x: 400, y: 300), timestamp: now))
        far.probe.cursor = CGPoint(x: 400, y: 300)
        await far.core.tick()
        let farTick = try #require(far.sink.sent.compactMap { e -> CursorContextTickPayload? in
            if case .cursorContextTick(let t) = e.message { return t } else { return nil }
        }.last)
        #expect(farTick.pressedNode == nil && farTick.frustrationSignals?.blockedPress == 0)
    }

    @Test("ticks are sent only when connected and only when something changed")
    func ticks() async {
        let h = Harness()
        h.core.connectionDidClose()
        await h.core.tick()
        #expect(h.sink.messages("cursor_context_tick").isEmpty)  // not connected
        h.core.connectionDidOpen()
        await h.core.tick()
        await h.core.tick()
        #expect(h.sink.messages("cursor_context_tick").count == 1)
        h.probe.cursor = CGPoint(x: 300, y: 300)
        await h.core.tick()
        #expect(h.sink.messages("cursor_context_tick").count == 2)
    }

    @Test("ghost guide clears on a click inside its bbox; tooltips show and clear")
    func ghostAndTooltip() {
        let h = Harness()
        h.deliver(#"{"id":"g","ts":1,"type":"ghost_guide_step","payload":{"step_id":"g1","bbox":{"x":380,"y":300,"w":96,"h":36},"instruction":"Click Export"}}"#)
        #expect(h.overlay.ghost?.stepID == "g1" && h.overlay.ghost?.advanceOnClick == true)
        h.core.noteTapEvent(TapEvent(id: 1, kind: .leftDown, location: CGPoint(x: 10, y: 10), timestamp: 1))
        #expect(h.overlay.ghost != nil)  // outside click: reported, ring stays
        h.core.noteTapEvent(TapEvent(id: 2, kind: .leftDown, location: CGPoint(x: 400, y: 310), timestamp: 2))
        #expect(h.overlay.ghost == nil)
        let advanced = h.sink.sent.compactMap { e -> GhostGuideAdvancedPayload? in
            if case .ghostGuideAdvanced(let g) = e.message { return g } else { return nil }
        }
        #expect(advanced == [GhostGuideAdvancedPayload(stepID: "g1", clickedInside: false, x: 10, y: 10),
                             GhostGuideAdvancedPayload(stepID: "g1", clickedInside: true, x: 400, y: 310)])
        // No ghost showing: clicks send nothing.
        h.core.noteTapEvent(TapEvent(id: 3, kind: .leftDown, location: CGPoint(x: 400, y: 310), timestamp: 3))
        #expect(h.sink.messages("ghost_guide_advanced").count == 2)
        // Click edges count: the bottom-right corner is inside.
        h.deliver(#"{"id":"g2","ts":1,"type":"ghost_guide_step","payload":{"step_id":"g2","bbox":{"x":380,"y":300,"w":96,"h":36},"instruction":"Click here"}}"#)
        h.core.noteTapEvent(TapEvent(id: 4, kind: .leftDown, location: CGPoint(x: 476, y: 336), timestamp: 4))
        guard case .ghostGuideAdvanced(let last)? = h.sink.messages("ghost_guide_advanced").last?.message else { return }
        #expect(last.stepID == "g2" && last.clickedInside)
        // advance_on_click false (a type, shortcut or scroll step): clicks are not reported and the
        // ring stays (finding 20; keyboard advancing is covered in Review35Tests).
        h.deliver(#"{"id":"g3","ts":1,"type":"ghost_guide_step","payload":{"step_id":"g3","bbox":{"x":380,"y":300,"w":96,"h":36},"instruction":"Type the name","advance_on_click":false}}"#)
        h.core.noteTapEvent(TapEvent(id: 5, kind: .leftDown, location: CGPoint(x: 400, y: 310), timestamp: 5))
        #expect(h.overlay.ghost?.stepID == "g3")
        #expect(h.sink.messages("ghost_guide_advanced").count == 3)
        h.deliver(#"{"id":"t","ts":1,"type":"hud_tooltip","payload":{"x":1,"y":2,"title":"Export","markdown_body":"**hi**"}}"#)
        #expect(h.overlay.tooltip?.title == "Export")
        h.deliver(#"{"id":"c","ts":1,"type":"clear_overlay","payload":{"what":"tooltip"}}"#)
        #expect(h.overlay.tooltip == nil)
    }

    @Test("user_invoke carries a full observation, the cursor and the autopilot preference")
    func invoke() async throws {
        let h = Harness()
        h.core.autopilotAllowed = true
        await h.core.invoke(mode: .act, prompt: "export csv")
        guard case .userInvoke(let u) = h.sink.messages("user_invoke").first?.message else {
            Issue.record("no user_invoke")
            return
        }
        #expect(u.mode == .act && u.prompt == "export csv" && u.autopilot && u.cursor == IPCPoint(x: 100, y: 100))
        #expect(u.observation?.axTreeJSON != nil && u.observation?.cropB64 != nil)
        let data = try? IPCCodec.encode(h.sink.messages("user_invoke")[0])
        #expect(try MiniSchema(url: Repo.ipcSchema).validateEnvelope(data!) == [])
    }
}

@MainActor
@Suite("Overlay panels (created, never shown)")
struct PanelTests {
    @Test("FlightPathPanel and CursorHUDPanel are non-activating and click-through")
    func panelConfig() {
        let p = FlightPathPanel(appKitFrame: NSRect(x: -1512, y: 458, width: 1512, height: 982))
        #expect(p.styleMask.contains(.borderless) && p.styleMask.contains(.nonactivatingPanel))
        #expect(p.level == .screenSaver)
        #expect(p.collectionBehavior == [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary])
        #expect(p.ignoresMouseEvents && !p.hidesOnDeactivate && !p.isOpaque && !p.hasShadow && p.backgroundColor == .clear)
        #expect(!p.canBecomeKey && !p.canBecomeMain)
        #expect(!p.isVisible)

        let hud = CursorHUDPanel()
        #expect(hud.styleMask.contains(.nonactivatingPanel) && hud.ignoresMouseEvents && !hud.canBecomeKey)
        hud.setAcceptsInput(true)
        #expect(!hud.ignoresMouseEvents && hud.canBecomeKey)
        hud.setAcceptsInput(false)
        #expect(hud.ignoresMouseEvents && !hud.canBecomeKey)
        #expect(!hud.isVisible)
    }
}

@Suite("WebSocket client")
struct IPCClientTests {
    @Test("with no core running it keeps retrying and never connects or crashes")
    func reconnectsForever() async {
        // Port 9 (discard) on loopback: nothing listens, connection is refused immediately.
        let client = IPCClient(url: URL(string: "ws://127.0.0.1:9/ws")!, backoff: Backoff(initial: 0.05, maximum: 0.1),
                               handshakeTimeout: .milliseconds(500), environment: { ["HANDIWORK_API_TOKEN": UUID().uuidString] })
        await client.start()
        try? await Task.sleep(for: .milliseconds(900))
        let attempts = await client.connectAttempts
        let connected = await client.isConnected
        let sent = await client.send(Data("{}".utf8))
        await client.stop()
        #expect(attempts >= 3)
        #expect(!connected && !sent)
    }
}
