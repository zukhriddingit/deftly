import Foundation

/// A message the daemon sends to the core.
public enum OutboundMessage: Sendable, Equatable {
    case hello(HelloPayload)
    case cursorContextTick(CursorContextTickPayload)
    case userInvoke(UserInvokePayload)
    case observation(ObservationPayload)
    case executionResult(ExecutionResultPayload)
    case userConfirmPlan(UserConfirmPlanPayload)
    case recordConsent(RecordConsentPayload)
    case recordedAction(RecordedActionPayload)
    case ghostGuideAdvanced(GhostGuideAdvancedPayload)
    case error(ErrorPayload)

    public var type: String {
        switch self {
        case .hello: "hello"
        case .cursorContextTick: "cursor_context_tick"
        case .userInvoke: "user_invoke"
        case .observation: "observation"
        case .executionResult: "execution_result"
        case .userConfirmPlan: "user_confirm_plan"
        case .recordConsent: "record_consent"
        case .recordedAction: "recorded_action"
        case .ghostGuideAdvanced: "ghost_guide_advanced"
        case .error: "error"
        }
    }

    public static let allTypes = [
        "hello", "cursor_context_tick", "user_invoke", "observation",
        "execution_result", "user_confirm_plan", "recorded_action", "record_consent", "ghost_guide_advanced", "error",
    ]
}

/// A message the core sends to the daemon.
public enum InboundMessage: Sendable, Equatable {
    case hudTooltip(HUDTooltipPayload)
    case flightPathPreview(FlightPathPreviewPayload)
    case executeStep(ExecuteStepPayload)
    case ghostGuideStep(GhostGuideStepPayload)
    case cursorHaloState(CursorHaloStatePayload)
    case observeRequest(ObserveRequestPayload)
    case clearOverlay(ClearOverlayPayload)
    case recordControl(RecordControlPayload)
    case error(ErrorPayload)

    public var type: String {
        switch self {
        case .hudTooltip: "hud_tooltip"
        case .flightPathPreview: "flight_path_preview"
        case .executeStep: "execute_step"
        case .ghostGuideStep: "ghost_guide_step"
        case .cursorHaloState: "cursor_halo_state"
        case .observeRequest: "observe_request"
        case .clearOverlay: "clear_overlay"
        case .recordControl: "record_control"
        case .error: "error"
        }
    }

    public static let allTypes = [
        "hud_tooltip", "flight_path_preview", "execute_step", "ghost_guide_step",
        "cursor_halo_state", "observe_request", "clear_overlay", "record_control", "error",
    ]
}

/// A decoded inbound envelope.
public struct InboundEnvelope: Sendable, Equatable {
    public var id: String
    public var ts: Int64
    public var replyTo: String?
    public var message: InboundMessage

    public init(id: String, ts: Int64, replyTo: String?, message: InboundMessage) {
        self.id = id
        self.ts = ts
        self.replyTo = replyTo
        self.message = message
    }
}

/// An outbound envelope, ready to encode.
public struct OutboundEnvelope: Sendable, Equatable {
    public var id: String
    public var ts: Int64
    public var replyTo: String?
    public var message: OutboundMessage

    public init(id: String = UUID().uuidString.lowercased(), ts: Int64 = IPCCodec.nowMs(), replyTo: String? = nil, message: OutboundMessage) {
        self.id = id
        self.ts = ts
        self.replyTo = replyTo
        self.message = message
    }
}

public enum IPCDecodeError: Error, Sendable, Equatable, CustomStringConvertible {
    /// Not a JSON object with id/ts/type/payload.
    case malformedEnvelope(String)
    /// The envelope parsed but the type is not one the core may send.
    case unknownType(id: String, type: String)
    /// The envelope parsed but the payload does not match the type.
    case badPayload(id: String, type: String, detail: String, stringFields: [String: String])

    public var description: String {
        switch self {
        case .malformedEnvelope(let d): "malformed envelope: \(d)"
        case .unknownType(_, let t): "unknown message type '\(t)'"
        case .badPayload(_, let t, let d, _): "bad \(t) payload: \(d)"
        }
    }

    /// The id of the offending message, when it could be read.
    public var messageID: String? {
        switch self {
        case .malformedEnvelope: nil
        case .unknownType(let id, _): id
        case .badPayload(let id, _, _, _): id
        }
    }
}

public enum IPCCodec {
    public static func nowMs() -> Int64 {
        Int64((Date().timeIntervalSince1970 * 1000).rounded())
    }

    public static func makeEncoder(pretty: Bool = false) -> JSONEncoder {
        let e = JSONEncoder()
        e.outputFormatting = pretty ? [.sortedKeys, .prettyPrinted, .withoutEscapingSlashes] : [.sortedKeys, .withoutEscapingSlashes]
        return e
    }

    private struct EnvelopeOut<P: Encodable>: Encodable {
        let id: String
        let ts: Int64
        let type: String
        let replyTo: String?
        let payload: P

        enum CodingKeys: String, CodingKey {
            case id, ts, type
            case replyTo = "reply_to"
            case payload
        }

        func encode(to encoder: Encoder) throws {
            var c = encoder.container(keyedBy: CodingKeys.self)
            try c.encode(id, forKey: .id)
            try c.encode(max(0, ts), forKey: .ts)
            try c.encode(type, forKey: .type)
            try c.encode(replyTo, forKey: .replyTo)
            try c.encode(payload, forKey: .payload)
        }
    }

    public static func encode(_ env: OutboundEnvelope, pretty: Bool = false) throws -> Data {
        let enc = makeEncoder(pretty: pretty)
        func wrap<P: Encodable>(_ p: P) throws -> Data {
            try enc.encode(EnvelopeOut(id: env.id, ts: env.ts, type: env.message.type, replyTo: env.replyTo, payload: p))
        }
        switch env.message {
        case .hello(let p): return try wrap(p)
        case .cursorContextTick(let p): return try wrap(p)
        case .userInvoke(let p): return try wrap(p)
        case .observation(let p): return try wrap(p)
        case .executionResult(let p): return try wrap(p)
        case .userConfirmPlan(let p): return try wrap(p)
        case .recordConsent(let p): return try wrap(p)
        case .recordedAction(let p): return try wrap(p)
        case .ghostGuideAdvanced(let p): return try wrap(p)
        case .error(let p): return try wrap(p)
        }
    }

    private struct Header: Decodable {
        let id: String
        let ts: Int64?
        let type: String
        let replyTo: String?

        enum CodingKeys: String, CodingKey {
            case id, ts, type
            case replyTo = "reply_to"
        }
    }

    private struct PayloadOnly<P: Decodable>: Decodable {
        let payload: P
    }

    public static func decodeInbound(_ data: Data) throws(IPCDecodeError) -> InboundEnvelope {
        let dec = JSONDecoder()
        let header: Header
        do {
            header = try dec.decode(Header.self, from: data)
        } catch {
            throw .malformedEnvelope(String(describing: error).prefix(200).description)
        }
        func payload<P: Decodable>(_: P.Type) throws(IPCDecodeError) -> P {
            do {
                return try dec.decode(PayloadOnly<P>.self, from: data).payload
            } catch {
                // Keep the payload's string fields so a bad execute_step can still be
                // answered with an execution_result for its plan_id / step_id.
                var strings: [String: String] = [:]
                if let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                   let p = obj["payload"] as? [String: Any] {
                    for (k, v) in p { if let s = v as? String { strings[k] = s } }
                }
                throw .badPayload(id: header.id, type: header.type, detail: describe(error), stringFields: strings)
            }
        }
        let msg: InboundMessage
        switch header.type {
        case "hud_tooltip": msg = .hudTooltip(try payload(HUDTooltipPayload.self))
        case "flight_path_preview": msg = .flightPathPreview(try payload(FlightPathPreviewPayload.self))
        case "execute_step": msg = .executeStep(try payload(ExecuteStepPayload.self))
        case "ghost_guide_step": msg = .ghostGuideStep(try payload(GhostGuideStepPayload.self))
        case "cursor_halo_state": msg = .cursorHaloState(try payload(CursorHaloStatePayload.self))
        case "observe_request": msg = .observeRequest(try payload(ObserveRequestPayload.self))
        case "clear_overlay": msg = .clearOverlay(try payload(ClearOverlayPayload.self))
        case "record_control": msg = .recordControl(try payload(RecordControlPayload.self))
        case "error": msg = .error(try payload(ErrorPayload.self))
        default: throw .unknownType(id: header.id, type: header.type)
        }
        return InboundEnvelope(id: header.id, ts: header.ts ?? 0, replyTo: header.replyTo, message: msg)
    }

    static func describe(_ error: Error) -> String {
        switch error {
        case DecodingError.dataCorrupted(let ctx):
            return "\(path(ctx.codingPath)): \(ctx.debugDescription)"
        case DecodingError.keyNotFound(let key, let ctx):
            return "\(path(ctx.codingPath + [key])): missing"
        case DecodingError.typeMismatch(_, let ctx):
            return "\(path(ctx.codingPath)): \(ctx.debugDescription)"
        case DecodingError.valueNotFound(_, let ctx):
            return "\(path(ctx.codingPath)): null not allowed"
        default:
            return String(describing: error)
        }
    }

    private static func path(_ keys: [CodingKey]) -> String {
        keys.map { $0.intValue.map { "[\($0)]" } ?? $0.stringValue }.joined(separator: ".")
    }
}
