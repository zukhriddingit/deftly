import CoreGraphics
import Foundation

// Wire geometry types. Every value is in global top-left logical points
// (CoreGraphics / Accessibility space), never AppKit bottom-left, never pixels.

public struct IPCPoint: Codable, Sendable, Equatable, Hashable {
    public var x: Double
    public var y: Double

    public init(x: Double, y: Double) {
        self.x = x
        self.y = y
    }

    public init(_ p: CGPoint) {
        self.init(x: Double(p.x), y: Double(p.y))
    }

    public var cgPoint: CGPoint { CGPoint(x: x, y: y) }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(JSONSafe.number(x), forKey: .x)
        try c.encode(JSONSafe.number(y), forKey: .y)
    }
}

public struct IPCRect: Codable, Sendable, Equatable, Hashable {
    public var x: Double
    public var y: Double
    public var w: Double
    public var h: Double

    public init(x: Double, y: Double, w: Double, h: Double) {
        self.x = x
        self.y = y
        self.w = w
        self.h = h
    }

    public init(_ r: CGRect) {
        let s = r.standardized
        self.init(x: Double(s.origin.x), y: Double(s.origin.y), w: Double(s.width), h: Double(s.height))
    }

    public var cgRect: CGRect { CGRect(x: x, y: y, width: w, height: h) }
    public var center: IPCPoint { IPCPoint(x: x + w / 2, y: y + h / 2) }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(JSONSafe.number(x), forKey: .x)
        try c.encode(JSONSafe.number(y), forKey: .y)
        // The schema requires w, h >= 0.
        try c.encode(max(0, JSONSafe.number(w)), forKey: .w)
        try c.encode(max(0, JSONSafe.number(h)), forKey: .h)
    }
}

public struct IPCSize: Codable, Sendable, Equatable, Hashable {
    public var w: Double
    public var h: Double

    public init(w: Double, h: Double) {
        self.w = w
        self.h = h
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(max(0, JSONSafe.number(w)), forKey: .w)
        try c.encode(max(0, JSONSafe.number(h)), forKey: .h)
    }
}

/// JSONEncoder throws on NaN and infinity. Every Double that goes on the wire passes through here.
public enum JSONSafe {
    public static func number(_ v: Double) -> Double {
        v.isFinite ? v : 0
    }

    public static func number(_ v: Double?) -> Double? {
        v.map { number($0) }
    }
}
