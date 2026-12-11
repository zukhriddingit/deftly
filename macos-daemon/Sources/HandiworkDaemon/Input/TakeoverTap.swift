import Carbon
import CoreGraphics
import Foundation
import HandiworkKit

/// Reaches the latch and the tap's own port from the C callback.
private final class TakeoverTapContext: @unchecked Sendable {
    let latch: TakeoverLatch
    // Written once before the tap is enabled, then read only on the tap's own thread.
    var port: CFMachPort?
    init(latch: TakeoverLatch) { self.latch = latch }
}

/// This listen-only source has its own run loop so an AX query or a busy AppKit thread
/// cannot delay latching input. It never requests characters.
final class TakeoverTap: NSObject {
    private let latch: TakeoverLatch
    // Installation, callbacks and removal run on the same thread. A permission change
    // cannot leave an old tap writing to the latch after its replacement is installed.
    private lazy var thread: Thread = {
        let thread = Thread {
            let loop = RunLoop.current
            loop.add(Port(), forMode: .default)
            loop.run()
        }
        thread.name = "handiwork.takeover"
        thread.start()
        return thread
    }()
    private var active: TakeoverTapContext?

    init(_ latch: TakeoverLatch) { self.latch = latch }

    func start() { perform(#selector(install), on: thread, with: nil, waitUntilDone: true) }
    func stop() { perform(#selector(removeTap), on: thread, with: nil, waitUntilDone: true) }

    @objc private func removeTap() {
        if let port = active?.port { CFMachPortInvalidate(port) }
        active = nil
        latch.setAvailable(false)
    }

    @objc private func install() {
        removeTap()
        let types: [CGEventType] = [.mouseMoved, .leftMouseDragged, .rightMouseDragged, .otherMouseDragged, .keyDown,
                                    .leftMouseDown, .rightMouseDown, .otherMouseDown]
        let mask = types.reduce(CGEventMask(0)) { $0 | (1 << $1.rawValue) }
        let box = TakeoverTapContext(latch: latch)
        let context = Unmanaged.passUnretained(box).toOpaque()
        guard let port = CGEvent.tapCreate(tap: .cghidEventTap, place: .headInsertEventTap, options: .listenOnly,
                                           eventsOfInterest: mask, callback: { _, type, event, context in
            let box = Unmanaged<TakeoverTapContext>.fromOpaque(context!).takeUnretainedValue()
            let latch = box.latch
            if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
                // The current plan aborts (input went unwatched); enable the tap again so later
                // plans are watched, instead of cancelling every one until a restart.
                var recovered = false
                if let port = box.port {
                    CGEvent.tapEnable(tap: port, enable: true)
                    recovered = CGEvent.tapIsEnabled(tap: port)
                }
                latch.tapInterrupted(recovered: recovered)
                HandiworkLog.info("takeover tap disabled by macOS (\(type == .tapDisabledByTimeout ? "timeout" : "user input")); \(recovered ? "enabled again" : "could not enable it again")")
            } else if event.getIntegerValueField(.eventSourceUserData) != handiworkSyntheticEventMarker {
                if type == .keyDown {
                    latch.input()
                    if event.getIntegerValueField(.keyboardEventKeycode) == Int64(kVK_Space),
                       event.getIntegerValueField(.keyboardEventAutorepeat) == 0,
                       TakeoverLatch.allowsSpaceModifiers(event.flags) {
                        // The key-down's own time, even if the tap thread receives it late; its
                        // units vary, so keyDownUptime reads them against the clock.
                        let at = TakeoverLatch.keyDownUptime(timestamp: event.timestamp,
                                                             receivedAt: ProcessInfo.processInfo.systemUptime,
                                                             ticksPerNanosecond: TakeoverLatch.ticksPerNanosecond)
                        latch.spaceKeyDown(pid: event.getIntegerValueField(.eventSourceUnixProcessID),
                                           state: event.getIntegerValueField(.eventSourceStateID), at: at)
                    }
                    if event.getIntegerValueField(.keyboardEventKeycode) == Int64(KeyCodes.escape) { latch.escape() }
                } else if [.leftMouseDown, .rightMouseDown, .otherMouseDown].contains(type) {
                    latch.input()
                } else {
                    let dx = event.getDoubleValueField(.mouseEventDeltaX), dy = event.getDoubleValueField(.mouseEventDeltaY)
                    if latch.move(dx: dx, dy: dy) {
                        // full-haiku-43 and -47: the first Safari click of the run aborted on a
                        // 41 and 69 point move with nobody at the VM. Say where such a move came from.
                        let at = event.location
                        HandiworkLog.info("takeover: a mouse move not Handiwork's tripped the kill switch: by (\(dx), \(dy)) to (\(Int(at.x)), \(Int(at.y))), source pid \(event.getIntegerValueField(.eventSourceUnixProcessID)), source state \(event.getIntegerValueField(.eventSourceStateID)), type \(type.rawValue)")
                    }
                }
            }
            return Unmanaged.passUnretained(event)
        }, userInfo: context) else { return }
        box.port = port
        let source = CFMachPortCreateRunLoopSource(nil, port, 0)
        CFRunLoopAddSource(CFRunLoopGetCurrent(), source, .commonModes)
        CGEvent.tapEnable(tap: port, enable: true)
        latch.setAvailable(CGEvent.tapIsEnabled(tap: port))
        active = box
    }
}
