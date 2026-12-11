import Foundation
import Testing
@testable import HandiworkKit

@Suite("Runtime tuning from the environment")
struct TuningTests {
    @Test("no variables gives the demo defaults")
    func defaults() {
        let t = RuntimeTuning(environment: [:])
        #expect(t == RuntimeTuning.standard)
        #expect(t.glide == 0.120)
        #expect(t.settle == 0.150)
        #expect(t.autoConfirm == 0.400)
    }

    @Test("values are read in milliseconds, zero included")
    func reads() {
        let t = RuntimeTuning(environment: [
            "HANDIWORK_GLIDE_MS": "0", "HANDIWORK_SETTLE_MS": "60", "HANDIWORK_AUTOCONFIRM_MS": " 25 ",
        ])
        #expect(t.glide == 0)
        #expect(t.settle == 0.060)
        #expect(t.autoConfirm == 0.025)
        #expect(t.actuatorConfig.glideDuration == 0)
    }

    @Test("bad values fall back and large values are capped")
    func badAndLarge() {
        let t = RuntimeTuning(environment: [
            "HANDIWORK_GLIDE_MS": "-5", "HANDIWORK_SETTLE_MS": "soon", "HANDIWORK_AUTOCONFIRM_MS": "999999",
        ])
        #expect(t.glide == RuntimeTuning.standard.glide)
        #expect(t.settle == RuntimeTuning.standard.settle)
        #expect(t.autoConfirm == 5.0)
    }

    @Test("the core config carries settle and autopilot delay")
    @MainActor
    func coreConfig() {
        let t = RuntimeTuning(glide: 0, settle: 0.05, autoConfirm: 0)
        #expect(t.coreConfig.settleDelay == 0.05)
        #expect(t.coreConfig.autoConfirmDelay == 0)
        #expect(t.summary == "glide 0 ms, settle 50 ms, autopilot preview 0 ms")
    }

    @Test("a zero-length glide is a single move straight to the target")
    func zeroGlide() {
        let samples = GlidePath.samples(from: CGPoint(x: 0, y: 0), to: CGPoint(x: 300, y: 40), duration: 0)
        #expect(samples == [CGPoint(x: 300, y: 40)])
    }
}
