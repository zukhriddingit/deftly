import CoreGraphics
import Foundation

/// Pure geometry for screenshots. All rects in CoreGraphics global points unless noted.
public enum CaptureGeometry {
    public static let maxWindowWidthPx = 1280
    public static let cropSizePx = 512
    public static let anchorSizePx = 128

    /// Pixel size for a window image: the window's backing size, scaled down so width <= 1280 px.
    public static func windowImageSize(frame: CGRect, scale: CGFloat, maxWidth: Int = maxWindowWidthPx) -> (w: Int, h: Int) {
        let pw = max(1, frame.width * scale)
        let ph = max(1, frame.height * scale)
        if pw <= CGFloat(maxWidth) { return (Int(pw.rounded()), Int(ph.rounded())) }
        let k = CGFloat(maxWidth) / pw
        return (maxWidth, max(1, Int((ph * k).rounded())))
    }

    /// The region, in points, that a `sizePx` x `sizePx` crop centered on `center` shows on a display
    /// with backing `scale`. Not clamped: parts off the display are rendered black.
    public static func cropFrame(center: CGPoint, scale: CGFloat, sizePx: Int = cropSizePx) -> CGRect {
        let side = CGFloat(sizePx) / max(scale, 0.1)
        return CGRect(x: center.x - side / 2, y: center.y - side / 2, width: side, height: side)
    }

    public struct CropPlan: Equatable, Sendable {
        /// Part of the display to capture, in display-local points (top-left origin).
        public var sourceRectLocal: CGRect
        /// Where that part lands in the output image, in pixels from its top-left.
        public var destRectPx: CGRect
        /// Pixel size to request from the capture (the destination size).
        public var capturePx: (w: Int, h: Int)

        public static func == (a: CropPlan, b: CropPlan) -> Bool {
            a.sourceRectLocal == b.sourceRectLocal && a.destRectPx == b.destRectPx && a.capturePx == b.capturePx
        }
    }

    public struct RegionPlan: Equatable, Sendable {
        /// Part of the display to capture, in display-local points (top-left origin).
        public var sourceRectLocal: CGRect
        /// The region the image shows, in global points: the window's frame clipped to the display.
        public var frame: CGRect
        /// Pixel size to request: the region's backing size, at most 1280 px wide.
        public var capturePx: (w: Int, h: Int)

        public static func == (a: RegionPlan, b: RegionPlan) -> Bool {
            a.sourceRectLocal == b.sourceRectLocal && a.frame == b.frame && a.capturePx == b.capturePx
        }
    }

    /// A window image taken as the region of `display` that `frame` covers (see `WindowCapture`).
    /// Nil when they do not overlap.
    public static func regionPlan(frame: CGRect, display: CGRect, scale: CGFloat,
                                  maxWidth: Int = maxWindowWidthPx) -> RegionPlan? {
        let inter = frame.intersection(display)
        guard !inter.isNull, inter.width >= 1, inter.height >= 1 else { return nil }
        let local = CGRect(x: inter.minX - display.minX, y: inter.minY - display.minY, width: inter.width, height: inter.height)
        return RegionPlan(sourceRectLocal: local, frame: inter,
                          capturePx: windowImageSize(frame: inter, scale: scale, maxWidth: maxWidth))
    }

    /// Clips a crop frame to the display it is taken from. Nil when they do not overlap.
    public static func plan(cropFrame: CGRect, display: CGRect, sizePx: Int) -> CropPlan? {
        let inter = cropFrame.intersection(display)
        guard !inter.isNull, inter.width > 0, inter.height > 0 else { return nil }
        let pxPerPt = CGFloat(sizePx) / cropFrame.width
        let dest = CGRect(
            x: (inter.minX - cropFrame.minX) * pxPerPt,
            y: (inter.minY - cropFrame.minY) * pxPerPt,
            width: inter.width * pxPerPt,
            height: inter.height * pxPerPt
        )
        let local = CGRect(x: inter.minX - display.minX, y: inter.minY - display.minY, width: inter.width, height: inter.height)
        return CropPlan(sourceRectLocal: local, destRectPx: dest,
                        capturePx: (max(1, Int(dest.width.rounded())), max(1, Int(dest.height.rounded()))))
    }

    /// Maps a point to a pixel of an image that shows `frame` at `imageSize` (the formula the core uses).
    public static func pixel(of p: CGPoint, frame: CGRect, imageSize: CGSize) -> CGPoint {
        CGPoint(x: (p.x - frame.minX) * imageSize.width / frame.width,
                y: (p.y - frame.minY) * imageSize.height / frame.height)
    }
}

/// The frontmost on-screen window of a process, from `CGWindowListCopyWindowInfo`.
public struct WindowListEntry: Sendable, Equatable {
    public var windowID: UInt32
    public var pid: Int
    public var title: String?
    /// CoreGraphics global points.
    public var frame: CGRect
    /// Take the image as the region of the screen `frame` covers, not by `windowID` (`WindowCapture`).
    public var byRegion: Bool = false
    /// The window server's alpha: below 1 while a window fades in (an alert takes about 0.4 s).
    public var alpha: Double = 1
}

/// How a window's image is taken. By window ID (`SCContentFilter(desktopIndependentWindow:)`) the
/// image shows that window alone, even under other windows. A sheet is the exception: on macOS 26,
/// capturing a sheet's window ID returned its whole parent window scaled into the sheet's size, so
/// every pixel mapped to the wrong point (Preview's Adjust Size sheet: number marks drawn about
/// 70 points left of and 110 points above their controls, and every click by position missed). A
/// sheet is captured as the region of the screen it covers, which maps exactly.
public enum WindowCapture {
    public static func byRegion(windowRole: String?) -> Bool {
        windowRole == "AXSheet"
    }

    /// The focused window's role in a dumped tree: the first root that is not the menu bar or a
    /// menu (the dump puts the window first, but does not promise it).
    public static func windowRole(in tree: AXTree) -> String? {
        windowRoot(in: tree)?.role
    }

    public static func windowSubrole(in tree: AXTree) -> String? {
        windowRoot(in: tree)?.subrole
    }

    static func windowRoot(in tree: AXTree) -> AXNode? {
        tree.nodes.first { ($0.parent ?? -1) < 0 && !["AXMenuBar", "AXMenu"].contains($0.role) }
    }

    /// Windows that may sit above the normal layer: alerts, dialogs and panels.
    static let panelSubroles: Set<String> = ["AXDialog", "AXSystemDialog", "AXFloatingWindow", "AXSystemFloatingWindow"]

    /// Read the window list again before capturing: the focused window is a dialog or panel that
    /// the list does not show yet, or shows still fading in. fix38-check-1 and a VM probe: after
    /// Return, Preview's "too large" alert was in the tree at once, but missing from the window list
    /// for about 0.5 s and then faded in for 0.4 s; the first look captured the sheet behind it.
    /// It judges the window `source` would capture (Codex, fifth review): none, one that is not the
    /// dialog (the fallback to the front window), or the dialog still fading in.
    public static func shouldLookAgain(windows: [WindowListEntry], panels: [WindowListEntry], axFrame: CGRect?,
                                       axTitle: String? = nil, role: String?, subrole: String?) -> Bool {
        guard let axFrame = usable(axFrame), let subrole, panelSubroles.contains(subrole),
              !byRegion(windowRole: role) else { return false }
        guard let entry = source(windows: windows, panels: panels, axFrame: axFrame, axTitle: axTitle, role: role, pid: 0),
              WindowList.overlap(entry.frame, axFrame) >= 0.9 else { return true }
        return entry.alpha < 0.95
    }

    /// The image source once looking again has stopped: as `source`, but a dialog still not ready
    /// after the wait is captured as the region of the screen its AX frame covers, so the picture
    /// never shows the window behind it with the dialog's tree (Codex, fifth review).
    public static func settledSource(windows: [WindowListEntry], panels: [WindowListEntry], axFrame: CGRect?,
                                     axTitle: String?, role: String?, subrole: String?, pid: Int) -> WindowListEntry? {
        if shouldLookAgain(windows: windows, panels: panels, axFrame: axFrame, axTitle: axTitle, role: role,
                           subrole: subrole), let axFrame = usable(axFrame) {
            return WindowListEntry(windowID: 0, pid: pid, title: nil, frame: axFrame, byRegion: true)
        }
        return source(windows: windows, panels: panels, axFrame: axFrame, axTitle: axTitle, role: role, pid: pid)
    }

    /// Where the focused window's image comes from, so that it shows the window the tree describes.
    /// - No usable AX frame: the app's frontmost normal window, by ID.
    /// - A sheet: the region of the screen its AX frame covers (above).
    /// - A normal window with the AX frame: by its ID.
    /// - A panel with the AX frame (`panels`: the app's windows above the normal layer): by its ID.
    ///   full-haiku-38, Preview: an app-modal alert ("Some values are too large") sits in the
    ///   modal-panel layer, which the normal list leaves out. The front normal window, the Adjust
    ///   Size sheet, stood in for it and was captured by ID: the whole window scaled into the
    ///   sheet's frame, with no alert in it. The tree showed only the alert's OK; the model clicked
    ///   "inches" in the picture five times, and each click landed on the alert.
    /// - Bounds that differ by more than 2 pt: the window (normal or panel) that overlaps the AX
    ///   frame almost entirely, so a document a few points off is not swapped for its own sheet.
    ///   Among several, the one with the AX title, else the closest overlap; never one outside them.
    /// - Otherwise: the frontmost normal window, as before.
    public static func source(windows: [WindowListEntry], panels: [WindowListEntry] = [], axFrame: CGRect?,
                              axTitle: String? = nil, role: String?, pid: Int) -> WindowListEntry? {
        guard let axFrame = usable(axFrame) else { return windows.first }
        if byRegion(windowRole: role) {
            let entry = WindowList.bestMatch(windows, frame: axFrame)
            return WindowListEntry(windowID: entry?.windowID ?? 0, pid: pid, title: entry?.title,
                                   frame: axFrame, byRegion: true)
        }
        // A unique title among the near matches decides first (Codex, fourth review): a window
        // with the exact bounds but another title is not the focused one.
        if let axTitle, !axTitle.isEmpty {
            let named = WindowList.close(windows + panels, frame: axFrame).filter { $0.title == axTitle }
            if named.count == 1 { return named[0] }
        }
        return WindowList.matching(windows, frame: axFrame) ?? WindowList.matching(panels, frame: axFrame)
            ?? WindowList.closest(windows + panels, frame: axFrame, title: axTitle) ?? windows.first
    }

    /// A frame with an area, or nil (an AX window can report a zero frame).
    public static func usable(_ frame: CGRect?) -> CGRect? {
        guard let frame, frame.width >= 1, frame.height >= 1 else { return nil }
        return frame
    }
}

public enum WindowList {
    /// Parses window-list dictionaries (front to back) and returns the first normal-layer window of `pid`.
    public static func frontWindow(of pid: Int, in list: [[String: Any]]) -> WindowListEntry? {
        windows(of: pid, in: list).first
    }

    /// All normal-layer, visible windows of `pid`, front to back.
    public static func windows(of pid: Int, in list: [[String: Any]]) -> [WindowListEntry] {
        windows(of: pid, in: list, layers: 0...0)
    }

    /// Visible windows of `pid` above the normal layer and below the menu bar (24): floating
    /// panels (3), app-modal alerts and panels (8), utility windows (19). Front to back.
    public static func panels(of pid: Int, in list: [[String: Any]]) -> [WindowListEntry] {
        windows(of: pid, in: list, layers: 1...20)
    }

    private static func windows(of pid: Int, in list: [[String: Any]], layers: ClosedRange<Int>) -> [WindowListEntry] {
        var out: [WindowListEntry] = []
        for d in list {
            guard (d[kCGWindowOwnerPID as String] as? Int) == pid,
                  let layer = d[kCGWindowLayer as String] as? Int, layers.contains(layer),
                  let num = d[kCGWindowNumber as String] as? Int,
                  let bounds = d[kCGWindowBounds as String] as? [String: Any],
                  let rect = CGRect(dictionaryRepresentation: bounds as CFDictionary),
                  rect.width > 1, rect.height > 1 else { continue }
            let alpha = d[kCGWindowAlpha as String] as? Double ?? 1
            if alpha <= 0 { continue }
            let title = (d[kCGWindowName as String] as? String).flatMap { $0.isEmpty ? nil : $0 }
            out.append(WindowListEntry(windowID: UInt32(num), pid: pid, title: title, frame: rect, alpha: alpha))
        }
        return out
    }

    /// The window whose frame matches the AX focused-window frame (within 2 pt per edge); without a
    /// frame, or with no match, the frontmost one.
    public static func bestMatch(_ windows: [WindowListEntry], frame: CGRect?) -> WindowListEntry? {
        guard let frame else { return windows.first }
        return matching(windows, frame: frame) ?? windows.first
    }

    /// The windows whose overlap with `frame` is at least 90% of their union.
    public static func close(_ windows: [WindowListEntry], frame: CGRect) -> [WindowListEntry] {
        windows.filter { overlap($0.frame, frame) >= 0.9 }
    }

    public static func overlap(_ a: CGRect, _ b: CGRect) -> CGFloat {
        let i = a.intersection(b)
        guard !i.isNull else { return 0 }
        let shared = i.width * i.height
        return shared / (a.width * a.height + b.width * b.height - shared)
    }

    /// Of the windows whose overlap with `frame` is at least 90% of their union: the one titled
    /// `title` if exactly one is, else the one that overlaps most. Nil when none is that close.
    public static func closest(_ windows: [WindowListEntry], frame: CGRect, title: String? = nil) -> WindowListEntry? {
        let close = close(windows, frame: frame)
        if let title, !title.isEmpty {
            let named = close.filter { $0.title == title }
            if named.count == 1 { return named[0] }
        }
        return close.max { overlap($0.frame, frame) < overlap($1.frame, frame) }
    }

    /// The window whose frame matches `frame` within 2 pt per edge, or nil.
    public static func matching(_ windows: [WindowListEntry], frame: CGRect) -> WindowListEntry? {
        windows.first { w in
            abs(w.frame.minX - frame.minX) <= 2 && abs(w.frame.minY - frame.minY) <= 2
                && abs(w.frame.width - frame.width) <= 2 && abs(w.frame.height - frame.height) <= 2
        }
    }

    private static func liveList() -> [[String: Any]] {
        (CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]) ?? []
    }

    /// The number of the window the tree describes: the entry at its AX frame, by its AX title
    /// among several, in the app's lists read before and after the tree, the same both times; else
    /// none. Not the app's front entry: System Settings' search suggestions came first there while
    /// the tree was of the window beneath, and the number changed within one typing step
    /// (full-haiku-49). Two windows swapping during the read give two answers, and none (Codex,
    /// round 29: window A's tree with window B's number).
    public static func walkedNumber(before: ([WindowListEntry], [WindowListEntry]),
                                    after: ([WindowListEntry], [WindowListEntry]),
                                    axFrame: CGRect?, axTitle: String?) -> Int? {
        guard let frame = WindowCapture.usable(axFrame),
              let first = walked(before.0, before.1, frame: frame, title: axTitle),
              let second = walked(after.0, after.1, frame: frame, title: axTitle),
              first == second else { return nil }
        return Int(first)
    }

    private static func walked(_ windows: [WindowListEntry], _ panels: [WindowListEntry], frame: CGRect,
                               title: String?) -> UInt32? {
        if let title, !title.isEmpty {
            let named = close(windows + panels, frame: frame).filter { $0.title == title }
            if named.count == 1 { return named[0].windowID }
        }
        return (matching(windows, frame: frame) ?? matching(panels, frame: frame))?.windowID
    }

    /// Live lookup. Window titles need Screen Recording permission; without it `title` is nil.

    public static func frontWindow(of pid: Int) -> WindowListEntry? {
        frontWindow(of: pid, in: liveList())
    }

    public static func windows(of pid: Int) -> [WindowListEntry] {
        windows(of: pid, in: liveList())
    }

    /// Live normal windows and panels of `pid`, from one read of the window list.
    public static func windowsAndPanels(of pid: Int) -> (windows: [WindowListEntry], panels: [WindowListEntry]) {
        let list = liveList()
        return (windows(of: pid, in: list), panels(of: pid, in: list))
    }
}
