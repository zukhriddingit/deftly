import CoreGraphics
import Foundation

/// A synthetic input event, described independently of CGEvent so the actuator's logic can be tested
/// without posting anything.
public enum SyntheticEvent: Sendable, Equatable {
    public enum Button: Sendable, Equatable { case left, right }

    case mouseMove(CGPoint)
    /// `flags` are the modifiers held for this click (a recorded Shift-click); empty for a plain one.
    case mouseDown(Button, CGPoint, clickState: Int, flags: CGEventFlags = [])
    case mouseUp(Button, CGPoint, clickState: Int, flags: CGEventFlags = [])
    /// A key press. `unicode` replaces the key's text (used for typing arbitrary text).
    case key(code: CGKeyCode, down: Bool, flags: CGEventFlags, unicode: String?)
    /// Pixel scroll. Positive `dy` scrolls the content down (towards the end of the document).
    case scroll(dx: Int32, dy: Int32, at: CGPoint)

    public static func == (a: SyntheticEvent, b: SyntheticEvent) -> Bool {
        switch (a, b) {
        case (.mouseMove(let p), .mouseMove(let q)): return p == q
        case (.mouseDown(let b1, let p, let c1, let f1), .mouseDown(let b2, let q, let c2, let f2)),
             (.mouseUp(let b1, let p, let c1, let f1), .mouseUp(let b2, let q, let c2, let f2)):
            return b1 == b2 && p == q && c1 == c2 && f1.rawValue == f2.rawValue
        case (.key(let c1, let d1, let f1, let u1), .key(let c2, let d2, let f2, let u2)):
            return c1 == c2 && d1 == d2 && f1.rawValue == f2.rawValue && u1 == u2
        case (.scroll(let x1, let y1, let p), .scroll(let x2, let y2, let q)): return x1 == x2 && y1 == y2 && p == q
        default: return false
        }
    }
}

/// Posts synthetic events. The real implementation is `CGEventPoster`.
public protocol EventPosting: Sendable {
    /// Returns false when the event could not be created or posted.
    func post(_ event: SyntheticEvent) -> Bool
}

/// Reads the physical state the kill switch watches.
public protocol PhysicalInputProbe: Sendable {
    var latch: TakeoverLatch { get }
    func focus(at point: CGPoint?) -> InputFocus?
    /// The same, with the walk to what is at a point in a web page cut short at `limit` (a plan's
    /// preview judges every step's point; each is judged again in full before its press).
    func focus(at point: CGPoint?, within limit: Duration) -> InputFocus?
    /// The focus with what Return would press there filled in (the default button of its sheet or
    /// window), read only for Return decisions: the walk up the tree costs AX calls.
    func returnTarget(_ focus: InputFocus?) -> InputFocus?
    /// Current cursor position, CoreGraphics global points.
    func cursorLocation() -> CGPoint
    /// True while the hardware Esc key is held.
    func isEscapeDown() -> Bool
    /// Opens the menu-bar title at `point` through accessibility when its title matches the
    /// approved step's label. False for anything else (the caller clicks).
    func pressMenuItem(at point: CGPoint, label: String) -> Bool
}

extension PhysicalInputProbe {
    public func focus(at point: CGPoint?, within limit: Duration) -> InputFocus? { focus(at: point) }
}

extension PhysicalInputProbe {
    public func pressMenuItem(at point: CGPoint, label: String) -> Bool { false }
    public func returnTarget(_ focus: InputFocus?) -> InputFocus? { focus }
}

/// Does a menu item's title name the step the user approved? ("New Folder" for "New Folder",
/// "click New Folder", "File > New Folder"), never a different item.
public enum MenuMatch {
    public static func matches(title: String, label: String) -> Bool {
        func words(_ s: String) -> [String] {
            s.lowercased().replacingOccurrences(of: "\u{2026}", with: "...")
                .components(separatedBy: CharacterSet.alphanumerics.inverted).filter { !$0.isEmpty }
        }
        let t = words(title), l = words(label)
        guard !t.isEmpty, t.count <= l.count else { return false }
        if t == l { return true }
        // The title must be the label's last words (the item named after any verb or menu path).
        return Array(l.suffix(t.count)) == t
    }
}

public enum AbortReason: Sendable, Equatable {
    case mouseDrift(CGFloat)
    case escape
    case cancelled
    case focusChanged
    /// What came under a click's point needs Space and the plan has none (`PressJudgement`): reported
    /// as the dispatch check reports it, DESTRUCTIVE_NOT_CONFIRMED, not as the user's abort.
    case consequential
}

/// What was judged under a click's point before the glide (`DaemonCore`), judged again just before
/// the press: the glide may wait up to `arrivalWait` for the cursor, and a sheet can come up at the
/// point meanwhile (Codex, round 31: a Replace button).
public struct PressJudgement: Sendable {
    /// The element under the point then; nil when it could not be read.
    public var judged: InputFocus?
    /// The person pressed Space for this plan: a consequential element may be pressed.
    public var approved: Bool
    /// The app the click was grounded in; nil when the click named none.
    public var pid: pid_t?

    public init(judged: InputFocus?, approved: Bool, pid: pid_t?) {
        self.judged = judged
        self.approved = approved
        self.pid = pid
    }

    public static let consequentialRefusal = "a consequential element came under the target"

    /// Why the element under the point now may not be pressed, or nil.
    public func refusal(_ now: InputFocus?) -> String? {
        if let pid, now?.pid != pid { return "another app is under the target" }
        guard let now else { return nil }
        // The words under the point count too: in a web page the text, not the button, is hit (third
        // Gemini review: a "Delete account" that came under the target during the glide).
        if !approved, DestructiveGate.consequential(label: now.said, text: nil, key: nil)
            || DestructiveGate.replacesSomething(now) {
            return Self.consequentialRefusal
        }
        guard let judged else { return nil }
        if let a = now.ownWindow, let b = judged.ownWindow, !CFEqual(a, b) {
            return "another window came under the target"
        }
        // A page's hit test answers at another depth from one moment to the next (fix49-check-1,
        // Chrome: the "Downloads" item, then a blank group at the same point; 33 clicks refused).
        // There, what came up is held to the app, the window and Space only.
        if judged.inWebArea || now.inWebArea { return nil }
        if now.role != judged.role || (!now.name.isEmpty && !judged.name.isEmpty && now.name != judged.name) {
            return "another element came under the target"
        }
        return nil
    }
}

public enum ActuationOutcome: Sendable, Equatable {
    /// Done; the cursor was left at `cursor`.
    case completed(cursor: CGPoint)
    case aborted(AbortReason)
    case failed(String)
}

/// Cubic-bezier eased glide samples.
public enum GlidePath {
    public static let duration: TimeInterval = 0.120
    public static let tick: TimeInterval = 0.008

    /// CSS `ease-in-out` (0.42, 0, 0.58, 1): progress for time fraction `t`.
    public static func ease(_ t: Double) -> Double {
        if t <= 0 { return 0 }
        if t >= 1 { return 1 }
        // Solve x(s) = t for s by bisection on the bezier's x, then return y(s).
        let p1x = 0.42, p2x = 0.58
        func bx(_ s: Double) -> Double { 3 * (1 - s) * (1 - s) * s * p1x + 3 * (1 - s) * s * s * p2x + s * s * s }
        func by(_ s: Double) -> Double { 3 * (1 - s) * s * s + s * s * s }  // p1y = 0, p2y = 1
        var lo = 0.0, hi = 1.0
        for _ in 0..<30 {
            let mid = (lo + hi) / 2
            if bx(mid) < t { lo = mid } else { hi = mid }
        }
        return by((lo + hi) / 2)
    }

    /// Positions to post, one per tick, ending exactly at `to`. Does not include `from`.
    public static func samples(from: CGPoint, to: CGPoint, duration: TimeInterval = duration, tick: TimeInterval = tick) -> [CGPoint] {
        let n = max(1, Int((duration / tick).rounded(.up)))
        return (1...n).map { i in
            if i == n { return to }
            let k = ease(Double(i) / Double(n))
            return CGPoint(x: from.x + (to.x - from.x) * k, y: from.y + (to.y - from.y) * k)
        }
    }
}

/// Executes `execute_step` actions with the kill switch checked before and during every tick.
///
/// Runs on its own serial queue so a busy main thread can never delay the abort decision.
public actor InputActuator {
    public struct Config: Sendable {
        public var glideDuration: TimeInterval = GlidePath.duration
        public var tick: TimeInterval = GlidePath.tick
        public var threshold: CGFloat = KillSwitch.thresholdPoints
        /// After the last move of a glide, how long the cursor may take to reach the target while it
        /// stays on the path (the window server can apply posted moves late; seen in a VM). A busy VM
        /// took longer than the 0.15 s this once was: the strict check before the click then read the
        /// cursor still on its way, 69 to 141 points back, as a hand on the mouse (full-haiku-43,
        /// -47 and -48, with no foreign move at the takeover tap).
        public var arrivalWait: TimeInterval = 1.5
        /// At a target in a web page, how long after arriving the element under the point is read
        /// for the last time before the press. Chrome showed a change in its accessibility tree 20 to
        /// 60 ms after it happened (measured in the guest), so a dialog that a page opened as the
        /// pointer came near was pressed when read at once (fifth Gemini review, live).
        public var webSettle: TimeInterval = 0.08
        /// Max UTF-16 units per synthetic key event when typing text.
        public var typeChunk: Int = 16
        public var scrollChunk: Int32 = 40
        /// Bottom edge (global y) of the menu bar on the display containing a point, or nil when
        /// unknown. When set, a glide that starts in the menu bar first drops straight down out of
        /// it: a diagonal path would cross other menu titles and macOS would switch the open menu.
        public var menuBarBottom: (@Sendable (CGPoint) -> CGFloat?)?
        public init() {}

        /// The real displays' menu bars; 38 points covers the taller bar on notched screens.
        public static let systemMenuBarBottom: @Sendable (CGPoint) -> CGFloat? = { point in
            var display: CGDirectDisplayID = 0
            var count: UInt32 = 0
            guard CGGetDisplaysWithPoint(point, 1, &display, &count) == .success, count == 1 else { return nil }
            return CGDisplayBounds(display).minY + 38
        }
    }

    /// Where a glide should turn so it leaves the menu bar vertically, or nil for a direct glide.
    static func menuExit(from start: CGPoint, to target: CGPoint, barBottom: CGFloat?) -> CGPoint? {
        guard let barBottom, start.y < barBottom, target.y >= barBottom, abs(target.x - start.x) >= 1 else { return nil }
        return CGPoint(x: start.x, y: min(target.y, barBottom + 6))
    }

    private let queue = DispatchSerialQueue(label: "handiwork.actuator", qos: .userInteractive)
    public nonisolated var unownedExecutor: UnownedSerialExecutor { queue.asUnownedSerialExecutor() }

    private let poster: any EventPosting
    private let probe: any PhysicalInputProbe
    private let config: Config

    public init(poster: any EventPosting, probe: any PhysicalInputProbe, config: Config = Config()) {
        self.poster = poster
        self.probe = probe
        self.config = config
    }

    public func perform(_ step: ExecuteStepPayload, focus: InputFocus? = nil, press: PressJudgement? = nil) async -> ActuationOutcome {
        let start = probe.cursorLocation()
        switch step.action {
        case .click, .doubleClick, .rightClick, .scroll:
            guard let target = step.point?.cgPoint else { return .failed("missing x/y") }
            var legs = [target]
            if let corner = Self.menuExit(from: start, to: target, barBottom: config.menuBarBottom?(start)) {
                legs.insert(corner, at: 0)
            }
            var from = start
            for leg in legs {
                switch await glide(from: from, to: leg) {
                case .aborted(let reason): return .aborted(reason)
                case .failed(let why): return .failed(why)
                case .completed: break
                }
                from = leg
            }
            if let reason = check(expected: target) { return .aborted(reason) }
            let ok: Bool
            switch step.action {
            case .click, .doubleClick, .rightClick:
                let button: SyntheticEvent.Button = step.action == .rightClick ? .right : .left
                let count = step.action == .doubleClick ? 2 : 1
                // A recorded Shift- or Cmd-click extends a selection: hold its modifier keys around
                // the presses and mark the presses with them, then release the keys on every path.
                let modifiers = Modifier.ordered(Set(step.modifiers).subtracting([.fn]))
                let flags = KeyCodes.flags(for: modifiers)
                var held: [Modifier] = []
                func releaseModifiers() -> Bool {
                    var ok = true
                    while let m = held.popLast() {
                        ok = poster.post(.key(code: KeyCodes.modifierKey(m), down: false, flags: KeyCodes.flags(for: held), unicode: nil)) && ok
                    }
                    return ok
                }
                // Judged before the modifier keys go down: the reads may take a moment, and no key is
                // held meanwhile (fourth Gemini review). The kill switch is checked again below.
                if let press, let refused = await pressRefusal(press, at: target) {
                    HandiworkLog.info("click refused at the press: \(refused)")
                    return .aborted(refused.hasPrefix(PressJudgement.consequentialRefusal) ? .consequential : .focusChanged)
                }
                // A hand on the mouse while the press was judged stops it before any key goes down
                // (fifth Gemini review).
                if let reason = check(expected: target) { return .aborted(reason) }
                for m in modifiers {
                    held.append(m)
                    guard poster.post(.key(code: KeyCodes.modifierKey(m), down: true, flags: KeyCodes.flags(for: held), unicode: nil)) else {
                        _ = releaseModifiers()
                        return .failed("modifier down")
                    }
                }
                for index in 1...count {
                    if let reason = check(expected: target) {
                        _ = releaseModifiers()
                        return .aborted(reason)
                    }
                    guard poster.post(.mouseDown(button, target, clickState: index, flags: flags)) else {
                        _ = releaseModifiers()
                        return .failed("mouse down")
                    }
                    // Always release a down already posted, including after a takeover.
                    let reason = check(expected: target)
                    guard poster.post(.mouseUp(button, target, clickState: index, flags: flags)) else {
                        _ = releaseModifiers()
                        return .failed("mouse up")
                    }
                    if let reason {
                        _ = releaseModifiers()
                        return .aborted(reason)
                    }
                }
                guard releaseModifiers() else { return .failed("modifier up") }
                ok = true
            default:
                let r = await scroll(dx: step.dx ?? 0, dy: step.dy ?? 0, at: target)
                if case .aborted(let reason)? = r { return .aborted(reason) }
                ok = r == nil
            }
            return ok ? .completed(cursor: target) : .failed("could not post mouse event")
        case .type:
            return await typeText(step.text ?? "", rest: start, focus: focus, confirmed: step.confirmed, field: step.field)
        case .hotkey:
            // A character with no key of its own is posted as that character, never a control
            // character other than those that stand for a key (KeyCodes.controlKeys): AppKit would
            // run the command bound to it, unjudged.
            guard let keyName = step.key,
                  let code = KeyCodes.virtualKey(for: keyName)
                    ?? (keyName.count == 1 && !keyName.utf16.contains(where: KeyCodes.isUntypable) ? 0 : nil) else {
                return .failed("unknown key")
            }
            // An Esc the step itself sends must not trip the Esc kill switch, so check first.
            if let reason = check(expected: start) { return .aborted(reason) }
            let flags = KeyCodes.flags(for: step.modifiers)
            let unicode: String? = KeyCodes.virtualKey(for: keyName) == nil ? keyName : nil
            // Press each modifier key, then the key, then release the modifiers in reverse. A key
            // event that only carries modifier flags leaves the session believing the modifier is
            // still held, and the next click arrives as Cmd+click (in Finder, Cmd+C then a
            // double-click on a folder opened the copied file in TextEdit as well).
            var held: [Modifier] = []
            func releaseModifiers() -> Bool {
                var ok = true
                while let m = held.popLast() {
                    ok = poster.post(.key(code: KeyCodes.modifierKey(m), down: false, flags: KeyCodes.flags(for: held), unicode: nil)) && ok
                }
                return ok
            }
            for m in step.modifiers {
                held.append(m)
                guard poster.post(.key(code: KeyCodes.modifierKey(m), down: true, flags: KeyCodes.flags(for: held), unicode: nil)) else {
                    _ = releaseModifiers()
                    return .failed("modifier down")
                }
            }
            // The kill switch again, right before the key itself goes down (Codex: a takeover while
            // Control went down was followed by the M of Ctrl+M), and for a Return judged on a
            // clicked field, no physical input since (a Tab may have moved the caret).
            if let reason = check(expected: start) {
                _ = releaseModifiers()
                return .aborted(reason)
            }
            if let caret = focus?.caret, probe.latch.inputs != caret.inputs {
                _ = releaseModifiers()
                return .aborted(.focusChanged)
            }
            if let judged = focus?.inputsAtJudgement, probe.latch.inputs != judged {
                _ = releaseModifiers()
                return .aborted(.focusChanged)
            }
            guard poster.post(.key(code: code, down: true, flags: flags, unicode: unicode)) else {
                _ = releaseModifiers()
                return .failed("key down")
            }
            // While our own Esc is down, the system key state reports Esc as pressed. Skip that one
            // signal for this check; a physical Esc still reaches the takeover latch, which ignores
            // only events carrying Handiwork's marker.
            let reason = check(expected: start, ignoringEscapeKey: code == KeyCodes.escape)
            let ok = poster.post(.key(code: code, down: false, flags: flags, unicode: nil))
            if code == KeyCodes.escape {
                // The system key state can still show this Escape for a moment (fix40-check-2):
                // the next step's checks skip the polled state until then; a physical Esc still
                // reaches the takeover latch, checked first.
                ownEscapeUntil = ContinuousClock.now + .milliseconds(500)
            }
            let released = releaseModifiers()
            if let reason { return .aborted(reason) }
            return ok && released ? .completed(cursor: start) : .failed("could not post key event")
        }
    }

    /// The element under the target judged again just before the press (`PressJudgement`). An
    /// unreadable hit test is read again for a moment, as before the glide.
    private func pressRefusal(_ press: PressJudgement, at target: CGPoint) async -> String? {
        let clock = ContinuousClock()
        let arrived = clock.now
        // Nil after a takeover: the caller's kill-switch check stops the press.
        func read() async -> InputFocus? {
            var now = probe.focus(at: target)
            let until = clock.now + .milliseconds(200)
            while now == nil, press.pid != nil || press.judged != nil, clock.now < until, check(expected: target) == nil {
                await sleepTick()
                // A takeover during the tick: no further read (seventh Gemini review).
                if check(expected: target) != nil { break }
                now = probe.focus(at: target)
            }
            return now
        }
        var now = await read()
        // A takeover during a slow first read: no second read (sixth Gemini review).
        if check(expected: target) != nil { return nil }
        if press.refusal(now) == nil, now?.inWebArea == true || press.judged?.inWebArea == true, config.webSettle > 0 {
            // Wait out the page's accessibility lag at the target, under the kill switch, and read
            // again: what the pointer's arrival set off is in the tree by then.
            let settled = arrived + .milliseconds(Int(config.webSettle * 1000))
            while clock.now < settled {
                if check(expected: target) != nil { return nil }
                await sleepTick()
            }
            if check(expected: target) != nil { return nil }
            now = await read()
        }
        // A takeover meanwhile is reported as the person's, not as what could not be read.
        if check(expected: target) != nil { return nil }
        return press.refusal(now).map { "\($0) [\(now?.summary ?? "unreadable")], judged [\(press.judged?.summary ?? "unreadable")]" }
    }

    /// Until then the polled Esc state may still be Handiwork's own Escape step.
    private var ownEscapeUntil: ContinuousClock.Instant?

    private func escapeHeld() -> Bool {
        if let until = ownEscapeUntil, ContinuousClock.now < until { return false }
        return probe.isEscapeDown()
    }

    /// Kill-switch check against a resting expectation.
    private func check(expected: CGPoint, ignoringEscapeKey: Bool = false) -> AbortReason? {
        if Task.isCancelled { return .cancelled }
        if let reason = probe.latch.abort { return reason }
        if !ignoringEscapeKey, escapeHeld() { return .escape }
        let actual = probe.cursorLocation()
        if KillSwitch.shouldAbort(expected: expected, actual: actual, threshold: config.threshold) {
            return .mouseDrift(KillSwitch.distance(expected, actual))
        }
        return nil
    }

    private func check(segmentFrom a: CGPoint, to b: CGPoint) -> AbortReason? {
        if Task.isCancelled { return .cancelled }
        if let reason = probe.latch.abort { return reason }
        if escapeHeld() { return .escape }
        let actual = probe.cursorLocation()
        if KillSwitch.shouldAbort(actual: actual, segmentFrom: a, to: b, threshold: config.threshold) {
            return .mouseDrift(KillSwitch.distance(from: actual, toSegment: a, b))
        }
        return nil
    }

    private func sleepTick() async {
        try? await Task.sleep(for: .milliseconds(Int(config.tick * 1000)), tolerance: .milliseconds(1))
    }

    /// Glides the cursor, checking the kill switch before every tick and once after the last one.
    private func glide(from start: CGPoint, to target: CGPoint) async -> ActuationOutcome {
        if KillSwitch.distance(start, target) < 1 {
            if let reason = check(expected: start) { return .aborted(reason) }
            return .completed(cursor: start)
        }
        // A glide is a straight line, so the real cursor is expected somewhere between the start
        // and the newest posted point: the window server can apply posted moves several ticks late
        // (in a VM the reading once stayed at the start while the posts were 40 pt ahead). A hand on
        // the mouse lands off that line, and moves the takeover latch at once (hardware events).
        var last = start
        for p in GlidePath.samples(from: start, to: target, duration: config.glideDuration, tick: config.tick) {
            if let r = check(segmentFrom: start, to: last) { return .aborted(r) }
            guard poster.post(.mouseMove(p)) else { return .failed("could not post mouse move") }
            last = p
            await sleepTick()
        }
        let clock = ContinuousClock()
        let deadline = clock.now + .milliseconds(Int(config.arrivalWait * 1000))
        while true {
            if let r = check(segmentFrom: start, to: target) { return .aborted(r) }
            if KillSwitch.distance(probe.cursorLocation(), target) < 1 { break }
            // Still on the path but not there: no hand moved it (that would leave the path or reach
            // the takeover tap), yet nothing is clicked where the cursor is not.
            if clock.now >= deadline { return .failed("the cursor did not reach the target") }
            await sleepTick()
        }
        return .completed(cursor: target)
    }

    /// `confirmed`: the person pressed Space for this plan (the daemon sets it; a core's claim is
    /// not enough). `field`: the element the core verified (`execute_step.field`); with it, every
    /// chunk goes only into that element (`FieldIdentity.stillReached`), not into any field of the
    /// same kind at the same place.
    private func typeText(_ text: String, rest: CGPoint, focus: InputFocus?, confirmed: Bool = false,
                          field: FieldIdentity? = nil) async -> ActuationOutcome {
        let units = Array(text.utf16)
        if units.contains(where: KeyCodes.isUntypable) { return .failed("control character in typed text") }
        var i = 0
        var afterReturn = false
        while i < units.count {
            if let r = check(expected: rest) { return .aborted(r) }
            // A line break is typed as the Return key, not as a character: Qt ignores a "\n"
            // character (shotcut-trim-sonnet-6: a typed position never moved the playhead), and the
            // Return it stands for was judged before dispatch like any other (DestructiveGate).
            let lineBreak = KeyCodes.isLineBreak(units[i])
            var end = min(units.count, i + config.typeChunk)
            if lineBreak {
                end = i + 1
                if units[i] == 0x0D, end < units.count, units[end] == 0x0A { end += 1 }  // "\r\n" is one Return
            } else if let next = units[i..<end].firstIndex(where: KeyCodes.isLineBreak) {
                end = next
            }
            // Never split a surrogate pair.
            if !lineBreak, end < units.count, UTF16.isLeadSurrogate(units[end - 1]) { end -= 1 }
            let chunk = String(decoding: units[i..<end], as: UTF16.self)
            // One live reading of the focus for this chunk: its identity, its field and, before a
            // Return, its risk all come from it (Codex: two reads let a replacement pass between them).
            // Physical input is counted from before these reads.
            let inputsBeforeReads = probe.latch.inputs
            let now = probe.focus(at: nil)
            guard let focus, let now,
                  field.map({ $0.stillReached(now, accepted: focus) }) ?? (now.sameField(as: focus) && now.sameSpinBoxChild(as: focus)) else {
                HandiworkLog.info("typing stopped: focus moved from [\(focus?.summary ?? "none")] to [\(now?.summary ?? "none")]")
                return .aborted(.focusChanged)
            }
            if afterReturn, focus.caret != nil || now != focus {
                // A Return may have closed the field or opened another one in its place (Codex: a
                // same-sized "Message" field after "first\n"). What follows goes only into the very
                // element that was judged before dispatch; a stand-in (the same kind of field at the
                // same place, or a clicked field the app never reports as focused) is not evidence.
                HandiworkLog.info("typing stopped after a Return: focus [\(now.summary)] is not the field that was judged")
                return .aborted(.focusChanged)
            }
            // The app never reports this field's focus: check that the field is still there, and
            // judge a Return against the field as it is now (Codex: renamed in place after preview).
            let caretHit = focus.caret.map { probe.focus(at: $0.point) } ?? nil
            if let caret = focus.caret, probe.latch.inputs != caret.inputs || !caret.holds(caretHit)
                || field.map({ !$0.reaches(caretHit) }) == true {
                HandiworkLog.info("typing stopped: the clicked field [\(caret.field.summary)] is no longer under its point")
                return .aborted(.focusChanged)
            }
            if lineBreak, !confirmed,
               DestructiveGate.returnNeedsConfirmation(probe.returnTarget(now), caret: caretHit.flatMap { probe.returnTarget($0) }) {
                // Each Return is judged where it lands, just before it is pressed: the text before it
                // may have changed what Return does there.
                HandiworkLog.info("typing stopped before a Return that needs Space: focus [\(now.summary)]")
                return .aborted(.focusChanged)
            }
            // The kill switch last, right before the key goes down (Codex: a takeover during the
            // focus reads above was followed by Return), and no physical input since the clicked
            // field was checked (a Tab during those reads may have moved the caret; Codex).
            if let reason = check(expected: rest) { return .aborted(reason) }
            if let caret = focus.caret, probe.latch.inputs != caret.inputs { return .aborted(.focusChanged) }
            if lineBreak, probe.latch.inputs != inputsBeforeReads { return .aborted(.focusChanged) }
            let code: CGKeyCode = lineBreak ? KeyCodes.returnKey : 0
            guard poster.post(.key(code: code, down: true, flags: [], unicode: lineBreak ? nil : chunk)) else {
                return .failed("key down")
            }
            let reason = check(expected: rest)
            guard poster.post(.key(code: code, down: false, flags: [], unicode: nil)) else {
                return .failed("could not post key event")
            }
            if let reason { return .aborted(reason) }
            if lineBreak { afterReturn = true }
            i = end
            await sleepTick()
        }
        return .completed(cursor: rest)
    }

    private func scroll(dx: Double, dy: Double, at p: CGPoint) async -> ActuationOutcome? {
        var remX = Int32(clamping: Int(dx.rounded()))
        var remY = Int32(clamping: Int(dy.rounded()))
        let c = config.scrollChunk
        while remX != 0 || remY != 0 {
            if let r = check(expected: p) { return .aborted(r) }
            let sx = max(-c, min(c, remX))
            let sy = max(-c, min(c, remY))
            guard poster.post(.scroll(dx: sx, dy: sy, at: p)) else { return .failed("could not post scroll event") }
            remX -= sx
            remY -= sy
            await sleepTick()
        }
        return nil
    }
}

/// Marker stored in `eventSourceUserData` of every event Handiwork posts, so its own taps ignore them.
public let handiworkSyntheticEventMarker: Int64 = 0x5048_414E_544F_4D  // ASCII "PHANTOM", the course project's name; any fixed value works

/// Posts real CGEvents to the HID event tap. Needs Accessibility permission.
public struct CGEventPoster: EventPosting {
    public init() {}

    public func post(_ event: SyntheticEvent) -> Bool {
        let source = CGEventSource(stateID: .combinedSessionState)
        let ev: CGEvent?
        switch event {
        case .mouseMove(let p):
            ev = CGEvent(mouseEventSource: source, mouseType: .mouseMoved, mouseCursorPosition: p, mouseButton: .left)
        case .mouseDown(let b, let p, let clicks, _):
            ev = CGEvent(mouseEventSource: source, mouseType: b == .left ? .leftMouseDown : .rightMouseDown,
                         mouseCursorPosition: p, mouseButton: b == .left ? .left : .right)
            ev?.setIntegerValueField(.mouseEventClickState, value: Int64(clicks))
        case .mouseUp(let b, let p, let clicks, _):
            ev = CGEvent(mouseEventSource: source, mouseType: b == .left ? .leftMouseUp : .rightMouseUp,
                         mouseCursorPosition: p, mouseButton: b == .left ? .left : .right)
            ev?.setIntegerValueField(.mouseEventClickState, value: Int64(clicks))
        case .key(let code, let down, let flags, let unicode):
            ev = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down)
            ev?.flags = flags
            if let unicode {
                let u = Array(unicode.utf16)
                ev?.keyboardSetUnicodeString(stringLength: u.count, unicodeString: u)
            }
        case .scroll(let dx, let dy, let p):
            // CG wheel deltas are positive towards the top of the document, so negate.
            ev = CGEvent(scrollWheelEvent2Source: source, units: .pixel, wheelCount: 2, wheel1: -dy, wheel2: -dx, wheel3: 0)
            ev?.location = p
        }
        guard let ev else { return false }
        switch event {
        case .key:
            break
        case .mouseDown(_, _, _, let flags), .mouseUp(_, _, _, let flags):
            // A pointer event takes the session's modifier state unless told otherwise; a click
            // carries exactly the modifiers its step asked for (none for a plain click).
            ev.flags = flags
        case .mouseMove, .scroll:
            // Handiwork never means a modified move or scroll.
            ev.flags = []
        }
        ev.setIntegerValueField(.eventSourceUserData, value: handiworkSyntheticEventMarker)
        ev.post(tap: .cghidEventTap)
        return true
    }
}

/// Reads the real cursor (CoreGraphics space, thread-safe) and the hardware Esc key state.
///
/// The spec mentions `NSEvent.mouseLocation`; that is AppKit space and main-thread bound, so this
/// uses `CGEvent(source: nil).location`, the same position already in CoreGraphics points.
public struct SystemInputProbe: PhysicalInputProbe {
    public let latch = TakeoverLatch()
    public init() {}

    public func cursorLocation() -> CGPoint {
        CGEvent(source: nil)?.location ?? .zero
    }

    public func isEscapeDown() -> Bool {
        CGEventSource.keyState(.hidSystemState, key: KeyCodes.escape)
    }
}
