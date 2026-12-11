import CoreGraphics
import Foundation
import ImageIO
@preconcurrency import ScreenCaptureKit
import UniformTypeIdentifiers

public struct CapturedImage: Sendable, Equatable {
    public var base64: String
    public var pixelSize: IPCSize
    /// Region shown, CoreGraphics global points.
    public var frame: IPCRect
}

public enum ImageEncoding {
    public static func jpegData(_ image: CGImage, quality: Double = 0.75) -> Data? {
        let data = NSMutableData()
        guard let dest = CGImageDestinationCreateWithData(data, UTType.jpeg.identifier as CFString, 1, nil) else { return nil }
        CGImageDestinationAddImage(dest, image, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
        guard CGImageDestinationFinalize(dest) else { return nil }
        return data as Data
    }

    /// Draws `image` into a `size` x `size` black canvas at `destRectPx` (top-left pixel coordinates),
    /// optionally with a small red crosshair at the canvas center.
    public static func compose(_ image: CGImage?, size: Int, destRectPx: CGRect, crosshair: Bool) -> CGImage? {
        guard let ctx = CGContext(data: nil, width: size, height: size, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.premultipliedFirst.rawValue | CGBitmapInfo.byteOrder32Little.rawValue)
        else { return nil }
        let s = CGFloat(size)
        ctx.setFillColor(CGColor(gray: 0, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: s, height: s))
        if let image {
            // CGContext is bottom-left; flip the top-left destination rect.
            let r = CGRect(x: destRectPx.minX, y: s - destRectPx.maxY, width: destRectPx.width, height: destRectPx.height)
            ctx.interpolationQuality = .high
            ctx.draw(image, in: r)
        }
        if crosshair {
            let c = s / 2
            let arm = max(6, s / 40)
            let gap = max(2, s / 170)
            ctx.setStrokeColor(CGColor(red: 1, green: 0.16, blue: 0.16, alpha: 0.85))
            ctx.setLineWidth(max(1.5, s / 340))
            for (dx, dy) in [(1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)] {
                ctx.move(to: CGPoint(x: c + dx * gap, y: c + dy * gap))
                ctx.addLine(to: CGPoint(x: c + dx * (gap + arm), y: c + dy * (gap + arm)))
            }
            ctx.strokePath()
        }
        return ctx.makeImage()
    }
}

/// On-demand screenshots through ScreenCaptureKit. Never streams, never blocks the main thread, and
/// returns nil instead of throwing when capture is denied, times out or fails.
public struct ScreenCropper: Sendable {
    public var timeout: Duration = .seconds(3)
    public var jpegQuality: Double = 0.75

    typealias ContentCallback = @Sendable (SCShareableContent?, Error?) -> Void
    var permission: @Sendable () -> Bool = { ScreenCropper.hasPermission }
    var requestContent: @Sendable (@escaping ContentCallback) -> Void = { callback in
        SCShareableContent.getExcludingDesktopWindows(false, onScreenWindowsOnly: true, completionHandler: callback)
    }

    public init() {}

    public static var hasPermission: Bool { CGPreflightScreenCaptureAccess() }

    /// ScreenCaptureKit may discard its callback. Finish the stream at the deadline
    /// independently of the framework. A callback after finish is harmless.
    static func result<T: Sendable>(until deadline: ContinuousClock.Instant,
                                    start: (@escaping @Sendable (T?, Error?) -> Void) -> Void) async -> T? {
        guard ContinuousClock.now < deadline, !Task.isCancelled else { return nil }
        let (stream, completion) = AsyncStream.makeStream(of: T.self, bufferingPolicy: .bufferingOldest(1))
        let timer = Task {
            try await Task.sleep(until: deadline, clock: .continuous)
            completion.finish()
        }
        defer { timer.cancel() }
        start { value, error in
            if let value, error == nil { completion.yield(value) }
            completion.finish()
        }
        var iterator = stream.makeAsyncIterator()
        return await iterator.next()
    }

    private func image(filter: SCContentFilter, config: SCStreamConfiguration, until deadline: ContinuousClock.Instant) async -> CGImage? {
        await Self.result(until: deadline) { callback in
            SCScreenshotManager.captureImage(contentFilter: filter, configuration: config, completionHandler: callback)
        }
    }

    /// Full window image, downscaled so width <= 1280 px. `frame` is the window frame in points.
    /// With `byRegion` (sheets, see `WindowCapture`) the image is the region of the display that
    /// `frame` covers, with Handiwork's own windows left out, and `windowID` is not used.
    public func captureWindow(windowID: UInt32, frame: CGRect, scale: CGFloat, byRegion: Bool = false) async -> CapturedImage? {
        guard permission(), frame.width > 0, frame.height > 0 else { return nil }
        let quality = jpegQuality
        let deadline = ContinuousClock.now + timeout
        guard let content = await Self.result(until: deadline, start: requestContent) else { return nil }
        if byRegion {
            return await captureRegion(frame: frame, content: content, until: deadline)
        }
        guard let window = content.windows.first(where: { $0.windowID == windowID }) else {
            HandiworkLog.info("window \(windowID) is not in the shareable content")
            return nil
        }
        let size = CaptureGeometry.windowImageSize(frame: frame, scale: scale)
        let config = SCStreamConfiguration()
        config.width = size.w
        config.height = size.h
        config.showsCursor = false
        config.ignoreShadowsSingleWindow = true
        config.scalesToFit = true
        let filter = SCContentFilter(desktopIndependentWindow: window)
        guard let image = await image(filter: filter, config: config, until: deadline),
              let jpeg = ImageEncoding.jpegData(image, quality: quality) else { return nil }
        return CapturedImage(base64: jpeg.base64EncodedString(),
                             pixelSize: IPCSize(w: Double(image.width), h: Double(image.height)),
                             frame: IPCRect(frame))
    }

    private func captureRegion(frame: CGRect, content: SCShareableContent, until deadline: ContinuousClock.Instant) async -> CapturedImage? {
        // The display that shows most of the frame (its center can be off every display).
        func shown(_ d: SCDisplay) -> CGFloat {
            let i = d.frame.intersection(frame)
            return i.isNull ? 0 : i.width * i.height
        }
        guard let display = content.displays.max(by: { shown($0) < shown($1) }), shown(display) > 0,
              let plan = CaptureGeometry.regionPlan(frame: frame, display: display.frame,
                                                    scale: Self.scale(of: display.displayID, pointWidth: display.frame.width))
        else { return nil }
        let pid = ProcessInfo.processInfo.processIdentifier
        let own = content.applications.filter { $0.processID == pid }
        let filter = SCContentFilter(display: display, excludingApplications: own, exceptingWindows: [])
        let config = SCStreamConfiguration()
        config.sourceRect = plan.sourceRectLocal
        config.width = plan.capturePx.w
        config.height = plan.capturePx.h
        config.showsCursor = false
        guard let image = await image(filter: filter, config: config, until: deadline),
              let jpeg = ImageEncoding.jpegData(image, quality: jpegQuality) else { return nil }
        return CapturedImage(base64: jpeg.base64EncodedString(),
                             pixelSize: IPCSize(w: Double(image.width), h: Double(image.height)),
                             frame: IPCRect(plan.frame))
    }

    /// A `sizePx` square crop centered on `center` (CoreGraphics points) from the display that contains
    /// it, with Handiwork's own overlay windows excluded. Parts off that display are black.
    public func captureCrop(center: CGPoint, sizePx: Int = CaptureGeometry.cropSizePx, crosshair: Bool = true) async -> CapturedImage? {
        guard permission() else { return nil }
        let quality = jpegQuality
        let deadline = ContinuousClock.now + timeout
        guard let content = await Self.result(until: deadline, start: requestContent) else { return nil }
        let displays = content.displays
        guard let display = displays.first(where: { $0.frame.contains(center) }) ?? displays.first else { return nil }
        let scale = Self.scale(of: display.displayID, pointWidth: display.frame.width)
        let cropFrame = CaptureGeometry.cropFrame(center: center, scale: scale, sizePx: sizePx)
        var captured: CGImage?
        var dest = CGRect.zero
        if let plan = CaptureGeometry.plan(cropFrame: cropFrame, display: display.frame, sizePx: sizePx) {
            let pid = ProcessInfo.processInfo.processIdentifier
            let own = content.applications.filter { $0.processID == pid }
            let filter = SCContentFilter(display: display, excludingApplications: own, exceptingWindows: [])
            let config = SCStreamConfiguration()
            config.sourceRect = plan.sourceRectLocal
            config.width = plan.capturePx.w
            config.height = plan.capturePx.h
            config.showsCursor = false
            captured = await image(filter: filter, config: config, until: deadline)
            dest = plan.destRectPx
        }
        guard captured != nil,
              let composed = ImageEncoding.compose(captured, size: sizePx, destRectPx: dest, crosshair: crosshair),
              let jpeg = ImageEncoding.jpegData(composed, quality: quality) else { return nil }
        return CapturedImage(base64: jpeg.base64EncodedString(),
                             pixelSize: IPCSize(w: Double(sizePx), h: Double(sizePx)),
                             frame: IPCRect(cropFrame))
    }

    static func scale(of displayID: CGDirectDisplayID, pointWidth: CGFloat) -> CGFloat {
        guard pointWidth > 0, let mode = CGDisplayCopyDisplayMode(displayID) else { return 1 }
        let s = CGFloat(mode.pixelWidth) / pointWidth
        return s > 0 ? s : 1
    }
}
