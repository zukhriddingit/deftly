import CoreGraphics
import Foundation

/// The element a recorded click is bound to.
///
/// macOS hit-testing can return a part of the control that was clicked: in Chrome, the text inside
/// a button, or the group around a radio button whose own frame holds the point. A skill that looks
/// for that text or group cannot find it again, and a repair that finds the button is refused as
/// another kind of element, so a skill recorded a moment earlier failed on its first replay. The
/// element recorded is the control itself, read from the window tree taken at the same click.
public enum RecordedTarget {
    /// Controls that a click operates. Text inputs are left out: a click in one places the caret
    /// at that point, and binding it to the field would move the replayed click to its centre.
    public static let controls: Set<String> = [
        "AXButton", "AXMenuItem", "AXMenuBarItem", "AXCheckBox", "AXRadioButton", "AXPopUpButton",
        "AXLink", "AXTab", "AXDisclosureTriangle", "AXSwitch",
    ]
    /// Parts of a control that hit-testing can return in its place (a heading inside a link).
    public static let parts: Set<String> = ["AXStaticText", "AXImage", "AXHeading"]
    /// Plain wrappers a part may sit in inside its control (`<button><div><span>`).
    static let maxWrappers = 3

    /// The control behind `hit` at `point` (global top-left points), with its ancestors nearest
    /// first; otherwise `hit` unchanged. `tree` is the focused window's tree read at the same click.
    ///
    /// - A control stays as it is.
    /// - A part becomes the control that holds it (`enclosingControl`) when the control has a name
    ///   and every word of the part is a word of that name (`covers`). Otherwise the part is kept,
    ///   and its words name the step and set its risk: a button labelled "Account action" around
    ///   the text "Delete account" stays "Delete account". The core also judges a kept part by the
    ///   name of the control it sits in, so "Confirm" inside a button named "Delete draft" is risky.
    /// - A plain group in web content becomes the smallest enabled control under the point among
    ///   its own descendants in the tree, or the text under the point inside that control when the
    ///   control's name does not cover it (the same rule). The group must be found in the tree
    ///   without doubt: a backdrop the size of the page is never mistaken for the wrapper behind it.
    ///   An unnamed group with no control under the point becomes the control it sits in, if any.
    /// - Anything else (a text field, a cell, a list) stays as reported.
    public static func refine(_ hit: AXHit, at point: CGPoint, tree: [AXNode]?) -> (node: AXNode, ancestors: [AXNode]) {
        let kept = (hit.node, hit.ancestors)
        if controls.contains(hit.node.role) { return kept }
        if parts.contains(hit.node.role) {
            let a = hit.ancestors
            guard let i = enclosingControl(a), promotes(hit.node, to: a[i]) else { return kept }
            return (a[i], Array(a.dropFirst(i + 1)))
        }
        guard hit.node.role == "AXGroup" else { return kept }
        if let tree, let i = AXSelectorBuilder.findIndex(of: hit.node, ancestors: hit.ancestors, in: tree),
           inWebArea(i, tree),
           let j = smallest(under: i, at: point, in: tree, where: { controls.contains($0.role) && $0.enabled != false }) {
            if let p = smallest(under: j, at: point, in: tree, where: { parts.contains($0.role) }), !promotes(tree[p], to: tree[j]) {
                return (tree[p], AXTreeBuilder.ancestors(of: p, in: tree))
            }
            return (tree[j], AXTreeBuilder.ancestors(of: j, in: tree))
        }
        // An unnamed wrapper inside a control (the padding of a card inside a link) is a click on
        // that control (fourth Gemini review), unless text under the point inside the wrapper says
        // more than the control's name: a wrapper inside a button named "Row 1" around the text
        // "Delete account" is that text (fifth Gemini review).
        if name(of: hit.node) == nil, let i = enclosingControl(hit.ancestors) {
            if let tree, let g = AXSelectorBuilder.findIndex(of: hit.node, ancestors: hit.ancestors, in: tree),
               let p = smallest(under: g, at: point, in: tree, where: { parts.contains($0.role) }),
               !promotes(tree[p], to: hit.ancestors[i]) {
                return (tree[p], AXTreeBuilder.ancestors(of: p, in: tree))
            }
            return (hit.ancestors[i], Array(hit.ancestors.dropFirst(i + 1)))
        }
        return kept
    }

    /// The index in `ancestors` (nearest first) of the control a part sits in: its parent, or the
    /// first control above up to three unnamed `AXGroup` wrappers. Nil when there is none.
    public static func enclosingControl(_ ancestors: [AXNode]) -> Int? {
        for (i, above) in ancestors.prefix(maxWrappers + 1).enumerated() {
            if controls.contains(above.role) { return i }
            guard above.role == "AXGroup", name(of: above) == nil else { return nil }
        }
        return nil
    }

    /// What the walk found under a level: something solid; something whose layer the budget left
    /// unread (cut); or only containers with nothing solid under the point (empty). Cut beats empty.
    enum Found { case empty, cut, solid }

    /// How the walk to what is at a point treats an element that holds the point.
    public enum Layer: Sendable, Equatable {
        /// Drawn and clicked: a control. Looked inside for something smaller.
        case solid
        /// A container (a group, a list, a scroll area, a frame), named or not. With nothing solid
        /// of its own under the point it may let the click through, as a `pointer-events: none`
        /// layer does (a toast region named "Notifications"), so what is drawn under it is looked
        /// for first (fifth Gemini review). Kept only when nothing is.
        case pass
        /// Judged as it is, never looked inside: text, an image.
        case leaf
        /// Not where a click lands: a table's column, which Chrome lists after the rows with the
        /// whole table's frame, holding the same cells as the rows (sixth Gemini review: the last
        /// column hid every other column of a table). Its cells are found through the rows.
        case skip
    }

    /// The layer of an element with this role. A text editor is looked inside: a button in a
    /// message body ("Delete attachment") is that button; text in it is judged as the editor
    /// (`judged`). A password field is not: it is found as itself, and never recorded (seventh
    /// Gemini review). An element whose role could not be read is a container.
    public static func layer(role: String, subrole: String? = nil) -> Layer {
        if ["AXStaticText", "AXImage"].contains(role) || isSecure(role: role, subrole: subrole) { return .leaf }
        if role == "AXColumn" { return .skip }
        if role.isEmpty || containers.contains(role) { return .pass }
        return .solid
    }

    /// Roles that hold other elements and do nothing when clicked themselves.
    static let containers: Set<String> = [
        "AXGroup", "AXScrollArea", "AXList", "AXTable", "AXOutline", "AXWebArea", "AXSplitGroup", "AXLayoutArea",
    ]

    /// How far up a part's ancestors a text editor is looked for (`judged`).
    static let editorReach = 8

    /// A password field: AppKit and Chrome report a text field with this subrole.
    public static func isSecure(role: String?, subrole: String?) -> Bool {
        role == "AXSecureTextField" || subrole == "AXSecureTextField"
    }

    /// What is at `point` below `root`, found by walking down the tree by frame. Chrome's hit test at
    /// a point it was not just asked about answers with the page (AXWebArea) or a wrapper, while the
    /// page's tree has the element (third Gemini review, on the real stack).
    ///
    /// Children are tried in paint order, the last first: later children are drawn over earlier ones
    /// (a dialog, or its backdrop, over the page, whatever their sizes). The first child holding the
    /// point that has something solid under it, or is solid itself, is the answer; a container with
    /// nothing solid under the point is kept only if no earlier child has (`Layer.pass`). A child
    /// with no frame or no size (a portal root) is looked through, three levels at most.
    ///
    /// A level of more than `wide` children (a long list, or a page of many sections with a dialog
    /// appended last) is tried in this order: its last `wide / 2` children, the last first; then,
    /// for rows down the page, the row whose top is the last at or above the point (found by
    /// halving) and the children before it in its band or still reaching the point; then the rest,
    /// the last first. A table's columns are skipped (`Layer.skip`).
    ///
    /// Each read (a child list, a frame, a layer) counts against `budget`; the walk also stops when
    /// `expired()` says so, and never reads after either. It answers with the deepest element found
    /// until then; nil when no child holds the point (fourth and fifth Gemini reviews).
    public static func deepest<E>(at point: CGPoint, under root: E, budget: Int = 150, wide: Int = 40,
                                  expired: () -> Bool = { false },
                                  children: (E) -> [E], frame: (E) -> CGRect?,
                                  layer: (E) -> Layer = { _ in .solid }) -> E? {
        typealias Kind = Found
        var reads = 0
        func spent() -> Bool { reads >= budget || expired() }
        func search(_ node: E, depth: Int, through: Int) -> (element: E, kind: Kind)? {
            guard depth < 40, !spent() else { return nil }
            reads += 1
            let kids = children(node)
            var boxes: [Int: CGRect?] = [:]
            func box(_ i: Int) -> CGRect? {
                if let known = boxes[i] { return known }
                reads += 1
                let f = frame(kids[i]).flatMap { $0.width > 0 && $0.height > 0 ? $0 : nil }
                boxes[i] = f
                return f
            }
            var fallback: (element: E, kind: Kind)?
            func keep(_ found: (element: E, kind: Kind)) {
                if fallback == nil || (fallback?.kind == .empty && found.kind == .cut) { fallback = found }
            }
            // What the level found; marked cut when the budget ended it before every child was tried.
            func unfinished() -> (element: E, kind: Kind)? {
                guard let found = fallback, found.kind == .empty, spent() else { return fallback }
                return (found.element, .cut)
            }
            var tried = Set<Int>()
            func attempt(_ i: Int) -> (element: E, kind: Kind)? {
                guard !spent(), tried.insert(i).inserted else { return nil }
                let child = kids[i]
                if let f = box(i) {
                    guard f.contains(point) else { return nil }
                    guard !spent() else {
                        keep((child, .cut))
                        return nil
                    }
                    reads += 1
                    let kind = layer(child)
                    switch kind {
                    case .skip: return nil
                    case .leaf: return (child, .solid)
                    case .solid, .pass: break
                    }
                    let inner = search(child, depth: depth + 1, through: 0)
                    if let inner, inner.kind == .solid { return inner }
                    if kind == .solid { return (child, .solid) }
                    keep(inner ?? (child, spent() ? .cut : .empty))
                } else if through < 3, let inner = search(child, depth: depth + 1, through: through + 1) {
                    if inner.kind == .solid { return inner }
                    keep(inner)
                }
                return nil
            }
            let n = kids.count
            if n <= wide {
                for i in stride(from: n - 1, through: 0, by: -1) {
                    if spent() { break }
                    if let found = attempt(i) { return found }
                }
                return unfinished()
            }
            let tail = wide / 2
            for i in stride(from: n - 1, through: n - tail, by: -1) {
                if spent() { break }
                if let found = attempt(i) { return found }
            }
            var lo = 0, hi = n - tail - 1
            var row: Int?
            while lo <= hi, !spent() {
                let mid = (lo + hi) / 2
                guard let f = box(mid) else {
                    row = nil
                    break
                }
                if f.minY <= point.y {
                    row = mid
                    lo = mid + 1
                } else {
                    hi = mid - 1
                }
            }
            if let row, let band = boxes[row] ?? nil {
                // Back from that row while children reach down into its band: the cells of one grid
                // row, tall or short, centred or not (sixth and seventh Gemini reviews), and
                // anything above that still reaches the point. Only frames already read are looked
                // at here.
                var i = row
                while i >= 0, !spent() {
                    if let found = attempt(i) { return found }
                    if let f = boxes[i] ?? nil, f.maxY < band.minY { break }
                    i -= 1
                }
            }
            for i in stride(from: n - tail - 1, through: 0, by: -1) {
                if spent() { break }
                if let found = attempt(i) { return found }
            }
            return unfinished()
        }
        return search(root, depth: 0, through: 0)?.element
    }

    /// What a click on an element is judged as (`judged`).
    public struct Judgement: Equatable, Sendable {
        /// The name of what is judged, by part: the element's title and description, or the
        /// control's or editor's when it is judged as that. Each part is judged on its own for the
        /// Replace exemptions (seventh Gemini review: a description ending in "…" exempted a title
        /// "Replace All").
        public var nameParts: [String]
        /// What the element shows besides: the value of text or a heading.
        public var words: String
        /// The role `name` and `words` are judged with.
        public var role: String
        /// The name of the control the element sits in when that name does not cover its words,
        /// by part, judged apart from them with `controlRole`; empty otherwise.
        public var controlParts: [String]
        public var controlRole: String?

        public var name: String {
            get { nameParts.joined(separator: " ") }
            set { nameParts = newValue.isEmpty ? [] : [newValue] }
        }
        public var control: String { controlParts.joined(separator: " ") }

        public init(_ name: [String], _ words: String, _ role: String, control: [String] = [], controlRole: String? = nil) {
            nameParts = name
            self.words = words
            self.role = role
            controlParts = control
            self.controlRole = controlRole
        }

        public init(_ name: String, _ words: String, _ role: String, control: String = "", controlRole: String? = nil) {
            self.init(name.isEmpty ? [] : [name], words, role, control: control.isEmpty ? [] : [control], controlRole: controlRole)
        }
    }

    /// What a click on `node` is judged as, with its ancestors nearest first (`above`; only read for
    /// text, an image, a heading or an unnamed group).
    ///
    /// - A name is the title and the description, each trimmed, blank ones left out (fifth and sixth
    ///   Gemini reviews: Chrome reports "" for an unnamed group; a control named "OK" may be described
    ///   "Delete account").
    /// - Text and headings also show their value.
    /// - Text, an image, a heading or an unnamed group goes up to the nearest control or text editor
    ///   above it. In a text editor (and in no control nearer) it is judged as the editor: its text is
    ///   what was typed. Inside a named control it is that control, judged by the control's name and
    ///   role, when that name covers its words (text "Toggle Replace" in the button "Toggle Replace");
    ///   otherwise it is judged by its own words and role, and the control by its own name and role
    ///   (sixth Gemini review: "Replace All" text in a menu item "More options…" took that item's
    ///   exemption).
    public static func judged(_ node: AXNode, above: () -> [AXNode]) -> Judgement {
        let own = nameParts(of: node)
        var said: [String] = []
        if ["AXStaticText", "AXHeading"].contains(node.role),
           let value = node.value?.trimmingCharacters(in: .whitespacesAndNewlines), !value.isEmpty {
            said.append(value)
        }
        let kept = Judgement(own, said.joined(separator: " "), node.role)
        guard parts.contains(node.role) || (node.role == "AXGroup" && own.isEmpty) else { return kept }
        // A password field holding the part is judged as one, so it is never recorded (seventh
        // Gemini review: its role is AXTextField, its subrole AXSecureTextField).
        let ancestors = above()
        if node.role != "AXHeading" {
            for a in ancestors.prefix(editorReach) {
                if controls.contains(a.role) { break }
                if DestructiveGate.textEditors.contains(a.role) {
                    return Judgement(nameParts(of: a), "", isSecure(role: a.role, subrole: a.subrole) ? "AXSecureTextField" : a.role)
                }
            }
        }
        guard let i = enclosingControl(ancestors) else { return kept }
        let control = nameParts(of: ancestors[i])
        guard !control.isEmpty else { return kept }
        if covers(control.joined(separator: " "), words(of: node)) { return Judgement(control, "", ancestors[i].role) }
        return Judgement(own, kept.words, node.role, control: control, controlRole: ancestors[i].role)
    }

    /// Title and description, each trimmed, blank ones and a description that repeats the title
    /// left out.
    static func nameParts(of n: AXNode) -> [String] {
        let title = n.title?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let description = n.description?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        let said = description.caseInsensitiveCompare(title) == .orderedSame ? [title] : [title, description]
        return said.filter { !$0.isEmpty }
    }

    static func fullName(of n: AXNode) -> String { nameParts(of: n).joined(separator: " ") }

    /// The name of the control a part sits in (`enclosingControl`), if it has one. The daemon's live
    /// check reads it with the part's own words: a click on the "×" of a "Delete account" button.
    public static func controlName(above ancestors: [AXNode]) -> String? {
        enclosingControl(ancestors).flatMap { name(of: ancestors[$0]) }
    }

    /// Whether a part is recorded as `control`: the control has a name that covers the part's words.
    static func promotes(_ part: AXNode, to control: AXNode) -> Bool {
        name(of: control).map { covers($0, words(of: part)) } ?? false
    }

    /// The smallest node under `tree[i]` that `matches`, has a size, holds `point`, and shows it
    /// through every scroll area between the two.
    static func smallest(under i: Int, at point: CGPoint, in tree: [AXNode], where matches: (AXNode) -> Bool) -> Int? {
        var best: Int?
        for j in tree.indices where j != i && matches(tree[j]) {
            guard let f = tree[j].frame, f.w > 0, f.h > 0, holds(f, point), visible(j, under: i, at: point, in: tree) else { continue }
            if let b = best, let bf = tree[b].frame, bf.w * bf.h <= f.w * f.h { continue }
            best = j
        }
        return best
    }

    /// A control's name: its title, else its description (browsers put the name there).
    static func name(of n: AXNode) -> String? {
        [n.title, n.description].lazy.compactMap { $0 }.first { !normalize($0).isEmpty }
    }

    /// The words a part shows: its title, description or value.
    static func words(of n: AXNode) -> String {
        normalize([n.title, n.description, n.value].compactMap { $0 }.joined(separator: " "))
    }

    /// Whether a control's name says everything its part says: every word of the part is a whole
    /// word of the name ("Export as CSV" covers "Export CSV"; "Descending" does not cover "Send").
    /// A part with no words (a "×" glyph, an icon font's character) says nothing the name does not.
    static func covers(_ name: String, _ words: String) -> Bool {
        Set(tokens(words)).isSubset(of: Set(tokens(name)))
    }

    /// The words of `s`, lowercased: its runs of letters and digits.
    static func tokens(_ s: String) -> [Substring] {
        s.lowercased().split { !($0.isLetter || $0.isNumber) }
    }

    static func normalize(_ s: String) -> String {
        s.lowercased().split(whereSeparator: \.isWhitespace).joined(separator: " ")
    }

    static func holds(_ f: IPCRect, _ p: CGPoint) -> Bool {
        Double(p.x) >= f.x && Double(p.x) <= f.x + f.w && Double(p.y) >= f.y && Double(p.y) <= f.y + f.h
    }

    /// Whether `tree[j]` sits under `tree[i]` (by parent links, bounded so a bad link cannot loop)
    /// with every scroll area between them showing `point`: a control scrolled out of view is not
    /// the one clicked.
    static func visible(_ j: Int, under i: Int, at point: CGPoint, in tree: [AXNode]) -> Bool {
        var p = tree[j].parent ?? -1
        for _ in 0..<tree.count {
            if p == i { return true }
            guard p >= 0, tree.indices.contains(p) else { return false }
            if tree[p].role == "AXScrollArea", let f = tree[p].frame, !holds(f, point) { return false }
            p = tree[p].parent ?? -1
        }
        return false
    }

    /// Whether `tree[i]` is, or sits inside, an `AXWebArea`. The hit's own ancestors stop at five.
    static func inWebArea(_ i: Int, _ tree: [AXNode]) -> Bool {
        var p = i
        for _ in 0..<tree.count {
            guard p >= 0, tree.indices.contains(p) else { return false }
            if tree[p].role == "AXWebArea" { return true }
            p = tree[p].parent ?? -1
        }
        return false
    }
}
