import Foundation
@testable import HandiworkKit
import Testing

@Suite("Benchmark autopilot switch")
struct BenchmarkAutopilotTests {
    #if HANDIWORK_BENCHMARK
    @Test("the switch works only for the bare binary, never inside Handiwork.app")
    func onlyOutsideTheApp() {
        let on = ["HANDIWORK_BENCHMARK_AUTOPILOT": "1"]
        #expect(RuntimeTuning(environment: on, insideAppBundle: false).benchmarkAutopilot)
        #expect(!RuntimeTuning(environment: on, insideAppBundle: true).benchmarkAutopilot)
        #expect(!RuntimeTuning(environment: ["HANDIWORK_BENCHMARK_AUTOPILOT": "true"], insideAppBundle: false).benchmarkAutopilot)
        #expect(!RuntimeTuning(environment: [:], insideAppBundle: false).benchmarkAutopilot)
        #expect(!RuntimeTuning.standard.benchmarkAutopilot)
    }

    #else
    @Test func normalBinaryIgnoresBenchmarkEnvironment() {
        let tuning = RuntimeTuning(environment: ["HANDIWORK_BENCHMARK_AUTOPILOT": "1"], insideAppBundle: false)
        #expect(!tuning.benchmarkAutopilot)
    }
    #endif

    @Test("in benchmark mode System Settings runs on autopilot; terminals, password managers, destructive steps and notices still wait",
          arguments: [
            ("com.apple.systempreferences", false, "", true),
            ("com.apple.Terminal", false, "", false),
            ("com.apple.Passwords", false, "", false),
            ("com.apple.systempreferences", true, "", false),
            ("com.apple.systempreferences", false, "Learned on another site", false),
          ])
    func policy(_ app: String, _ destructive: Bool, _ notice: String, _ automatic: Bool) {
        let step = PlanStep(stepID: "s", index: 1, action: .click, label: "Choose",
                            riskLevel: destructive ? .destructive : .safe)
        let preview = FlightPathPreviewPayload(planID: "p", source: .compiledSkill, autoConfirm: true,
                                               steps: [step], notice: notice)
        let policy = ConfirmationPolicy.decide(preview, autopilotAllowed: true, frontmostBundleID: app, benchmark: true)
        #expect((policy.heldFor == nil) == automatic)
        // Without the switch, System Settings always waits.
        #expect(ConfirmationPolicy.decide(preview, autopilotAllowed: true, frontmostBundleID: app).heldFor != nil
                || app != "com.apple.systempreferences")
    }

    @MainActor @Test("benchmark mode counts Autopilot as on without touching the user's setting")
    func effectivePreference() {
        let h = Harness { $0.benchmarkAutopilot = true }
        h.preference.autopilotAllowed = false
        #expect(h.core.autopilotAllowed)
        h.observer.frontmostApp = ("com.apple.systempreferences", "System Settings")
        h.deliver(previewJSON(autoConfirm: true))
        #expect(h.overlay.confirmBar?.automatic == true)
        #expect(h.overlay.confirmBar?.message.contains("sensitive") == false)
    }
}
