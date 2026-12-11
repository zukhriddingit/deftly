import Foundation

public enum ActionType: String, Codable, Sendable, CaseIterable {
    case click
    case doubleClick = "double_click"
    case rightClick = "right_click"
    case type
    case hotkey
    case scroll

    /// Actions whose x, y are a screen target the cursor glides to.
    public var usesPointer: Bool {
        switch self {
        case .click, .doubleClick, .rightClick, .scroll: true
        case .type, .hotkey: false
        }
    }
}

public enum RiskLevel: String, Codable, Sendable, CaseIterable, Comparable {
    case safe
    case caution
    case destructive

    private var rank: Int {
        switch self {
        case .safe: 0
        case .caution: 1
        case .destructive: 2
        }
    }

    public static func < (lhs: RiskLevel, rhs: RiskLevel) -> Bool { lhs.rank < rhs.rank }
}

public enum Modifier: String, Codable, Sendable, CaseIterable, Hashable {
    case cmd
    case shift
    case alt
    case ctrl
    case fn

    /// Canonical order used whenever a modifier list is emitted.
    public static func ordered(_ set: Set<Modifier>) -> [Modifier] {
        allCases.filter { set.contains($0) }
    }
}

public enum HaloState: String, Codable, Sendable, CaseIterable {
    case idle
    case frustrated
    case thinking
    case compiledReady = "compiled_ready"
    case executing
    case healing
}

public enum InvokeMode: String, Codable, Sendable, CaseIterable {
    case explain
    case guide
    case act
    case recordStart = "record_start"
    case recordStop = "record_stop"
}

public enum ExecutionErrorCode: String, Codable, Sendable, CaseIterable {
    case userAbort = "USER_ABORT"
    case timeout = "TIMEOUT"
    case actuationFailed = "ACTUATION_FAILED"
    case notTrusted = "NOT_TRUSTED"
    case destructiveNotConfirmed = "DESTRUCTIVE_NOT_CONFIRMED"
    case badRequest = "BAD_REQUEST"
}

public enum ConfirmReason: String, Codable, Sendable, CaseIterable {
    case space
    case esc
    case focusChanged = "focus_changed"
    case mouseJiggle = "mouse_jiggle"
    case autopilot
    case timeout
    /// A preview still waiting when a newer `flight_path_preview` arrived.
    case superseded
    /// A preview removed by `clear_overlay` while still waiting.
    case cleared
}

public enum PlanSource: String, Codable, Sendable, CaseIterable {
    case compiledSkill = "compiled_skill"
    case hybridVLM = "hybrid_vlm"
}

public enum ObserveInclude: String, Codable, Sendable, CaseIterable, Hashable {
    case axTree = "ax_tree"
    case window
    case crop
}

public enum ClearTarget: String, Codable, Sendable, CaseIterable {
    case all
    case flightPath = "flight_path"
    case ghostGuide = "ghost_guide"
    case tooltip
}

public enum RecordCommand: String, Codable, Sendable, CaseIterable {
    case start
    case stop
}

public enum ImageMediaType: String, Codable, Sendable {
    case jpeg = "image/jpeg"
    case png = "image/png"
    case webp = "image/webp"
}
