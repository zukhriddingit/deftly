import Foundation

/// Frustration scoring over a sliding 12-second window. Pure: time is passed in.
///
/// Three signals, each 0...1:
/// - **Undo burst**: Cmd+Z presses in the window; full strength at >= 3.
/// - **Aimless hovering**: distinct AX containers (menus, toolbars, groups) hovered since the last
///   click; full strength at >= 3. A click clears it.
/// - **App ping-pong**: app activations in the last 10 s; full strength at >= 4.
/// - **Blocked press**: presses on a control accessibility reports as disabled; full at >= 2.
/// - **Repeat press**: presses on one spot (within 8 pt) with no press elsewhere in between; full at
///   >= 4, so a double- or triple-click alone never reaches the halo.
///
/// Each signal holds for half the window after its most recent event, then fades linearly to 0 as
/// that event ages out, so the score decays smoothly back to 0 when the user calms down. Signals combine as a noisy-OR:
/// `1 - Π(1 - weight_i * signal_i)`. Any one signal at full strength reaches the 0.75 halo threshold.
public struct FrustrationScorer: Sendable {
    public static let window: TimeInterval = 12
    public static let appSwitchWindow: TimeInterval = 10
    public static let undoThreshold = 3
    public static let hoverThreshold = 3
    public static let appSwitchThreshold = 4
    public static let blockedThreshold = 2
    public static let repeatThreshold = 4
    public static let repeatRadius = 8.0
    public static let weights = (undo: 0.8, hover: 0.78, appSwitch: 0.8, blocked: 0.8, repeatPress: 0.8)
    /// Cap on stored events per kind (ring buffer size).
    public static let capacity = 64

    private var undos: [TimeInterval] = []
    private var hovers: [(container: String, at: TimeInterval)] = []
    private var switches: [(bundleID: String, at: TimeInterval)] = []
    private var lastClick: TimeInterval = -.infinity
    private var blockedPresses: [TimeInterval] = []
    private var presses: [(at: TimeInterval, x: Double, y: Double)] = []

    public init() {}

    public mutating func recordUndo(at t: TimeInterval) {
        undos.append(t)
        trim(now: t)
    }

    public mutating func recordHover(container: String, at t: TimeInterval) {
        if let last = hovers.last, last.container == container {
            hovers[hovers.count - 1].at = t
        } else {
            hovers.append((container, t))
        }
        trim(now: t)
    }

    public mutating func recordClick(at t: TimeInterval) {
        lastClick = t
        hovers.removeAll()
    }

    /// A physical press at a point; `disabled` when accessibility reports the control under it as
    /// disabled. Counts as a click for the hover signal too.
    public mutating func recordPress(at t: TimeInterval, x: Double, y: Double, disabled: Bool) {
        recordClick(at: t)
        if disabled { blockedPresses.append(t) }
        presses.append((t, x, y))
        trim(now: t)
    }

    public mutating func recordAppSwitch(to bundleID: String, at t: TimeInterval) {
        if switches.last?.bundleID == bundleID { return }
        switches.append((bundleID, t))
        trim(now: t)
    }

    private mutating func trim(now: TimeInterval) {
        undos.removeAll { now - $0 > Self.window }
        hovers.removeAll { now - $0.at > Self.window }
        switches.removeAll { now - $0.at > Self.appSwitchWindow }
        blockedPresses.removeAll { now - $0 > Self.window }
        presses.removeAll { now - $0.at > Self.window }
        if blockedPresses.count > Self.capacity { blockedPresses.removeFirst(blockedPresses.count - Self.capacity) }
        if presses.count > Self.capacity { presses.removeFirst(presses.count - Self.capacity) }
        if undos.count > Self.capacity { undos.removeFirst(undos.count - Self.capacity) }
        if hovers.count > Self.capacity { hovers.removeFirst(hovers.count - Self.capacity) }
        if switches.count > Self.capacity { switches.removeFirst(switches.count - Self.capacity) }
    }

    /// Full strength for the first half of the window after the latest event, then a linear fade
    /// to 0 at the end of the window.
    private static func fade(lastEvent: TimeInterval?, now: TimeInterval, window: TimeInterval) -> Double {
        guard let lastEvent else { return 0 }
        let age = now - lastEvent
        let half = window / 2
        if age <= half { return 1 }
        return max(0, 1 - (age - half) / half)
    }

    public struct Signals: Sendable, Equatable {
        public var undo: Double
        public var hover: Double
        public var appSwitch: Double
        public var blockedPress: Double = 0
        public var repeatPress: Double = 0
    }

    public func signals(at now: TimeInterval) -> Signals {
        let u = undos.filter { now - $0 <= Self.window && $0 <= now }
        let undoStrength = min(1, Double(u.count) / Double(Self.undoThreshold))
        let undo = undoStrength * Self.fade(lastEvent: u.max(), now: now, window: Self.window)

        let h = hovers.filter { now - $0.at <= Self.window && $0.at <= now && $0.at > lastClick }
        let distinct = Set(h.map(\.container)).count
        let hoverStrength = distinct >= 2 ? min(1, Double(distinct) / Double(Self.hoverThreshold)) : 0
        let hover = hoverStrength * Self.fade(lastEvent: h.map(\.at).max(), now: now, window: Self.window)

        let s = switches.filter { now - $0.at <= Self.appSwitchWindow && $0.at <= now }
        let switchStrength = min(1, Double(s.count) / Double(Self.appSwitchThreshold))
        let appSwitch = switchStrength * Self.fade(lastEvent: s.map(\.at).max(), now: now, window: Self.appSwitchWindow)

        let b = blockedPresses.filter { now - $0 <= Self.window && $0 <= now }
        let blockedStrength = min(1, Double(b.count) / Double(Self.blockedThreshold))
        let blocked = blockedStrength * Self.fade(lastEvent: b.max(), now: now, window: Self.window)

        // The run of presses, newest first, that all landed near the newest one.
        let recent = presses.filter { now - $0.at <= Self.window && $0.at <= now }
        var run = 0
        if let last = recent.last {
            for p in recent.reversed() {
                guard hypot(p.x - last.x, p.y - last.y) <= Self.repeatRadius else { break }
                run += 1
            }
        }
        let repeatStrength = run >= 2 ? min(1, Double(run - 1) / Double(Self.repeatThreshold - 1)) : 0
        let repeatPress = repeatStrength * Self.fade(lastEvent: recent.last?.at, now: now, window: Self.window)

        return Signals(undo: undo, hover: hover, appSwitch: appSwitch, blockedPress: blocked, repeatPress: repeatPress)
    }

    /// Frustration score in 0...1.
    public func score(at now: TimeInterval) -> Double {
        let s = signals(at: now)
        let calm = (1 - Self.weights.undo * s.undo)
            * (1 - Self.weights.hover * s.hover)
            * (1 - Self.weights.appSwitch * s.appSwitch)
            * (1 - Self.weights.blocked * s.blockedPress)
            * (1 - Self.weights.repeatPress * s.repeatPress)
        return min(1, max(0, 1 - calm))
    }
}
