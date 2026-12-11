import Carbon.HIToolbox
import Foundation
import HandiworkKit

/// Carbon global hotkeys. The configured prompt and recording chords are permanent; Space and Esc are
/// registered only while a plan preview is on screen (see `setPlanHotkeys`), because a global
/// Space hotkey would swallow every space typed in every app.
@MainActor
final class GlobalHotkeys: PlanHotkeyRegistering {
    enum Hotkey: UInt32, CaseIterable {
        case recordToggle = 1
        case quickPrompt = 2
        case planSpace = 3
        case planEscape = 4
    }

    let settings = HotkeySettings.fromEnvironment()

    private func binding(for hotkey: Hotkey) -> (UInt32, UInt32)? {
        let chord: HotkeyChord?
        switch hotkey {
        case .quickPrompt: chord = settings.prompt
        case .recordToggle: chord = settings.record
        case .planSpace: return (UInt32(kVK_Space), 0)
        case .planEscape: return (UInt32(kVK_Escape), 0)
        }
        guard let chord else { return nil }
        var flags = 0
        if chord.modifiers.contains(.cmd) { flags |= cmdKey }
        if chord.modifiers.contains(.alt) { flags |= optionKey }
        if chord.modifiers.contains(.ctrl) { flags |= controlKey }
        if chord.modifiers.contains(.shift) { flags |= shiftKey }
        return (UInt32(chord.keyCode), UInt32(flags))
    }

    final class Context: @unchecked Sendable {
        // Touched only on the main thread: Carbon dispatches application-target events there.
        var handler: (@MainActor (Hotkey) -> Void)?
    }

    private static let signature: OSType = 0x5048_4E54  // 'PHNT'
    private let context = Context()
    private var refs: [Hotkey: EventHotKeyRef] = [:]
    private var handlerRef: EventHandlerRef?

    var onHotkey: (@MainActor (Hotkey) -> Void)? {
        get { context.handler }
        set { context.handler = newValue }
    }

    init() {
        var spec = EventTypeSpec(eventClass: OSType(kEventClassKeyboard), eventKind: UInt32(kEventHotKeyPressed))
        let status = InstallEventHandler(GetApplicationEventTarget(), hotkeyCallback, 1, &spec,
                                         Unmanaged.passUnretained(context).toOpaque(), &handlerRef)
        if status != noErr { HandiworkLog.error("InstallEventHandler failed: \(status)") }
    }

    var registered: Set<Hotkey> { Set(refs.keys) }

    @discardableResult
    func register(_ key: Hotkey) -> Bool {
        guard refs[key] == nil else { return true }
        guard let (code, flags) = binding(for: key) else { return false }
        var ref: EventHotKeyRef?
        let id = EventHotKeyID(signature: Self.signature, id: key.rawValue)
        let status = RegisterEventHotKey(code, flags, id, GetApplicationEventTarget(), 0, &ref)
        guard status == noErr, let ref else {
            HandiworkLog.error("RegisterEventHotKey(\(key)) failed: \(status)")
            return false
        }
        refs[key] = ref
        return true
    }

    func unregister(_ key: Hotkey) {
        if let ref = refs.removeValue(forKey: key) { UnregisterEventHotKey(ref) }
    }

    /// PlanHotkeyRegistering: exactly `keys` of {space, escape} are registered afterwards.
    func setPlanHotkeys(_ keys: Set<PlanHotkey>) {
        for (plan, key) in [(PlanHotkey.space, Hotkey.planSpace), (.escape, .planEscape)] {
            if keys.contains(plan) { register(key) } else { unregister(key) }
        }
    }
}

private func hotkeyCallback(_ next: EventHandlerCallRef?, _ event: EventRef?, _ userData: UnsafeMutableRawPointer?) -> OSStatus {
    guard let event, let userData else { return OSStatus(eventNotHandledErr) }
    var hk = EventHotKeyID()
    let status = GetEventParameter(event, EventParamName(kEventParamDirectObject), EventParamType(typeEventHotKeyID), nil,
                                   MemoryLayout<EventHotKeyID>.size, nil, &hk)
    guard status == noErr, let key = GlobalHotkeys.Hotkey(rawValue: hk.id) else { return OSStatus(eventNotHandledErr) }
    let ctx = Unmanaged<GlobalHotkeys.Context>.fromOpaque(userData).takeUnretainedValue()
    MainActor.assumeIsolated { ctx.handler?(key) }
    return noErr
}
