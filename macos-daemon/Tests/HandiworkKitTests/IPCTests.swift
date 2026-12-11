import Foundation
@testable import HandiworkKit
import Testing

@Suite("IPC contract")
struct IPCTests {
    static func examples() throws -> [(direction: String, envelope: [String: Any], data: Data)] {
        let arr = try Repo.json(Repo.ipcExamples) as! [[String: Any]]
        return try arr.map { ex in
            let env = ex["envelope"] as! [String: Any]
            return (ex["direction"] as! String, env, try JSONSerialization.data(withJSONObject: env))
        }
    }

    @Test("every python_to_swift (and either) example decodes into its typed model")
    func decodesEveryInboundExample() throws {
        let inbound = try Self.examples().filter { $0.direction != "swift_to_python" }
        #expect(inbound.count >= 10)
        var seen = Set<String>()
        for ex in inbound {
            let env = try IPCCodec.decodeInbound(ex.data)
            #expect(env.message.type == ex.envelope["type"] as? String)
            #expect(env.id == ex.envelope["id"] as? String)
            seen.insert(env.message.type)
        }
        #expect(seen == Set(InboundMessage.allTypes))
    }

    @Test("execute_step without optional fields gets the documented defaults")
    func executeStepDefaults() throws {
        let ex = try Self.examples().first { ($0.envelope["id"] as? String) == "0b6f1c1e-000b-4000-8000-00000000000b" }!
        guard case .executeStep(let s) = try IPCCodec.decodeInbound(ex.data).message else {
            Issue.record("not an execute_step")
            return
        }
        #expect(s.action == .hotkey)
        #expect(s.key == "s")
        #expect(s.modifiers == [.cmd, .shift])
        #expect(s.x == nil && s.y == nil && s.text == nil && s.dx == nil && s.dy == nil)
        #expect(s.riskLevel == .caution)
        #expect(s.confirmed == false)

        let bare = #"{"id":"x","ts":1,"type":"execute_step","payload":{"plan_id":"p","step_id":"s","action":"type","text":"hi"}}"#
        guard case .executeStep(let b) = try IPCCodec.decodeInbound(Data(bare.utf8)).message else {
            Issue.record("not an execute_step")
            return
        }
        #expect(b.riskLevel == .safe && b.confirmed == false && b.modifiers.isEmpty)
    }

    @Test("decoded inbound examples carry the fixture's values")
    func inboundValues() throws {
        let all = try Self.examples()
        func decode(_ id: String) throws -> InboundMessage {
            try IPCCodec.decodeInbound(all.first { ($0.envelope["id"] as? String) == id }!.data).message
        }
        guard case .flightPathPreview(let p) = try decode("0b6f1c1e-0009-4000-8000-000000000009") else { Issue.record("preview"); return }
        #expect(p.planID == "plan-7f3a" && p.source == .compiledSkill && p.estimatedMs == 280 && !p.autoConfirm)
        #expect(p.steps.count == 3 && p.steps[2].x == nil && p.steps[2].bbox == nil && p.steps[0].bbox == IPCRect(x: 380, y: 300, w: 96, h: 36))
        guard case .observeRequest(let o) = try decode("0b6f1c1e-000d-4000-8000-00000000000d") else { Issue.record("observe"); return }
        #expect(o.includeSet == [.axTree, .window] && o.maxDepth == 12 && o.maxNodes == 400)
        guard case .cursorHaloState(let h) = try decode("0b6f1c1e-000e-4000-8000-00000000000e") else { Issue.record("halo"); return }
        #expect(h.state == .healing)
        guard case .error(let e) = try decode("0b6f1c1e-0011-4000-8000-000000000011") else { Issue.record("error"); return }
        #expect(e.code == "BAD_REQUEST")
    }

    @Test("empty observe_request and clear_overlay payloads use schema defaults")
    func emptyPayloadDefaults() throws {
        guard case .observeRequest(let o) = try IPCCodec.decodeInbound(Data(#"{"id":"a","ts":1,"type":"observe_request","payload":{}}"#.utf8)).message
        else { Issue.record("observe"); return }
        #expect(o.includeSet == [.axTree, .window, .crop] && o.maxDepth == 40 && o.maxNodes == 600)
        guard case .clearOverlay(let c) = try IPCCodec.decodeInbound(Data(#"{"id":"b","ts":1,"type":"clear_overlay","payload":{}}"#.utf8)).message
        else { Issue.record("clear"); return }
        #expect(c.what == .all)
    }

    @Test("bad inbound messages are classified, not crashed on")
    func badInbound() {
        #expect(throws: IPCDecodeError.self) { try IPCCodec.decodeInbound(Data("not json".utf8)) }
        do {
            _ = try IPCCodec.decodeInbound(Data(#"{"id":"u","ts":1,"type":"teleport","payload":{}}"#.utf8))
            Issue.record("should throw")
        } catch {
            #expect(error == .unknownType(id: "u", type: "teleport"))
        }
        do {
            _ = try IPCCodec.decodeInbound(Data(#"{"id":"d","ts":1,"type":"execute_step","payload":{"plan_id":"p","step_id":"s","action":"drag"}}"#.utf8))
            Issue.record("should throw")
        } catch {
            guard case .badPayload(let id, let type, _, let fields) = error else { Issue.record("wrong error \(error)"); return }
            #expect(id == "d" && type == "execute_step" && fields["plan_id"] == "p" && fields["step_id"] == "s")
        }
    }

    @Test("every swift_to_python example round-trips through the typed model")
    func outboundRoundTrip() throws {
        let schema = try MiniSchema(url: Repo.ipcSchema)
        for ex in try Self.examples().filter({ $0.direction == "swift_to_python" }) {
            let type = ex.envelope["type"] as! String
            let payloadData = try JSONSerialization.data(withJSONObject: ex.envelope["payload"]!)
            let dec = JSONDecoder()
            let message: OutboundMessage
            switch type {
            case "hello": message = .hello(try dec.decode(HelloPayload.self, from: payloadData))
            case "cursor_context_tick": message = .cursorContextTick(try dec.decode(CursorContextTickPayload.self, from: payloadData))
            case "user_invoke": message = .userInvoke(try dec.decode(UserInvokePayload.self, from: payloadData))
            case "observation": message = .observation(try dec.decode(ObservationPayload.self, from: payloadData))
            case "execution_result": message = .executionResult(try dec.decode(ExecutionResultPayload.self, from: payloadData))
            case "user_confirm_plan": message = .userConfirmPlan(try dec.decode(UserConfirmPlanPayload.self, from: payloadData))
            case "record_consent": message = .recordConsent(try dec.decode(RecordConsentPayload.self, from: payloadData))
            case "recorded_action": message = .recordedAction(try dec.decode(RecordedActionPayload.self, from: payloadData))
            case "ghost_guide_advanced": message = .ghostGuideAdvanced(try dec.decode(GhostGuideAdvancedPayload.self, from: payloadData))
            default:
                Issue.record("unexpected swift_to_python type \(type)")
                continue
            }
            let env = OutboundEnvelope(id: ex.envelope["id"] as! String, ts: (ex.envelope["ts"] as! NSNumber).int64Value,
                                       replyTo: ex.envelope["reply_to"] as? String, message: message)
            let data = try IPCCodec.encode(env)
            #expect(try schema.validateEnvelope(data) == [], "\(type) re-encoded is invalid")
            let reencoded = stripNulls(try JSONSerialization.jsonObject(with: data)) as! NSDictionary
            let original = stripNulls(ex.envelope) as! NSDictionary
            #expect(reencoded == original, "\(type) changed in the round trip")
        }
    }

    @Test("every outgoing message from the fixture factory validates against ipc.schema.json")
    func factoryEnvelopesValidate() throws {
        let schema = try MiniSchema(url: Repo.ipcSchema)
        let envs = FixtureFactory.envelopes()
        #expect(Set(envs.map { $0.envelope.message.type }) == Set(OutboundMessage.allTypes))
        for (name, env) in envs {
            let errors = try schema.validateEnvelope(try IPCCodec.encode(env))
            #expect(errors == [], "\(name): \(errors)")
        }
    }

    @Test("encoded payloads use exactly the schema's key names")
    func exactKeyNames() throws {
        let schema = try MiniSchema(url: Repo.ipcSchema)
        let defs = ["hello": "hello", "cursor_context_tick": "cursor_context_tick", "user_invoke": "user_invoke",
                    "observation": "observation", "execution_result": "execution_result",
                    "user_confirm_plan": "user_confirm_plan", "recorded_action": "recorded_action",
                    "record_consent": "record_consent", "ghost_guide_advanced": "ghost_guide_advanced", "error": "error"]
        for (name, env) in FixtureFactory.envelopes() where defs[name] != nil {
            let obj = try JSONSerialization.jsonObject(with: try IPCCodec.encode(env)) as! [String: Any]
            #expect(Set(obj.keys) == ["id", "ts", "type", "reply_to", "payload"])
            let payload = obj["payload"] as! [String: Any]
            let props = Set((schema.def(defs[name]!)["properties"] as! [String: Any]).keys)
            // Every key we write is a schema key, and only image_media_type / reason may be omitted.
            #expect(Set(payload.keys).isSubset(of: props), "\(name) has extra keys \(Set(payload.keys).subtracting(props))")
            #expect(props.subtracting(payload.keys).isSubset(of: ["image_media_type", "reason"]), "\(name) is missing \(props.subtracting(payload.keys))")
        }
    }

    @Test("nullable fields are written as null, non-nullable optional fields are omitted")
    func nullHandling() throws {
        let node = AXNode(role: "AXButton")
        let obj = try JSONSerialization.jsonObject(with: try JSONEncoder().encode(node)) as! [String: Any]
        #expect(obj["title"] is NSNull && obj["frame"] is NSNull)
        #expect(obj["idx"] == nil && obj["enabled"] == nil && obj["actions"] == nil)

        let r = ExecutionResultPayload(planID: "p", stepID: "s", ok: true, errorCode: nil, postAXHash: nil, elapsedMs: .nan)
        let ro = try JSONSerialization.jsonObject(with: try JSONEncoder().encode(r)) as! [String: Any]
        #expect(ro["error_code"] is NSNull && ro["post_ax_hash"] is NSNull && (ro["elapsed_ms"] as? Double) == 0)

        let c = UserConfirmPlanPayload(planID: "p", approved: false, reason: nil)
        let co = try JSONSerialization.jsonObject(with: try JSONEncoder().encode(c)) as! [String: Any]
        #expect(co["reason"] == nil)

        let o = ObservationPayload(bundleID: "b", screenScale: 1, cursor: IPCPoint(x: -5, y: 3))
        let oo = try JSONSerialization.jsonObject(with: try JSONEncoder().encode(o)) as! [String: Any]
        #expect(oo["image_media_type"] == nil && oo["ax_tree_json"] is NSNull && oo["window_b64"] is NSNull)
    }

    @Test("cursor tick clamps the score and caps ancestors at 5, without tree bookkeeping")
    func tickSanitizing() throws {
        let anc = (0..<8).map { AXNode(idx: $0, parent: $0 - 1, depth: $0, role: "AXGroup") }
        let t = CursorContextTickPayload(x: 1, y: 2, bundleID: "b", appName: nil, windowTitle: nil,
                                         axNodeUnderCursor: AXNode(idx: 3, parent: 1, depth: 2, role: "AXButton"),
                                         axAncestors: anc, frustrationScore: 1.7)
        let env = OutboundEnvelope(message: .cursorContextTick(t))
        let errors = try MiniSchema(url: Repo.ipcSchema).validateEnvelope(try IPCCodec.encode(env))
        #expect(errors == [])
        let obj = try JSONSerialization.jsonObject(with: try IPCCodec.encode(env)) as! [String: Any]
        let p = obj["payload"] as! [String: Any]
        #expect((p["ax_ancestors"] as! [Any]).count == 5)
        #expect((p["frustration_score"] as! Double) == 1)
        #expect((p["ax_node_under_cursor"] as! [String: Any])["idx"] == nil)
    }

    @Test("HANDIWORK_WS_URL overrides the default URL")
    func wsURL() {
        #expect(IPCClient.urlFromEnvironment([:]).absoluteString == "ws://127.0.0.1:18420/ws")
        #expect(IPCClient.urlFromEnvironment(["HANDIWORK_WS_URL": "ws://127.0.0.1:9999/ws"]).absoluteString == "ws://127.0.0.1:9999/ws")
        #expect(IPCClient.urlFromEnvironment(["HANDIWORK_WS_URL": "not a url"]).absoluteString == "ws://127.0.0.1:18420/ws")
    }
}
