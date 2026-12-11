import CoreGraphics
import Foundation
import SwiftUI

/// Colors of the overlay. One accent per agent state; red only for steps that cannot be undone.
enum OverlayPalette {
    /// The model is choosing or performing a step.
    static let indigo = Color(red: 0.48, green: 0.42, blue: 1.0)
    static let violet = Color(red: 0.74, green: 0.42, blue: 1.0)
    static let blue = Color(red: 0.30, green: 0.58, blue: 1.0)
    /// A compiled skill is replaying (no model in the loop).
    static let mint = Color(red: 0.18, green: 0.85, blue: 0.60)
    static let cyan = Color(red: 0.17, green: 0.78, blue: 0.94)
    /// A step is being repaired, or the user looks stuck.
    static let amber = Color(red: 1.0, green: 0.69, blue: 0.13)
    static let orange = Color(red: 1.0, green: 0.48, blue: 0.27)
    static let danger = Color(red: 1.0, green: 0.30, blue: 0.37)
    /// Chip and bar backgrounds: opaque enough to read over any app, light or dark.
    static let ink = Color(red: 0.08, green: 0.085, blue: 0.11)
    static let keycap = Color(red: 0.20, green: 0.21, blue: 0.25)
}

/// What Handiwork is doing, as the overlay presents it. Derived from the halo state the core sends and
/// the source of the plan on screen.
enum AgentState: Equatable {
    case thinking, acting, replaying, repairing, ready, waiting, frustrated

    static func from(halo: HaloState, source: PlanSource?) -> AgentState? {
        switch halo {
        case .thinking: return .thinking
        case .healing: return .repairing
        case .executing: return source == .compiledSkill ? .replaying : .acting
        case .compiledReady: return .ready
        case .frustrated: return .frustrated
        case .idle:
            guard let source else { return nil }
            return source == .compiledSkill ? .replaying : .waiting
        }
    }

    var color: Color {
        switch self {
        case .thinking, .acting, .waiting: OverlayPalette.indigo
        case .replaying, .ready: OverlayPalette.mint
        case .repairing, .frustrated: OverlayPalette.amber
        }
    }

    /// Colors swept around the screen-edge glow.
    var gradient: [Color] {
        switch self {
        case .thinking, .acting, .waiting:
            [OverlayPalette.indigo, OverlayPalette.violet, OverlayPalette.blue, OverlayPalette.indigo]
        case .replaying, .ready:
            [OverlayPalette.mint, OverlayPalette.cyan, OverlayPalette.mint]
        case .repairing, .frustrated:
            [OverlayPalette.amber, OverlayPalette.orange, OverlayPalette.amber]
        }
    }

    /// Words on the tag that rides with the pointer. Frustration shows no tag (never nag the user).
    var tagText: String? {
        switch self {
        case .thinking: "Thinking"
        case .acting: "Acting"
        case .replaying: "Replaying · no AI"
        case .repairing: "Repairing a step"
        case .ready: "Skill ready"
        case .waiting: "Plan ready"
        case .frustrated: nil
        }
    }

    /// Thinking and repairing breathe; the others hold still.
    var breathes: Bool { self == .thinking || self == .repairing }

    /// Whether the screen-edge glow says "the agent is in control".
    var showsEdge: Bool { self != .frustrated }
}

/// Sentence-case wording for a step: `Click “CSV”`, `Type “q3_report”`, `Press ⌘S`.
enum StepWording {
    static let maxLabel = 30

    static func chip(for step: PlanStep) -> String {
        let label = quoted(step.label)
        switch step.action {
        case .click: return "Click \(label)"
        case .doubleClick: return "Double-click \(label)"
        case .rightClick: return "Right-click \(label)"
        case .scroll: return "Scroll \(step.label.isEmpty ? "" : label)".trimmingCharacters(in: .whitespaces)
        case .type:
            guard let text = step.text, !text.isEmpty else { return "Type into \(label)" }
            return typing(text)
        case .hotkey:
            let keys = keySymbols(step)
            return keys.isEmpty ? "Press \(label)" : "Press \(keys)"
        }
    }

    /// Typed text with each line break shown as the Return it presses, in the order they happen
    /// (Codex: `Type “first second”, then ↩` hid that the first Return may send "first" alone). A
    /// long text keeps every Return marker; only the words are shortened.
    static func typing(_ text: String) -> String {
        // "\r\n" is one Character, so each Return counts once.
        let isBreak: (Character) -> Bool = { ["\n", "\r", "\r\n", "\u{03}"].contains($0) }
        guard text.contains(where: isBreak) else { return "Type \(quoted(text))" }
        let parts = text.split(omittingEmptySubsequences: false, whereSeparator: isBreak).map(String.init)
        let returns = parts.count - 1
        let words = parts.filter { !$0.trimmingCharacters(in: .whitespaces).isEmpty }
        if words.isEmpty { return returns == 1 ? "Press ↩" : "Press ↩ ×\(returns)" }
        guard parts.count <= 4 else {
            // Many lines: the first words, then how many Returns in all.
            return "Type \(quoted(words[0], max: 16))… with ↩ ×\(returns)"
        }
        let budget = max(8, maxLabel / max(1, words.count))
        var out: [String] = []
        for (i, part) in parts.enumerated() {
            if !part.trimmingCharacters(in: .whitespaces).isEmpty { out.append(quoted(part, max: budget)) }
            if i < parts.count - 1 { out.append("↩") }
        }
        return "Type " + out.joined(separator: " ")
    }

    static func quoted(_ s: String, max limit: Int) -> String {
        let trimmed = s.trimmingCharacters(in: .whitespaces)
        let short = trimmed.count > limit ? String(trimmed.prefix(limit - 1)) + "…" : trimmed
        return "“\(short)”"
    }

    static func quoted(_ s: String) -> String {
        let trimmed = s.trimmingCharacters(in: .whitespacesAndNewlines)
        let short = trimmed.count > maxLabel ? String(trimmed.prefix(maxLabel - 1)) + "…" : trimmed
        return "“\(short)”"
    }

    static func keySymbols(_ step: PlanStep) -> String {
        let order: [Modifier] = [.ctrl, .alt, .shift, .cmd]
        let mods = Set(step.modifiers ?? [])
        let symbols = order.filter(mods.contains).map { m -> String in
            switch m {
            case .ctrl: "⌃"
            case .alt: "⌥"
            case .shift: "⇧"
            case .cmd: "⌘"
            case .fn: "fn "
            }
        }.joined()
        guard let key = step.key, !key.isEmpty else { return symbols }
        let named: [String: String] = [
            "return": "↩", "enter": "↩", "escape": "esc", "esc": "esc", "tab": "⇥", "space": "space",
            "delete": "⌫", "backspace": "⌫", "up": "↑", "down": "↓", "left": "←", "right": "→",
        ]
        // A key spelled as a control character shows as the key it presses ("\r" is ↩).
        let shown = KeyCodes.isReturn(key) ? "↩" : KeyCodes.isEscape(key) ? "esc" : key == "\t" ? "⇥" : nil
        return symbols + (shown ?? named[key.lowercased()] ?? key.uppercased())
    }
}

/// Where to put a step's label chip: next to its control, never on top of any control the plan
/// touches or another chip, and preferably below or to the right so the form labels that usually sit
/// above a field stay readable.
enum ChipPlacement {
    static let gap: CGFloat = 6

    static func place(size: CGSize, target: CGRect, obstacles: [CGRect], screen: CGRect) -> CGRect? {
        let w = size.width, h = size.height
        let candidates = [
            CGRect(x: target.minX, y: target.maxY + gap, width: w, height: h),  // below, left-aligned
            CGRect(x: target.maxX + gap, y: target.midY - h / 2, width: w, height: h),  // right
            CGRect(x: target.maxX - w, y: target.maxY + gap, width: w, height: h),  // below, right-aligned
            CGRect(x: target.minX - gap - w, y: target.midY - h / 2, width: w, height: h),  // left
            CGRect(x: target.minX, y: target.minY - gap - h, width: w, height: h),  // above
        ]
        let blocked = obstacles + [target]
        for c in candidates {
            let fitted = clamp(c, into: screen)
            if fitted.width < w || fitted.height < h { continue }
            if blocked.contains(where: { $0.insetBy(dx: -2, dy: -2).intersects(fitted) }) { continue }
            return fitted
        }
        return nil
    }

    /// Shifts a rect inside `screen` (with a small margin) without resizing it, when it fits.
    static func clamp(_ r: CGRect, into screen: CGRect, margin: CGFloat = 4) -> CGRect {
        let bounds = screen.insetBy(dx: margin, dy: margin)
        guard r.width <= bounds.width, r.height <= bounds.height else { return .zero }
        let x = min(max(r.minX, bounds.minX), bounds.maxX - r.width)
        let y = min(max(r.minY, bounds.minY), bounds.maxY - r.height)
        return CGRect(x: x, y: y, width: r.width, height: r.height)
    }
}

/// Where the pointer's tag sits: below-right of the arrow, flipped near screen edges.
enum TagPlacement {
    static let offset = CGSize(width: 18, height: 20)

    /// The first of below-right, above-right, below-left and above-left of the pointer that stays on
    /// screen and clear of `avoiding` (chips and targets); else below-right, flipped at the edges.
    static func frame(pointer: CGPoint, size: CGSize, screen: CGRect, avoiding: [CGRect] = []) -> CGRect {
        let w = size.width, h = size.height, dx = offset.width, dy = offset.height
        let candidates = [
            CGRect(x: pointer.x + dx, y: pointer.y + dy, width: w, height: h),
            CGRect(x: pointer.x + dx, y: pointer.y - dy - h, width: w, height: h),
            CGRect(x: pointer.x - dx - w, y: pointer.y + dy, width: w, height: h),
            CGRect(x: pointer.x - dx - w, y: pointer.y - dy - h, width: w, height: h),
        ]
        let margin = screen.insetBy(dx: 6, dy: 6)
        if let free = candidates.first(where: { c in margin.contains(c) && !avoiding.contains { $0.intersects(c) } }) {
            return free
        }
        var r = candidates[0]
        if r.maxX > screen.maxX - 6 { r.origin.x = pointer.x - dx - w }
        if r.maxY > screen.maxY - 6 { r.origin.y = pointer.y - dy - h }
        return ChipPlacement.clamp(r, into: screen)
    }
}

/// A click ripple drawn where a step acts.
public struct ClickPulse: Sendable, Equatable {
    public var point: CGPoint  // CoreGraphics global points
    public var start: Date
    public var replay: Bool
    public var destructive: Bool

    static let duration: TimeInterval = 0.55

    func progress(at now: Date) -> Double? {
        let p = now.timeIntervalSince(start) / Self.duration
        return (0...1).contains(p) ? p : nil
    }
}
