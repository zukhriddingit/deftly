import CoreGraphics
import Foundation

/// macOS virtual key codes (US ANSI layout positions) and the key names used on the wire.
public enum KeyCodes {
    public static let named: [String: CGKeyCode] = [
        "return": 0x24, "enter": 0x24, "tab": 0x30, "space": 0x31, "delete": 0x33, "backspace": 0x33,
        "escape": 0x35, "esc": 0x35, "forward_delete": 0x75, "home": 0x73, "end": 0x77,
        "page_up": 0x74, "page_down": 0x79,
        "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
        "f1": 0x7A, "f2": 0x78, "f3": 0x63, "f4": 0x76, "f5": 0x60, "f6": 0x61,
        "f7": 0x62, "f8": 0x64, "f9": 0x65, "f10": 0x6D, "f11": 0x67, "f12": 0x6F,
    ]

    /// Canonical name for each named key code (the first name in the wire vocabulary).
    public static let canonicalName: [CGKeyCode: String] = [
        0x24: "return", 0x30: "tab", 0x31: "space", 0x33: "delete", 0x35: "escape",
        0x75: "forward_delete", 0x73: "home", 0x77: "end", 0x74: "page_up", 0x79: "page_down",
        0x7B: "left", 0x7C: "right", 0x7D: "down", 0x7E: "up",
        0x7A: "f1", 0x78: "f2", 0x63: "f3", 0x76: "f4", 0x60: "f5", 0x61: "f6",
        0x62: "f7", 0x64: "f8", 0x65: "f9", 0x6D: "f10", 0x67: "f11", 0x6F: "f12",
    ]

    public static let characters: [Character: CGKeyCode] = [
        "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07,
        "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10,
        "t": 0x11, "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17, "=": 0x18,
        "9": 0x19, "7": 0x1A, "-": 0x1B, "8": 0x1C, "0": 0x1D, "]": 0x1E, "o": 0x1F, "u": 0x20,
        "[": 0x21, "i": 0x22, "p": 0x23, "l": 0x25, "j": 0x26, "'": 0x27, "k": 0x28, ";": 0x29,
        "\\": 0x2A, ",": 0x2B, "/": 0x2C, "n": 0x2D, "m": 0x2E, ".": 0x2F, "`": 0x32, " ": 0x31,
    ]

    public static let characterForCode: [CGKeyCode: Character] = {
        var out: [CGKeyCode: Character] = [:]
        for (ch, code) in characters where ch != " " { out[code] = ch }
        return out
    }()

    public static let escape: CGKeyCode = 0x35
    public static let returnKey: CGKeyCode = 0x24

    /// A line feed, a carriage return, or ETX (the keypad Enter character, which AppKit binds to
    /// insertNewline: like the others) in typed text: the actuator presses Return for it.
    public static func isLineBreak(_ unit: UTF16.CodeUnit) -> Bool { unit == 0x0A || unit == 0x0D || unit == 0x03 }

    /// A control character that typed text may not carry: AppKit binds such characters to commands
    /// (ESC is cancelOperation:, DEL deleteBackward:), so posting one as text runs that command
    /// unjudged. Tab and the line breaks are typed as their keys.
    public static func isUntypable(_ unit: UTF16.CodeUnit) -> Bool {
        if unit == 0x09 || isLineBreak(unit) { return false }
        // AppKit's function-key characters (U+F700...U+F8FF: NSDeleteFunctionKey is
        // deleteForward:) run their commands too (Codex).
        return unit < 0x20 || (0x7F...0x9F).contains(unit) || (0xF700...0xF8FF).contains(unit)
    }

    /// Key spellings that are control characters (Codex: a hotkey with key "\r" was posted as that
    /// character, which Cocoa takes as insertNewline:, past both Return checks). "\r\n" is one
    /// Character in Swift.
    static let controlKeys: [String: CGKeyCode] = [
        "\r": 0x24, "\n": 0x24, "\r\n": 0x24, "\u{03}": 0x24, "\t": 0x30, "\u{1B}": 0x35,
    ]

    /// Whether a wire key presses Return, however it is spelled ("return", "Enter", "\r", "\n").
    public static func isReturn(_ key: String?) -> Bool {
        key.flatMap(virtualKey(for:)) == returnKey
    }

    /// Whether a key with these modifiers presses Return or does what it does: Ctrl+M and Ctrl+J are
    /// a carriage return and a line feed, with or without Shift, and a shell runs the command line
    /// on either (zsh and bash bind both to accept-line; Codex).
    public static func pressesReturn(_ key: String?, modifiers: [Modifier]) -> Bool {
        if isReturn(key) { return true }
        let mods = Set(modifiers)
        guard mods.contains(.ctrl), mods.isSubset(of: [.ctrl, .shift]), let key = key?.lowercased() else { return false }
        return key == "m" || key == "j"
    }

    /// Whether a wire key presses Escape ("escape", "esc", "\u{1B}").
    public static func isEscape(_ key: String?) -> Bool {
        key.flatMap(virtualKey(for:)) == escape
    }
    public static let z: CGKeyCode = 0x06
    public static let r: CGKeyCode = 0x0F

    /// Virtual key for a wire key name: a named key, a control character that stands for one, or a
    /// single character on the US layout.
    public static func virtualKey(for key: String) -> CGKeyCode? {
        if let code = controlKeys[key] { return code }
        let lower = key.lowercased()
        if let code = named[lower] { return code }
        if lower.count == 1, let ch = lower.first, let code = characters[ch] { return code }
        return nil
    }

    /// Wire name for a key code seen by the recorder.
    public static func name(for code: CGKeyCode, characters typed: String?) -> String? {
        if let n = canonicalName[code] { return n }
        if let ch = characterForCode[code] { return String(ch) }
        if let typed, typed.count == 1 { return typed.lowercased() }
        return nil
    }

    /// Key codes that never count as typed text.
    public static func isNamedKey(_ code: CGKeyCode) -> Bool {
        canonicalName[code] != nil && code != 0x31
    }

    /// The key that produces each modifier (left-hand keys), so a shortcut can press and release
    /// it as a hand does.
    public static func modifierKey(_ modifier: Modifier) -> CGKeyCode {
        switch modifier {
        case .cmd: 0x37
        case .shift: 0x38
        case .alt: 0x3A
        case .ctrl: 0x3B
        case .fn: 0x3F
        }
    }

    public static func flags(for modifiers: [Modifier]) -> CGEventFlags {
        var f: CGEventFlags = []
        for m in modifiers {
            switch m {
            case .cmd: f.insert(.maskCommand)
            case .shift: f.insert(.maskShift)
            case .alt: f.insert(.maskAlternate)
            case .ctrl: f.insert(.maskControl)
            case .fn: f.insert(.maskSecondaryFn)
            }
        }
        return f
    }

    public static func modifiers(from flags: CGEventFlags) -> [Modifier] {
        var out: [Modifier] = []
        if flags.contains(.maskCommand) { out.append(.cmd) }
        if flags.contains(.maskShift) { out.append(.shift) }
        if flags.contains(.maskAlternate) { out.append(.alt) }
        if flags.contains(.maskControl) { out.append(.ctrl) }
        if flags.contains(.maskSecondaryFn) { out.append(.fn) }
        return out
    }
}
