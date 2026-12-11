import CoreGraphics
import CryptoKit
import Foundation

/// Raw attributes read from one accessibility element (one round trip per element).
public struct AXElementSnapshot: Sendable, Equatable {
    public var role: String?
    public var subrole: String?
    public var title: String?
    public var description: String?
    public var identifier: String?
    /// `AXDOMIdentifier`, exposed by web content (Chromium, Electron, Safari).
    public var domIdentifier: String?
    public var value: String?
    /// Frame in CoreGraphics global points, from `kAXPositionAttribute` + `kAXSizeAttribute`.
    public var frame: CGRect?
    public var enabled: Bool?
    public var focused: Bool?
    public var hidden: Bool?
    /// `kAXSelectedAttribute`; on an `AXMenuBarItem` it is true while its menu is open.
    public var selected: Bool?
    public var actions: [String]?
    /// `AXMenuItemCmdChar` and `AXMenuItemCmdModifiers`: a menu item's keyboard shortcut.
    public var menuKey: String?
    public var menuModifiers: Int?
    /// `kAXSelectedTextAttribute`, read only for a focused text field or area.
    public var selectedText: String?

    public init(
        role: String?, subrole: String? = nil, title: String? = nil, description: String? = nil,
        identifier: String? = nil, domIdentifier: String? = nil, value: String? = nil, frame: CGRect? = nil,
        enabled: Bool? = nil, focused: Bool? = nil, hidden: Bool? = nil, selected: Bool? = nil, actions: [String]? = nil,
        menuKey: String? = nil, menuModifiers: Int? = nil, selectedText: String? = nil
    ) {
        self.role = role
        self.subrole = subrole
        self.title = title
        self.description = description
        self.identifier = identifier
        self.domIdentifier = domIdentifier
        self.value = value
        self.frame = frame
        self.enabled = enabled
        self.focused = focused
        self.hidden = hidden
        self.selected = selected
        self.actions = actions
        self.menuKey = menuKey
        self.menuModifiers = menuModifiers
        self.selectedText = selectedText
    }
}

/// Anything the tree walker can read: the live `AXUIElement` wrapper, or a fixture in tests.
public protocol AXTreeElement {
    func snapshot() -> AXElementSnapshot
    func children() -> [Self]
}

public enum AXNodeConversion {
    public static let maxValueLength = 200

    private static func clean(_ s: String?) -> String? {
        guard let s else { return nil }
        let t = s.trimmingCharacters(in: .whitespacesAndNewlines)
        return t.isEmpty ? nil : s
    }

    /// Qt Quick names an unnamed item after its QML type and a registration counter
    /// ("TextField_QMLTYPE_50", "ScrollView_QMLTYPE_53.ToolButton_QMLTYPE_7"). The counter changes
    /// from one launch to the next (Shotcut's add-filter button was Button_QMLTYPE_45 in one run
    /// and Button_QMLTYPE_47 in the next), so a selector learned in one session missed in the next.
    /// Such an identifier names no control, so it is dropped: the control is matched by role,
    /// place and ancestors like any unnamed one. Dropping only the counter made every Shotcut text
    /// field "TextField_QMLTYPE", and a nameless field passed for another (Codex).
    public static func stableIdentifier(_ s: String?) -> String? {
        guard let s, s.range(of: "_QMLTYPE", options: .literal) == nil else { return nil }
        return s
    }

    /// Converts a snapshot to the wire node (without idx/parent/depth).
    /// - `identifier` falls back to `AXDOMIdentifier` for web content; a generated Qt Quick
    ///   identifier is dropped (`stableIdentifier`).
    /// - Secure text fields never expose their value.
    /// - Values are truncated to 200 characters.
    /// - A menu item's shortcut is kept only when it has a key; macOS reports modifiers 0 without one.
    /// - A focused text input's selected text, the same way (never a secure field's): after a
    ///   double-click, the model sees which word it got. An empty string is a caret with nothing
    ///   selected (full-haiku-47, VS Code: a double-click by point selected nothing, and the
    ///   model, told nothing either way, typed as if it had selected "west"). Nil when the app
    ///   gives no selection.
    public static func node(from s: AXElementSnapshot) -> AXNode {
        let secure = s.subrole == "AXSecureTextField" || s.role == "AXSecureTextField"
        var value = secure ? nil : clean(s.value)
        if let v = value, v.count > maxValueLength { value = String(v.prefix(maxValueLength)) }
        var selectedText = secure || s.focused != true || !selectionRoles.contains(s.role ?? "") ? nil : s.selectedText
        if let t = selectedText, t.count > maxValueLength {
            selectedText = String(t.prefix(maxValueLength))
        }
        let menuKey = s.role == "AXMenuItem" ? clean(s.menuKey) : nil
        return AXNode(
            role: clean(s.role) ?? "AXUnknown",
            subrole: clean(s.subrole),
            title: clean(s.title),
            description: clean(s.description),
            identifier: stableIdentifier(clean(s.identifier)) ?? clean(s.domIdentifier),
            value: value,
            frame: s.frame.map { IPCRect($0) },
            enabled: s.enabled,
            focused: s.focused,
            actions: s.actions,
            menuKey: menuKey,
            menuModifiers: menuKey == nil ? nil : s.menuModifiers.map { max(0, $0) },
            selectedText: selectedText
        )
    }

    /// The selection to report from `kAXSelectedTextAttribute` and the length of
    /// `kAXSelectedTextRangeAttribute`: the text when there is some, "" (a caret) only when the
    /// range also says nothing is selected, else nil. Fable review: a toolkit that answers "" with a
    /// selection would otherwise read as "nothing selected" after Command-A.
    public static func selection(text: String?, rangeLength: Int?) -> String? {
        guard let text else { return nil }
        if !text.isEmpty { return text }
        return rangeLength == 0 ? "" : nil
    }

    /// The roles whose selection is read and listed: text the model may be about to type over.
    public static let selectionRoles: Set<String> = ["AXTextField", "AXTextArea", "AXComboBox"]

    /// Zero-size and invisible nodes are dropped from trees and ancestor paths.
    /// A node with no frame at all is kept (some containers do not report one).
    public static func isKept(_ s: AXElementSnapshot) -> Bool {
        if s.hidden == true { return false }
        if let f = s.frame, f.width <= 0 || f.height <= 0 { return false }
        return true
    }
}

protocol PageTreeElement: AXTreeElement {
    func originSnapshot() -> AXElementSnapshot
    /// The page's AXURL, as read.
    func webURL() -> String?
    func children(limit: Int) -> [Self]
}

extension PageTreeElement {
    /// The page's site: an http(s) origin or a browser page (chrome://settings); nil for none.
    func webOrigin() -> String? { PageOrigin.classify(webURL()).site }
}

/// The focused window's site, from its top-level pages visible inside it (iframes never count):
/// the largest http(s) page; when there is none, no site if a page with no site is visible
/// (an about:blank popup a website filled); else the largest browser page (chrome://settings).
struct WindowPage {
    private let windowFrame: CGRect?
    private var web: (site: String, area: CGFloat)?
    private var browser: (site: String, area: CGFloat)?
    private var siteless = false

    var origin: String? {
        if let web { return web.site }
        return siteless ? nil : browser?.site
    }

    private mutating func consider(_ frame: CGRect?, url: @autoclosure () -> String?) {
        guard let frame, let windowFrame, frame.size.width > 0, frame.size.height > 0,
              windowFrame.size.width > 0, windowFrame.size.height > 0 else { return }
        let clipped = windowFrame.intersection(frame)
        guard !clipped.isEmpty else { return }
        let size = clipped.width * clipped.height
        guard size.isFinite else { return }
        switch PageOrigin.classify(url()) {
        case .web(let site): if size > (web?.area ?? 0) { web = (site, size) }
        case .browser(let site): if size > (browser?.area ?? 0) { browser = (site, size) }
        case .none: siteless = true
        }
    }

    static func read<E: PageTreeElement>(_ window: E, windowSnapshot: AXElementSnapshot,
                                         maxDepth: Int, maxNodes: Int, originOnly: Bool)
        -> (tree: AXTreeBuilder.Result, origin: String?) {
        var page = WindowPage(windowFrame: windowSnapshot.frame)
        let tree: AXTreeBuilder.Result
        if originOnly {
            tree = .init(nodes: [AXNodeConversion.node(from: windowSnapshot)], truncated: false)
        } else {
            tree = AXTreeBuilder.build(roots: [(window, .window)], maxDepth: maxDepth, maxNodes: maxNodes,
                                       webArea: { element, frame in page.consider(frame, url: element.webURL()) })
        }
        if originOnly || tree.truncated { page.search(window) }
        return (tree, page.origin)
    }

    /// Search breadth first so a large page subtree cannot crowd out its siblings.
    private mutating func search<E: PageTreeElement>(_ root: E, limit: Int = 512) {
        var queue = [root]
        var index = 0
        while index < queue.count && index < limit {
            let element = queue[index]
            index += 1
            let s = element.originSnapshot()
            if s.hidden == true { continue }
            if s.role == "AXWebArea" {
                consider(s.frame, url: element.webURL())
                continue
            }
            if queue.count < limit {
                queue.append(contentsOf: element.children(limit: limit - queue.count))
            }
        }
    }
}

/// Builds the flat DFS pre-order node list for `ax_tree_json`.
public enum AXTreeBuilder {
    public enum RootKind: Sendable {
        /// Focused window: descend everywhere.
        case window
        /// Menu bar: top-level items always; an item's menu only while it is open.
        case menuBar
        /// An open context/pop-up menu: descend everywhere.
        case menu
    }

    public struct Result: Sendable, Equatable {
        public var nodes: [AXNode]
        public var truncated: Bool
    }

    /// Roles a skill targets. When the node budget runs out these, and their ancestors, are kept first.
    public static let interactiveRoles: Set<String> = TreeSummary.interactiveRoles.union([
        "AXComboBox", "AXSearchField", "AXSlider", "AXIncrementor", "AXDisclosureTriangle", "AXMenuButton",
        "AXSegmentedControl", "AXSwitch", "AXColorWell", "AXDateField",
    ])

    /// A pass-through wrapper: an `AXGroup` with no title, description, identifier or value and exactly
    /// one visible child (hidden and zero-size children do not count). It is still emitted, but does
    /// not count against `maxDepth` (web pages nest many of them).
    public static func isPassThrough(_ s: AXElementSnapshot, childCount: Int) -> Bool {
        func empty(_ v: String?) -> Bool { (v ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        return s.role == "AXGroup" && childCount == 1 && empty(s.title) && empty(s.description)
            && empty(s.identifier) && empty(s.domIdentifier) && empty(s.value)
    }

    /// A collected node: its parent is the index of the nearest kept ancestor (-1 for roots).
    struct Candidate {
        var node: AXNode
        var parent: Int
        var hasKeptChild = false
    }

    /// Walks `roots` in order and returns at most `maxNodes` kept nodes, flat DFS pre-order.
    ///
    /// - `maxDepth` bounds AX depth (1 = roots only). Pass-through wrappers (see `isPassThrough`) do
    ///   not count; a hard cap of `4 * maxDepth` raw levels still applies.
    /// - Dropped (zero-size) nodes are not emitted; their visible children are attached to the
    ///   nearest kept ancestor. A hidden node's subtree is skipped.
    /// - The walk collects up to `maxVisits` elements (default `3 * maxNodes`, at least 200). When more
    ///   than `maxNodes` were collected, the budget goes first to roots, then interactive nodes with
    ///   their ancestors, then other nodes with their ancestors, and last to leaf static text.
    /// - `truncated` is true whenever anything was left out: children beyond the depth limit, an
    ///   exhausted visit budget, or nodes not selected for lack of budget.
    public static func build<E: AXTreeElement>(
        roots: [(element: E, kind: RootKind)],
        maxDepth: Int,
        maxNodes: Int,
        maxVisits: Int? = nil,
        webArea: ((E, CGRect?) -> Void)? = nil
    ) -> Result {
        var cands: [Candidate] = []
        var truncated = false
        var visits = 0
        let visitBudget = maxVisits ?? max(maxNodes * 3, 200)
        let rawCap = max(maxDepth * 4, maxDepth + 8)

        /// Reads one element, counting it against the visit budget. Nil when the budget is spent.
        func read(_ el: E) -> AXElementSnapshot? {
            guard visits < visitBudget else {
                truncated = true
                return nil
            }
            visits += 1
            return el.snapshot()
        }

        func visit(_ el: E, snap: AXElementSnapshot, kind: RootKind, effDepth: Int, rawDepth: Int, parent: Int,
                   insideWebArea: Bool) {
            if snap.hidden == true { return }
            let isWebArea = snap.role == "AXWebArea"
            if kind == .window, isWebArea, !insideWebArea {
                webArea?(el, snap.frame)
            }
            var me = parent
            if AXNodeConversion.isKept(snap) {
                me = cands.count
                if parent >= 0 { cands[parent].hasKeptChild = true }
                cands.append(Candidate(node: AXNodeConversion.node(from: snap), parent: parent))
            }
            // Closed menus: list the menu bar item (or submenu item), not the items of its menu.
            if kind != .window, snap.role == "AXMenuBarItem" || snap.role == "AXMenuItem", snap.selected != true { return }
            let kids = el.children()
            if kids.isEmpty { return }
            // Children are read before deciding whether this node is a pass-through wrapper, which
            // depends on how many of them are actually visible.
            var kidSnaps: [(element: E, snap: AXElementSnapshot)] = []
            kidSnaps.reserveCapacity(kids.count)
            for k in kids {
                guard let ks = read(k) else { break }
                kidSnaps.append((k, ks))
            }
            let live = kidSnaps.filter { $0.snap.hidden != true }
            if live.isEmpty { return }
            let visible = live.filter { AXNodeConversion.isKept($0.snap) }.count
            let childEff = isPassThrough(snap, childCount: visible) ? effDepth : effDepth + 1
            if childEff >= maxDepth || rawDepth + 1 >= rawCap {
                truncated = true
                return
            }
            for k in live {
                visit(k.element, snap: k.snap, kind: kind, effDepth: childEff, rawDepth: rawDepth + 1, parent: me,
                      insideWebArea: insideWebArea || isWebArea)
            }
        }

        for root in roots {
            guard let snap = read(root.element) else { break }
            visit(root.element, snap: snap, kind: root.kind, effDepth: 0, rawDepth: 0, parent: -1, insideWebArea: false)
        }

        // Choose what to keep.
        var selected = [Bool](repeating: false, count: cands.count)
        var count = 0
        if cands.count <= maxNodes {
            selected = [Bool](repeating: true, count: cands.count)
            count = cands.count
        } else {
            truncated = true
            /// Adds `i` and every unselected ancestor, if they all fit.
            func take(_ i: Int) {
                guard !selected[i] else { return }
                var chain: [Int] = []
                var j = i
                while j >= 0, !selected[j] {
                    chain.append(j)
                    j = cands[j].parent
                }
                guard count + chain.count <= maxNodes else { return }
                for c in chain { selected[c] = true }
                count += chain.count
            }
            func tier(_ c: Candidate) -> Int {
                if c.parent < 0 { return 0 }
                if interactiveRoles.contains(c.node.role) { return 1 }
                if c.node.role == "AXStaticText" && !c.hasKeptChild { return 3 }
                return 2
            }
            let tiers = cands.map(tier)
            for t in 0...3 {
                for i in cands.indices where tiers[i] == t {
                    if count >= maxNodes { break }
                    take(i)
                }
            }
        }

        // Emit in DFS pre-order with renumbered idx / parent / depth.
        var newIndex = [Int](repeating: -1, count: cands.count)
        var nodes: [AXNode] = []
        nodes.reserveCapacity(count)
        for (i, c) in cands.enumerated() where selected[i] {
            var n = c.node
            let p = c.parent >= 0 ? newIndex[c.parent] : -1
            n.idx = nodes.count
            n.parent = p
            n.depth = p >= 0 ? (nodes[p].depth ?? 0) + 1 : 0
            newIndex[i] = nodes.count
            nodes.append(n)
        }
        return Result(nodes: nodes, truncated: truncated)
    }

    /// Concatenates separately built trees, renumbering `idx`/`parent`.
    public static func concatenate(_ parts: [Result]) -> Result {
        var out: [AXNode] = []
        var truncated = false
        for part in parts {
            let offset = out.count
            for var n in part.nodes {
                n.idx = (n.idx ?? 0) + offset
                if let p = n.parent, p >= 0 { n.parent = p + offset }
                out.append(n)
            }
            truncated = truncated || part.truncated
        }
        return Result(nodes: out, truncated: truncated)
    }

    /// The window's tree with the app's focused text input added, when the walk did not reach it.
    ///
    /// full-haiku-47, Finder: the rename field is the app's focused element but no child of the
    /// icon it renames, so the tree never showed it. The model could not tell whether the name was
    /// being edited, pressed Return, Command-A and Return in turn for 14 steps, and the skill
    /// learned from that run replayed a double-click that opened the file.
    ///
    /// - `field` is the focused element as a node; `ancestors` are its kept ancestors up to the
    ///   window, nearest first. Both must come from one window, checked by the caller.
    /// - Nil (nothing to add) unless `field` is a text input (`selectionRoles`) and the tree has no
    ///   focused text input already.
    /// - When exactly one node of the tree is the field (the same role, subrole, title, description,
    ///   identifier and frame to the point), that node takes the fresh read and is marked focused
    ///   instead; with two, nil.
    /// - An added node says so (`focusAdded`): selectors keep added and walked nodes apart, so one
    ///   never shifts the other's index (Codex).
    /// - Its parent is the nearest ancestor that matches exactly one node of the tree (role,
    ///   subrole, title, description, identifier and frame to the point), else the tree's root
    ///   (the walked window, whatever its role).
    /// - It goes in as that parent's last child, in DFS order, with `idx`, `parent` and `depth`
    ///   renumbered after it.
    public static func addingFocusedInput(_ field: AXNode, ancestors: [AXNode], to nodes: [AXNode]) -> [AXNode]? {
        guard AXNodeConversion.selectionRoles.contains(field.role),
              !nodes.contains(where: { AXNodeConversion.selectionRoles.contains($0.role) && $0.focused == true }),
              let root = nodes.firstIndex(where: { ($0.parent ?? -1) < 0 }) else { return nil }
        func same(_ a: AXNode, _ b: AXNode) -> Bool {
            a.role == b.role && a.subrole == b.subrole && a.title == b.title && a.description == b.description
                && a.identifier == b.identifier && a.frame.map(AXTreeHasher.rounded) == b.frame.map(AXTreeHasher.rounded)
        }
        // Fable review: the walk may list the field itself, unfocused (it does not say AXFocused, or
        // the focus came between the walk and this read). It is marked in place, never listed twice;
        // with two such nodes, which one has the keys cannot be told, and nothing changes.
        let listed = nodes.indices.filter { same(nodes[$0], field) }
        if listed.count > 1 { return nil }
        if let i = listed.first {
            // The fresh read replaces the walk's: the app may have filled the field since (Codex).
            var out = nodes
            var fresh = field
            fresh.idx = nodes[i].idx
            fresh.parent = nodes[i].parent
            fresh.depth = nodes[i].depth
            fresh.focused = true
            fresh.focusAdded = nil
            out[i] = fresh
            return out
        }
        var parent = root
        for ancestor in ancestors {
            let matches = nodes.indices.filter { same(nodes[$0], ancestor) }
            if matches.count == 1 {
                parent = matches[0]
                break
            }
        }
        let depth = nodes[parent].depth ?? 0
        var at = parent + 1
        while at < nodes.count, (nodes[at].depth ?? 0) > depth { at += 1 }
        var added = field
        added.focused = true
        added.focusAdded = true
        added.parent = parent
        added.depth = depth + 1
        var out = nodes
        out.insert(added, at: at)
        for i in out.indices {
            out[i].idx = i
            if let p = out[i].parent, p >= at { out[i].parent = p + 1 }
        }
        return out
    }

    /// Ancestors of `nodes[idx]`, nearest parent first, following `parent` links.
    public static func ancestors(of idx: Int, in nodes: [AXNode], limit: Int = 5) -> [AXNode] {
        var out: [AXNode] = []
        var p = nodes.indices.contains(idx) ? (nodes[idx].parent ?? -1) : -1
        while p >= 0, nodes.indices.contains(p), out.count < limit {
            out.append(nodes[p])
            p = nodes[p].parent ?? -1
        }
        return out
    }
}

/// Builds `ax_selector`s.
public enum AXSelectorBuilder {
    /// Roles whose text lives in `value` rather than `title`; for these the value is part of the selector.
    static let valueIsLabelRoles: Set<String> = ["AXStaticText", "AXHeading"]

    /// The selector for a node given its ancestors (nearest first), without `index`.
    public static func selector(for node: AXNode, ancestors: [AXNode]) -> AXSelector {
        let anc = Array(ancestors.prefix(5))
        let useValue = valueIsLabelRoles.contains(node.role) && node.title == nil
        return AXSelector(
            role: node.role,
            subrole: node.subrole,
            title: node.title,
            identifier: node.identifier,
            description: node.description,
            value: useValue ? node.value : nil,
            ancestorRoles: anc.map(\.role),
            // The name the core matches against: a browser puts it in description (observation.named).
            ancestorTitles: anc.map { a in a.title?.isEmpty == false ? a.title : a.description?.isEmpty == false ? a.description : a.title },
            index: nil,
            focusAdded: node.focusAdded
        )
    }

    /// Selector for `nodes[idx]`, with `index` = its position among nodes whose selector (every field
    /// but `index`) is identical, in tree order.
    public static func selector(forNodeAt idx: Int, in nodes: [AXNode]) -> AXSelector {
        var target = selector(for: nodes[idx], ancestors: AXTreeBuilder.ancestors(of: idx, in: nodes))
        var position = 0
        for i in nodes.indices where i < idx {
            if nodes[i].role != target.role { continue }
            let s = selector(for: nodes[i], ancestors: AXTreeBuilder.ancestors(of: i, in: nodes))
            if s == target { position += 1 }
        }
        target.index = position
        return target
    }

    /// Selector for a live element (node + live ancestor path). When a tree of the same window is
    /// available and contains the element without doubt (`findIndex`), the tree version is used so
    /// `index` is filled; otherwise `index` is nil.
    public static func selector(for node: AXNode, ancestors: [AXNode], tree: [AXNode]?) -> AXSelector {
        if let tree, let i = findIndex(of: node, ancestors: ancestors, in: tree) {
            return selector(forNodeAt: i, in: tree)
        }
        return selector(for: node, ancestors: ancestors)
    }

    /// A live element's index in `tree`: the only node with its role, frame (rounded to whole points),
    /// subrole, title, description and identifier; among several, the only one whose ancestor roles
    /// are `ancestors`' (nearest first). Nil when none, or still more than one: a selector with no
    /// index is better than one for another node. Names are checked even when one node has the
    /// frame: a tree read after the click changed the page may hold another element there (Gemini
    /// reviews: a dismissed backdrop and the wrapper behind it, a Delete that became Undo).
    public static func findIndex(of node: AXNode, ancestors: [AXNode], in tree: [AXNode]) -> Int? {
        guard let f = node.frame else { return nil }
        let key = AXTreeHasher.rounded(f)
        var found = tree.indices.filter { i in
            let t = tree[i]
            return t.role == node.role && t.frame.map(AXTreeHasher.rounded) == key && t.subrole == node.subrole
                && t.title == node.title && t.description == node.description && t.identifier == node.identifier
                && (!valueIsLabelRoles.contains(node.role) || node.title != nil || t.value == node.value)
        }
        if found.count > 1 {
            let roles = ancestors.map(\.role)
            found = found.filter { AXTreeBuilder.ancestors(of: $0, in: tree, limit: roles.count).map(\.role) == roles }
        }
        return found.count == 1 ? found[0] : nil
    }
}

/// `post_ax_hash`: a hex digest over (role, title, identifier, frame rounded to whole points) of every
/// node, in tree order.
public enum AXTreeHasher {
    public struct RoundedFrame: Hashable, Sendable {
        public let x: Int, y: Int, w: Int, h: Int
    }

    public static func rounded(_ r: IPCRect) -> RoundedFrame {
        func i(_ v: Double) -> Int { v.isFinite ? Int(v.rounded()) : 0 }
        return RoundedFrame(x: i(r.x), y: i(r.y), w: i(r.w), h: i(r.h))
    }

    /// 16 hex characters (first 8 bytes of SHA-256).
    public static func hash(_ nodes: [AXNode]) -> String {
        var h = SHA256()
        func field(_ s: String?) {
            // Length-prefixed so nil, "" and different splits never collide.
            if let s {
                let d = Data(s.utf8)
                h.update(data: Data("s\(d.count):".utf8))
                h.update(data: d)
            } else {
                h.update(data: Data("n;".utf8))
            }
        }
        for n in nodes {
            field(n.role)
            field(n.title)
            field(n.identifier)
            if let f = n.frame {
                let r = rounded(f)
                field("\(r.x),\(r.y),\(r.w),\(r.h)")
            } else {
                field(nil)
            }
            h.update(data: Data("|".utf8))
        }
        return h.finalize().prefix(8).map { String(format: "%02x", $0) }.joined()
    }
}
