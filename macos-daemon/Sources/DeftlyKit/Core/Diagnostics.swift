import Foundation

/// A privacy-safe description of one AX tree dump, for `--dump-observation --summary`.
/// Contains counts and geometry only: no titles, values, descriptions or images.
public struct TreeSummary: Encodable, Equatable, Sendable {
    /// Roles that a skill typically targets.
    public static let interactiveRoles: Set<String> = [
        "AXButton", "AXMenuItem", "AXMenuBarItem", "AXTextField", "AXTextArea",
        "AXCheckBox", "AXRadioButton", "AXPopUpButton", "AXLink", "AXTab",
    ]

    public struct Interactive: Encodable, Equatable, Sendable {
        public var count: Int
        public var withTitle: Int
        public var descriptionOnly: Int
        public var withIdentifier: Int

        enum CodingKeys: String, CodingKey {
            case count
            case withTitle = "with_title"
            case descriptionOnly = "description_only"
            case withIdentifier = "with_identifier"
        }
    }

    public var bundleID: String
    public var pid: Int?
    public var axTrusted: Bool
    public var webAXRequested: Bool
    public var maxDepth: Int
    public var maxNodes: Int
    public var windowTitleLength: Int?
    public var windowFrame: IPCRect?
    public var nodeCount: Int
    public var truncated: Bool
    public var deepestDepth: Int?
    public var roleHistogram: [String: Int]
    public var interactive: Interactive
    public var treeMs: Double

    enum CodingKeys: String, CodingKey {
        case bundleID = "bundle_id"
        case pid
        case axTrusted = "ax_trusted"
        case webAXRequested = "web_ax_requested"
        case maxDepth = "max_depth"
        case maxNodes = "max_nodes"
        case windowTitleLength = "window_title_length"
        case windowFrame = "window_frame"
        case nodeCount = "node_count"
        case truncated
        case deepestDepth = "deepest_depth"
        case roleHistogram = "role_histogram"
        case interactive
        case treeMs = "tree_ms"
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(bundleID, forKey: .bundleID)
        try c.encode(pid, forKey: .pid)
        try c.encode(axTrusted, forKey: .axTrusted)
        try c.encode(webAXRequested, forKey: .webAXRequested)
        try c.encode(maxDepth, forKey: .maxDepth)
        try c.encode(maxNodes, forKey: .maxNodes)
        try c.encode(windowTitleLength, forKey: .windowTitleLength)
        try c.encode(windowFrame, forKey: .windowFrame)
        try c.encode(nodeCount, forKey: .nodeCount)
        try c.encode(truncated, forKey: .truncated)
        try c.encode(deepestDepth, forKey: .deepestDepth)
        try c.encode(roleHistogram, forKey: .roleHistogram)
        try c.encode(interactive, forKey: .interactive)
        try c.encode((treeMs * 10).rounded() / 10, forKey: .treeMs)
    }

    private static func nonEmpty(_ s: String?) -> Bool {
        !(s ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }

    public static func make(tree: AXTree?, bundleID: String, pid: Int?, axTrusted: Bool, webAXRequested: Bool,
                            maxDepth: Int, maxNodes: Int, treeMs: Double) -> TreeSummary {
        let nodes = tree?.nodes ?? []
        var histogram: [String: Int] = [:]
        var inter = Interactive(count: 0, withTitle: 0, descriptionOnly: 0, withIdentifier: 0)
        for n in nodes {
            histogram[n.role, default: 0] += 1
            guard interactiveRoles.contains(n.role) else { continue }
            inter.count += 1
            if nonEmpty(n.title) {
                inter.withTitle += 1
            } else if nonEmpty(n.description) {
                inter.descriptionOnly += 1
            }
            if nonEmpty(n.identifier) { inter.withIdentifier += 1 }
        }
        return TreeSummary(
            bundleID: bundleID, pid: pid, axTrusted: axTrusted, webAXRequested: webAXRequested,
            maxDepth: maxDepth, maxNodes: maxNodes, windowTitleLength: tree?.windowTitle?.count,
            windowFrame: tree?.windowFrame, nodeCount: nodes.count, truncated: tree?.truncated ?? false,
            deepestDepth: nodes.compactMap(\.depth).max(), roleHistogram: histogram, interactive: inter, treeMs: treeMs
        )
    }
}
