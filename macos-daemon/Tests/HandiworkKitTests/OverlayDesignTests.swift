import CoreGraphics
import Foundation
import ImageIO
@testable import HandiworkKit
import SwiftUI
import Testing
import UniformTypeIdentifiers

@Suite("Overlay design")
struct OverlayDesignTests {
    let screen = CGRect(x: 0, y: 0, width: 1024, height: 768)

    @Test("a chip goes below its target when that is free")
    func chipBelow() {
        let target = CGRect(x: 100, y: 100, width: 80, height: 28)
        let chip = ChipPlacement.place(size: CGSize(width: 90, height: 24), target: target, obstacles: [], screen: screen)
        #expect(chip == CGRect(x: 100, y: 134, width: 90, height: 24))
    }

    @Test("a chip never covers another target, and moves to the right when below is taken")
    func chipAvoidsObstacles() throws {
        let target = CGRect(x: 100, y: 100, width: 80, height: 28)
        let below = CGRect(x: 90, y: 132, width: 200, height: 30)
        let chip = try #require(ChipPlacement.place(size: CGSize(width: 90, height: 24), target: target, obstacles: [below], screen: screen))
        #expect(!chip.intersects(below))
        #expect(!chip.intersects(target))
        #expect(chip.minX >= target.maxX)
    }

    @Test("no chip when every side is blocked")
    func chipOmitted() {
        let target = CGRect(x: 100, y: 100, width: 80, height: 28)
        let wall = CGRect(x: 0, y: 0, width: 1024, height: 768)
        #expect(ChipPlacement.place(size: CGSize(width: 90, height: 24), target: target, obstacles: [wall], screen: screen) == nil)
    }

    @Test("chips stay on screen near the edges")
    func chipClamped() throws {
        let target = CGRect(x: 980, y: 740, width: 40, height: 24)
        let chip = try #require(ChipPlacement.place(size: CGSize(width: 120, height: 24), target: target, obstacles: [], screen: screen))
        #expect(screen.contains(chip))
        #expect(!chip.intersects(target))
    }

    @Test("the pointer tag flips to the other side near the screen edge")
    func tagFlips() {
        let size = CGSize(width: 160, height: 24)
        let middle = TagPlacement.frame(pointer: CGPoint(x: 400, y: 300), size: size, screen: screen)
        #expect(middle.minX > 400 && middle.minY > 300)
        let corner = TagPlacement.frame(pointer: CGPoint(x: 1000, y: 750), size: size, screen: screen)
        #expect(corner.maxX < 1000 && corner.maxY < 750)
    }

    @Test("steps are worded in sentence case with the typed text or keys")
    func wording() {
        var type = PlanStep(stepID: "s1", index: 1, action: .type, label: "File name", riskLevel: .safe)
        type.text = "q3_report"
        #expect(StepWording.chip(for: type) == "Type “q3_report”")
        let click = PlanStep(stepID: "s2", index: 2, action: .click, label: "CSV", riskLevel: .safe)
        #expect(StepWording.chip(for: click) == "Click “CSV”")
        var save = PlanStep(stepID: "s3", index: 3, action: .hotkey, label: "Save", riskLevel: .caution)
        save.key = "s"
        save.modifiers = [.cmd, .shift]
        #expect(StepWording.chip(for: save) == "Press ⇧⌘S")
        let long = PlanStep(stepID: "s4", index: 4, action: .click, label: String(repeating: "x", count: 50), riskLevel: .safe)
        #expect(StepWording.chip(for: long).count < 45)
    }

    @Test("agent states follow the halo and the plan's source")
    func states() {
        #expect(AgentState.from(halo: .executing, source: .compiledSkill) == .replaying)
        #expect(AgentState.from(halo: .executing, source: .hybridVLM) == .acting)
        #expect(AgentState.from(halo: .healing, source: .compiledSkill) == .repairing)
        #expect(AgentState.from(halo: .thinking, source: nil) == .thinking)
        #expect(AgentState.from(halo: .idle, source: nil) == nil)
        #expect(AgentState.frustrated.tagText == nil)
        #expect(!AgentState.frustrated.showsEdge)
    }

    /// Renders design snapshots when HANDIWORK_OVERLAY_SNAPSHOT_DIR is set (transparent PNGs at 2x for
    /// a 1024x768 screen, to lay over recorded frames). Otherwise does nothing.
    @Test("design snapshots")
    @MainActor
    func snapshots() throws {
        guard let dir = ProcessInfo.processInfo.environment["HANDIWORK_OVERLAY_SNAPSHOT_DIR"] else { return }
        let mapper = CoordinateMapper(screens: [ScreenDescriptor(appKitFrame: CGRect(x: 0, y: 0, width: 1024, height: 768), scale: 2, isPrimary: true)])
        let now = Date(timeIntervalSinceReferenceDate: 800_000_000)
        func rect(_ x: Double, _ y: Double, _ w: Double, _ h: Double) -> IPCRect { IPCRect(x: x, y: y, w: w, h: h) }
        func step(_ id: String, _ i: Int, _ a: ActionType, _ label: String, _ box: IPCRect?, text: String? = nil, risk: RiskLevel = .safe) -> PlanStep {
            var s = PlanStep(stepID: id, index: i, bbox: box, action: a, label: label, riskLevel: risk)
            s.text = text
            return s
        }
        let skill = [
            step("s1", 1, .click, "Export", rect(195, 179, 72, 28)),
            step("s2", 2, .click, "CSV", rect(161, 253, 112, 27)),
            step("s3", 3, .click, "File name", rect(443, 253, 222, 27)),
            step("s4", 4, .type, "File name", nil, text: "q3_report"),
            step("s5", 5, .click, "Save", rect(679, 253, 82, 27)),
        ]
        func scene(_ name: String, configure: (OverlayModel) -> Void) throws {
            let model = OverlayModel(mapper: mapper)
            model.haloSince = now.addingTimeInterval(-2)
            model.previewSince = now.addingTimeInterval(-2)
            model.activeSince = now.addingTimeInterval(-2)
            configure(model)
            let view = ScreenOverlayContent(model: model, screenIndex: 0, now: now).frame(width: 1024, height: 768)
            let renderer = ImageRenderer(content: view)
            renderer.scale = 2
            renderer.isOpaque = false
            let image = try #require(renderer.cgImage)
            let url = URL(fileURLWithPath: dir).appendingPathComponent("\(name).png")
            let dest = try #require(CGImageDestinationCreateWithURL(url as CFURL, UTType.png.identifier as CFString, 1, nil))
            CGImageDestinationAddImage(dest, image, nil)
            #expect(CGImageDestinationFinalize(dest))
        }
        try scene("replay-preview") { m in
            m.preview = FlightPathPreviewPayload(planID: "p1", source: .compiledSkill, autoConfirm: true, steps: skill)
            m.confirmBar = ConfirmBar(automatic: true, message: "")
            m.halo = .compiledReady
            m.cursor = CGPoint(x: 720, y: 268)
            m.tagPoint = m.cursor
        }
        try scene("replay-step") { m in
            m.preview = FlightPathPreviewPayload(planID: "p1", source: .compiledSkill, autoConfirm: true, steps: skill)
            m.activeStepID = "s2"
            m.activeSince = now.addingTimeInterval(-0.3)
            m.halo = .executing
            m.lastSource = .compiledSkill
            m.cursor = CGPoint(x: 217, y: 266)
            m.tagPoint = CGPoint(x: 230, y: 250)
            m.pulses = [ClickPulse(point: CGPoint(x: 217, y: 266), start: now.addingTimeInterval(-0.15), replay: true, destructive: false)]
        }
        try scene("replay-type") { m in
            m.preview = FlightPathPreviewPayload(planID: "p1", source: .compiledSkill, autoConfirm: true, steps: skill)
            m.activeStepID = "s4"
            m.halo = .executing
            m.lastSource = .compiledSkill
            m.cursor = CGPoint(x: 554, y: 266)
            m.tagPoint = m.cursor
        }
        try scene("learn-step") { m in
            m.preview = FlightPathPreviewPayload(planID: "p2", source: .hybridVLM, autoConfirm: true, steps: [skill[1]])
            m.activeStepID = "s2"
            m.halo = .executing
            m.cursor = CGPoint(x: 217, y: 266)
            m.tagPoint = m.cursor
        }
        try scene("learn-preview") { m in
            m.preview = FlightPathPreviewPayload(planID: "p2", source: .hybridVLM, autoConfirm: true, steps: [skill[1]])
            m.confirmBar = ConfirmBar(automatic: true, message: "")
            m.halo = .thinking
            m.cursor = CGPoint(x: 230, y: 192)
            m.tagPoint = m.cursor
        }
        try scene("thinking") { m in
            m.halo = .thinking
            m.cursor = CGPoint(x: 230, y: 192)
            m.tagPoint = m.cursor
        }
        try scene("repairing") { m in
            m.halo = .healing
            m.lastSource = .compiledSkill
            m.cursor = CGPoint(x: 230, y: 192)
            m.tagPoint = m.cursor
        }
        try scene("await-space") { m in
            var save = skill[4]
            save.riskLevel = .destructive
            m.preview = FlightPathPreviewPayload(planID: "p3", source: .hybridVLM, autoConfirm: false, steps: [save])
            m.confirmBar = ConfirmBar(automatic: false, message: "")
            m.cursor = CGPoint(x: 600, y: 400)
            m.tagPoint = m.cursor
        }
    }
}

@Suite("Overlay tag placement")
struct OverlayTagTests {
    @Test("the pointer tag moves off a chip that sits below-right of the pointer")
    func tagAvoidsChip() {
        let screen = CGRect(x: 0, y: 0, width: 1024, height: 768)
        let chip = CGRect(x: 410, y: 310, width: 200, height: 24)
        let tag = TagPlacement.frame(pointer: CGPoint(x: 400, y: 300), size: CGSize(width: 160, height: 24), screen: screen, avoiding: [chip])
        #expect(!tag.intersects(chip))
        #expect(screen.contains(tag))
    }
}
