import CoreGraphics
import Foundation

public struct HotkeyChord: Equatable, Sendable {
    public let keyCode: CGKeyCode
    public let modifiers: Set<Modifier>

    public var label: String {
        let symbols: [(Modifier, String)] = [(.ctrl, "⌃"), (.alt, "⌥"), (.shift, "⇧"), (.cmd, "⌘")]
        let prefix = symbols.filter { modifiers.contains($0.0) }.map(\.1).joined()
        let name = KeyCodes.canonicalName[keyCode]?.capitalized ?? KeyCodes.characterForCode[keyCode]?.uppercased() ?? ""
        return prefix + name
    }

    static func parse(_ value: String) -> Self? {
        let parts = value.lowercased().components(separatedBy: "+").map { $0.trimmingCharacters(in: .whitespaces) }
        guard let last = parts.last, let code = KeyCodes.virtualKey(for: last) else { return nil }
        var modifiers = Set<Modifier>()
        for part in parts.dropLast() {
            guard let modifier = Modifier(rawValue: part), modifier != .fn,
                  modifiers.insert(modifier).inserted else { return nil }
        }
        // Bare Space and Escape belong exclusively to an active plan.
        guard !modifiers.isEmpty || (code != KeyCodes.escape && code != KeyCodes.named["space"]) else { return nil }
        return Self(keyCode: code, modifiers: modifiers)
    }
}

public struct HotkeySettings: Sendable {
    public var prompt: HotkeyChord?
    public var record: HotkeyChord?
    public let doubleTapOption: Bool
    public let invalidVariables: [String]

    public init(environment: [String: String] = [:]) {
        var invalid: [String] = []
        func chord(_ name: String, fallback: HotkeyChord) -> HotkeyChord? {
            guard let raw = environment[name] else { return fallback }
            if raw.trimmingCharacters(in: .whitespaces).lowercased() == "none" { return nil }
            if let parsed = HotkeyChord.parse(raw) { return parsed }
            invalid.append(name)
            return fallback
        }
        prompt = chord("HANDIWORK_PROMPT_HOTKEY", fallback: HotkeyChord(keyCode: 0x31, modifiers: [.ctrl, .alt]))
        record = chord("HANDIWORK_RECORD_HOTKEY", fallback: HotkeyChord(keyCode: KeyCodes.r, modifiers: [.alt, .shift]))
        doubleTapOption = environment["HANDIWORK_DOUBLE_TAP_OPTION"] == "1"
        invalidVariables = invalid
    }

    public static func fromEnvironment() -> Self {
        let settings = Self(environment: ProcessInfo.processInfo.environment)
        for variable in settings.invalidVariables { HandiworkLog.error("Invalid \(variable), using default hotkey") }
        return settings
    }
}
