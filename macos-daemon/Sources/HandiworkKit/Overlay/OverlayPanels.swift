import AppKit

/// Hard rule 1: overlay windows never take focus and never take clicks.
public enum OverlayPanelConfig {
    public static let styleMask: NSWindow.StyleMask = [.borderless, .nonactivatingPanel]
    public static let level: NSWindow.Level = .screenSaver
    public static let collectionBehavior: NSWindow.CollectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]

    @MainActor
    static func apply(to panel: NSPanel) {
        panel.level = level
        panel.collectionBehavior = collectionBehavior
        panel.ignoresMouseEvents = true
        panel.hidesOnDeactivate = false
        panel.backgroundColor = .clear
        panel.isOpaque = false
        panel.hasShadow = false
        panel.isReleasedWhenClosed = false
        panel.isMovable = false
        panel.animationBehavior = .none
        panel.isExcludedFromWindowsMenu = true
    }
}

/// Full-screen transparent click-through overlay. One per connected screen.
public final class FlightPathPanel: NSPanel {
    public init(appKitFrame: NSRect) {
        super.init(contentRect: appKitFrame, styleMask: OverlayPanelConfig.styleMask, backing: .buffered, defer: true)
        OverlayPanelConfig.apply(to: self)
        becomesKeyOnlyIfNeeded = true
    }

    override public var canBecomeKey: Bool { false }
    override public var canBecomeMain: Bool { false }
}

/// The floating cursor HUD pill (hover tooltip and quick prompt). Click-through except while the
/// quick-prompt input is open; it can then become key without activating Handiwork.
public final class CursorHUDPanel: NSPanel {
    public private(set) var acceptsInput = false

    public init() {
        super.init(contentRect: NSRect(x: 0, y: 0, width: 360, height: 80), styleMask: OverlayPanelConfig.styleMask,
                   backing: .buffered, defer: true)
        OverlayPanelConfig.apply(to: self)
        becomesKeyOnlyIfNeeded = false
    }

    /// Turns the input mode on or off. Only in input mode does the panel take mouse events or key focus.
    public func setAcceptsInput(_ on: Bool) {
        acceptsInput = on
        ignoresMouseEvents = !on
    }

    override public var canBecomeKey: Bool { acceptsInput }
    override public var canBecomeMain: Bool { false }
}
