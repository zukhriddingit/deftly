import AppKit
import ApplicationServices

/// `--probe-focus`: each accessibility read behind the typing and click checks, with its error
/// code and time, at the check's own timeout and at a longer one. Read-only unless asked to enable
/// a browser's web accessibility. Explains refused steps on a machine nobody is watching (a VM).
public enum FocusDiagnostics {
    /// `report` as pretty, key-sorted JSON. Callers on the main actor use this: Swift 6.0 and 6.1
    /// refuse to bring the non-Sendable dictionary across from this nonisolated function.
    public static func reportJSON(points: [CGPoint], enableWebAX: Bool) async throws -> Data {
        let report = await report(points: points, enableWebAX: enableWebAX)
        return try JSONSerialization.data(withJSONObject: report, options: [.prettyPrinted, .sortedKeys])
    }

    public static func report(points: [CGPoint], enableWebAX: Bool) async -> [String: Any] {
        var out: [String: Any] = ["ax_trusted": AXIsProcessTrusted()]
        if let front = NSWorkspace.shared.frontmostApplication {
            out["frontmost"] = ["pid": front.processIdentifier, "name": front.localizedName ?? "", "bundle": front.bundleIdentifier ?? ""]
        }
        out["before"] = probe(points: points)
        if enableWebAX, let front = NSWorkspace.shared.frontmostApplication {
            let app = AXUIElementCreateApplication(front.processIdentifier)
            let manual = AXUIElementSetAttributeValue(app, "AXManualAccessibility" as CFString, kCFBooleanTrue)
            out["set_manual_accessibility"] = manual.rawValue
            try? await Task.sleep(for: .seconds(1))
            out["after_web_ax"] = probe(points: points)
        }
        return out
    }

    private static func probe(points: [CGPoint]) -> [[String: Any]] {
        [Float(0.15), 1.0].map { timeout in
            let system = AXUIElementCreateSystemWide()
            AXUIElementSetMessagingTimeout(system, timeout)
            var row: [String: Any] = ["timeout_s": timeout, "focused": focused(system)]
            row["points"] = points.map { point(system, $0) }
            // The daemon's own check, exactly as it runs (it sets its own 0.15 s timeout).
            let check = SystemInputProbe()
            row["check_focus"] = check.focus(at: nil)?.summary ?? "none"
            row["check_at_points"] = points.map { check.focus(at: $0)?.summary ?? "none" }
            return row
        }
    }

    private static func timed(_ body: () -> AXError) -> (AXError, Int) {
        let start = DispatchTime.now().uptimeNanoseconds
        let error = body()
        return (error, Int((DispatchTime.now().uptimeNanoseconds - start) / 1_000_000))
    }

    private static func read(_ el: AXUIElement, _ attr: String) -> (CFTypeRef?, [String: Any]) {
        var value: CFTypeRef?
        let (error, ms) = timed { AXUIElementCopyAttributeValue(el, attr as CFString, &value) }
        return (value, ["err": error.rawValue, "ms": ms])
    }

    private static func describe(_ el: AXUIElement) -> [String: Any] {
        var pid: pid_t = 0
        AXUIElementGetPid(el, &pid)
        let role = AXValueText.string(AXRead.value(el, kAXRoleAttribute)) ?? ""
        let subrole = AXValueText.string(AXRead.value(el, kAXSubroleAttribute)) ?? ""
        let name = NSRunningApplication(processIdentifier: pid)?.localizedName ?? ""
        let focused = AXValueText.bool(AXRead.value(el, kAXFocusedAttribute)).map { $0 ? "yes" : "no" } ?? "n/a"
        var names: CFArray?
        AXUIElementCopyAttributeNames(el, &names)
        let linked = ((names as? [String]) ?? []).filter {
            ["AXLinkedUIElements", "AXOwns", "AXControls", "AXActiveDescendant", "AXFocusableAncestor",
             "AXEditableAncestor", "AXHighestEditableAncestor", "AXSelectedChildren"].contains($0)
        }
        var links: [String: [String]] = [:]
        for attr in ["AXOwns", "AXLinkedUIElements", "AXFocusableAncestor", "AXEditableAncestor"] {
            let value = AXRead.value(el, attr)
            if let value, CFGetTypeID(value) == AXUIElementGetTypeID() {
                links[attr] = [AXValueText.string(AXRead.value(value as! AXUIElement, kAXRoleAttribute)) ?? "?"] // swiftlint:disable:this force_cast
            } else {
                let items = AXRead.elements(el, attr)
                if !items.isEmpty { links[attr] = items.map { AXValueText.string(AXRead.value($0, kAXRoleAttribute)) ?? "?" } }
            }
        }
        return ["pid": pid, "app": name, "role": role, "subrole": subrole, "ax_focused": focused, "attributes": linked, "links": links]
    }

    private static func ancestors(of element: AXUIElement) -> [[String: Any]] {
        var chain: [[String: Any]] = []
        var node = AXRead.element(element, kAXParentAttribute)
        while let current = node, chain.count < 8 {
            chain.append(describe(current))
            node = AXRead.element(current, kAXParentAttribute)
        }
        return chain
    }

    private static func focused(_ system: AXUIElement) -> [String: Any] {
        var out: [String: Any] = [:]
        let (appRef, appRead) = read(system, kAXFocusedApplicationAttribute)
        out["focused_application"] = appRead
        if let front = NSWorkspace.shared.frontmostApplication {
            // The same questions asked of the frontmost app directly, as the tree dump does.
            out["by_pid"] = elementReads(AXUIElementCreateApplication(front.processIdentifier))
        }
        guard let appRef, CFGetTypeID(appRef) == AXUIElementGetTypeID() else { return out }
        return out.merging(elementReads(appRef as! AXUIElement)) { a, _ in a } // swiftlint:disable:this force_cast
    }

    private static func elementReads(_ app: AXUIElement) -> [String: Any] {
        var out: [String: Any] = ["app": describe(app)]
        let (fieldRef, fieldRead) = read(app, kAXFocusedUIElementAttribute)
        out["focused_element"] = fieldRead
        out["focused_window"] = read(app, kAXFocusedWindowAttribute).1
        out["main_window"] = read(app, kAXMainWindowAttribute).1
        if let fieldRef, CFGetTypeID(fieldRef) == AXUIElementGetTypeID() {
            let field = fieldRef as! AXUIElement // swiftlint:disable:this force_cast
            out["field"] = describe(field)
            out["field_window"] = read(field, kAXWindowAttribute).1
            out["field_ancestors"] = ancestors(of: field)
        }
        return out
    }

    private static func point(_ system: AXUIElement, _ p: CGPoint) -> [String: Any] {
        var out: [String: Any] = ["x": p.x, "y": p.y]
        var hit: AXUIElement?
        let (error, ms) = timed { AXUIElementCopyElementAtPosition(system, Float(p.x), Float(p.y), &hit) }
        out["hit"] = ["err": error.rawValue, "ms": ms]
        if let hit {
            out["element"] = describe(hit)
            out["ancestors"] = ancestors(of: hit)
        }
        // What the window server would deliver a click to: the windows under the point, front first.
        let windows = (CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]) ?? []
        out["windows"] = windows.compactMap { info -> [String: Any]? in
            guard let bounds = info[kCGWindowBounds as String] as? [String: Any],
                  let rect = CGRect(dictionaryRepresentation: bounds as CFDictionary), rect.contains(p) else { return nil }
            return ["pid": info[kCGWindowOwnerPID as String] ?? 0, "owner": info[kCGWindowOwnerName as String] ?? "",
                    "layer": info[kCGWindowLayer as String] ?? 0, "alpha": info[kCGWindowAlpha as String] ?? 1]
        }.prefix(5).map { $0 }
        return out
    }
}
