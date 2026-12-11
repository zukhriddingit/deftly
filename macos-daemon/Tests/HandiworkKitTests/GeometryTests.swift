import CoreGraphics
import Foundation
@testable import HandiworkKit
import Testing

@Suite("CoordinateMapper")
struct CoordinateMapperTests {
    @Test("single display: AppKit <-> CoreGraphics round trip")
    func singleDisplay() {
        let m = CoordinateMapper(screens: [ScreenDescriptor(appKitFrame: CGRect(x: 0, y: 0, width: 1440, height: 900), scale: 2, isPrimary: true)])
        #expect(m.primaryHeight == 900)
        #expect(m.cgPoint(fromAppKit: CGPoint(x: 0, y: 900)) == CGPoint(x: 0, y: 0))  // top-left corner
        #expect(m.cgPoint(fromAppKit: CGPoint(x: 100, y: 0)) == CGPoint(x: 100, y: 900))
        let p = CGPoint(x: 321.5, y: 123.25)
        #expect(m.appKitPoint(fromCG: m.cgPoint(fromAppKit: p)) == p)
        let r = CGRect(x: 10, y: 20, width: 300, height: 200)
        #expect(m.cgRect(fromAppKit: r) == CGRect(x: 10, y: 680, width: 300, height: 200))
        #expect(m.appKitRect(fromCG: m.cgRect(fromAppKit: r)) == r)
    }

    @Test("this Mac: main 3440x1440 @1x, built-in 1512x982 @2x on the left")
    func thisMac() {
        let m = CoordinateMapper(screens: Layouts.thisMac)
        #expect(m.primaryHeight == 1440)
        let frames = m.cgScreenFrames
        #expect(frames[0] == CGRect(x: 0, y: 0, width: 3440, height: 1440))
        // The built-in display's top-left corner in CoreGraphics space is (-1512, 0).
        #expect(frames[1] == CGRect(x: -1512, y: 0, width: 1512, height: 982))
        #expect(m.appKitRect(fromCG: frames[1]) == Layouts.builtIn.appKitFrame)
        // Its bottom-left AppKit corner is CG (-1512, 982).
        #expect(m.cgPoint(fromAppKit: CGPoint(x: -1512, y: 458)) == CGPoint(x: -1512, y: 982))
        // Round trips anywhere, including negative x.
        for p in [CGPoint(x: -1000, y: 500), CGPoint(x: 2000, y: 1439), CGPoint(x: -1, y: 0), CGPoint(x: -1512, y: 981.5)] {
            #expect(m.cgPoint(fromAppKit: m.appKitPoint(fromCG: p)) == p)
        }
        #expect(m.screenIndex(containingCG: CGPoint(x: -700, y: 400)) == 1)
        #expect(m.screenIndex(containingCG: CGPoint(x: 700, y: 400)) == 0)
        // Below the short built-in display: nearest screen.
        #expect(m.screenIndex(containingCG: CGPoint(x: -700, y: 1200)) == 1)
    }

    @Test("a point on the Retina display maps to local points and backing pixels")
    func retinaPoint() {
        let m = CoordinateMapper(screens: Layouts.thisMac)
        let p = CGPoint(x: -756, y: 491)  // centre of the built-in display
        #expect(m.scale(atCG: p) == 2)
        #expect(m.localPoint(p, inScreenAt: 1) == CGPoint(x: 756, y: 491))
        #expect(m.pixel(ofCG: p, inScreenAt: 1) == CGPoint(x: 1512, y: 982))
        #expect(m.appKitPoint(fromCG: p) == CGPoint(x: -756, y: 949))
        // The same point is far off the main screen's local space (it is drawn there clipped away).
        #expect(m.localPoint(p, inScreenAt: 0) == CGPoint(x: -756, y: 491))
        #expect(m.scale(atCG: CGPoint(x: 10, y: 10)) == 1)
    }

    @Test("a rect spanning both screens converts consistently")
    func spanningRect() {
        let m = CoordinateMapper(screens: Layouts.thisMac)
        let r = CGRect(x: -100, y: 100, width: 300, height: 50)
        #expect(m.cgRect(fromAppKit: m.appKitRect(fromCG: r)) == r)
        #expect(m.localRect(r, inScreenAt: 1).origin == CGPoint(x: 1412, y: 100))
        #expect(m.localRect(r, inScreenAt: 0).origin == CGPoint(x: -100, y: 100))
    }
}

@Suite("Capture geometry")
struct CaptureGeometryTests {
    @Test("window images are downscaled to 1280 px wide, matching the fixture")
    func windowSize() {
        let f = CGRect(x: -1400, y: 40, width: 1200, height: 880)
        #expect(CaptureGeometry.windowImageSize(frame: f, scale: 2) == (1280, 939))
        #expect(CaptureGeometry.windowImageSize(frame: f, scale: 1) == (1200, 880))
        #expect(CaptureGeometry.windowImageSize(frame: CGRect(x: 0, y: 30, width: 3440, height: 1410), scale: 1) == (1280, 525))
    }

    @Test("crop frame is 512 px centred on the cursor, in points")
    func cropFrame() {
        // Fixture: cursor (412.5, 318) at scale 1 -> crop_frame (156.5, 62, 512, 512).
        #expect(CaptureGeometry.cropFrame(center: CGPoint(x: 412.5, y: 318), scale: 1) == CGRect(x: 156.5, y: 62, width: 512, height: 512))
        #expect(CaptureGeometry.cropFrame(center: CGPoint(x: -756, y: 491), scale: 2) == CGRect(x: -884, y: 363, width: 256, height: 256))
        #expect(CaptureGeometry.cropFrame(center: .zero, scale: 1, sizePx: 128) == CGRect(x: -64, y: -64, width: 128, height: 128))
    }

    @Test("crops near a display edge are clipped and placed with a black margin")
    func cropClipping() throws {
        let display = CGRect(x: -1512, y: 0, width: 1512, height: 982)
        let crop = CaptureGeometry.cropFrame(center: CGPoint(x: -10, y: 50), scale: 2)  // (-138, -78, 256, 256)
        let plan = try #require(CaptureGeometry.plan(cropFrame: crop, display: display, sizePx: 512))
        #expect(plan.sourceRectLocal == CGRect(x: 1374, y: 0, width: 138, height: 178))
        #expect(plan.destRectPx == CGRect(x: 0, y: 156, width: 276, height: 356))
        #expect(plan.capturePx == (276, 356))
        #expect(CaptureGeometry.plan(cropFrame: CGRect(x: 10, y: 10, width: 5, height: 5), display: display, sizePx: 512) == nil)
        // Pixel mapping formula from the schema description.
        #expect(CaptureGeometry.pixel(of: CGPoint(x: -10, y: 50), frame: crop, imageSize: CGSize(width: 512, height: 512)) == CGPoint(x: 256, y: 256))
    }

    @Test("window list parsing picks the front normal window of the app and matches the AX frame")
    func windowList() {
        func w(_ num: Int, pid: Int, layer: Int = 0, _ r: CGRect, name: String? = nil) -> [String: Any] {
            var d: [String: Any] = [kCGWindowNumber as String: num, kCGWindowOwnerPID as String: pid, kCGWindowLayer as String: layer,
                                    kCGWindowBounds as String: r.dictionaryRepresentation as NSDictionary, kCGWindowAlpha as String: 1.0]
            if let name { d[kCGWindowName as String] = name }
            return d
        }
        let list = [
            w(1, pid: 9, layer: 25, CGRect(x: 0, y: 0, width: 100, height: 25)),
            w(2, pid: 7, CGRect(x: 0, y: 0, width: 500, height: 500), name: "other app"),
            w(3, pid: 9, CGRect(x: -1400, y: 40, width: 1200, height: 880), name: "Front"),
            w(4, pid: 9, CGRect(x: 100, y: 100, width: 640, height: 480), name: "Back"),
        ]
        #expect(WindowList.frontWindow(of: 9, in: list)?.windowID == 3)
        #expect(WindowList.frontWindow(of: 9, in: list)?.title == "Front")
        let all = WindowList.windows(of: 9, in: list)
        #expect(all.map(\.windowID) == [3, 4])
        #expect(WindowList.bestMatch(all, frame: CGRect(x: 100.5, y: 99.5, width: 640, height: 480))?.windowID == 4)
        #expect(WindowList.bestMatch(all, frame: nil)?.windowID == 3)
        #expect(WindowList.frontWindow(of: 42, in: list) == nil)
    }

    @Test("image composition makes a square JPEG with the crop drawn in")
    func compose() throws {
        let img = try #require(ImageEncoding.compose(nil, size: 64, destRectPx: .zero, crosshair: true))
        #expect(img.width == 64 && img.height == 64)
        let jpeg = try #require(ImageEncoding.jpegData(img))
        #expect(jpeg.starts(with: [0xFF, 0xD8]))
    }
}

@Suite("Overlay placement")
struct PlacementTests {
    let mapper = CoordinateMapper(screens: Layouts.thisMac)

    @Test("HUD sits +24 pt from the cursor and stays inside the cursor's screen")
    func hud() {
        let screens = mapper.cgScreenFrames
        let size = CGSize(width: 360, height: 80)
        #expect(HUDPlacement.frame(anchor: CGPoint(x: 100, y: 100), size: size, screens: screens).origin == CGPoint(x: 124, y: 124))
        // Near the right edge of the main display: flipped to the left of the cursor.
        let r = HUDPlacement.frame(anchor: CGPoint(x: 3430, y: 100), size: size, screens: screens)
        #expect(r.maxX <= 3440 - 8 && r.minX == 3430 - 24 - 360)
        // Bottom of the built-in display (y up to 982): flipped above the cursor and inside the display.
        let b = HUDPlacement.frame(anchor: CGPoint(x: -1500, y: 975), size: size, screens: screens)
        #expect(b.minX >= -1512 + 8 && b.maxY <= 982 - 8 && b.minY == 975 - 24 - 80)
    }

    @Test("flight path markers are in each screen's local space; target-less steps inherit")
    func markers() throws {
        let preview = FlightPathPreviewPayload(planID: "p", source: .compiledSkill, estimatedMs: 280, steps: [
            PlanStep(stepID: "s1", index: 1, x: -700, y: 300, bbox: IPCRect(x: -748, y: 282, w: 96, h: 36), action: .click, label: "Export", riskLevel: .safe),
            PlanStep(stepID: "s2", index: 2, x: 500, y: 376, action: .click, label: "File name", riskLevel: .caution),
            PlanStep(stepID: "s3", index: 3, action: .type, label: "Type", riskLevel: .safe),
        ])
        let onBuiltIn = FlightPathLayout.markers(for: preview, mapper: mapper, screenIndex: 1)
        #expect(onBuiltIn.map(\.point) == [CGPoint(x: 812, y: 300), CGPoint(x: 2012, y: 376), CGPoint(x: 2012, y: 376)])
        #expect(onBuiltIn[0].bbox == CGRect(x: 764, y: 282, width: 96, height: 36))
        #expect(onBuiltIn.map(\.inherited) == [false, false, true])
        let onMain = FlightPathLayout.markers(for: preview, mapper: mapper, screenIndex: 0)
        #expect(onMain[1].point == CGPoint(x: 500, y: 376))
        #expect(FlightPathLayout.confirmBarScreen(for: preview, mapper: mapper) == 1)
        let noTargets = FlightPathPreviewPayload(planID: "q", source: .hybridVLM, steps: [PlanStep(stepID: "a", index: 1, action: .hotkey, label: "Save", riskLevel: .safe)])
        #expect(FlightPathLayout.confirmBarScreen(for: noTargets, mapper: mapper) == 0)
        #expect(FlightPathLayout.markers(for: noTargets, mapper: mapper, screenIndex: 0).isEmpty)
        let (c1, c2) = FlightPathLayout.curveControls(from: .zero, to: CGPoint(x: 300, y: 0))
        #expect(c1.x == 100 && c2.x == 200 && c1.y == c2.y && c1.y != 0)
    }

    @Test("confirmation bar text")
    func confirmBar() {
        var p = FlightPathPreviewPayload(planID: "p", source: .compiledSkill, estimatedMs: 280, steps: [
            PlanStep(stepID: "s1", index: 1, x: 1, y: 1, action: .click, label: "a", riskLevel: .safe),
        ])
        #expect(ConfirmBar.text(for: p) == "[SPACE] Run 1 step (about 0.3 s, compiled)  |  [ESC] Cancel")
        p.source = .hybridVLM
        p.estimatedMs = nil
        #expect(ConfirmBar.text(for: p) == "[SPACE] Run 1 step (model)  |  [ESC] Cancel")
        p.autoConfirm = true
        #expect(ConfirmBar.text(for: p) == "Autopilot 1 step (model)  |  [ESC] Cancel")
        p.steps.append(PlanStep(stepID: "s2", index: 2, x: 1, y: 1, action: .click, label: "Delete", riskLevel: .destructive))
        #expect(ConfirmBar.text(for: p) == "[SPACE] Run 2 steps, including 1 that cannot be undone  |  [ESC] Cancel")
    }
}
