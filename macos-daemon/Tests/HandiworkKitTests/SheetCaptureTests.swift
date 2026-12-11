import CoreGraphics
import Foundation
@testable import HandiworkKit
import Testing

/// A sheet's window image is the region of the screen it covers. Capturing a sheet's window ID on
/// macOS 26 returned the whole parent window scaled into the sheet's size (preview-rerun-1, -2).
@Suite("Sheet capture")
struct SheetCaptureTests {
    // Preview's Adjust Size sheet in preview-rerun-2, on the VM's 1024 x 768 display at 2x.
    let sheet = CGRect(x: 186, y: 160, width: 415, height: 414)
    let display = CGRect(x: 0, y: 0, width: 1024, height: 768)

    @Test("only a sheet is captured by region")
    func onlySheets() {
        #expect(WindowCapture.byRegion(windowRole: "AXSheet"))
        #expect(!WindowCapture.byRegion(windowRole: "AXWindow"))
        #expect(!WindowCapture.byRegion(windowRole: nil))
        #expect(WindowListEntry(windowID: 1, pid: 1, title: nil, frame: sheet).byRegion == false)
    }

    @Test("the focused window's role is the first root that is not a menu bar or menu")
    func windowRoleInTree() {
        func tree(_ roots: [String]) -> AXTree {
            var nodes: [AXNode] = []
            for role in roots {
                let root = nodes.count
                nodes.append(AXNode(idx: root, parent: -1, depth: 0, role: role))
                nodes.append(AXNode(idx: root + 1, parent: root, depth: 1, role: "AXButton", title: "OK"))
            }
            return AXTree(bundleID: "com.apple.Preview", appName: "Preview", pid: 1, windowTitle: nil,
                          windowFrame: nil, nodes: nodes, truncated: false)
        }
        #expect(WindowCapture.windowRole(in: tree(["AXSheet", "AXMenuBar"])) == "AXSheet")
        #expect(WindowCapture.windowRole(in: tree(["AXMenuBar", "AXMenu", "AXSheet"])) == "AXSheet")
        #expect(WindowCapture.windowRole(in: tree(["AXWindow", "AXMenuBar"])) == "AXWindow")
        #expect(WindowCapture.windowRole(in: tree(["AXMenuBar"])) == nil)
    }

    @Test("a sheet's region maps every point to its own pixel")
    func sheetRegion() throws {
        let plan = try #require(CaptureGeometry.regionPlan(frame: sheet, display: display, scale: 2))
        #expect(plan.sourceRectLocal == sheet)
        #expect(plan.frame == sheet)
        #expect(plan.capturePx == (830, 828))
        // The sheet's OK button (514, 529, 68 x 26) lands where the core will look for it.
        let ok = CGPoint(x: 548, y: 542)
        let px = CaptureGeometry.pixel(of: ok, frame: plan.frame,
                                       imageSize: CGSize(width: plan.capturePx.w, height: plan.capturePx.h))
        #expect(px == CGPoint(x: 724, y: 764))
    }

    @Test("a region on a display left of the primary uses display-local points")
    func secondaryDisplay() throws {
        let left = CGRect(x: -1512, y: 0, width: 1512, height: 982)
        let frame = CGRect(x: -1000, y: 100, width: 400, height: 300)
        let plan = try #require(CaptureGeometry.regionPlan(frame: frame, display: left, scale: 2))
        #expect(plan.sourceRectLocal == CGRect(x: 512, y: 100, width: 400, height: 300))
        #expect(plan.frame == frame)
    }

    @Test("a region is clipped to its display, and the image says what it shows")
    func clipped() throws {
        let frame = CGRect(x: 900, y: 600, width: 300, height: 300)
        let plan = try #require(CaptureGeometry.regionPlan(frame: frame, display: display, scale: 2))
        #expect(plan.frame == CGRect(x: 900, y: 600, width: 124, height: 168))
        #expect(plan.sourceRectLocal == plan.frame)
        #expect(plan.capturePx == (248, 336))
        #expect(CaptureGeometry.regionPlan(frame: CGRect(x: 2000, y: 0, width: 100, height: 100),
                                           display: display, scale: 2) == nil)
    }

    @Test("an alert above the normal layer is captured by its own ID, not as the sheet behind it")
    func alertOverSheet() throws {
        // full-haiku-38: Preview's app-modal "Some values are too large" alert over the Adjust
        // Size sheet. The alert is in the modal-panel layer (8), which the normal list leaves out.
        let alert = CGRect(x: 382, y: 142, width: 260, height: 234)
        func w(_ num: Int, pid: Int = 9, layer: Int, _ r: CGRect) -> [String: Any] {
            [kCGWindowNumber as String: num, kCGWindowOwnerPID as String: pid, kCGWindowLayer as String: layer,
             kCGWindowBounds as String: r.dictionaryRepresentation as NSDictionary, kCGWindowAlpha as String: 1.0]
        }
        let list = [w(29, layer: 25, CGRect(x: 0, y: 0, width: 40, height: 24)),  // a status item
                    w(30, layer: 8, alert), w(33, pid: 7, layer: 8, alert),  // another app's alert
                    w(31, layer: 0, CGRect(x: 187, y: 161, width: 415, height: 414)),
                    w(32, layer: 0, CGRect(x: 0, y: 25, width: 830, height: 700))]
        let windows = WindowList.windows(of: 9, in: list)
        let panels = WindowList.panels(of: 9, in: list)
        #expect(windows.map(\.windowID) == [31, 32])
        #expect(panels.map(\.windowID) == [30])
        let entry = try #require(WindowCapture.source(windows: windows, panels: panels, axFrame: alert,
                                                      role: "AXWindow", pid: 9))
        #expect(entry.windowID == 30 && !entry.byRegion && entry.frame == alert)
        // Without the panel list (the old behavior) the sheet stood in: that image has no alert.
        #expect(WindowCapture.source(windows: windows, axFrame: alert, role: "AXWindow", pid: 9)?.windowID == 31)
    }

    @Test("a dialog the window list does not show yet, or shows fading in, is looked for again")
    func lookAgainForAFadingAlert() {
        // A VM probe: after Return, the alert was in the AX tree at once, missing from the window
        // list for about 0.5 s, then at alpha 0.02 to 1 over 0.4 s.
        let alert = CGRect(x: 382, y: 142, width: 260, height: 234)
        let docs = [WindowListEntry(windowID: 31, pid: 9, title: nil, frame: sheet)]
        func panel(_ alpha: Double) -> [WindowListEntry] {
            [WindowListEntry(windowID: 30, pid: 9, title: nil, frame: alert, alpha: alpha)]
        }
        #expect(WindowCapture.shouldLookAgain(windows: docs, panels: [], axFrame: alert, role: "AXWindow", subrole: "AXDialog"))
        #expect(WindowCapture.shouldLookAgain(windows: docs, panels: panel(0.2), axFrame: alert, role: "AXWindow",
                                              subrole: "AXDialog"))
        #expect(!WindowCapture.shouldLookAgain(windows: docs, panels: panel(1), axFrame: alert, role: "AXWindow",
                                               subrole: "AXDialog"))
        // Normal windows, sheets and unknown frames never wait.
        #expect(!WindowCapture.shouldLookAgain(windows: docs, panels: [], axFrame: alert, role: "AXWindow",
                                               subrole: "AXStandardWindow"))
        #expect(!WindowCapture.shouldLookAgain(windows: docs, panels: [], axFrame: sheet, role: "AXSheet", subrole: nil))
        #expect(!WindowCapture.shouldLookAgain(windows: docs, panels: [], axFrame: nil, role: "AXWindow", subrole: "AXDialog"))
        // After the wait (Codex, fifth review): a dialog still missing is taken as its own screen
        // region, never as the sheet behind it; a ready one by its ID.
        let late = WindowCapture.settledSource(windows: docs, panels: [], axFrame: alert, axTitle: nil, role: "AXWindow",
                                               subrole: "AXDialog", pid: 9)
        #expect(late?.byRegion == true && late?.frame == alert)
        let ready = WindowCapture.settledSource(windows: docs, panels: panel(1), axFrame: alert, axTitle: nil,
                                                role: "AXWindow", subrole: "AXDialog", pid: 9)
        #expect(ready?.windowID == 30 && ready?.byRegion == false)
        // A normal window that is not ready-checked keeps the old choice.
        let normal = WindowCapture.settledSource(windows: docs, panels: [], axFrame: alert, axTitle: nil,
                                                 role: "AXWindow", subrole: "AXStandardWindow", pid: 9)
        #expect(normal?.windowID == 31)
    }

    @Test("a matched window is captured by ID, a sheet by region; no usable frame or no match means the front window")
    func sources() throws {
        let doc = WindowListEntry(windowID: 32, pid: 9, title: "photo.png", frame: CGRect(x: 0, y: 25, width: 830, height: 700))
        let sheetEntry = WindowListEntry(windowID: 31, pid: 9, title: nil, frame: sheet)
        let windows = [sheetEntry, doc]
        let byID = try #require(WindowCapture.source(windows: windows, axFrame: doc.frame.insetBy(dx: 0.5, dy: 0.5),
                                                     role: "AXWindow", pid: 9))
        #expect(byID == doc)
        let region = try #require(WindowCapture.source(windows: windows, axFrame: sheet, role: "AXSheet", pid: 9))
        #expect(region.byRegion && region.frame == sheet && region.windowID == 31)
        // A normal window whose AX bounds differ by more than 2 pt is still captured by its own ID
        // (Codex: it used to fall back to the front window, its sheet), never as a screen region.
        let off = try #require(WindowCapture.source(windows: windows, axFrame: doc.frame.offsetBy(dx: 3, dy: 0),
                                                    role: "AXWindow", pid: 9))
        #expect(off == doc && !off.byRegion)
        // Nothing overlapping almost entirely: the front window, as before.
        let far = CGRect(x: 600, y: 600, width: 100, height: 100)
        #expect(WindowCapture.source(windows: windows, axFrame: far, role: "AXWindow", pid: 9) == sheetEntry)
        // Two that do (Codex, third review): never the sheet, which is neither. The AX title picks
        // one; without it, the closer overlap.
        let twin = WindowListEntry(windowID: 33, pid: 9, title: "draft.txt", frame: doc.frame.offsetBy(dx: 0, dy: 5))
        let ax = doc.frame.offsetBy(dx: 3, dy: 3)
        #expect(WindowCapture.source(windows: [sheetEntry, doc, twin], axFrame: ax, role: "AXWindow", pid: 9) == twin)
        #expect(WindowCapture.source(windows: [sheetEntry, doc, twin], axFrame: ax, axTitle: "photo.png",
                                     role: "AXWindow", pid: 9) == doc)
        // The title decides before an exact-bounds window with another title (Codex, fourth review).
        #expect(WindowCapture.source(windows: [sheetEntry, twin, doc], axFrame: twin.frame, axTitle: "photo.png",
                                     role: "AXWindow", pid: 9) == doc)
        #expect(WindowCapture.source(windows: [sheetEntry, twin, doc], axFrame: twin.frame, role: "AXWindow",
                                     pid: 9) == twin)
        #expect(WindowCapture.usable(.zero) == nil && WindowCapture.usable(doc.frame) == doc.frame)
        #expect(WindowCapture.source(windows: windows, axFrame: nil, role: "AXWindow", pid: 9) == sheetEntry)
        #expect(WindowCapture.source(windows: windows, axFrame: .zero, role: "AXSheet", pid: 9) == sheetEntry)
        #expect(WindowCapture.source(windows: [], axFrame: nil, role: nil, pid: 9) == nil)
    }

    @Test("a wide region keeps the 1280-pixel limit and its proportions")
    func wide() throws {
        let wide = CGRect(x: 0, y: 0, width: 3440, height: 1440)
        let plan = try #require(CaptureGeometry.regionPlan(frame: CGRect(x: 0, y: 0, width: 1000, height: 500),
                                                            display: wide, scale: 2))
        #expect(plan.capturePx == (1280, 640))
    }
}
