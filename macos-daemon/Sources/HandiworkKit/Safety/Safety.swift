import CoreGraphics
import Foundation

/// Hard rule 2: the kill-switch decision. Pure, local, never waits on IPC.
public enum KillSwitch {
    /// Physical drift, in points, beyond which execution aborts. Exactly 18 pt does not abort.
    public static let thresholdPoints: CGFloat = 18

    public static func distance(_ a: CGPoint, _ b: CGPoint) -> CGFloat {
        hypot(a.x - b.x, a.y - b.y)
    }

    /// `expected position, actual position, threshold -> abort?`
    public static func shouldAbort(expected: CGPoint, actual: CGPoint, threshold: CGFloat = thresholdPoints) -> Bool {
        distance(expected, actual) > threshold
    }

    /// Distance from `p` to the segment `a`–`b`.
    public static func distance(from p: CGPoint, toSegment a: CGPoint, _ b: CGPoint) -> CGFloat {
        let abx = b.x - a.x
        let aby = b.y - a.y
        let len2 = abx * abx + aby * aby
        guard len2 > 0 else { return distance(p, a) }
        let t = max(0, min(1, ((p.x - a.x) * abx + (p.y - a.y) * aby) / len2))
        return distance(p, CGPoint(x: a.x + t * abx, y: a.y + t * aby))
    }

    /// During a glide the window server may not have applied the newest synthetic move yet, so the
    /// real cursor is expected somewhere on the last posted segment. Abort when it is farther than
    /// `threshold` from that segment.
    public static func shouldAbort(actual: CGPoint, segmentFrom a: CGPoint, to b: CGPoint, threshold: CGFloat = thresholdPoints) -> Bool {
        distance(from: actual, toSegment: a, b) > threshold
    }
}

/// Hard rule 3: the destructive gate. Pure.
extension AbortReason {
    var confirmReason: ConfirmReason {
        switch self {
        case .escape: .esc
        case .mouseDrift: .mouseJiggle
        case .focusChanged, .consequential: .focusChanged
        case .cancelled: .timeout
        }
    }
}

public enum DestructiveGate {
    /// `judgeReturn: false` leaves Return to the check made just before it runs (a Return later in
    /// a plan lands wherever the earlier steps put the focus, which is unknowable at preview time).
    /// `caretTarget` is the clicked field typed keys reach when the app names only its window as
    /// focused (UnreportedFieldFocus); a Return is judged against it too.
    static func consequential(label: String, text: String?, key: String?, modifiers: [Modifier]? = nil,
                              keyTarget: InputFocus? = nil, caretTarget: InputFocus? = nil,
                              judgeReturn: Bool = true) -> Bool {
        if let key = key?.lowercased() {
            // A plain Delete in a focused text field edits text (fix40-check-1: a Backspace in VS
            // Code's editor waited for Space); anywhere else it deletes the item. Like Return, a
            // later step's key is judged against the live focus just before it runs.
            if judgeReturn && isDeleteKey(key) && !deleteEditsText(keyTarget, modifiers: modifiers) { return true }
            if judgeReturn && KeyCodes.pressesReturn(key, modifiers: modifiers ?? [])
                && returnNeedsConfirmation(keyTarget, caret: caretTarget) { return true }
        }
        // What is clicked or named is judged by the core's own word list (hybrid_grounder.DESTRUCTIVE,
        // but Replace, which replacesSomething judges with its exceptions): the daemon is the only check
        // on a control that came under a step after the core looked ("Remove account"; third Gemini
        // review). Typed text keeps the short list: typing "remove the duplicates" is not consequential.
        let named = #"\b(delet\w*|trash|eras\w*|remov\w*|discard\w*|send\w*|sent|submit|pay\w*|purchas\w*|buy|overwrit\w*|"#
            + #"empt(?:y|ies|ied|ying)\s+(?:the\s+)?(?:trash|bin|recycl\w*|cache\w*|folder|mailbox|junk|spam|deleted\w*|cart)|"#
            + #"reformat\w*|format(?: the| a)? (?:disk|drive|volume)|rm|unlink|rmdir)\b"#
        let typed = #"\b(delete|erase|send|pay|purchase|overwrite|rm|reformat)\b"#
        return label.range(of: named, options: [.regularExpression, .caseInsensitive]) != nil
            || (text ?? "").range(of: typed, options: [.regularExpression, .caseInsensitive]) != nil
    }

    /// Typed text that holds a line break: the actuator presses Return for it, so it is judged as a
    /// Return (a typed "hi\n" in a chat box would otherwise send without Space).
    public static func typesReturn(_ text: String?) -> Bool {
        text?.utf16.contains(where: KeyCodes.isLineBreak) ?? false
    }

    /// The physical Delete keys: "backspace" is the Delete key too (Cmd+Backspace in Finder is Move
    /// to Trash), and the wire spells forward delete "forward_delete".
    public static func isDeleteKey(_ key: String?) -> Bool {
        guard let key = key?.lowercased() else { return false }
        let deleteKeys: Set<CGKeyCode> = [0x33, 0x75]
        return key == "forwarddelete" || KeyCodes.named[key].map(deleteKeys.contains) == true
    }

    /// A Delete key with no modifier, in an editable text field, text area or search field, edits
    /// that text. Unknown focus, any modifier, or any other control (a combo box: a recipient
    /// picker's Backspace removes a token; Codex) counts as deleting something.
    public static func deleteEditsText(_ target: InputFocus?, modifiers: [Modifier]?) -> Bool {
        // The focused element itself, not the text box inferred for a focused list option: there
        // Backspace may remove the option (a recipient token; Codex, eleventh review).
        guard let target, (modifiers ?? []).isEmpty, !target.inferredOwner else { return false }
        return target.editable && textEditors.contains(target.role)
    }

    /// The live control under a click is a Replace (Save sheet's Replace, a find bar's Replace
    /// All), which overwrites. Not the find widget's "Toggle Replace" (it shows the replace field),
    /// a menu item that opens a dialog ("Find and Replace…"), or a text field named Replace.
    /// Judged on the control's name and on the words under the point (`InputFocus.words`): in a web
    /// page a click on a Replace button's text hits the text (Gemini review).
    /// "Toggle Replace" is exempt only as a toggle control's whole name, glyphs aside ("▸ Toggle
    /// Replace"), as in the core; text inside the toggle is judged as the toggle (`judged`), and
    /// "Toggle Replace All" is a Replace (eighth Gemini review).
    /// In a web page the exemptions go by the element found under the point (`judgedRole`).
    public static func replacesSomething(_ target: InputFocus) -> Bool {
        // What was clicked is judged with its role, and the control it sits in with the control's
        // (sixth Gemini review: "Replace All" text in a menu item "More options…").
        // A name is judged by part: a title "Replace All" is not exempted by a description ending
        // in "…" (seventh Gemini review).
        let role = target.judgedRole ?? target.role
        let names = target.nameParts.isEmpty ? [target.name] : target.nameParts
        let controls = target.controlParts.isEmpty ? [target.control] : target.controlParts
        return (names + [target.words]).contains { replaces($0, as: role) }
            || target.controlRole.map { controlRole in controls.contains { replaces($0, as: controlRole) } } == true
    }

    static func replaces(_ said: String, as role: String) -> Bool {
        if textEditors.contains(role) { return false }
        let name = said.trimmingCharacters(in: .whitespaces)
        // VS Code's "Toggle Replace" only shows the replace field: that control, by that whole name
        // (glyphs aside), as the core judges it. The phrase used to be struck out of any name, so
        // "Toggle Replace All" passed (eighth Gemini review).
        if toggles.contains(role),
           name.range(of: #"^\W*toggle\s+replace\W*$"#, options: [.regularExpression, .caseInsensitive]) != nil {
            return false
        }
        guard name.range(of: #"\breplac\w*"#, options: [.regularExpression, .caseInsensitive]) != nil else { return false }
        return !(role == "AXMenuItem" && (name.hasSuffix("…") || name.hasSuffix("...")))
    }

    /// The roles a "Toggle Replace" control has (the core's `risk_for` uses the same).
    static let toggles: Set<String> = ["AXButton", "AXCheckBox", "AXDisclosureTriangle"]

    /// Roles whose Delete key edits text.
    static let textEditors: Set<String> = ["AXTextField", "AXTextArea", "AXSearchField", "AXSecureTextField"]

    /// Fields where Return sends or posts rather than confirming a name or a dialog.
    static let messageBox = #"\b(message|reply|comment|chat|compose|post|tweet|send|e-?mail)\b"#

    /// Return confirms a rename or a native dialog, but sends a message or submits a web form.
    /// Autopilot may press it only when the daemon itself reads the focused field and finds a native
    /// field (no web area above it), or a field of a code editor built as a web page, whose name does
    /// not look like a message box. Unknown focus counts as needing Space.
    public static func returnNeedsConfirmation(_ target: InputFocus?) -> Bool {
        guard let target else { return true }
        if target.name.range(of: messageBox, options: [.regularExpression, .caseInsensitive]) != nil { return true }
        // Return in a sheet or dialog presses its default button (Codex: "draft\n" typed into the
        // name field of a sheet whose default button is Delete would delete on autopilot).
        if destructiveDefault(target.defaultButton) || target.defaultButtonUnreadable { return true }
        // A dialog named for its consequence ("Discard changes?") with a generic OK (Codex).
        if destructiveDefault(target.dialogName) { return true }
        guard target.inWebArea else { return false }
        // A code editor built as a web page (VS Code, Cursor) is a native editor for this purpose:
        // Return there adds a line, opens the file picked in Quick Open or runs the picked command.
        // Its terminal and console run what was typed, and a page it shows (a webview) is a page.
        guard codeEditors.contains(target.bundleID), !target.nestedWebArea else { return true }
        return target.name.range(of: commandLine, options: [.regularExpression, .caseInsensitive]) != nil
    }

    /// Judges the focused element and, when typed keys reach a clicked field the app never reports
    /// as focused (`caret`), that field as well (Codex: a Qt window that names only itself as
    /// focused passed a Return into a clicked "Message" field on the window's neutral title).
    public static func returnNeedsConfirmation(_ target: InputFocus?, caret: InputFocus?) -> Bool {
        // An app that names only its bare window as focused, with no clicked field known to hold
        // the caret, gives Return no known recipient (Codex: once the click had expired, a Return
        // into a QML "Message" field was judged on the window's neutral title).
        if caret == nil, let target, target.role == "AXWindow", !target.editable { return true }
        return returnNeedsConfirmation(target) || (caret.map { returnNeedsConfirmation($0) } ?? false)
    }

    /// Default buttons that Return must not press without Space.
    static let destructiveButton =
        #"\b(delet\w*|eras\w*|remov\w*|trash|discard\w*|replac\w*|overwrit\w*|send|submit|pay|purchase|buy|empty|format|reformat|revert|rm)\b"#

    static func destructiveDefault(_ name: String) -> Bool {
        name.range(of: destructiveButton, options: [.regularExpression, .caseInsensitive]) != nil
    }

    /// Electron code editors whose whole window is one web page.
    static let codeEditors: Set<String> = [
        "com.microsoft.VSCode", "com.microsoft.VSCodeInsiders", "com.vscodium", "com.todesktop.230313mzl4w4u92",
    ]

    /// Fields where Return runs a command.
    static let commandLine = #"\b(terminal|console|shell|command line)\b"#

    /// The risk the daemon enforces for a step: the higher of what `execute_step` says and what the
    /// plan preview said for the same step, so a core cannot downgrade a destructive step.
    public static func effectiveRisk(of step: ExecuteStepPayload, previewRisk: RiskLevel?) -> RiskLevel {
        max(step.riskLevel, previewRisk ?? .safe)
    }

    /// Returns `.destructiveNotConfirmed` when the step must be refused.
    ///
    /// A destructive step runs only when the message says `confirmed: true` **and** the daemon itself
    /// saw the user press Space for that plan. Autopilot never satisfies the gate.
    public static func refusal(
        for step: ExecuteStepPayload,
        previewRisk: RiskLevel? = nil,
        spaceApprovedPlans: Set<String>
    ) -> ExecutionErrorCode? {
        guard effectiveRisk(of: step, previewRisk: previewRisk) == .destructive else { return nil }
        if step.confirmed && spaceApprovedPlans.contains(step.planID) { return nil }
        return .destructiveNotConfirmed
    }

    /// The literal contract rule: `destructive` and `confirmed != true` is refused.
    public static func isRefused(riskLevel: RiskLevel, confirmed: Bool) -> Bool {
        riskLevel == .destructive && !confirmed
    }
}

/// What to do when a `flight_path_preview` arrives.
public enum ConfirmationPolicy: Equatable, Sendable {
    /// Show the path for `delay` seconds, then approve with reason `autopilot`.
    case autoConfirm(delay: TimeInterval)
    /// Wait for Space or Esc.
    case awaitUser(HoldReason)

    public var heldFor: HoldReason? {
        if case .awaitUser(let reason) = self { return reason }
        return nil
    }

    public static let autopilotDelay: TimeInterval = 0.4

    public static let sensitiveBundleIDs: Set<String> = [
        "com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp-Stable", "com.mitchellh.ghostty",
        "net.kovidgoyal.kitty", "io.alacritty", "com.github.wez.wezterm", "com.1password.1password",
        "com.agilebits.onepassword7", "com.bitwarden.desktop", "com.apple.keychainaccess", "com.apple.Passwords",
        "org.keepassxc.keepassxc", "com.apple.DiskUtility", "com.apple.ActivityMonitor", "com.apple.systempreferences",
    ]

    /// Sensitive apps the benchmark runs tasks in. Only `Config.benchmarkAutopilot` exempts them, and
    /// the app never sets that (see `RuntimeTuning.benchmarkAutopilot`).
    public static let benchmarkExemptBundleIDs: Set<String> = ["com.apple.systempreferences"]

    static func isSensitive(_ bundleID: String, benchmark: Bool = false, defaults: UserDefaults = .standard) -> Bool {
        let extra = defaults.array(forKey: "extraSensitiveApps") ?? []
        if extra.contains(where: { ($0 as? String)?.caseInsensitiveCompare(bundleID) == .orderedSame }) { return true }
        func listed(_ set: Set<String>) -> Bool { set.contains { $0.caseInsensitiveCompare(bundleID) == .orderedSame } }
        return listed(sensitiveBundleIDs) && !(benchmark && listed(benchmarkExemptBundleIDs))
    }

    public static func decide(_ preview: FlightPathPreviewPayload, autopilotAllowed: Bool,
                              frontmostBundleID: String?, benchmark: Bool = false,
                              autopilotDelay: TimeInterval = autopilotDelay) -> ConfirmationPolicy {
        if preview.hasDestructiveStep { return .awaitUser(.destructive) }
        guard autopilotAllowed else { return .awaitUser(.autopilotOff) }
        guard let frontmostBundleID, !frontmostBundleID.isEmpty else { return .awaitUser(.unknownApp) }
        if isSensitive(frontmostBundleID, benchmark: benchmark) { return .awaitUser(.sensitiveApp) }
        if preview.notice?.isEmpty == false { return .awaitUser(.notice) }
        guard preview.autoConfirm else { return .awaitUser(.autopilotOff) }
        return .autoConfirm(delay: autopilotDelay)
    }

    /// Plan-scoped hotkeys to register while the preview is on screen. Space only when the user is
    /// actually asked to confirm; Esc always, so an autopilot preview can still be cancelled.
    public var hotkeys: Set<PlanHotkey> {
        switch self {
        case .autoConfirm: [.escape]
        case .awaitUser: [.space, .escape]
        }
    }
}

public enum PlanHotkey: String, Sendable, Hashable, CaseIterable {
    case space
    case escape
}

/// Field validation for `execute_step`. Returns a human-readable problem or nil.
public enum StepValidator {
    public static func problem(with step: ExecuteStepPayload) -> String? {
        func finite(_ v: Double?) -> Bool { v.map(\.isFinite) ?? false }
        if step.field != nil && step.action != .type { return "field is only for a type step" }
        switch step.action {
        case .click, .doubleClick, .rightClick:
            if !(finite(step.x) && finite(step.y)) { return "\(step.action.rawValue) needs x and y" }
        case .scroll:
            if !(finite(step.x) && finite(step.y)) { return "scroll needs x and y" }
            let dx = step.dx ?? 0
            let dy = step.dy ?? 0
            if !dx.isFinite || !dy.isFinite || (dx == 0 && dy == 0) { return "scroll needs a non-zero dx or dy" }
        case .type:
            if (step.text ?? "").isEmpty { return "type needs text" }
        case .hotkey:
            guard let key = step.key, !key.isEmpty else { return "hotkey needs key" }
            if KeyCodes.virtualKey(for: key) == nil && key.count != 1 { return "unknown key '\(key)'" }
        }
        return nil
    }
}

/// Which approved step an `execute_step` may run. The core skips an approved step that is already
/// done (a checkbox already set), so any step still remaining in the plan is admitted when every
/// field matches the preview; the remaining steps before it are dropped as skipped and can never run
/// later. A step already run or skipped, an unknown step, or one whose fields differ is refused.
public enum StepOrder {
    /// The admitted step's position in `remaining`, or nil when the step must be refused.
    public static func admit(_ step: ExecuteStepPayload, remaining: [PlanStep]) -> Int? {
        guard let i = remaining.firstIndex(where: { $0.stepID == step.stepID }) else { return nil }
        let planned = remaining[i]
        guard planned.action == step.action, planned.x == step.x, planned.y == step.y,
              planned.text == step.text, planned.key == step.key, (planned.modifiers ?? []) == step.modifiers,
              planned.dx == step.dx, planned.dy == step.dy else { return nil }
        return i
    }
}

/// Which halo the overlay shows. Local frustration only colours an otherwise idle halo; anything
/// the core asked for (thinking, executing, healing...) wins, and local execution wins over all.
public enum HaloResolver {
    public static let frustratedOn = 0.75
    public static let frustratedOff = 0.6

    public static func resolve(coreState: HaloState, frustration: Double, wasFrustrated: Bool, locallyExecuting: Bool) -> HaloState {
        if locallyExecuting { return .executing }
        guard coreState == .idle || coreState == .frustrated else { return coreState }
        let threshold = wasFrustrated ? frustratedOff : frustratedOn
        if frustration >= threshold { return .frustrated }
        return coreState == .frustrated ? .frustrated : .idle
    }
}

/// Exponential reconnect backoff: 0.5 s doubling to a 5 s cap, reset after a good connection.
public struct Backoff: Sendable, Equatable {
    public let initial: TimeInterval
    public let maximum: TimeInterval
    private var current: TimeInterval

    public init(initial: TimeInterval = 0.5, maximum: TimeInterval = 5) {
        self.initial = initial
        self.maximum = maximum
        current = initial
    }

    public mutating func next() -> TimeInterval {
        let d = current
        current = min(maximum, current * 2)
        return d
    }

    public mutating func reset() {
        current = initial
    }
}
