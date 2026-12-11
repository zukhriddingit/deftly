import Foundation

/// Timing knobs read from the environment.
///
/// The defaults make the agent easy to follow with your eyes: the cursor glides, each step waits
/// for the UI to settle, and an autopilot plan stays on screen for a moment. A benchmark run can
/// turn those cosmetic delays down so they do not dominate what is being measured. Every arm of
/// the benchmark runs against the same daemon, so the settings never favour one arm.
///
/// - `HANDIWORK_GLIDE_MS`: cursor glide per pointer step (default 120, max 1000).
/// - `HANDIWORK_SETTLE_MS`: wait after a step before the result is sent (default 150, max 2000).
/// - `HANDIWORK_AUTOCONFIRM_MS`: how long an autopilot plan is shown before it is approved
///   (default 400, max 5000).
///
/// A missing, negative or unparseable value falls back to the default.
public struct RuntimeTuning: Sendable, Equatable {
    public var glide: TimeInterval
    public var settle: TimeInterval
    public var autoConfirm: TimeInterval
    /// `HANDIWORK_BENCHMARK_AUTOPILOT=1`, honored only by the bare `HandiworkDaemon` binary the benchmark VM
    /// runs, never inside Handiwork.app: see `DaemonCore.Config.benchmarkAutopilot`.
    public var benchmarkAutopilot = false

    public static let standard = RuntimeTuning(
        glide: GlidePath.duration,
        settle: 0.150,
        autoConfirm: ConfirmationPolicy.autopilotDelay
    )

    public init(glide: TimeInterval, settle: TimeInterval, autoConfirm: TimeInterval) {
        self.glide = glide
        self.settle = settle
        self.autoConfirm = autoConfirm
    }

    public init(environment: [String: String], insideAppBundle: Bool = Bundle.main.bundleIdentifier != nil) {
        func seconds(_ key: String, fallback: TimeInterval, maxMilliseconds: Double) -> TimeInterval {
            guard let raw = environment[key]?.trimmingCharacters(in: .whitespaces),
                  let value = Double(raw), value.isFinite, value >= 0 else { return fallback }
            return min(value, maxMilliseconds) / 1000
        }
        let base = RuntimeTuning.standard
        self.init(
            glide: seconds("HANDIWORK_GLIDE_MS", fallback: base.glide, maxMilliseconds: 1000),
            settle: seconds("HANDIWORK_SETTLE_MS", fallback: base.settle, maxMilliseconds: 2000),
            autoConfirm: seconds("HANDIWORK_AUTOCONFIRM_MS", fallback: base.autoConfirm, maxMilliseconds: 5000)
        )
        #if HANDIWORK_BENCHMARK
        benchmarkAutopilot = environment["HANDIWORK_BENCHMARK_AUTOPILOT"] == "1" && !insideAppBundle
        #endif
    }

    public var actuatorConfig: InputActuator.Config {
        var config = InputActuator.Config()
        config.glideDuration = glide
        config.menuBarBottom = InputActuator.Config.systemMenuBarBottom
        return config
    }

    @MainActor
    public var coreConfig: DaemonCore.Config {
        var config = DaemonCore.Config()
        config.settleDelay = settle
        config.autoConfirmDelay = autoConfirm
        config.benchmarkAutopilot = benchmarkAutopilot
        config.pressMenusThroughAccessibility = ProcessInfo.processInfo.environment["HANDIWORK_AX_MENUS"] == "1"
        return config
    }

    /// One line for the startup log.
    public var summary: String {
        func ms(_ t: TimeInterval) -> String { String(Int((t * 1000).rounded())) }
        return "glide \(ms(glide)) ms, settle \(ms(settle)) ms, autopilot preview \(ms(autoConfirm)) ms"
            + (benchmarkAutopilot ? ", BENCHMARK autopilot (System Settings not sensitive)" : "")
    }
}
