import Foundation

/// One accessibility element (`$defs/ax_node`).
///
/// Nullable schema fields (`subrole`, `title`, `description`, `identifier`, `value`, `frame`)
/// are always encoded, as `null` when absent. Non-nullable optional fields (`idx`, `parent`,
/// `depth`, `enabled`, `focused`, `actions`) are omitted when absent: `idx`/`parent`/`depth`
/// appear only on nodes that belong to an `ax_tree`.
public struct AXNode: Codable, Sendable, Equatable, Hashable {
    public var idx: Int?
    public var parent: Int?
    public var depth: Int?
    public var role: String
    public var subrole: String?
    public var title: String?
    public var description: String?
    public var identifier: String?
    public var value: String?
    public var frame: IPCRect?
    public var enabled: Bool?
    public var focused: Bool?
    public var actions: [String]?
    /// A menu item's keyboard shortcut (`menu_key`, `menu_modifiers`); see the schema.
    public var menuKey: String?
    public var menuModifiers: Int?
    /// A focused text input's selected text (`selected_text`); see the schema.
    public var selectedText: String?
    /// True only on a text input the window walk did not reach, added because it is the app's
    /// focused element (`focus_added`); see the schema and `AXTreeBuilder.addingFocusedInput`.
    public var focusAdded: Bool?

    public init(
        idx: Int? = nil, parent: Int? = nil, depth: Int? = nil,
        role: String, subrole: String? = nil, title: String? = nil, description: String? = nil,
        identifier: String? = nil, value: String? = nil, frame: IPCRect? = nil,
        enabled: Bool? = nil, focused: Bool? = nil, actions: [String]? = nil,
        menuKey: String? = nil, menuModifiers: Int? = nil, selectedText: String? = nil, focusAdded: Bool? = nil
    ) {
        self.idx = idx
        self.parent = parent
        self.depth = depth
        self.role = role
        self.subrole = subrole
        self.title = title
        self.description = description
        self.identifier = identifier
        self.value = value
        self.frame = frame
        self.enabled = enabled
        self.focused = focused
        self.actions = actions
        self.menuKey = menuKey
        self.menuModifiers = menuModifiers
        self.selectedText = selectedText
        self.focusAdded = focusAdded
    }

    /// The same node without tree bookkeeping, for `ax_node_under_cursor`, `ax_ancestors`
    /// and `recorded_action.ax_node`.
    public var detached: AXNode {
        var n = self
        n.idx = nil
        n.parent = nil
        n.depth = nil
        return n
    }

    enum CodingKeys: String, CodingKey {
        case idx, parent, depth, role, subrole, title, description, identifier, value, frame, enabled, focused, actions
        case menuKey = "menu_key"
        case menuModifiers = "menu_modifiers"
        case selectedText = "selected_text"
        case focusAdded = "focus_added"
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encodeIfPresent(idx.map { max(0, $0) }, forKey: .idx)
        try c.encodeIfPresent(parent.map { max(-1, $0) }, forKey: .parent)
        try c.encodeIfPresent(depth.map { max(0, $0) }, forKey: .depth)
        try c.encode(role, forKey: .role)
        try c.encode(subrole, forKey: .subrole)
        try c.encode(title, forKey: .title)
        try c.encode(description, forKey: .description)
        try c.encode(identifier, forKey: .identifier)
        try c.encode(value, forKey: .value)
        try c.encode(frame, forKey: .frame)
        try c.encodeIfPresent(enabled, forKey: .enabled)
        try c.encodeIfPresent(focused, forKey: .focused)
        try c.encodeIfPresent(actions, forKey: .actions)
        try c.encodeIfPresent(menuKey, forKey: .menuKey)
        try c.encodeIfPresent(menuModifiers, forKey: .menuModifiers)
        try c.encodeIfPresent(selectedText, forKey: .selectedText)
        try c.encodeIfPresent(focusAdded == true ? true : nil, forKey: .focusAdded)
    }
}

/// `$defs/ax_tree`: focused window of the frontmost app plus its menu bar, flat DFS pre-order.
public struct AXTree: Codable, Sendable, Equatable {
    /// Local result of this walk. Encoded on the enclosing observation, never on ax_tree_json.
    var pageOrigin: String?
    public var bundleID: String
    public var appName: String?
    public var pid: Int?
    public var windowTitle: String?
    public var windowFrame: IPCRect?
    public var nodes: [AXNode]
    public var truncated: Bool

    public init(
        bundleID: String, appName: String?, pid: Int?, windowTitle: String?,
        windowFrame: IPCRect?, nodes: [AXNode], truncated: Bool
    ) {
        self.bundleID = bundleID
        self.appName = appName
        self.pid = pid
        self.windowTitle = windowTitle
        self.windowFrame = windowFrame
        self.nodes = nodes
        self.truncated = truncated
    }

    enum CodingKeys: String, CodingKey {
        case bundleID = "bundle_id"
        case appName = "app_name"
        case pid
        case windowTitle = "window_title"
        case windowFrame = "window_frame"
        case nodes
        case truncated
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(bundleID, forKey: .bundleID)
        try c.encode(appName, forKey: .appName)
        try c.encode(pid, forKey: .pid)
        try c.encode(windowTitle, forKey: .windowTitle)
        try c.encode(windowFrame, forKey: .windowFrame)
        try c.encode(nodes, forKey: .nodes)
        try c.encode(truncated, forKey: .truncated)
    }
}

/// `$defs/ax_selector`: a stable way to find one element again.
public struct AXSelector: Codable, Sendable, Equatable, Hashable {
    public var role: String
    public var subrole: String?
    public var title: String?
    public var identifier: String?
    public var description: String?
    public var value: String?
    /// Nearest parent first, at most 5.
    public var ancestorRoles: [String]
    /// Nearest parent first, at most 5, aligned with `ancestorRoles`.
    public var ancestorTitles: [String?]
    /// Position among elements matching every other field, in tree order. Nil when unknown.
    public var index: Int?
    /// Learned on a node the daemon added (`AXNode.focusAdded`): it matches only such nodes, and a
    /// selector without it never matches one (Codex: an added field shifted another's index).
    public var focusAdded: Bool?

    public init(
        role: String, subrole: String? = nil, title: String? = nil, identifier: String? = nil,
        description: String? = nil, value: String? = nil, ancestorRoles: [String] = [],
        ancestorTitles: [String?] = [], index: Int? = nil, focusAdded: Bool? = nil
    ) {
        self.role = role
        self.subrole = subrole
        self.title = title
        self.identifier = identifier
        self.description = description
        self.value = value
        self.ancestorRoles = Array(ancestorRoles.prefix(5))
        self.ancestorTitles = Array(ancestorTitles.prefix(5))
        self.index = index
        self.focusAdded = focusAdded == true ? true : nil
    }

    enum CodingKeys: String, CodingKey {
        case role, subrole, title, identifier, description, value
        case ancestorRoles = "ancestor_roles"
        case ancestorTitles = "ancestor_titles"
        case index
        case focusAdded = "focus_added"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        role = try c.decode(String.self, forKey: .role)
        subrole = try c.decodeIfPresent(String.self, forKey: .subrole)
        title = try c.decodeIfPresent(String.self, forKey: .title)
        identifier = try c.decodeIfPresent(String.self, forKey: .identifier)
        description = try c.decodeIfPresent(String.self, forKey: .description)
        value = try c.decodeIfPresent(String.self, forKey: .value)
        ancestorRoles = try c.decodeIfPresent([String].self, forKey: .ancestorRoles) ?? []
        ancestorTitles = try c.decodeIfPresent([String?].self, forKey: .ancestorTitles) ?? []
        index = try c.decodeIfPresent(Int.self, forKey: .index)
        focusAdded = try c.decodeIfPresent(Bool.self, forKey: .focusAdded) == true ? true : nil
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(role, forKey: .role)
        try c.encode(subrole, forKey: .subrole)
        try c.encode(title, forKey: .title)
        try c.encode(identifier, forKey: .identifier)
        try c.encode(description, forKey: .description)
        try c.encode(value, forKey: .value)
        try c.encode(Array(ancestorRoles.prefix(5)), forKey: .ancestorRoles)
        try c.encode(Array(ancestorTitles.prefix(5)), forKey: .ancestorTitles)
        try c.encode(index.map { max(0, $0) }, forKey: .index)
        try c.encodeIfPresent(focusAdded == true ? true : nil, forKey: .focusAdded)
    }
}
