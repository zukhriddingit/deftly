import CoreGraphics
import Foundation

/// A physical input event as seen by Handiwork's passive event tap, in plain Sendable form.
public struct TapEvent: Sendable, Equatable {
    public enum Kind: Sendable, Equatable {
        case leftDown
        case rightDown
        case keyDown
        case scroll
        case flagsChanged
    }

    /// Monotonic id assigned by whoever owns the tap.
    public var id: Int
    public var kind: Kind
    /// CoreGraphics global points.
    public var location: CGPoint
    public var keyCode: CGKeyCode
    public var characters: String?
    public var modifiers: [Modifier]
    public var clickState: Int
    /// Points; positive `scrollDY` means the content scrolled down (towards the end).
    public var scrollDX: Double
    public var scrollDY: Double
    /// True for events Handiwork posted itself.
    public var isSynthetic: Bool
    /// Seconds, monotonic.
    public var timestamp: TimeInterval

    public init(
        id: Int, kind: Kind, location: CGPoint = .zero, keyCode: CGKeyCode = 0, characters: String? = nil,
        modifiers: [Modifier] = [], clickState: Int = 1, scrollDX: Double = 0, scrollDY: Double = 0,
        isSynthetic: Bool = false, timestamp: TimeInterval
    ) {
        self.id = id
        self.kind = kind
        self.location = location
        self.keyCode = keyCode
        self.characters = characters
        self.modifiers = modifiers
        self.clickState = clickState
        self.scrollDX = scrollDX
        self.scrollDY = scrollDY
        self.isSynthetic = isSynthetic
        self.timestamp = timestamp
    }

    public var isUndo: Bool {
        kind == .keyDown && keyCode == KeyCodes.z && modifiers.contains(.cmd) && !modifiers.contains(.shift)
    }

    func matches(_ chord: HotkeyChord?) -> Bool {
        guard kind == .keyDown, let chord, keyCode == chord.keyCode else { return false }
        return Set(modifiers).subtracting([.fn]) == chord.modifiers
    }
}

/// Watch-Once recording logic: turns tap events into `recorded_action` drafts. Pure.
///
/// - Consecutive typed characters merge into one `type` action; Backspace edits the pending text.
/// - A click is held for the double-click interval so a second press becomes one `double_click`.
/// - Consecutive scroll events at the same place merge into one `scroll` with summed deltas.
/// - Seq numbers are assigned when an action is finalized, so they are emitted in order.
public struct RecorderCore: Sendable {
    public struct Draft: Sendable, Equatable {
        public var seq: Int
        public var actionType: ActionType
        public var x: Double?
        public var y: Double?
        public var key: String?
        public var text: String?
        public var modifiers: [Modifier]
        public var dx: Double?
        public var dy: Double?
        /// Id of the tap event whose context (AX element, crop, window) describes this action.
        public var contextEventID: Int
        var lastAt: TimeInterval
    }

    public enum Capture: Sendable, Equatable {
        /// Capture the element under this point and an anchor crop around it, for a click: the
        /// element is bound to the control clicked (RecordedTarget).
        case pointer(CGPoint)
        /// The same for a scroll, whose element stays as reported: a scroll operates no control.
        case scroll(CGPoint)
        /// Typed text belongs to the focused element.
        case focused
        /// A shortcut applies to the window. Keep its focus for the recorded selector.
        case hotkey
    }

    public struct Output: Sendable, Equatable {
        public var finalized: [Draft] = []
        /// Context the caller should capture right now for the event just handled.
        public var capture: Capture?
    }

    public var doubleClickInterval: TimeInterval
    public var scrollMergeGap: TimeInterval = 0.6
    public var doubleClickSlop: CGFloat = 6
    public var scrollSlop: CGFloat = 40

    public private(set) var isRecording = false
    private var nextSeq = 0
    private var pending: Draft?
    private var lastDoubleClick: (at: CGPoint, time: TimeInterval)?

    private let shortcuts: HotkeySettings

    public init(doubleClickInterval: TimeInterval = 0.5, shortcuts: HotkeySettings = HotkeySettings()) {
        self.shortcuts = shortcuts
        self.doubleClickInterval = doubleClickInterval
    }

    public mutating func start() {
        guard !isRecording else { return }
        isRecording = true
        nextSeq = 0
        pending = nil
    }

    mutating func discardPendingText() -> Int? {
        guard pending?.actionType == .type else { return nil }
        let id = pending?.contextEventID
        pending = nil
        return id
    }

    /// Finishes text that was typed into a field that has since lost focus to another readable
    /// field (Finder moves focus back to the file list the moment Return commits a name).
    mutating func finishPendingText() -> [Draft] {
        guard pending?.actionType == .type else { return [] }
        return flushPending()
    }

    /// Stops and returns whatever was still pending.
    public mutating func stop() -> [Draft] {
        guard isRecording else { return [] }
        let out = flushPending()
        isRecording = false
        return out
    }

    private mutating func finalize(_ d: Draft) -> Draft {
        var d = d
        d.seq = nextSeq
        nextSeq += 1
        return d
    }

    private mutating func flushPending() -> [Draft] {
        guard let p = pending else { return [] }
        pending = nil
        if p.actionType == .type, (p.text ?? "").isEmpty { return [] }
        return [finalize(p)]
    }

    private func draft(_ type: ActionType, _ e: TapEvent, x: Double? = nil, y: Double? = nil) -> Draft {
        Draft(seq: -1, actionType: type, x: x, y: y, key: nil, text: nil, modifiers: [], dx: nil, dy: nil,
              contextEventID: e.id, lastAt: e.timestamp)
    }

    /// Flushes a held click or merged scroll once enough time has passed.
    public mutating func flushDue(now: TimeInterval) -> [Draft] {
        guard isRecording, let p = pending else { return [] }
        switch p.actionType {
        case .click where now - p.lastAt >= doubleClickInterval: return flushPending()
        case .scroll where now - p.lastAt >= scrollMergeGap: return flushPending()
        default: return []
        }
    }

    public mutating func handle(_ e: TapEvent) -> Output {
        var out = Output()
        guard isRecording, !e.isSynthetic, !e.matches(shortcuts.record), !e.matches(shortcuts.prompt) else { return out }
        let px = Double(e.location.x)
        let py = Double(e.location.y)

        switch e.kind {
        case .flagsChanged:
            return out

        case .leftDown:
            if var p = pending, p.actionType == .click, e.clickState >= 2,
               let x = p.x, let y = p.y, hypot(x - px, y - py) <= Double(doubleClickSlop),
               e.timestamp - p.lastAt <= doubleClickInterval {
                p.actionType = .doubleClick
                pending = nil
                lastDoubleClick = (e.location, e.timestamp)
                out.finalized.append(finalize(p))
                return out
            }
            if e.clickState >= 3, let last = lastDoubleClick,
               hypot(last.at.x - e.location.x, last.at.y - e.location.y) <= doubleClickSlop,
               e.timestamp - last.time <= doubleClickInterval * 2 {
                // Triple click: already emitted as a double click; ignore the extra press.
                return out
            }
            out.finalized += flushPending()
            var d = draft(.click, e, x: px, y: py)
            d.modifiers = Modifier.ordered(Set(e.modifiers).subtracting([.fn]))
            pending = d
            out.capture = .pointer(e.location)

        case .rightDown:
            out.finalized += flushPending()
            var d = draft(.rightClick, e, x: px, y: py)
            d.modifiers = Modifier.ordered(Set(e.modifiers).subtracting([.fn]))
            out.finalized.append(finalize(d))
            out.capture = .pointer(e.location)

        case .keyDown:
            let mods = Set(e.modifiers).subtracting([.fn])
            let isCommand = mods.contains(.cmd) || mods.contains(.ctrl)
            let named = KeyCodes.isNamedKey(e.keyCode)
            if !isCommand && !named, let chars = e.characters, !chars.isEmpty,
               chars.unicodeScalars.allSatisfy({ !CharacterSet.controlCharacters.contains($0) }) {
                if var p = pending, p.actionType == .type {
                    p.text = (p.text ?? "") + chars
                    p.lastAt = e.timestamp
                    pending = p
                } else {
                    out.finalized += flushPending()
                    var d = draft(.type, e)
                    d.text = chars
                    pending = d
                    out.capture = .focused
                }
                return out
            }
            if !isCommand, e.keyCode == 0x33, var p = pending, p.actionType == .type, let t = p.text, !t.isEmpty {
                p.text = String(t.dropLast())
                p.lastAt = e.timestamp
                pending = p
                return out
            }
            guard let name = KeyCodes.name(for: e.keyCode, characters: e.characters) else { return out }
            out.finalized += flushPending()
            var d = draft(.hotkey, e)
            d.key = name
            d.modifiers = Modifier.ordered(mods)
            out.finalized.append(finalize(d))
            out.capture = .hotkey

        case .scroll:
            if e.scrollDX == 0 && e.scrollDY == 0 { return out }
            if var p = pending, p.actionType == .scroll, let x = p.x, let y = p.y,
               hypot(x - px, y - py) <= Double(scrollSlop), e.timestamp - p.lastAt <= scrollMergeGap {
                p.dx = (p.dx ?? 0) + e.scrollDX
                p.dy = (p.dy ?? 0) + e.scrollDY
                p.lastAt = e.timestamp
                pending = p
                return out
            }
            out.finalized += flushPending()
            var d = draft(.scroll, e, x: px, y: py)
            d.dx = e.scrollDX
            d.dy = e.scrollDY
            pending = d
            out.capture = .scroll(e.location)
        }
        return out
    }
}

/// Detects a double tap of the Option key on its own (opens the quick prompt). Pure.
public struct DoubleTapDetector: Sendable {
    public var interval: TimeInterval
    private var optionDownAt: TimeInterval?
    private var lastTapAt: TimeInterval?
    private var dirty = false

    public init(interval: TimeInterval = 0.35) {
        self.interval = interval
    }

    /// Feed every flagsChanged event (with the full modifier set after the change) and every key
    /// down. Returns true when the second tap completes.
    public mutating func flagsChanged(modifiers: [Modifier], at t: TimeInterval) -> Bool {
        let m = Set(modifiers).subtracting([.fn])
        if m == [.alt] {
            optionDownAt = t
            dirty = false
            return false
        }
        if m.isEmpty, let down = optionDownAt {
            optionDownAt = nil
            guard !dirty, t - down <= interval else {
                lastTapAt = nil
                return false
            }
            if let last = lastTapAt, t - last <= interval * 2 {
                lastTapAt = nil
                return true
            }
            lastTapAt = t
            return false
        }
        // Some other modifier joined in: not a clean Option tap.
        optionDownAt = nil
        lastTapAt = nil
        return false
    }

    public mutating func keyDown() {
        dirty = true
        lastTapAt = nil
    }
}
