import CoreGraphics
import Foundation

/// A connected display, described in AppKit terms (bottom-left origin) as NSScreen reports it.
public struct ScreenDescriptor: Sendable, Equatable {
    /// `NSScreen.frame`: AppKit global coordinates, origin at the bottom-left of the primary display.
    public var appKitFrame: CGRect
    /// `NSScreen.backingScaleFactor`.
    public var scale: CGFloat
    /// True for the primary display (the one whose AppKit frame origin is (0, 0); it carries the menu bar).
    public var isPrimary: Bool
    /// `CGDirectDisplayID`, when known.
    public var displayID: UInt32?

    public init(appKitFrame: CGRect, scale: CGFloat, isPrimary: Bool, displayID: UInt32? = nil) {
        self.appKitFrame = appKitFrame
        self.scale = scale
        self.isPrimary = isPrimary
        self.displayID = displayID
    }
}

/// The only place that converts between AppKit (bottom-left) and CoreGraphics (top-left) space.
///
/// CoreGraphics/AX global space has its origin at the top-left of the primary display and y grows
/// downward. AppKit global space has its origin at the bottom-left of the primary display and y
/// grows upward. The two are related by the primary display's height alone:
/// `cg.y = primaryHeight - appKit.y` for points, and for rects
/// `cg.minY = primaryHeight - appKit.maxY`.
public struct CoordinateMapper: Sendable, Equatable {
    public let screens: [ScreenDescriptor]
    public let primaryHeight: CGFloat

    public init(screens: [ScreenDescriptor]) {
        self.screens = screens
        let primary = screens.first(where: { $0.isPrimary })
            ?? screens.first(where: { $0.appKitFrame.origin == .zero })
            ?? screens.first
        primaryHeight = primary?.appKitFrame.height ?? 0
    }

    // MARK: Points

    public func cgPoint(fromAppKit p: CGPoint) -> CGPoint {
        CGPoint(x: p.x, y: primaryHeight - p.y)
    }

    public func appKitPoint(fromCG p: CGPoint) -> CGPoint {
        CGPoint(x: p.x, y: primaryHeight - p.y)
    }

    // MARK: Rects

    public func cgRect(fromAppKit r: CGRect) -> CGRect {
        let s = r.standardized
        return CGRect(x: s.minX, y: primaryHeight - s.maxY, width: s.width, height: s.height)
    }

    public func appKitRect(fromCG r: CGRect) -> CGRect {
        let s = r.standardized
        return CGRect(x: s.minX, y: primaryHeight - s.maxY, width: s.width, height: s.height)
    }

    // MARK: Screens

    /// Each screen's frame in CoreGraphics points, in the same order as `screens`.
    public var cgScreenFrames: [CGRect] {
        screens.map { cgRect(fromAppKit: $0.appKitFrame) }
    }

    /// Index of the screen that contains a CoreGraphics point (falls back to the nearest screen).
    public func screenIndex(containingCG p: CGPoint) -> Int? {
        let frames = cgScreenFrames
        if let i = frames.firstIndex(where: { $0.contains(p) }) { return i }
        guard !frames.isEmpty else { return nil }
        var best = 0
        var bestD = CGFloat.greatestFiniteMagnitude
        for (i, f) in frames.enumerated() {
            let cx = min(max(p.x, f.minX), f.maxX)
            let cy = min(max(p.y, f.minY), f.maxY)
            let d = hypot(cx - p.x, cy - p.y)
            if d < bestD {
                bestD = d
                best = i
            }
        }
        return best
    }

    public func screen(containingCG p: CGPoint) -> ScreenDescriptor? {
        screenIndex(containingCG: p).map { screens[$0] }
    }

    /// Backing scale of the screen holding a CoreGraphics point (1 if unknown).
    public func scale(atCG p: CGPoint) -> CGFloat {
        screen(containingCG: p)?.scale ?? 1
    }

    /// A CoreGraphics global point expressed in a screen's local top-left space, which is what a
    /// SwiftUI view filling that screen's overlay panel draws in.
    public func localPoint(_ p: CGPoint, inScreenAt index: Int) -> CGPoint {
        let f = cgScreenFrames[index]
        return CGPoint(x: p.x - f.minX, y: p.y - f.minY)
    }

    public func localRect(_ r: CGRect, inScreenAt index: Int) -> CGRect {
        let o = localPoint(r.origin, inScreenAt: index)
        return CGRect(origin: o, size: r.size)
    }

    /// Pixel position of a CoreGraphics point inside its screen's backing store.
    public func pixel(ofCG p: CGPoint, inScreenAt index: Int) -> CGPoint {
        let local = localPoint(p, inScreenAt: index)
        let s = screens[index].scale
        return CGPoint(x: local.x * s, y: local.y * s)
    }
}
