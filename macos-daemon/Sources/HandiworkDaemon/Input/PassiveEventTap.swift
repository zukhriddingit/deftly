import CoreGraphics
import Foundation
import HandiworkKit

/// One listen-only CGEventTap shared by the frustration monitor, the Watch-Once recorder, the ghost
/// guide and the Option double-tap detector. It never modifies or swallows events.
///
/// Needs Accessibility (or Input Monitoring) permission; `start()` returns false without it.
@MainActor
final class PassiveEventTap {
    /// Holds the handler; the C callback reaches it through the tap's userInfo pointer.
    final class Context: @unchecked Sendable {
        // Touched only on the main thread: the tap's run-loop source is on the main run loop.
        var handler: (@MainActor (TapEvent) -> Void)?
        var mayReadCharacters: (@MainActor () -> Bool)?
        var port: CFMachPort?
        var nextID = 0
    }

    private let context = Context()
    private var source: CFRunLoopSource?

    var onEvent: (@MainActor (TapEvent) -> Void)? {
        get { context.handler }
        set { context.handler = newValue }
    }

    var mayReadCharacters: (@MainActor () -> Bool)? {
        get { context.mayReadCharacters }
        set { context.mayReadCharacters = newValue }
    }

    var isRunning: Bool { context.port != nil }

    @discardableResult
    func start() -> Bool {
        guard context.port == nil else { return true }
        let types: [CGEventType] = [.leftMouseDown, .rightMouseDown, .keyDown, .scrollWheel, .flagsChanged]
        let mask = types.reduce(CGEventMask(0)) { $0 | (CGEventMask(1) << CGEventMask($1.rawValue)) }
        let refcon = Unmanaged.passUnretained(context).toOpaque()
        guard let port = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .tailAppendEventTap, options: .listenOnly,
                                           eventsOfInterest: mask, callback: passiveTapCallback, userInfo: refcon) else {
            HandiworkLog.error("event tap unavailable (Accessibility / Input Monitoring not granted)")
            return false
        }
        context.port = port
        let src = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, port, 0)
        CFRunLoopAddSource(CFRunLoopGetMain(), src, .commonModes)
        source = src
        CGEvent.tapEnable(tap: port, enable: true)
        return true
    }

    func stop() {
        if let port = context.port { CGEvent.tapEnable(tap: port, enable: false) }
        if let source { CFRunLoopRemoveSource(CFRunLoopGetMain(), source, .commonModes) }
        source = nil
        context.port = nil
    }

    /// Converts a CGEvent to the Sendable TapEvent the logic consumes.
    nonisolated static func makeTapEvent(type: CGEventType, event: CGEvent, id: Int, readCharacters: Bool) -> TapEvent? {
        let kind: TapEvent.Kind
        switch type {
        case .leftMouseDown: kind = .leftDown
        case .rightMouseDown: kind = .rightDown
        case .keyDown: kind = .keyDown
        case .scrollWheel: kind = .scroll
        case .flagsChanged: kind = .flagsChanged
        default: return nil
        }
        var chars: String?
        if kind == .keyDown && readCharacters {
            var length = 0
            var buffer = [UniChar](repeating: 0, count: 8)
            event.keyboardGetUnicodeString(maxStringLength: buffer.count, actualStringLength: &length, unicodeString: &buffer)
            if length > 0 { chars = String(utf16CodeUnits: buffer, count: min(length, buffer.count)) }
        }
        // Same sign convention as CGEventPoster: positive dy = content scrolled down.
        let dy = -Double(event.getIntegerValueField(.scrollWheelEventPointDeltaAxis1))
        let dx = -Double(event.getIntegerValueField(.scrollWheelEventPointDeltaAxis2))
        return TapEvent(
            id: id, kind: kind, location: event.location,
            keyCode: CGKeyCode(truncatingIfNeeded: event.getIntegerValueField(.keyboardEventKeycode)),
            characters: chars, modifiers: KeyCodes.modifiers(from: event.flags),
            clickState: Int(event.getIntegerValueField(.mouseEventClickState)),
            scrollDX: kind == .scroll ? dx : 0, scrollDY: kind == .scroll ? dy : 0,
            isSynthetic: event.getIntegerValueField(.eventSourceUserData) == handiworkSyntheticEventMarker,
            timestamp: ProcessInfo.processInfo.systemUptime
        )
    }
}

/// C callback. Runs on the main thread (the source is on the main run loop).
private func passiveTapCallback(proxy: CGEventTapProxy, type: CGEventType, event: CGEvent, refcon: UnsafeMutableRawPointer?) -> Unmanaged<CGEvent>? {
    guard let refcon else { return Unmanaged.passUnretained(event) }
    let ctx = Unmanaged<PassiveEventTap.Context>.fromOpaque(refcon).takeUnretainedValue()
    if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
        if let port = ctx.port { CGEvent.tapEnable(tap: port, enable: true) }
        return Unmanaged.passUnretained(event)
    }
    // Convert to the Sendable TapEvent before touching main-actor state; the CGEvent never leaves here.
    guard event.getIntegerValueField(.eventSourceUserData) != handiworkSyntheticEventMarker else { return Unmanaged.passUnretained(event) }
    let read = MainActor.assumeIsolated { type == .keyDown && ctx.mayReadCharacters?() == true }
    ctx.nextID += 1
    if let decoded = PassiveEventTap.makeTapEvent(type: type, event: event, id: ctx.nextID, readCharacters: read) {
        MainActor.assumeIsolated { ctx.handler?(decoded) }
    }
    return Unmanaged.passUnretained(event)
}
