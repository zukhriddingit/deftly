import CoreGraphics
import Foundation

/// Text for the bottom-center plan confirmation bar.
public struct ConfirmBar: Sendable, Equatable {
    public var automatic: Bool
    public var message: String

    public static func text(for preview: FlightPathPreviewPayload, bar: ConfirmBar? = nil) -> String {
        let message = bar?.message ?? preview.notice ?? ""
        let prefix = message.isEmpty ? "" : message + ". "

        let count = preview.steps.count
        let steps = "\(count) " + (count == 1 ? "step" : "steps")
        let cancel = "  |  [ESC] Cancel"
        let destructive = preview.steps.filter { $0.riskLevel == .destructive }.count
        if destructive > 0 {
            return prefix + "[SPACE] Run \(steps), including \(destructive) that cannot be undone" + cancel
        }
        var details: [String] = []
        if let ms = preview.estimatedMs, ms.isFinite, ms >= 100 {
            details.append(String(format: "about %.1f s", locale: Locale(identifier: "en_US_POSIX"), ms / 1000))
        }
        details.append(preview.source == .compiledSkill ? "compiled" : "model")
        let automatic = bar?.automatic ?? (preview.autoConfirm && message.isEmpty)
        let action = automatic ? "Autopilot" : "[SPACE] Run"
        return prefix + "\(action) \(steps) (\(details.joined(separator: ", ")))" + cancel
    }
}

/// Which AX container the cursor is hovering, for the "aimless hovering" frustration signal.
public enum HoverContainer {
    static let containerRoles: Set<String> = [
        "AXMenuBarItem", "AXMenu", "AXMenuButton", "AXToolbar", "AXTabGroup", "AXPopUpButton",
    ]

    /// A stable key for the nearest menu/toolbar-like container at or above the hovered node.
    public static func key(node: AXNode?, ancestors: [AXNode]) -> String? {
        let chain = (node.map { [$0] } ?? []) + ancestors
        guard let c = chain.first(where: { containerRoles.contains($0.role) }) else { return nil }
        let f = c.frame.map(AXTreeHasher.rounded)
        return "\(c.role)|\(c.title ?? "")|\(f.map { "\($0.x),\($0.y)" } ?? "-")"
    }
}

/// Geometry of the flight path, computed per screen in that screen's local top-left space.
public enum FlightPathLayout {
    public struct Marker: Sendable, Equatable {
        public var stepID: String
        public var index: Int
        /// Local point the path passes through.
        public var point: CGPoint
        /// Local bbox, if the step has one.
        public var bbox: CGRect?
        public var action: ActionType
        public var label: String
        public var risk: RiskLevel
        /// True when the step has no target of its own and is drawn at the previous step's point.
        public var inherited: Bool
    }

    /// Markers for every step, in local coordinates of screen `screenIndex`, at the step's explicit
    /// x,y when given, else its box center. Steps without a target
    /// (typing, hotkeys) are anchored at the previous step's point and flagged `inherited`; a leading
    /// target-less step is anchored at `fallback` (usually the cursor) when given.
    public static func markers(for preview: FlightPathPreviewPayload, mapper: CoordinateMapper, screenIndex: Int, fallback: CGPoint? = nil) -> [Marker] {
        var out: [Marker] = []
        var last: CGPoint? = fallback
        for s in preview.steps.sorted(by: { $0.index < $1.index }) {
            // The point that will be clicked: x,y when given (an off-center word in a large text
            // area), else the box center.
            let target = s.targetPoint?.cgPoint
            guard let global = target ?? last else { continue }
            last = global
            out.append(Marker(
                stepID: s.stepID, index: s.index,
                point: mapper.localPoint(global, inScreenAt: screenIndex),
                bbox: s.bbox.map { mapper.localRect($0.cgRect, inScreenAt: screenIndex) },
                action: s.action, label: s.displayLabel, risk: s.riskLevel, inherited: target == nil
            ))
        }
        return out
    }

    static let markerRadius: CGFloat = 13

    struct Annotation {
        let center: CGPoint
        let badge: CGRect
    }

    /// Sizes include badge padding. Off-screen targets still contribute to the trajectory,
    /// but do not acquire a clamped annotation on this display.
    static func annotations(markers: [Marker], badgeSizes: [CGSize], screen: CGRect) -> [Annotation?] {
        let r = markerRadius
        func clamp(_ value: CGFloat, _ low: CGFloat, _ high: CGFloat) -> CGFloat {
            min(max(value, low), high)
        }
        func corner(_ box: CGRect) -> CGPoint {
            CGPoint(x: clamp(box.minX, screen.minX + r, screen.maxX - r),
                    y: clamp(box.minY, screen.minY + r, screen.maxY - r))
        }
        func circle(_ p: CGPoint) -> CGRect {
            CGRect(x: p.x - r, y: p.y - r, width: 2 * r, height: 2 * r)
        }

        var occupied = markers.compactMap(\.bbox)
        for m in markers where !m.inherited && screen.contains(m.point) {
            occupied.append(circle(corner(m.bbox ?? CGRect(origin: m.point, size: .zero))))
        }
        var lastBox: CGRect?
        return zip(markers, badgeSizes).map { m, size in
            let pointBox = CGRect(origin: m.point, size: .zero)
            if !m.inherited { lastBox = m.bbox ?? pointBox }
            guard screen.contains(m.point) else { return nil }
            let box = lastBox ?? pointBox
            // A target-less step has its number and badge side-by-side on the same row.
            let indent = m.inherited ? 2 * r + 4 : 0
            let width = min(screen.width - indent, size.width)
            let height = min(screen.height, max(m.inherited ? 2 * r : 0, size.height))
            let x = clamp(box.minX, screen.minX, screen.maxX - width - indent)
            let above = min(box.minY, corner(box).y - r) - height - 3
            let below = box.maxY + 5
            var rows = m.inherited ? [below] : [above, below]
            // Tight clusters may need additional rows. Only obstacle edges can start a new gap.
            rows += occupied.map { $0.maxY + 4 }.filter { $0 >= below }.sorted()
            if m.inherited { rows.append(above) }
            rows += occupied.map { $0.minY - height - 4 }.filter { $0 <= above }.sorted(by: >)
            func row(at y: CGFloat) -> CGRect {
                CGRect(x: x, y: y, width: width + indent, height: height)
            }
            let frame = rows.map(row).first { candidate in
                screen.contains(candidate) && !occupied.contains { $0.intersects(candidate) }
            } ?? row(at: clamp(rows[0], screen.minY, screen.maxY - height))
            occupied.append(frame)
            let center = m.inherited ? CGPoint(x: x + r, y: frame.midY) : corner(box)
            return Annotation(center: center, badge: CGRect(x: x + indent, y: frame.minY, width: width, height: height))
        }
    }

    /// Control points for a gentle arc from `a` to `b` (bulging to the left of the direction of travel).
    public static func curveControls(from a: CGPoint, to b: CGPoint, bend: CGFloat = 0.18) -> (CGPoint, CGPoint) {
        let dx = b.x - a.x
        let dy = b.y - a.y
        let nx = -dy * bend
        let ny = dx * bend
        return (CGPoint(x: a.x + dx / 3 + nx, y: a.y + dy / 3 + ny),
                CGPoint(x: a.x + 2 * dx / 3 + nx, y: a.y + 2 * dy / 3 + ny))
    }

    /// The screen that shows the confirmation bar: the one holding the first step with a target,
    /// else the primary screen.
    /// A plan of keyboard steps only has its bar on the pointer's display, where its chip is.
    public static func confirmBarScreen(for preview: FlightPathPreviewPayload, mapper: CoordinateMapper, cursor: CGPoint? = nil) -> Int {
        if let p = preview.steps.sorted(by: { $0.index < $1.index }).compactMap({ $0.targetPoint?.cgPoint }).first,
           let i = mapper.screenIndex(containingCG: p) {
            return i
        }
        if let cursor, let i = mapper.screenIndex(containingCG: cursor) { return i }
        return mapper.screens.firstIndex(where: \.isPrimary) ?? 0
    }
}

/// Placement of the cursor HUD pill: +24 pt right/below the anchor, kept inside the anchor's screen.
public enum HUDPlacement {
    public static let offset: CGFloat = 24
    public static let margin: CGFloat = 8

    /// Returns the HUD frame in CoreGraphics points.
    public static func frame(anchor: CGPoint, size: CGSize, screens: [CGRect]) -> CGRect {
        var r = CGRect(x: anchor.x + offset, y: anchor.y + offset, width: size.width, height: size.height)
        guard let screen = screens.first(where: { $0.contains(anchor) }) ?? screens.first else { return r }
        let bounds = screen.insetBy(dx: margin, dy: margin)
        // Flip to the other side of the cursor before clamping, so the pill never covers the target.
        if r.maxX > bounds.maxX { r.origin.x = anchor.x - offset - size.width }
        if r.maxY > bounds.maxY { r.origin.y = anchor.y - offset - size.height }
        r.origin.x = min(max(r.minX, bounds.minX), max(bounds.minX, bounds.maxX - size.width))
        r.origin.y = min(max(r.minY, bounds.minY), max(bounds.minY, bounds.maxY - size.height))
        return r
    }
}

/// When to send a `cursor_context_tick`: at most every tick (4 Hz), and only when something changed,
/// unless forced by a trigger (frustration crossing the halo threshold, a guide click).
public enum TickPolicy {
    public static let interval: TimeInterval = 0.25
    public static let heartbeat: TimeInterval = 5

    public static func shouldSend(_ new: CursorContextTickPayload, last: CursorContextTickPayload?, sinceLast: TimeInterval, forced: Bool) -> Bool {
        if forced { return true }
        guard let last else { return true }
        if sinceLast >= heartbeat { return true }
        if hypot(new.x - last.x, new.y - last.y) >= 2 { return true }
        if new.bundleID != last.bundleID || new.windowTitle != last.windowTitle { return true }
        if new.axNodeUnderCursor != last.axNodeUnderCursor { return true }
        if abs(new.frustrationScore - last.frustrationScore) >= 0.05 { return true }
        return false
    }
}

/// Whether a click lands in a ghost-guide step's box (edges included).
public enum GhostGuideHit {
    public static func isInside(_ p: CGPoint, _ bbox: IPCRect) -> Bool {
        let x = Double(p.x), y = Double(p.y)
        return x >= bbox.x && x <= bbox.x + bbox.w && y >= bbox.y && y <= bbox.y + bbox.h
    }
}

/// What the user is told when the core refuses a recording they started.
public enum RecordingRefusal {
    public static func message(for code: String) -> String {
        switch code {
        case "BUSY": return "Handiwork is busy with another task, so nothing was recorded. Start recording again when it finishes."
        default: return "The core refused to start recording (\(code)), so nothing was recorded."
        }
    }
}

/// What a physical event reports while a ghost-guide step is showing. A click step
/// (`advance_on_click: true`) reports every click, inside its box or not, and an inside click
/// clears the ring. Any other step (type, hotkey, scroll) reports only the first key press or
/// scroll after it is shown, with `clicked_inside: false`; its clicks are not reported, so a click
/// that puts the caret into the field to type in does not advance the guide.
public enum GhostGuideAdvance {
    public enum Report: Sendable, Equatable {
        case none
        case click(inside: Bool)
        case input
    }

    public static func report(for kind: TapEvent.Kind, location: CGPoint, step: GhostGuideStepPayload, inputReported: Bool) -> Report {
        switch kind {
        case .leftDown, .rightDown:
            return step.advanceOnClick ? .click(inside: GhostGuideHit.isInside(location, step.bbox)) : .none
        case .keyDown, .scroll:
            return !step.advanceOnClick && !inputReported ? .input : .none
        case .flagsChanged:
            return .none
        }
    }
}

extension PlanStep {
    /// How a step is named in the daemon's "plan awaiting Space" log line, which the benchmark's
    /// stand-in user parses: `<step_id> <action>[ key=<key>][ mods=<a+b>] '<label>'`. The modifiers
    /// let it tell Cmd+Return from a bare Return.
    public var awaitingSummary: String {
        let mods = (modifiers ?? []).map(\.rawValue).joined(separator: "+")
        return "\(stepID) \(action.rawValue)\(key.map { " key=\($0)" } ?? "")\(mods.isEmpty ? "" : " mods=\(mods)") '\(label)'"
    }
}
