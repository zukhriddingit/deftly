import ApplicationServices
import Carbon
import CoreGraphics
import Foundation

/// What a page's AXURL says about its site.
enum PageSite: Equatable {
    /// An http or https page: scheme://host[:port].
    case web(String)
    /// A browser's own page, which no website can open or fill: chrome://settings, about:preferences.
    case browser(String)
    /// No site: about:blank, about:srcdoc, data:, blob:, a file, an extension page, an unreadable URL.
    case none

    var site: String? {
        switch self {
        case .web(let site), .browser(let site): site
        case .none: nil
        }
    }
}

/// The only part of AXURL carried out of the window walk.
enum PageOrigin {
    /// Browsers whose own pages use their name as the scheme (chrome://settings, edge://settings).
    static let browserSchemes: Set<String> = ["chrome", "edge", "brave", "vivaldi", "opera", "arc"]
    /// Firefox's own pages. An allowlist: about:blank and about:srcdoc hold a website's content, and
    /// about:reader shows an article from one.
    static let browserAboutPages: Set<String> = [
        "preferences", "settings", "addons", "config", "downloads", "newtab", "home", "profiles", "support",
        "logins", "privatebrowsing", "policies", "certificate",
    ]

    static func classify(_ value: String?) -> PageSite {
        if let origin = extract(value) { return .web(origin) }
        return browserPage(value).map(PageSite.browser) ?? .none
    }

    /// `scheme://host` of a browser's own page, or `about:name` of one of Firefox's.
    static func browserPage(_ value: String?) -> String? {
        guard let value, value.unicodeScalars.allSatisfy({ $0.isASCII }) else { return nil }
        let lower = value.lowercased()
        if lower.hasPrefix("about:") {
            let name = lower.dropFirst(6).prefix { $0 != "?" && $0 != "#" && $0 != "/" }
            return browserAboutPages.contains(String(name)) ? "about:" + name : nil
        }
        guard let delimiter = lower.range(of: "://", options: .literal),
              browserSchemes.contains(String(lower[..<delimiter.lowerBound])) else { return nil }
        let host = lower[delimiter.upperBound...].prefix { $0 != "/" && $0 != "?" && $0 != "#" }
        guard !host.isEmpty, host.count <= 100,
              host.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "-" || $0 == "." }) else { return nil }
        return String(lower[..<delimiter.upperBound]) + host
    }

    static func extract(_ value: String?) -> String? {
        guard let value, let delimiter = value.range(of: "://", options: .literal) else { return nil }
        let scheme = value[..<delimiter.lowerBound].lowercased()
        guard scheme == "http" || scheme == "https" else { return nil }
        // URL delimiters are ASCII scalars, even when followed by a combining mark.
        let authority = value[delimiter.upperBound...].unicodeScalars.prefix { $0 != "/" && $0 != "?" && $0 != "#" }
        let fields = authority.split(separator: "@", omittingEmptySubsequences: false)
        guard fields.count <= 2, let last = fields.last, !last.isEmpty,
              !authority.contains(where: { $0 == "\\" || CharacterSet.whitespacesAndNewlines.contains($0)
                  || CharacterSet.controlCharacters.contains($0) }) else { return nil }
        let endpoint = String(last)

        let host: Substring
        let suffix: Substring
        if endpoint.first == "[" {
            guard let end = endpoint.firstIndex(of: "]") else { return nil }
            var address = in6_addr()
            let literal = String(endpoint[endpoint.index(after: endpoint.startIndex)..<end])
            guard inet_pton(AF_INET6, literal, &address) == 1 else { return nil }
            host = endpoint[...end]
            suffix = endpoint[endpoint.index(after: end)...]
        } else {
            host = endpoint.prefix { $0 != ":" }
            guard !host.isEmpty, host.allSatisfy({
                $0.isASCII && ($0.isLetter || $0.isNumber || "-._".contains($0))
            }) else { return nil }
            suffix = endpoint[host.endIndex...]
        }
        var origin = scheme + "://" + host.lowercased()
        if !suffix.isEmpty {
            let digits = suffix.dropFirst()
            guard suffix.first == ":", digits.allSatisfy({ $0.isASCII && $0.isNumber }),
                  let port = Int(digits), (1...65535).contains(port) else { return nil }
            if port != (scheme == "http" ? 80 : 443) { origin += ":\(port)" }
        }
        return origin.count <= 300 ? origin : nil
    }
}

/// Thin wrapper over a live `AXUIElement` for the tree walker.
struct LiveAXElement: PageTreeElement {
    let ref: AXUIElement

    static let attributes: [String] = [
        kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
        kAXIdentifierAttribute, "AXDOMIdentifier", kAXValueAttribute, kAXPositionAttribute,
        kAXSizeAttribute, kAXEnabledAttribute, kAXFocusedAttribute, kAXHiddenAttribute,
        kAXSelectedAttribute, kAXMenuItemCmdCharAttribute, kAXMenuItemCmdModifiersAttribute,
    ]

    /// The attributes in one call; nil for each one the element does not have.
    private func read(_ attributes: [String]) -> [CFTypeRef?] {
        var raw: CFArray?
        let err = AXUIElementCopyMultipleAttributeValues(ref, attributes as CFArray, [], &raw)
        var values: [CFTypeRef?] = Array(repeating: nil, count: attributes.count)
        if err == .success, let arr = raw as? [CFTypeRef] {
            for (i, v) in arr.prefix(values.count).enumerated() {
                // Missing attributes come back as an AXValue of type .axError.
                if CFGetTypeID(v) == AXValueGetTypeID(), AXValueGetType(v as! AXValue) == .axError { continue }
                values[i] = v
            }
        }
        return values
    }

    static let identityAttributes: [String] = [
        kAXRoleAttribute, kAXSubroleAttribute, kAXTitleAttribute, kAXDescriptionAttribute,
        kAXIdentifierAttribute, "AXDOMIdentifier", kAXPositionAttribute, kAXSizeAttribute,
    ]

    /// What names the element, exactly as the tree lists it (`AXNodeConversion.node`): identifier,
    /// role, subrole, title, description and frame. A typing step's `field` is compared with it
    /// before every chunk, so it reads no value (a long document is not copied each time).
    func identity() -> AXNode {
        let values = read(Self.identityAttributes)
        var frame: CGRect?
        if let pos = AXValueText.point(values[6]), let size = AXValueText.size(values[7]) {
            frame = CGRect(origin: pos, size: size)
        }
        func str(_ i: Int) -> String? { AXValueText.string(values[i]) }
        return AXNodeConversion.node(from: AXElementSnapshot(
            role: str(0), subrole: str(1), title: str(2), description: str(3), identifier: str(4),
            domIdentifier: str(5), frame: frame
        ))
    }

    func snapshot() -> AXElementSnapshot {
        let values = read(Self.attributes)
        func str(_ i: Int) -> String? { AXValueText.string(values[i]) }
        func bool(_ i: Int) -> Bool? { AXValueText.bool(values[i]) }
        var frame: CGRect?
        if let pos = AXValueText.point(values[7]), let size = AXValueText.size(values[8]) {
            frame = CGRect(origin: pos, size: size)
        }
        var actions: CFArray?
        var actionList: [String]?
        if AXUIElementCopyActionNames(ref, &actions) == .success, let a = actions as? [String] {
            actionList = a
        }
        // One more read, only for the focused text input (`AXNodeConversion.selectionRoles`).
        var selectedText: String?
        if bool(10) == true, AXNodeConversion.selectionRoles.contains(str(0) ?? "") {
            selectedText = AXRead.selection(ref)
        }
        return AXElementSnapshot(
            role: str(0), subrole: str(1), title: str(2), description: str(3), identifier: str(4),
            domIdentifier: str(5), value: AXValueText.describe(values[6]), frame: frame,
            enabled: bool(9), focused: bool(10), hidden: bool(11), selected: bool(12), actions: actionList,
            menuKey: str(13), menuModifiers: AXValueText.int(values[14]), selectedText: selectedText
        )
    }

    func originSnapshot() -> AXElementSnapshot {
        let v = read([kAXRoleAttribute, kAXPositionAttribute, kAXSizeAttribute, kAXHiddenAttribute])
        let frame = AXValueText.point(v[1]).flatMap { p in AXValueText.size(v[2]).map { CGRect(origin: p, size: $0) } }
        return AXElementSnapshot(role: AXValueText.string(v[0]), frame: frame, hidden: AXValueText.bool(v[3]))
    }

    func webURL() -> String? {
        let value = AXRead.value(ref, kAXURLAttribute)
        return (value as? URL)?.absoluteString ?? value as? String
    }

    func children(limit: Int) -> [Self] {
        var values: CFArray?
        guard AXUIElementCopyAttributeValues(ref, kAXChildrenAttribute as CFString, 0, limit, &values) == .success,
              let elements = values as? [AXUIElement] else { return [] }
        return elements.map(LiveAXElement.init)
    }

    func children() -> [LiveAXElement] {
        AXRead.elements(ref, kAXChildrenAttribute).map(LiveAXElement.init)
    }
}

enum AXRead {
    static func value(_ el: AXUIElement, _ attr: String) -> CFTypeRef? {
        var v: CFTypeRef?
        guard AXUIElementCopyAttributeValue(el, attr as CFString, &v) == .success else { return nil }
        return v
    }

    static func element(_ el: AXUIElement, _ attr: String) -> AXUIElement? {
        guard let v = value(el, attr), CFGetTypeID(v) == AXUIElementGetTypeID() else { return nil }
        return (v as! AXUIElement)
    }

    static func elements(_ el: AXUIElement, _ attr: String) -> [AXUIElement] {
        guard let v = value(el, attr), CFGetTypeID(v) == CFArrayGetTypeID() else { return [] }
        let arr = v as! [CFTypeRef]
        return arr.compactMap { CFGetTypeID($0) == AXUIElementGetTypeID() ? ($0 as! AXUIElement) : nil }
    }

    /// A text input's selection as `AXNodeConversion.selection` decides it; the range is read only
    /// when the text is empty.
    static func selection(_ el: AXUIElement) -> String? {
        // Never a secure field's: not while secure input is on, and not when the subrole cannot be
        // read (Codex: a failed read looked like no subrole, and a password field's selection
        // would have gone out as text).
        var subrole: CFTypeRef?
        let status = AXUIElementCopyAttributeValue(el, kAXSubroleAttribute as CFString, &subrole)
        guard status == .success || status == .attributeUnsupported || status == .noValue,
              AXValueText.string(subrole) != "AXSecureTextField", !IsSecureEventInputEnabled() else { return nil }
        let text = AXValueText.string(value(el, kAXSelectedTextAttribute))
        guard text?.isEmpty == true else { return text }
        let length = AXValueText.range(value(el, kAXSelectedTextRangeAttribute))?.length
        return AXNodeConversion.selection(text: text, rangeLength: length)
    }

    static func pid(_ el: AXUIElement) -> pid_t? {
        var p: pid_t = 0
        return AXUIElementGetPid(el, &p) == .success ? p : nil
    }
}

/// Converts CF attribute values to Swift values.
enum AXValueText {
    static func string(_ v: CFTypeRef?) -> String? {
        guard let v else { return nil }
        if CFGetTypeID(v) == CFStringGetTypeID() { return (v as! CFString) as String }
        if CFGetTypeID(v) == CFAttributedStringGetTypeID() { return CFAttributedStringGetString((v as! CFAttributedString)) as String }
        return nil
    }

    static func int(_ v: CFTypeRef?) -> Int? {
        guard let v, CFGetTypeID(v) == CFNumberGetTypeID() else { return nil }
        return (v as! NSNumber).intValue
    }

    static func bool(_ v: CFTypeRef?) -> Bool? {
        guard let v else { return nil }
        if CFGetTypeID(v) == CFBooleanGetTypeID() { return CFBooleanGetValue((v as! CFBoolean)) }
        if CFGetTypeID(v) == CFNumberGetTypeID() { return ((v as! NSNumber).intValue) != 0 }
        return nil
    }

    static func point(_ v: CFTypeRef?) -> CGPoint? {
        guard let v, CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
        let ax = v as! AXValue
        var p = CGPoint.zero
        return AXValueGetType(ax) == .cgPoint && AXValueGetValue(ax, .cgPoint, &p) ? p : nil
    }

    static func range(_ v: CFTypeRef?) -> CFRange? {
        guard let v, CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
        let ax = v as! AXValue
        var r = CFRange()
        return AXValueGetType(ax) == .cfRange && AXValueGetValue(ax, .cfRange, &r) ? r : nil
    }

    static func size(_ v: CFTypeRef?) -> CGSize? {
        guard let v, CFGetTypeID(v) == AXValueGetTypeID() else { return nil }
        let ax = v as! AXValue
        var s = CGSize.zero
        return AXValueGetType(ax) == .cgSize && AXValueGetValue(ax, .cgSize, &s) ? s : nil
    }

    /// Stringifies `kAXValueAttribute` (string, number, bool, URL, AXValue...).
    static func describe(_ v: CFTypeRef?) -> String? {
        guard let v else { return nil }
        if let s = string(v) { return s }
        let t = CFGetTypeID(v)
        if t == CFBooleanGetTypeID() { return CFBooleanGetValue((v as! CFBoolean)) ? "1" : "0" }
        if t == CFNumberGetTypeID() { return (v as! NSNumber).stringValue }
        if t == CFURLGetTypeID() { return (v as! URL).absoluteString }
        if t == AXValueGetTypeID() {
            if let p = point(v) { return "\(p.x),\(p.y)" }
            if let s = size(v) { return "\(s.width)x\(s.height)" }
            return nil
        }
        return nil
    }
}

/// The node under the cursor plus its ancestors (nearest first, at most 5, zero-size ones dropped).
public struct AXHit: Sendable, Equatable {
    public var node: AXNode
    public var ancestors: [AXNode]
    public var pid: Int?
    var targetPage = TargetPage.outside

    /// How far up a click's ancestry is read. Web apps nest deeply (Gmail, Docs); past the first
    /// 5 ancestors each step reads 4 attributes.
    static let maxAncestry = 128

    static func read<E: PageTreeElement>(_ target: E, pid: Int?, includePage: Bool,
                                         parent: (E) -> E?) -> AXHit {
        let node = AXNodeConversion.node(from: target.snapshot())
        var outermostPage = includePage && node.role == "AXWebArea" ? target : nil
        var ancestors: [AXNode] = []
        var cur = parent(target)
        for _ in 0..<maxAncestry {
            guard let element = cur, ancestors.count < 5 || includePage else { break }
            let role: String?
            if ancestors.count < 5 {
                let snap = element.snapshot()
                role = snap.role
                if role != "AXApplication", AXNodeConversion.isKept(snap) {
                    ancestors.append(AXNodeConversion.node(from: snap))
                }
            } else {
                role = element.originSnapshot().role
            }
            if role == "AXApplication" || (includePage && role == "AXWindow") {
                cur = nil
                break
            }
            if includePage && role == "AXWebArea" { outermostPage = element }
            cur = parent(element)
        }
        // If the safety bound cut the walk short, a higher web area could still own the target.
        let page: TargetPage
        if includePage && cur != nil {
            page = .web(nil)
        } else if let outermostPage {
            page = .web(outermostPage.webOrigin())
        } else {
            page = .outside
        }
        return AXHit(node: node, ancestors: ancestors, pid: pid, targetPage: page)
    }
}

/// An unreadable web area is still the target. Only a native target falls back to the window.
enum TargetPage: Equatable, Sendable {
    case outside
    case web(String?)

    func origin(window: String?) -> String? {
        switch self {
        case .outside: window
        case .web(let site): site
        }
    }
}

/// Reads the Accessibility tree. All AX calls run on one dedicated serial queue (they are
/// synchronous IPC into the target app and can block), never on the main thread.
///
/// Every method returns nil / empty when the process is not trusted.
public actor AXInspector {
    private let queue = DispatchSerialQueue(label: "handiwork.ax", qos: .userInitiated)
    public nonisolated var unownedExecutor: UnownedSerialExecutor { queue.asUnownedSerialExecutor() }

    /// Per-call messaging timeout so a hung app cannot stall the daemon (default is ~6 s).
    public static let messagingTimeout: Float = 0.5

    private let systemWide: AXUIElement
    private var webAccessibilityEnabled: Set<pid_t> = []
    private var lastWebWake: [pid_t: ContinuousClock.Instant] = [:]
    /// The attribute each process accepted when first woken (Electron takes `AXManualAccessibility`).
    /// Only these processes are woken again, with the same attribute, so an app that accepted neither
    /// is never written to repeatedly. Chrome 13x in the VM rejects both (-25205, -25208) and builds
    /// its page tree by itself a few seconds after launch; the core waits for that page instead.
    private var wakeAttribute: [pid_t: String] = [:]
    private let ownPID = ProcessInfo.processInfo.processIdentifier
    /// When false the inspector never writes to another app (no `AXManualAccessibility`), which
    /// keeps `--dump-observation` strictly read-only.
    public nonisolated let enablesWebAccessibility: Bool

    public init(enablesWebAccessibility: Bool = true) {
        self.enablesWebAccessibility = enablesWebAccessibility
        systemWide = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(systemWide, Self.messagingTimeout)
    }

    public nonisolated static var isTrusted: Bool { AXIsProcessTrusted() }

    // MARK: Element under cursor

    /// The element at a CoreGraphics point and its 5-level ancestor path.
    public func hit(at p: CGPoint, includePage: Bool = false) -> AXHit? {
        guard AXIsProcessTrusted() else { return nil }
        var el: AXUIElement?
        guard AXUIElementCopyElementAtPosition(systemWide, Float(p.x), Float(p.y), &el) == .success, let el else { return nil }
        let pid = AXRead.pid(el)
        if pid == ownPID { return nil }
        return hit(element: el, pid: pid.map(Int.init), includePage: includePage)
    }

    /// The focused UI element of the frontmost app, with ancestors.
    public func focusedElement(pid: pid_t, includePage: Bool = false) -> AXHit? {
        guard AXIsProcessTrusted() else { return nil }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, Self.messagingTimeout)
        guard let el = AXRead.element(app, kAXFocusedUIElementAttribute) else { return nil }
        return hit(element: el, pid: Int(pid), includePage: includePage)
    }

    private func hit(element: AXUIElement, pid: Int?, includePage: Bool) -> AXHit {
        AXHit.read(LiveAXElement(ref: element), pid: pid, includePage: includePage) {
            AXRead.element($0.ref, kAXParentAttribute).map(LiveAXElement.init)
        }
    }

    // MARK: Tree dump

    public struct WindowInfo: Sendable, Equatable {
        public var title: String?
        public var frame: IPCRect?
        /// `AXSheet` for a sheet; decides how the window image is taken (`WindowCapture`).
        public var role: String? = nil
        public var subrole: String? = nil
    }

    /// Asks Chromium/Electron apps to build their web accessibility tree: once per process, and
    /// again (`rewake`, at most every `WebAccessibilityPolicy.rewakeInterval`) when a dump finds no
    /// page content, for an app that accepted the attribute. Apple's own apps (Safari included) expose
    /// web content without it and are skipped, which also keeps `AXEnhancedUserInterface` (it has side
    /// effects on window animation) away from them.
    private func enableWebAccessibility(app: AXUIElement, pid: pid_t, bundleID: String, rewake: Bool = false) -> Bool {
        guard enablesWebAccessibility, WebAccessibilityPolicy.shouldEnable(bundleID: bundleID) else { return false }
        let now = ContinuousClock.now
        if webAccessibilityEnabled.contains(pid) {
            guard rewake, let attribute = wakeAttribute[pid],
                  lastWebWake[pid].map({ now - $0 >= WebAccessibilityPolicy.rewakeInterval }) ?? true else { return false }
            lastWebWake[pid] = now
            // Turn it off and on: setting the same value again is ignored, a change rebuilds the tree.
            AXUIElementSetAttributeValue(app, attribute as CFString, kCFBooleanFalse)
            let result = AXUIElementSetAttributeValue(app, attribute as CFString, kCFBooleanTrue)
            HandiworkLog.info("web accessibility woken again for pid \(pid) via \(attribute) (\(result.rawValue)): the window had no page content")
            return result == .success
        }
        webAccessibilityEnabled.insert(pid)
        lastWebWake[pid] = now
        for attribute in ["AXManualAccessibility", "AXEnhancedUserInterface"] {
            let result = AXUIElementSetAttributeValue(app, attribute as CFString, kCFBooleanTrue)
            HandiworkLog.info("web accessibility enabled for pid \(pid) (\(bundleID)) via \(attribute): \(result.rawValue)")
            if result == .success {
                wakeAttribute[pid] = attribute
                return true
            }
        }
        return false
    }

    private func focusedWindow(of app: AXUIElement) -> AXUIElement? {
        AXRead.element(app, kAXFocusedWindowAttribute)
            ?? AXRead.element(app, kAXMainWindowAttribute)
            ?? AXRead.elements(app, kAXWindowsAttribute).first
    }

    /// Title and frame of the focused window, or nil. A Chromium app's web accessibility is woken
    /// here too, even when no tree is wanted: the daemon's own focus and click checks read it
    /// (asleep, Chrome reports no focused field at all).
    public func focusedWindowInfo(pid: pid_t, bundleID: String = "") -> WindowInfo? {
        guard AXIsProcessTrusted() else { return nil }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, Self.messagingTimeout)
        _ = enableWebAccessibility(app: app, pid: pid, bundleID: bundleID)
        guard let win = focusedWindow(of: app) else { return nil }
        let s = LiveAXElement(ref: win).snapshot()
        return WindowInfo(title: s.title, frame: s.frame.map { IPCRect($0) }, role: s.role, subrole: s.subrole)
    }

    /// `ax_tree_json`: the focused window of `pid` and its menu bar (plus any open context menu).
    /// The menu bar is walked first with up to half the node budget so a big window can never
    /// crowd it out, then emitted after the window.
    public func dumpFocusedWindowTree(pid: pid_t, bundleID: String, appName: String?, maxDepth: Int, maxNodes: Int, includeMenuBar: Bool = true, originOnly: Bool = false) async -> AXTree? {
        guard AXIsProcessTrusted() else { return nil }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, Self.messagingTimeout)
        let enabled = enableWebAccessibility(app: app, pid: pid, bundleID: bundleID)
        let tree = await readSettledTree(app: app, pid: pid, bundleID: bundleID, appName: appName, maxDepth: maxDepth,
                                         maxNodes: maxNodes, includeMenuBar: includeMenuBar, originOnly: originOnly,
                                         justEnabled: enabled)
        let needsWake = originOnly ? tree.pageOrigin == nil && !tree.nodes.isEmpty : WebAccessibilityPolicy.lacksPageContent(tree)
        guard !enabled, needsWake,
              enableWebAccessibility(app: app, pid: pid, bundleID: bundleID, rewake: true) else { return tree }
        return await readSettledTree(app: app, pid: pid, bundleID: bundleID, appName: appName, maxDepth: maxDepth,
                                     maxNodes: maxNodes, includeMenuBar: includeMenuBar, originOnly: originOnly,
                                     justEnabled: true)
    }

    /// Reads the tree. Right after web accessibility was woken, the page fills in over a few
    /// hundred milliseconds, so the read is repeated until `WakeWait` is satisfied.
    /// The loop stays inside the actor: handing a closure that captures `app` to another function
    /// is rejected as a data race by Swift 6.2 (Xcode 26.3), though Swift 6.3 accepts it.
    private func readSettledTree(app: AXUIElement, pid: pid_t, bundleID: String, appName: String?, maxDepth: Int,
                                 maxNodes: Int, includeMenuBar: Bool, originOnly: Bool, justEnabled: Bool) async -> AXTree {
        func read() -> AXTree {
            readTree(app: app, pid: pid, bundleID: bundleID, appName: appName, maxDepth: maxDepth,
                     maxNodes: maxNodes, includeMenuBar: includeMenuBar && !originOnly, originOnly: originOnly)
        }
        var tree = read()
        var wait = WebAccessibilityPolicy.WakeWait(justEnabled: justEnabled, originOnly: originOnly)
        while wait.wantsAnotherRead(after: tree) {
            do { try await Task.sleep(for: WebAccessibilityPolicy.WakeWait.delay) } catch { break }
            tree = read()
        }
        return tree
    }

    private func readTree(app: AXUIElement, pid: pid_t, bundleID: String, appName: String?, maxDepth: Int,
                          maxNodes: Int, includeMenuBar: Bool, originOnly: Bool) -> AXTree {

        var menuPart = AXTreeBuilder.Result(nodes: [], truncated: false)
        if includeMenuBar {
            var roots: [(element: LiveAXElement, kind: AXTreeBuilder.RootKind)] = []
            if let mb = AXRead.element(app, kAXMenuBarAttribute) { roots.append((LiveAXElement(ref: mb), .menuBar)) }
            // An open context menu is a direct child of the application element.
            for child in AXRead.elements(app, kAXChildrenAttribute) {
                if let role = AXValueText.string(AXRead.value(child, kAXRoleAttribute)), role == kAXMenuRole as String {
                    roots.append((LiveAXElement(ref: child), .menu))
                }
            }
            menuPart = AXTreeBuilder.build(roots: roots, maxDepth: maxDepth, maxNodes: max(1, maxNodes / 2))
        }

        let win = focusedWindow(of: app)
        var pageOrigin: String?
        var winPart = AXTreeBuilder.Result(nodes: [], truncated: false)
        var info = WindowInfo(title: nil, frame: nil)
        if let win {
            let root = LiveAXElement(ref: win)
            let s = root.snapshot()
            info = WindowInfo(title: s.title, frame: s.frame.map { IPCRect($0) })
            (winPart, pageOrigin) = WindowPage.read(root, windowSnapshot: s, maxDepth: maxDepth,
                                                    maxNodes: max(0, maxNodes - menuPart.nodes.count), originOnly: originOnly)
            if !originOnly, let added = focusedInput(app: app, pid: pid, window: win, nodes: winPart.nodes) {
                winPart.nodes = added
            }
        }
        let all = AXTreeBuilder.concatenate([winPart, menuPart])
        var tree = AXTree(bundleID: bundleID, appName: appName, pid: Int(pid), windowTitle: info.title,
                          windowFrame: info.frame, nodes: all.nodes, truncated: all.truncated)
        tree.pageOrigin = pageOrigin
        return tree
    }

    /// The window's nodes with the app's focused text input added (`AXTreeBuilder.addingFocusedInput`),
    /// or nil when there is nothing to add. Nothing is read beyond the focused element unless the
    /// tree lacks a focused text input; the field must belong to the walked window (its AXWindow or
    /// parent chain, else the one window holding it, as the typing check finds Finder's).
    private func focusedInput(app: AXUIElement, pid: pid_t, window win: AXUIElement, nodes: [AXNode]) -> [AXNode]? {
        // One read of the focused element's role on most looks (no text input has the focus).
        guard !nodes.contains(where: { AXNodeConversion.selectionRoles.contains($0.role) && $0.focused == true }),
              let field = AXRead.element(app, kAXFocusedUIElementAttribute), AXRead.pid(field) == pid,
              AXNodeConversion.selectionRoles.contains(AXValueText.string(AXRead.value(field, kAXRoleAttribute)) ?? "")
        else { return nil }
        var snap = LiveAXElement(ref: field).snapshot()
        guard AXNodeConversion.isKept(snap),
              let owner = SystemInputProbe.windowAncestor(of: field) ?? SystemInputProbe.soleWindow(of: field, in: app),
              CFEqual(owner, win) else { return nil }
        // The app's focused element has the keys, whether or not it says AXFocused itself.
        if snap.focused != true {
            snap.focused = true
            snap.selectedText = AXRead.selection(field)
        }
        var ancestors: [AXNode] = []
        var current = AXRead.element(field, kAXParentAttribute)
        for _ in 0..<12 {
            guard let c = current, !CFEqual(c, win) else { break }
            let s = LiveAXElement(ref: c).snapshot()
            if AXNodeConversion.isKept(s) { ancestors.append(AXNodeConversion.node(from: s)) }
            current = AXRead.element(c, kAXParentAttribute)
        }
        return AXTreeBuilder.addingFocusedInput(AXNodeConversion.node(from: snap), ancestors: ancestors, to: nodes)
    }

    /// `post_ax_hash` over the focused window's tree (no menu bar).
    public func focusedWindowHash(pid: pid_t, maxDepth: Int = 12, maxNodes: Int = 1000) -> String? {
        guard AXIsProcessTrusted() else { return nil }
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, Self.messagingTimeout)
        guard let win = focusedWindow(of: app) else { return nil }
        let r = AXTreeBuilder.build(roots: [(LiveAXElement(ref: win), .window)], maxDepth: maxDepth, maxNodes: maxNodes,
                                   maxVisits: maxNodes)
        return AXTreeHasher.hash(r.nodes)
    }
}

public enum WebAccessibilityPolicy {
    /// The shortest time between two wakes of one process when its page keeps reading empty.
    public static let rewakeInterval: Duration = .seconds(2)

    /// A Chromium or Electron window whose page is not in the tree: no web area at all (seen in the
    /// VM in two thirds of the benchmark's model calls: toolbar and tabs, no page), or one with
    /// nothing under it. Only processes that accepted `AXManualAccessibility` are woken for it.
    public static func lacksPageContent(_ tree: AXTree) -> Bool {
        let parents = Set(tree.nodes.compactMap(\.parent))
        let areas = tree.nodes.filter { $0.role == "AXWebArea" }
        guard tree.nodes.contains(where: { $0.role == "AXWindow" }) else { return false }
        return areas.isEmpty || areas.allSatisfy { area in area.idx.map { !parents.contains($0) } ?? true }
    }

    /// When to read a tree again. Only right after web accessibility was woken, and only until the
    /// tree has what the read wants (a page site for origin-only reads, otherwise a web area with
    /// something under it): at most `maxRereads` times, `delay` apart.
    struct WakeWait {
        static let maxRereads = 8
        static let delay: Duration = .milliseconds(150)

        let justEnabled: Bool
        let originOnly: Bool
        private(set) var rereads = 0

        init(justEnabled: Bool, originOnly: Bool) {
            self.justEnabled = justEnabled
            self.originOnly = originOnly
        }

        mutating func wantsAnotherRead(after tree: AXTree) -> Bool {
            guard justEnabled, rereads < Self.maxRereads, !Self.settled(tree, originOnly: originOnly) else { return false }
            rereads += 1
            return true
        }

        static func settled(_ tree: AXTree, originOnly: Bool) -> Bool {
            if originOnly { return tree.pageOrigin != nil }
            // Nodes are in DFS order. A populated web area's first child immediately follows it.
            return zip(tree.nodes, tree.nodes.dropFirst()).contains { node, next in
                node.role == "AXWebArea" && node.idx != nil && node.idx == next.parent
            }
        }
    }

    /// Apple apps (Safari included) expose web content natively; everything else might be
    /// Chromium or Electron and is asked to enable its accessibility tree.
    public static func shouldEnable(bundleID: String) -> Bool {
        !bundleID.isEmpty && !bundleID.hasPrefix("com.apple.")
    }
}
