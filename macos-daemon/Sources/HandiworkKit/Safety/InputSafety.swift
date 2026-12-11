import AppKit
import ApplicationServices
import Carbon
import Foundation

/// AX identities are immutable CF references. CFEqual compares the actual remote elements,
/// even when AX returns a new wrapper, or two fields have identical labels.
public struct InputFocus: @unchecked Sendable, Equatable {
    let pid: pid_t
    let window: CFTypeRef
    let field: CFTypeRef
    let recordable: Bool
    var name = ""
    /// `name` by part (title, description), each judged on its own for the Replace exemptions.
    /// Empty when `name` was not built from parts: then `name` is the one part.
    var nameParts: [String] = []
    /// What a click at this point says besides `name`: the words static text or a heading shows
    /// (its AXValue; `RecordedTarget.judged`). In a web page a click at a button's text or icon hits
    /// the text or icon, and either may carry the words: the text "Delete account" in a button named
    /// "Row 1" (Gemini reviews).
    var words = ""
    /// The role of what `name` and `words` describe when it is not `role`'s: the control a part sits
    /// in, or in a web page whose hit test answered with the page or a wrapper, what was found under
    /// the point (`RecordedTarget.deepest`). Its exemptions apply (a text field named Replace, the
    /// menu item "Find and Replace…"). Nil otherwise.
    var judgedRole: String?
    /// The name of the control the clicked text or icon sits in, when that name does not cover its
    /// words (a "×" in a button named "Delete account"), judged with `controlRole`; empty otherwise.
    var control = ""
    /// `control` by part, as `nameParts`.
    var controlParts: [String] = []
    var controlRole: String?
    var role = ""
    var windowTitle = ""
    /// The field sits inside a web page (an AXWebArea ancestor): browsers and Electron apps.
    var inWebArea = false
    /// A web page inside another web page: an iframe, or a webview inside an Electron app.
    var nestedWebArea = false
    /// The bundle identifier of the app that owns the field ("" when it cannot be read).
    var bundleID = ""
    /// A text field, text area, combo or search box, or anything whose value can be set.
    var editable = true
    /// Where the field sits on screen; lets two readings of a transient editor match.
    var frame: CGRect?
    /// The field's window is a sheet or a dialog (a Save sheet, an Export panel).
    var inDialog = false
    /// The field is the text box that owns the focused list option, not the focused element itself
    /// (a combobox reports its highlighted option as focused).
    var inferredOwner = false
    /// For a hit test at a point: the AXWindow the element itself sits in (its nearest window
    /// ancestor), which `window` (the app's focused window) may not be. Nil when unreadable.
    var ownWindow: CFTypeRef?
    /// Typing into a field the app never reports as focused (UnreportedFieldFocus): the actuator
    /// checks before every chunk that this field is still under the clicked point.
    var caret: ClickedCaret?
    /// AXEnabled, when the element reports it (a disabled field ignores the click that would put
    /// the caret in it).
    var enabled: Bool?
    /// The title of the default button (AXDefaultButton) of the sheet or window the element sits
    /// in, the button Return presses there ("" when there is none). Filled by
    /// `PhysicalInputProbe.returnTarget` for Return decisions only.
    var defaultButton = ""
    /// The element sits in a sheet or dialog whose default button could not be read (an error, not
    /// "none"): what Return presses there is unknown.
    var defaultButtonUnreadable = false
    /// The title and description of the sheet, dialog or alert the element sits in ("" otherwise):
    /// "Discard changes?" says what its OK does (Codex).
    var dialogName = ""
    /// A text field's AX parent (a Qt spin box's line edit sits in its AXIncrementor). Nil when
    /// not read.
    var parent: CFTypeRef?
    /// The takeover latch's count of physical key presses and clicks when a Return was judged on
    /// this focus: the actuator presses that Return only if no input came since (Codex: a Tab
    /// during the AX reads moved the focus to a composer).
    var inputsAtJudgement: Int?
    /// The element as an `ax_tree` would list it (identifier, role, subrole, title, description,
    /// frame), read the same way: what a typing step's `field` is compared with. Nil when unread.
    var node: AXNode?
    /// For a focused spin box (AXIncrementor): its one text field, which takes the keys, as an
    /// `ax_tree` would list it. Nil otherwise, or when it has no text field or more than one.
    var spinBoxField: AXNode?

    /// A menu, its bar or one of its items has focus: choosing an item closes the menu.
    public var isMenu: Bool { SystemInputProbe.menuRoles.contains(role) }

    /// One line for the log: app, window, field.
    public var summary: String {
        // What a click here was judged as, when that is not the element hit: the walk's find under
        // the point, or the hit's words and the control holding it.
        let judged = judgedRole.map { " -> \($0) '\(said)'" } ?? (said == name ? "" : " -> '\(said)'")
        return "pid \(pid) window '\(windowTitle)' \(role)\(editable ? "" : " (not editable)")\(recordable ? "" : " (not recorded)") '\(name)'\(judged)"
    }

    public static func == (lhs: Self, rhs: Self) -> Bool {
        lhs.pid == rhs.pid && CFEqual(lhs.window, rhs.window) && CFEqual(lhs.field, rhs.field)
    }

    /// Same app and same window, whichever field inside it has focus.
    public func sameWindow(as other: Self) -> Bool {
        pid == other.pid && CFEqual(window, other.window)
    }

    /// Focus moved from a control that is not a field to a field of a dialog this step opened:
    /// a menu command (File > Save…) or a button opened a sheet or panel of the same app, and its
    /// name field took the focus. Focus out of a menu lands in the same app's window or dialog.
    public func opened(from other: Self) -> Bool {
        pid == other.pid && !other.editable && (other.isMenu || inDialog)
    }

    /// The same field. In-place editors (Finder's rename field) can come back as a new
    /// accessibility object on every query, so the identical object or the same kind of field at
    /// the same place in the same window both count.
    public func sameField(as other: Self) -> Bool {
        if self == other { return true }
        guard sameWindow(as: other), !role.isEmpty, role == other.role, let a = frame, let b = other.frame else { return false }
        return abs(a.minX - b.minX) < 1 && abs(a.minY - b.minY) < 1 && abs(a.width - b.width) < 1 && abs(a.height - b.height) < 1
    }

    /// The same text field inside, when either focus is a spin box: the spin box can stay the same
    /// object while its child is swapped (Codex, round 26: typing that named no field went on into
    /// Duration after Current position). Always true for two other foci.
    public func sameSpinBoxChild(as other: Self) -> Bool {
        guard role == "AXIncrementor" || other.role == "AXIncrementor" else { return true }
        switch (spinBoxField, other.spinBoxField) {
        case (nil, nil): return true  // no one child field to read on either side: as before
        case let (mine?, theirs?): return FieldIdentity(theirs).matches(mine)
        default: return false  // a child came or went
        }
    }

    /// This spin box still holds `child`'s field: its one text field reads as `child` does. True
    /// when no one child can be read (Codex, round 28: the box kept its object while Qt swapped the
    /// clicked Current position for Duration before the typing).
    public func stillHolds(_ child: Self) -> Bool {
        guard let field = spinBoxField, let clicked = child.node else { return true }
        return FieldIdentity(clicked).matches(field)
    }

    /// This is a Qt spin box (an AXIncrementor) and `child` is its own text field. A click lands on
    /// the field, but the spin box reports the keyboard focus (Shotcut's player position; Codex:
    /// a replayed click and type in one plan was refused on the role mismatch).
    public func isSpinBox(holding child: Self) -> Bool {
        guard role == "AXIncrementor", child.role == "AXTextField", pid == child.pid, let parent = child.parent else { return false }
        return CFEqual(parent, field)
    }
}

extension InputFocus {
    /// Everything a click here says: its name, its words and the name of the control it sits in.
    public var said: String {
        [name, words, control].filter { !$0.isEmpty }.joined(separator: " ")
    }
}

/// Typing into the exact element the core verified (`execute_step.field`).
///
/// The daemon's own rules accept a field by window and frame: when its expected focus was not a
/// text field, any editable field of the window; when it was, the same kind of field at the same
/// place, so a replacement field there passes. That expected focus can also predate the look the
/// core accepted (it is read before the tree is built). The core names the field it verified in
/// that look instead, and only the element that matches it takes the keys.
extension FieldIdentity {
    /// Exactly this element: identifier, role, subrole, title and description equal (nil only to
    /// nil), and x, y, w and h of the frame each less than 1 point apart (two missing frames are
    /// equal). The frame alone is not enough: a replacement field at the same place differs in
    /// its identifier or name.
    public func matches(_ node: AXNode?) -> Bool {
        guard let node else { return false }
        guard node.identifier == identifier, node.role == role, node.subrole == subrole,
              node.title == title, node.description == description else { return false }
        switch (node.frame, frame) {
        case (nil, nil): return true
        case let (a?, b?):
            return abs(a.x - b.x) < 1 && abs(a.y - b.y) < 1 && abs(a.w - b.w) < 1 && abs(a.h - b.h) < 1
        default: return false
        }
    }

    /// The keys reach this element at `focus`: the focused element itself (or, for a combobox, the
    /// text box that owns its focused option, which `focus` already names), or the text field of a
    /// focused spin box (a Qt spin box reports focus on itself; its field takes the keys).
    public func reaches(_ focus: InputFocus?) -> Bool {
        guard let focus else { return false }
        return matches(focus.node) || (focus.role == "AXIncrementor" && matches(focus.spinBoxField))
    }

    /// Before each chunk: the keys still reach the element accepted at dispatch. The very element
    /// counts whatever it reads now (a text area grows as it is typed into); another element only
    /// when it matches this identity in the same window at the same place (an in-place editor such
    /// as Finder's rename field answers as a new object on every read).
    public func stillReached(_ now: InputFocus, accepted: InputFocus) -> Bool {
        // A spin box's text field is checked on every chunk, even when the spin box is the very
        // same object (Codex, round 25: Qt may swap its child, Current position for Duration).
        if now.role == "AXIncrementor" || accepted.role == "AXIncrementor" {
            return reaches(now) && (now == accepted || now.sameField(as: accepted))
        }
        return now == accepted || (reaches(now) && now.sameField(as: accepted))
            // Never for a spin box: its own frame says nothing of the text field inside it (Codex:
            // a replacement spin box holding a Duration field passed as the Current position one).
            || (now.role != "AXIncrementor" && accepted.role != "AXIncrementor" && now.sameWindow(as: accepted)
                && reaches(accepted) && Self.grewInPlace(now.node, from: accepted.node))
    }

    /// `now` is `accepted` grown or shrunk sideways with what was typed: the same identifier, role,
    /// subrole, title and description, the same top and height, and its left edge, centre or right
    /// edge where it was (each less than 1 point apart). Finder centres its rename field under the
    /// icon and answers it as a new object on every read: "untitled folder" at x 414, 82 wide, was
    /// x 405, 100 wide once it held "handiwork_reports" (fix47-check-2), so a name longer than one
    /// chunk stopped after the first. A field that moved down, or grew taller, is not this one.
    public static func grewInPlace(_ now: AXNode?, from accepted: AXNode?) -> Bool {
        guard let now, let accepted, now.identifier == accepted.identifier, now.role == accepted.role,
              now.subrole == accepted.subrole, now.title == accepted.title, now.description == accepted.description,
              let a = now.frame, let b = accepted.frame, abs(a.y - b.y) < 1, abs(a.h - b.h) < 1 else { return false }
        return abs(a.x - b.x) < 1 || abs((a.x + a.w / 2) - (b.x + b.w / 2)) < 1 || abs((a.x + a.w) - (b.x + b.w)) < 1
    }
}

/// Whether an approved shortcut may be posted to the focus it would land in now. Key events go to
/// whatever has focus, so a document or app that became active after approval would receive it.
/// Whether one window of the app holds a field's centre, for `soleWindow`: a window that may hold
/// it but whose frame or subrole cannot be read leaves the owner unknown.
public enum WindowOwnership: Equatable, Sendable {
    case owns, not, unknown

    /// Windows that can hold a field: Preview's Adjust Color panel is an AXSystemFloatingWindow
    /// (Codex, round 27).
    public static let normal: Set<String> = [
        "AXStandardWindow", "AXDialog", "AXFloatingWindow", "AXSystemDialog", "AXSystemFloatingWindow",
    ]

    public static func judge(frame: CGRect?, subrole: String?, subroleKnown: Bool, center: CGPoint) -> WindowOwnership {
        guard let frame else { return .unknown }  // it may hold the field
        guard frame.contains(center) else { return .not }
        // A window that holds the field and names no subrole may be a floating panel: neither
        // owner nor excluded (Codex, round 26). A named non-normal one (a desktop) is excluded.
        guard subroleKnown, let subrole, !subrole.isEmpty else { return .unknown }
        return normal.contains(subrole) ? .owns : .not
    }
}

public enum HotkeyTarget {
    /// - anchor: the focus read at approval, or after the plan's latest completed step.
    /// - afterCompletedStep: a step of this plan has completed. Such a step may have opened another
    ///   window of the same app (File > New, then Cmd+S), so only the app must still match.
    ///   Before any step has run, the shortcut must land in the very window that had focus at approval.
    /// An unreadable focus on either side is not evidence of a change and is allowed.
    public static func allows(anchor: InputFocus?, current: InputFocus?, afterCompletedStep: Bool) -> Bool {
        guard let anchor, let current else { return true }
        return afterCompletedStep ? current.pid == anchor.pid : current.sameWindow(as: anchor)
    }
}

/// Typing into a text field that never reports focus. Qt Quick (QML) fields, such as Shotcut's
/// filter search box and its filters' Duration fields, take the caret when clicked, but the app
/// keeps naming its window as the focused element: with the caret in Shotcut's search box,
/// `--probe-focus` read the AXWindow as focused and the field under the click as an AXTextField
/// with AXFocused = no (shotcut-b-1: every type step of the fade task was refused). A Cocoa app
/// with a focused field never names its bare window. So typing may go to the field the last click
/// landed on when all of these hold:
/// - the app names its window itself (not editable) as the focused element;
/// - that click landed on an editable field of the same app and window, at most `maxAge` ago,
///   and nothing but select-all was pressed since (the caller forgets the click otherwise);
/// - the same field is still under that point.
public enum UnreportedFieldFocus {
    /// A click, a look at the screen, a model call and the type step took about 10 s on Haiku.
    public static let maxAge: TimeInterval = 45

    /// Only an unmodified primary click on a text box puts a caret there (not a slider whose value
    /// is settable, not a right click).
    public static func setsCaret(action: ActionType, modifiers: [Modifier], target: InputFocus?) -> Bool {
        guard let target, [.click, .doubleClick].contains(action), modifiers.isEmpty else { return false }
        // Not a password field (`recordable` is false for a secure role or subrole), not disabled.
        return SystemInputProbe.textRoles.contains(target.role) && target.role != "AXSecureTextField"
            && target.recordable && target.enabled != false
    }

    /// The same field: the same accessibility object, or the same kind of field at the same place
    /// with the same name (a hit test can hand back a new object for the same control). Two
    /// unnamed fields at the same place are not taken for each other.
    public static func sameField(_ hit: InputFocus, as clicked: InputFocus) -> Bool {
        hit == clicked || (!clicked.name.trimmingCharacters(in: .whitespaces).isEmpty
                           && hit.name == clicked.name && hit.sameField(as: clicked))
    }

    static func ownedBy(_ field: InputFocus, _ window: CFTypeRef) -> Bool {
        guard let own = field.ownWindow else { return false }
        return CFEqual(own, window)
    }

    public static func allows(current: InputFocus?, clicked: InputFocus?, clickedAt: TimeInterval?,
                              now: TimeInterval, stillThere: InputFocus?) -> Bool {
        guard let current, let clicked, let clickedAt, let stillThere else { return false }
        return current.role == "AXWindow" && !current.editable
            && clicked.editable && clicked.sameWindow(as: current)
            && ownedBy(clicked, current.window) && ownedBy(stillThere, current.window)
            && now >= clickedAt && now - clickedAt <= maxAge
            && stillThere.editable && stillThere.enabled != false && sameField(stillThere, as: clicked)
    }

    /// Cmd+A keeps the caret in the field (select its text, then type over it); any other key
    /// may move it (Tab, Return, Escape), so the click is forgotten.
    public static func keepsCaret(key: String?, modifiers: [Modifier]) -> Bool {
        key?.lowercased() == "a" && modifiers == [.cmd]
    }
}

/// The field a click put the caret in, for the actuator to check again while it types. A class:
/// InputFocus carries one, and a struct cannot hold itself.
public final class ClickedCaret: @unchecked Sendable {
    public let point: CGPoint
    public let field: InputFocus
    /// The takeover latch's count of physical key presses and clicks when the field was clicked.
    public let inputs: Int

    public init(point: CGPoint, field: InputFocus, inputs: Int) {
        self.point = point
        self.field = field
        self.inputs = inputs
    }

    /// The clicked field is still the one under the point, in the same window, still enabled.
    public func holds(_ hit: InputFocus?) -> Bool {
        guard let hit, hit.editable, hit.enabled != false, let own = field.ownWindow else { return false }
        return UnreportedFieldFocus.ownedBy(hit, own) && UnreportedFieldFocus.sameField(hit, as: field)
    }
}

extension SystemInputProbe {
    public func focus(at point: CGPoint? = nil) -> InputFocus? {
        focus(at: point, within: Self.walkLimit)
    }

    /// How long the walk to what is at a point may take before a press.
    public static let walkLimit: Duration = .milliseconds(40)

    public func focus(at point: CGPoint?, within limit: Duration) -> InputFocus? {
        let system = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(system, 0.15)
        // Chrome answers "cannot complete" to the system-wide question while its web accessibility
        // is asleep; the frontmost app asked directly still answers, and a hit test wakes it.
        guard let app = AXRead.element(system, kAXFocusedApplicationAttribute) ?? Self.frontmostApplication(),
              let pid = AXRead.pid(app) else { return nil }
        let field: AXUIElement
        var inferred = false
        if let point {
            var hit: AXUIElement?
            guard AXUIElementCopyElementAtPosition(system, Float(point.x), Float(point.y), &hit) == .success,
                  let hit, AXRead.pid(hit) == pid else { return nil }
            field = hit
        } else {
            guard let focused = AXRead.element(app, kAXFocusedUIElementAttribute), AXRead.pid(focused) == pid else { return nil }
            // A combobox (VS Code's Command Palette, a web autocomplete) keeps the keys in its text
            // box but reports the highlighted option as focused (aria-activedescendant).
            if let owner = Self.comboboxOwner(of: focused) {
                field = owner
                inferred = true
            } else {
                field = focused
            }
        }
        // Finder's rename field (and other in-place editors) leaves the app with no focused
        // window; the field's own window or the app's main window still names it. While a menu is
        // open there is no focused window either; a menu command acts on the main window.
        guard let role = AXValueText.string(AXRead.value(field, kAXRoleAttribute)),
              let window = AXRead.element(app, kAXFocusedWindowAttribute) ?? AXRead.element(field, kAXWindowAttribute)
                ?? (Self.menuRoles.contains(role) ? AXRead.element(app, kAXMainWindowAttribute) : nil)
                ?? Self.owningWindow(of: field, in: app) else { return nil }
        var subrole: CFTypeRef?
        let status = AXUIElementCopyAttributeValue(field, kAXSubroleAttribute as CFString, &subrole)
        let known = status == .success || status == .attributeUnsupported || status == .noValue
        var secure = role == "AXSecureTextField" || AXValueText.string(subrole) == "AXSecureTextField"
        let webAreas = Self.webAreaCount(above: field)
        // What a click here is judged as: the element hit, or when the page or a wrapper answered the
        // hit test, what the page's tree has under the point (RecordedTarget.deepest; fourth Gemini
        // review). The walk stops at `limit` or when the kill switch trips: it runs just before a press.
        var judged = field
        if let point, webAreas > 0, !secure, Self.pageContainers.contains(role) {
            let until = ContinuousClock.now + limit
            judged = RecordedTarget.deepest(at: point, under: field,
                                            expired: { ContinuousClock.now >= until || self.latch.abort != nil },
                                            children: { AXRead.elements($0, kAXChildrenAttribute) },
                                            frame: Self.quickFrame(of:), layer: Self.layer(of:)) ?? field
        }
        let node = Self.judgedNode(judged)
        var lineage: [AXNode]?
        var verdict = RecordedTarget.judged(node, above: {
            if lineage == nil { lineage = Self.ancestors(of: judged) }
            return lineage ?? []
        })
        // A page's title says what the page is, not what a click on it does ("Sent - Gmail"), in a
        // frame too (fifth Gemini review).
        if point != nil, node.role == "AXWebArea" { verdict.name = "" }
        // A password field found under the point, or holding what is, is never recorded (fifth and
        // sixth Gemini reviews).
        if RecordedTarget.isSecure(role: node.role, subrole: node.subrole) || verdict.role == "AXSecureTextField"
            || lineage?.contains(where: { RecordedTarget.isSecure(role: $0.role, subrole: $0.subrole) }) == true {
            secure = true
        }
        let windowRole = AXValueText.string(AXRead.value(window, kAXRoleAttribute)) ?? ""
        let windowSubrole = AXValueText.string(AXRead.value(window, kAXSubroleAttribute)) ?? ""
        return InputFocus(pid: pid, window: window, field: field, recordable: known && !secure && !IsSecureEventInputEnabled(),
                          name: verdict.name, nameParts: verdict.nameParts,
                          words: verdict.words, judgedRole: verdict.role == role ? nil : verdict.role,
                          control: verdict.control, controlParts: verdict.controlParts, controlRole: verdict.controlRole,
                          role: role, windowTitle: AXValueText.string(AXRead.value(window, kAXTitleAttribute)) ?? "",
                          inWebArea: webAreas > 0, nestedWebArea: webAreas > 1,
                          bundleID: NSRunningApplication(processIdentifier: pid)?.bundleIdentifier ?? "",
                          editable: Self.isEditable(field, role: role), frame: Self.frame(of: field),
                          inDialog: windowRole == "AXSheet" || ["AXDialog", "AXSystemDialog"].contains(windowSubrole),
                          inferredOwner: inferred, ownWindow: point == nil ? nil : Self.windowAncestor(of: field),
                          enabled: AXRead.value(field, kAXEnabledAttribute) as? Bool,
                          parent: role == "AXTextField" ? AXRead.element(field, kAXParentAttribute) : nil,
                          node: LiveAXElement(ref: field).identity(),
                          spinBoxField: role == "AXIncrementor" ? Self.spinBoxField(of: field) : nil)
    }

    /// What Chrome's hit test may answer with in place of the element at the point: the page, a
    /// wrapper, a container, a table's row or cell, or a rich text editor holding controls (seventh
    /// Gemini review).
    static let pageContainers: Set<String> = RecordedTarget.containers.union(["AXRow", "AXCell", "AXTextArea"])

    /// The element a click is judged by, as a node: its identity, and the value of text or a heading.
    static func judgedNode(_ element: AXUIElement) -> AXNode {
        var node = LiveAXElement(ref: element).identity()
        if ["AXStaticText", "AXHeading"].contains(node.role) {
            node.value = AXValueText.string(AXRead.value(element, kAXValueAttribute))
        }
        return node
    }

    /// An element's parents, nearest first, as many as `RecordedTarget.judged` looks at.
    static func ancestors(of element: AXUIElement) -> [AXNode] {
        var above: [AXNode] = []
        var node = AXRead.element(element, kAXParentAttribute)
        while above.count < RecordedTarget.editorReach, let current = node {
            above.append(LiveAXElement(ref: current).identity())
            node = AXRead.element(current, kAXParentAttribute)
        }
        return above
    }

    /// How the walk to what is at a point treats `element` (`RecordedTarget.Layer`): one read (its
    /// role, and a text field's subrole).
    static func layer(of element: AXUIElement) -> RecordedTarget.Layer {
        let role = AXValueText.string(AXRead.value(element, kAXRoleAttribute)) ?? ""
        // Only a text field can be a password field: its subrole says so.
        let subrole = role == "AXTextField" ? AXValueText.string(AXRead.value(element, kAXSubroleAttribute)) : nil
        return RecordedTarget.layer(role: role, subrole: subrole)
    }

    /// A spin box's one text field, as the tree lists it (the core's `spin_box_field` takes the only
    /// AXTextField child of the focused AXIncrementor). Nil when there is none or more than one.
    static func spinBoxField(of box: AXUIElement) -> AXNode? {
        let fields = AXRead.elements(box, kAXChildrenAttribute).map { LiveAXElement(ref: $0).identity() }
            .filter { $0.role == "AXTextField" }
        return fields.count == 1 ? fields[0] : nil
    }

    public func returnTarget(_ focus: InputFocus?) -> InputFocus? {
        guard var focus, CFGetTypeID(focus.field) == AXUIElementGetTypeID(),
              CFGetTypeID(focus.window) == AXUIElementGetTypeID() else { return focus }
        let (title, unreadable, dialogName) = Self.defaultButton(above: focus.field as! AXUIElement, window: focus.window as! AXUIElement)
        focus.defaultButton = title
        focus.defaultButtonUnreadable = unreadable
        focus.dialogName = dialogName
        return focus
    }

    /// The static text inside a dialog, a few levels down: its message.
    static func messageText(of dialog: AXUIElement) -> [String] {
        var out: [String] = []
        var level = [dialog]
        var visited = 0
        for _ in 0..<4 {
            var next: [AXUIElement] = []
            for element in level {
                for child in AXRead.elements(element, kAXChildrenAttribute) {
                    visited += 1
                    if visited > 60 { return out }
                    if AXValueText.string(AXRead.value(child, kAXRoleAttribute)) == "AXStaticText" {
                        out += [kAXValueAttribute, kAXTitleAttribute, kAXDescriptionAttribute]
                            .compactMap { AXValueText.string(AXRead.value(child, $0)) }
                    }
                    next.append(child)
                }
            }
            level = next
        }
        return out
    }

    /// The default button of the nearest sheet or window above the element, else of the focused
    /// window: what Return would press there. `unreadable` when that container is a sheet or dialog
    /// and its default is unknown: the attribute is unsupported, the read failed, or the button has
    /// no readable name (Codex: each of these passed as "no default"). A known "none" is safe.
    static func defaultButton(above element: AXUIElement, window: AXUIElement) -> (title: String, unreadable: Bool, dialogName: String) {
        enum Read { case button(String), none, unknown }
        func read(_ container: AXUIElement) -> Read {
            var value: CFTypeRef?
            let status = AXUIElementCopyAttributeValue(container, kAXDefaultButtonAttribute as CFString, &value)
            if status == .noValue { return .none }
            guard status == .success, let value, CFGetTypeID(value) == AXUIElementGetTypeID() else { return .unknown }
            let button = value as! AXUIElement
            let name = [kAXTitleAttribute, kAXDescriptionAttribute]
                .compactMap { AXValueText.string(AXRead.value(button, $0)) }.joined(separator: " ")
            return name.trimmingCharacters(in: .whitespaces).isEmpty ? .unknown : .button(name)
        }
        func role(_ e: AXUIElement) -> String { AXValueText.string(AXRead.value(e, kAXRoleAttribute)) ?? "" }
        func subrole(_ e: AXUIElement) -> String { AXValueText.string(AXRead.value(e, kAXSubroleAttribute)) ?? "" }
        /// A sheet, dialog or alert by role or subrole, as the IPC contract names blocking dialogs
        /// (an editor's or a page's alert is an AXGroup with subrole AXApplicationAlertDialog; Codex).
        func dialogLike(_ role: String, _ subrole: String) -> Bool {
            let kind = (role + subrole).lowercased()
            return ["sheet", "dialog", "alert"].contains { kind.contains($0) }
        }
        var container: (element: AXUIElement, dialog: Bool)?
        var node: AXUIElement? = element
        for _ in 0..<12 {
            guard let current = node else { break }
            let r = role(current)
            let sub = r == "AXSheet" ? "" : subrole(current)
            if r == "AXSheet" || r == "AXWindow" || dialogLike(r, sub) {
                container = (current, dialogLike(r, sub))  // the reads that chose it; not read again (Codex)
                break
            }
            node = AXRead.element(current, kAXParentAttribute)
        }
        let box = container?.element ?? window
        let dialog = container?.dialog ?? dialogLike(role(window), subrole(window))
        // A dialog's name and its message: an alert with a neutral title and a generic OK says what
        // OK does only in its text ("Permanently delete this file?"; Codex).
        let name = dialog ? ([kAXTitleAttribute, kAXDescriptionAttribute]
            .compactMap { AXValueText.string(AXRead.value(box, $0)) } + messageText(of: box)).joined(separator: " ") : ""
        switch read(box) {
        case .button(let title): return (title, false, name)
        case .none: return ("", false, name)
        case .unknown: return ("", dialog, name)
        }
    }

    /// The nearest AXWindow above the element (Qt Quick fields answer no AXWindow attribute of
    /// their own, but their parent chain ends in the window).
    static func windowAncestor(of element: AXUIElement) -> AXUIElement? {
        if let window = AXRead.element(element, kAXWindowAttribute) { return window }
        var node = AXRead.element(element, kAXParentAttribute)
        for _ in 0..<40 {
            guard let current = node else { return nil }
            if AXValueText.string(AXRead.value(current, kAXRoleAttribute)) == "AXWindow" { return current }
            node = AXRead.element(current, kAXParentAttribute)
        }
        return nil
    }

    static let menuRoles: Set<String> = ["AXMenuItem", "AXMenuBarItem", "AXMenu", "AXMenuBar"]

    static func frontmostApplication() -> AXUIElement? {
        guard let front = NSWorkspace.shared.frontmostApplication else { return nil }
        let app = AXUIElementCreateApplication(front.processIdentifier)
        AXUIElementSetMessagingTimeout(app, 0.15)
        return app
    }

    /// With no focused window and no AXWindow on the field: the app's main window if the field
    /// lies inside it, else the one normal window that contains it (Finder also lists its
    /// full-screen desktop as a window), else nil rather than a guess between two windows.
    static func owningWindow(of field: AXUIElement, in app: AXUIElement) -> AXUIElement? {
        guard let box = frame(of: field) else { return nil }
        let center = CGPoint(x: box.midX, y: box.midY)
        if let main = AXRead.element(app, kAXMainWindowAttribute), frame(of: main)?.contains(center) == true { return main }
        return soleWindow(of: field, in: app)
    }

    /// The one normal window of the app that holds the field's centre, or nil. No main-window
    /// shortcut: for listing a field in a window's tree, two windows that both hold it are no
    /// evidence for either (Codex: a floating editor over the main window).
    static func soleWindow(of field: AXUIElement, in app: AXUIElement) -> AXUIElement? {
        guard let box = frame(of: field) else { return nil }
        let center = CGPoint(x: box.midX, y: box.midY)
        var owners: [AXUIElement] = []
        for window in AXRead.elements(app, kAXWindowsAttribute) {
            var subrole: CFTypeRef?
            let status = AXUIElementCopyAttributeValue(window, kAXSubroleAttribute as CFString, &subrole)
            let known = status == .success || status == .attributeUnsupported || status == .noValue
            switch WindowOwnership.judge(frame: frame(of: window), subrole: known ? AXValueText.string(subrole) : nil,
                                         subroleKnown: known, center: center) {
            case .owns: owners.append(window)
            case .unknown: return nil  // a window that may hold it cannot be read (Codex, round 25)
            case .not: continue
            }
        }
        return owners.count == 1 ? owners[0] : nil
    }

    public func pressMenuItem(at point: CGPoint, label: String) -> Bool {
        let system = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(system, 0.15)
        var hit: AXUIElement?
        guard AXUIElementCopyElementAtPosition(system, Float(point.x), Float(point.y), &hit) == .success else { return false }
        var node = hit
        for _ in 0..<3 {
            guard let current = node else { return false }
            let role = AXValueText.string(AXRead.value(current, kAXRoleAttribute)) ?? ""
            // Only menu-bar titles: opening a menu this way keeps the cursor off the menu bar, so
            // no other title is crossed. Items inside the menu still get a real click, because apps
            // can react differently to an accessibility press (Finder creates the folder but does
            // not open its name for editing).
            if role == "AXMenuBarItem" {
                let title = AXValueText.string(AXRead.value(current, kAXTitleAttribute)) ?? ""
                guard MenuMatch.matches(title: title, label: label) else { return false }
                if let enabled = AXRead.value(current, kAXEnabledAttribute) as? Bool, !enabled { return false }
                return AXUIElementPerformAction(current, kAXPressAction as CFString) == .success
            }
            node = AXRead.element(current, kAXParentAttribute)
        }
        return false
    }

    /// `frame(of:)` in one round trip to the app (the walk under a point reads many).
    static func quickFrame(of element: AXUIElement) -> CGRect? {
        var raw: CFArray?
        guard AXUIElementCopyMultipleAttributeValues(element, [kAXPositionAttribute, kAXSizeAttribute] as CFArray, [], &raw) == .success,
              let values = raw as? [CFTypeRef], values.count == 2,
              let origin = AXValueText.point(values[0]), let size = AXValueText.size(values[1]) else { return nil }
        return CGRect(origin: origin, size: size)
    }

    static func frame(of element: AXUIElement) -> CGRect? {
        guard let origin = AXValueText.point(AXRead.value(element, kAXPositionAttribute)),
              let size = AXValueText.size(AXRead.value(element, kAXSizeAttribute)) else { return nil }
        return CGRect(origin: origin, size: size)
    }

    static let textRoles: Set<String> = ["AXTextField", "AXTextArea", "AXComboBox", "AXSearchField", "AXSecureTextField"]

    static func isEditable(_ element: AXUIElement, role: String) -> Bool {
        if textRoles.contains(role) { return true }
        var settable: DarwinBoolean = false
        return AXUIElementIsAttributeSettable(element, kAXValueAttribute as CFString, &settable) == .success && settable.boolValue
    }

    static let listRoles: Set<String> = ["AXList", "AXTable", "AXOutline"]

    /// When focus sits on an option inside a list, the text box that owns that list, if one names
    /// it in AXOwns or AXLinkedUIElements (Chromium's mapping of aria-owns / aria-controls). A list
    /// that no text box claims gets nil: letters typed at a bare web list are often shortcuts.
    static func comboboxOwner(of option: AXUIElement) -> AXUIElement? {
        func role(_ element: AXUIElement) -> String { AXValueText.string(AXRead.value(element, kAXRoleAttribute)) ?? "" }
        guard !isEditable(option, role: role(option)) else { return nil }
        var chain: [AXUIElement] = []
        var node = AXRead.element(option, kAXParentAttribute)
        while let current = node, chain.count < 8 {
            chain.append(current)
            node = AXRead.element(current, kAXParentAttribute)
        }
        guard let index = chain.prefix(4).firstIndex(where: { listRoles.contains(role($0)) }) else { return nil }
        let list = chain[index]
        func claimsList(_ box: AXUIElement) -> Bool {
            ["AXOwns", "AXLinkedUIElements"].contains { attribute in
                linked(box, attribute).contains { CFEqual($0, list) }
            }
        }
        // Breadth first from the list's nearest ancestors outward, with a fixed budget of reads.
        var budget = 400
        for ancestor in chain[(index + 1)...] {
            var queue = [ancestor]
            while !queue.isEmpty, budget > 0 {
                let element = queue.removeFirst()
                budget -= 1
                if textRoles.contains(role(element)), claimsList(element) { return element }
                queue.append(contentsOf: AXRead.elements(element, kAXChildrenAttribute))
            }
        }
        return nil
    }

    static func linked(_ element: AXUIElement, _ attribute: String) -> [AXUIElement] {
        if let value = AXRead.value(element, attribute), CFGetTypeID(value) == AXUIElementGetTypeID() {
            return [value as! AXUIElement] // swiftlint:disable:this force_cast
        }
        return AXRead.elements(element, attribute)
    }

    /// How many web pages contain the element (the element itself included), walking up to 40
    /// parents: 0 native, 1 a page, 2 or more a frame or webview inside a page.
    static func webAreaCount(above element: AXUIElement) -> Int {
        var current: AXUIElement? = element
        var count = 0
        for _ in 0..<40 {
            guard let node = current else { break }
            if AXValueText.string(AXRead.value(node, kAXRoleAttribute)) == "AXWebArea" { count += 1 }
            current = AXRead.element(node, kAXParentAttribute)
        }
        return count
    }
}

/// Written directly on the hardware event-tap thread, read on the input queue. A short Esc
/// press or a movement followed by a return to the original point remains latched.
public final class TakeoverLatch: @unchecked Sendable {
    private let lock = NSLock()
    private var available: Bool
    private var delta = CGPoint.zero
    private var reason: AbortReason?
    private var physicalInputs = 0
    private var lastPhysicalSpace: TimeInterval?

    /// A key-down's time on `ProcessInfo.systemUptime`'s clock. `CGEvent.timestamp` is documented in
    /// nanoseconds, but hardware events on Apple silicon have been seen in mach ticks (1/24 µs), so
    /// take whichever reading lands within `slack` seconds before the tap received the event, and
    /// fall back to the receipt time when neither does.
    public static func keyDownUptime(timestamp: UInt64, receivedAt uptime: TimeInterval,
                                     ticksPerNanosecond: Double, slack: TimeInterval = 5) -> TimeInterval {
        let asNanoseconds = Double(timestamp) / 1_000_000_000
        let asTicks = Double(timestamp) / ticksPerNanosecond / 1_000_000_000
        for candidate in [asNanoseconds, asTicks] where candidate <= uptime && uptime - candidate <= slack {
            return candidate
        }
        return uptime
    }

    /// mach ticks per nanosecond on this Mac (1 on Intel, 0.024 on Apple silicon).
    public static let ticksPerNanosecond: Double = {
        var info = mach_timebase_info_data_t()
        mach_timebase_info(&info)
        return Double(info.denom) / Double(info.numer)
    }()

    public static func allowsSpaceModifiers(_ flags: CGEventFlags) -> Bool {
        flags.intersection([.maskCommand, .maskControl, .maskAlternate, .maskShift]).isEmpty
    }

    public func spaceKeyDown(pid: Int64, state: Int64, at time: TimeInterval) {
        guard pid == 0, state == Int64(CGEventSourceStateID.hidSystemState.rawValue) else { return }
        lock.withLock { if available { lastPhysicalSpace = time } }
    }

    func acceptsSpace(at now: TimeInterval, since awaitingSince: TimeInterval, window: TimeInterval,
                      benchmark: Bool) -> Bool {
        lock.withLock {
            guard available else { return false }
            if benchmark { return true }
            guard let lastPhysicalSpace, lastPhysicalSpace > awaitingSince, lastPhysicalSpace <= now,
                  now - lastPhysicalSpace <= window else { return false }
            self.lastPhysicalSpace = nil
            return true
        }
    }

    public init(available: Bool = false) { self.available = available }
    public var isAvailable: Bool { lock.withLock { available } }
    public func setAvailable(_ enabled: Bool) {
        lock.withLock {
            available = enabled
            if !enabled { reason = .cancelled; lastPhysicalSpace = nil }
        }
    }
    /// macOS disabled the takeover tap (a callback timeout, or user input): input went unwatched
    /// for a moment, so whatever is armed now aborts. `recovered` says whether the tap was enabled
    /// again; if it was, the next `arm()` (the next plan) works as before.
    public func tapInterrupted(recovered: Bool) {
        lock.withLock {
            lastPhysicalSpace = nil
            available = recovered
            reason = .cancelled
        }
    }
    public func arm() {
        lock.withLock {
            delta = .zero
            reason = available ? nil : .cancelled
        }
    }
    /// True when this move is the one that set the abort reason (the tap logs where it came from).
    @discardableResult
    public func move(dx: Double, dy: Double) -> Bool {
        lock.withLock {
            delta.x += dx
            delta.y += dy
            let distance = max(hypot(dx, dy), hypot(delta.x, delta.y))
            guard reason == nil && distance > KillSwitch.thresholdPoints else { return false }
            reason = .mouseDrift(distance)
            return true
        }
    }
    public func escape() { lock.withLock { reason = .escape } }
    /// A physical key press or click (not Handiwork's own): it may have moved a caret that the app
    /// never reports (UnreportedFieldFocus), so a remembered click no longer says where keys go.
    public func input() { lock.withLock { physicalInputs += 1 } }
    public var inputs: Int { lock.withLock { physicalInputs } }
    public var abort: AbortReason? { lock.withLock { reason } }
}
