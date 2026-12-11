import CoreGraphics
import Foundation

public enum DaemonInfo {
    public static let version = "0.1.0"
}

/// The daemon's brain: routes core messages, owns the plan/confirmation state machine, the local
/// kill switch between steps, the recorder, frustration scoring and the tick loop.
///
/// Everything here runs on the main actor; the work that must not wait on the main thread (AX
/// calls, capture, the per-tick kill switch inside a glide) runs in the actors behind the seams.
@MainActor
public final class DaemonCore {
    public struct Config: Sendable {
        /// Autopilot preview display time before `approved: true, reason: autopilot`.
        public var autoConfirmDelay: TimeInterval = ConfirmationPolicy.autopilotDelay
        /// Maximum age of the HID tap evidence for a Space hot key.
        public var physicalSpaceWindow: TimeInterval = 0.250
        /// The tap runs on its own thread, so its evidence can land just after the hot key: wait this
        /// long for it before ignoring the press.
        public var physicalSpaceGrace: TimeInterval = 0.150
        public var consentTimeout: TimeInterval = 60
        /// Unanswered preview is cancelled with `reason: timeout` after this long.
        public var previewTimeout: TimeInterval = 120
        /// Physical mouse movement (pt) that cancels a preview or aborts a running plan.
        public var jiggleThreshold: CGFloat = KillSwitch.thresholdPoints
        /// Poll interval of the preview / between-steps watchdogs.
        public var pollInterval: TimeInterval = 0.010
        /// UI settle time after a step before hashing.
        public var settleDelay: TimeInterval = 0.150
        /// Extra settle time after a click on an item inside an open menu. The menu fades out and
        /// the command (New Folder, Export...) shows its result a moment later; an observation
        /// taken sooner still shows the menu, and the model concludes the click did nothing.
        public var menuItemSettleDelay: TimeInterval = 0.45
        /// Extra settle time after a Command or Control shortcut: it runs a menu command too (Save,
        /// New Folder, Developer Tools), whose sheet or panel appears a moment later.
        public var shortcutSettleDelay: TimeInterval = 0.3
        /// Hard deadline for one `execution_result`, from receipt of `execute_step`.
        public var stepTimeout: TimeInterval = 5.0
        /// Margin kept free at the end of the step deadline for hashing and sending.
        public var stepMargin: TimeInterval = 0.35
        /// An executing plan with no step for this long stops being watched.
        public var sessionIdleTimeout: TimeInterval = 30
        public var tickInterval: TimeInterval = TickPolicy.interval
        public var tooltipDuration: TimeInterval = 12
        public var recorderFlushInterval: TimeInterval = 0.1
        /// How long a typing step waits for an editable text field to take focus (an app may open
        /// its name or search field a moment after the click that asked for it).
        public var editableWait: TimeInterval = 1.5
        /// How long a click reads the target point again when accessibility answers nothing there
        /// (System Settings right after a scroll). A window that really covers the target reads as
        /// another app at once and is still refused. fixes-haiku-33: 0.5 s was not enough once.
        public var unreadableTargetWait: TimeInterval = 1.5
        /// Open approved menu-bar titles through accessibility instead of a click. Off by default:
        /// in the VM, Finder left menus opened this way stuck open and replays lost focus.
        public var pressMenusThroughAccessibility = false
        /// Benchmark VMs only: Autopilot counts as on, and System Settings is not treated as sensitive.
        /// Destructive steps, notices, terminals and password managers still wait for Space.
        public var benchmarkAutopilot = false
        public init() {}
    }

    public struct Dependencies {
        public var sink: any MessageSink
        public var observer: any ObservationProviding
        public var actuator: any StepActuating
        public var overlay: any OverlayPresenting
        public var hotkeys: any PlanHotkeyRegistering
        public var permissions: any PermissionChecking
        public var screens: any ScreensProviding
        public var probe: any PhysicalInputProbe
        public var clock: any DaemonClock

        public init(
            sink: any MessageSink, observer: any ObservationProviding, actuator: any StepActuating,
            overlay: any OverlayPresenting, hotkeys: any PlanHotkeyRegistering, permissions: any PermissionChecking,
            screens: any ScreensProviding, probe: any PhysicalInputProbe, clock: any DaemonClock = SystemClock()
        ) {
            self.sink = sink
            self.observer = observer
            self.actuator = actuator
            self.overlay = overlay
            self.hotkeys = hotkeys
            self.permissions = permissions
            self.screens = screens
            self.probe = probe
            self.clock = clock
        }
    }

    private var recordingConsent: (id: String, awaitingSince: TimeInterval)?
    private var consentTimeoutTask: Task<Void, Never>?
    private var spaceRetry: Task<Void, Never>?
    private var loggedSyntheticSpace = Set<String>()

    struct PreviewState {
        var payload: FlightPathPreviewPayload
        var policy: ConfirmationPolicy
        var anchor: CGPoint
        var expectedFocus: InputFocus?
        var shownAt: TimeInterval
        var awaitingSince: TimeInterval?
    }

    struct ExecSession {
        var remaining: [PlanStep]
        var expectedFocus: InputFocus?
        /// Where a shortcut may land: the focus read at approval, then after each completed step.
        var keyAnchor: InputFocus?
        /// A step of this plan has completed (it may have opened another window of the app).
        var stepsCompleted = false
        var planID: String
        var rest: CGPoint
        var actuating: Bool
        var lastActivity: TimeInterval
        /// Until then the polled Esc key state may still show Handiwork's own Escape (fix40-check-2:
        /// a model's Escape step ended its own plan as "esc"). A physical Esc still reaches the
        /// takeover latch, which ignores only events carrying Handiwork's marker.
        var ownEscapeUntil: TimeInterval = 0
    }

    let deps: Dependencies
    public var config: Config

    // Plan state
    var preview: PreviewState?
    private var previewWatch: Task<Void, Never>?
    var session: ExecSession?
    private var sessionWatch: Task<Void, Never>?
    private var planMetadata: [String: (steps: Int, source: PlanSource, risks: [String: RiskLevel])] = [:]
    private var planOrder: [String] = []
    public private(set) var spaceApprovedPlans: Set<String> = []
    public private(set) var abortedPlans: Set<String> = []
    /// Plans whose takeover (`user_confirm_plan approved: false` after approval) was already sent.
    private var takeoverReported: Set<String> = []
    private var connectionGeneration = UUID()
    private var generation = UUID()
    private var previewID = ""
    private var seenPlans = Set<String>()
    private var seenPreviews = Set<String>()
    private var requiresPreviewID = false
    private var cancelWorker: (() -> Void)?
    private var groundedFocus: InputFocus?
    private var clickedFocus: InputFocus?
    /// The text box the last click landed on, where, and when. Unlike `clickedFocus`, a newer look
    /// at the screen keeps it: it stands in for focus the app never reports (UnreportedFieldFocus).
    /// Another click, a key other than select-all, a scroll, an aborted or rejected plan, the
    /// end of the task (clear_overlay) and any physical key press or click forget it.
    /// `spaces`: Space presses that approved a plan since the click. The takeover tap counts them as
    /// physical input like any other key (Codex: the Space a typed Return asked for then voided the
    /// click it needed), so exactly that many are allowed.
    private var clickedField: (focus: InputFocus, point: CGPoint, at: TimeInterval, inputs: Int, spaces: Int)?

    /// No physical input since the click but the Space presses that approved a plan.
    private func clickStillHolds(_ clicked: (focus: InputFocus, point: CGPoint, at: TimeInterval, inputs: Int, spaces: Int)) -> Bool {
        let since = deps.probe.latch.inputs - clicked.inputs
        return since >= 0 && since <= clicked.spaces
    }

    /// The clicked field that typed keys reach while the app names only its window as focused
    /// (UnreportedFieldFocus), when that click still holds; nil otherwise. A Return is judged
    /// against it as well as against the window. It is the field as read now, under the click's
    /// point, not as it was at the click (Codex: a field renamed in place kept its old risk).
    private func caretField(current: InputFocus?) -> InputFocus? {
        guard let current, !current.editable, let clicked = clickedField, clickStillHolds(clicked) else { return nil }
        let still = deps.probe.focus(at: clicked.point)
        guard UnreportedFieldFocus.allows(current: current, clicked: clicked.focus, clickedAt: clicked.at,
                                          now: deps.clock.now(), stillThere: still) else { return nil }
        return still
    }
    private var recordingFocus: InputFocus?
    private var stepTail: Task<Void, Never>?

    // Overlay state
    public private(set) var coreHalo: HaloState = .idle
    public private(set) var shownHalo: HaloState = .idle
    private var locallyExecuting = false
    private var ghost: GhostGuideStepPayload?
    /// The showing keyboard or scroll guide step already reported the user's first key or scroll.
    private var ghostInputReported = false
    private var tooltipHide: Task<Void, Never>?

    // Sensors
    private var frustration = FrustrationScorer()
    /// The element the last tick found under the cursor, and where: a press close to that point
    /// landed on it (ticks run at 4 Hz and the pointer usually rests before a click).
    private var lastHover: (node: AXNode?, at: CGPoint)?
    private var lastPressed: (node: AXNode, at: TimeInterval)?
    private var lastTick: CursorContextTickPayload?
    private var lastTickAt: TimeInterval = -.infinity
    private var forceNextTick = false
    private var doubleTap = DoubleTapDetector()
    private var tickLoop: Task<Void, Never>?

    // Recorder
    private var recorder: RecorderCore
    private var contextTasks: [Int: Task<RecordingContext, Never>] = [:]
    private var recordTail: Task<Void, Never>?
    private var recorderFlush: Task<Void, Never>?
    /// Envelope id of the `user_invoke record_start` the user's toggle sent, while the core may still
    /// refuse it (BUSY). A refusal stops the local recorder.
    private var pendingRecordStart: String?

    /// Why the core refused the last recording the user started, until another one starts (the
    /// menu bar can show it).
    public private(set) var recordingRefusal: String?

    // Connection / user settings
    public private(set) var isConnected = false
    /// User preference sent with `user_invoke`.
    private let preference: any AutopilotPreference
    public var autopilotAllowed: Bool {
        get { config.benchmarkAutopilot || preference.autopilotAllowed }
        set {
            preference.autopilotAllowed = newValue
            refreshLocalState()
        }
    }

    private var lastAllowed: Bool
    public private(set) var accessibilityGranted: Bool
    public private(set) var screenRecordingGranted: Bool
    private let screenRecordingAtLaunch: Bool
    public var needsScreenRecordingRelaunch: Bool { screenRecordingGranted && !screenRecordingAtLaunch }
    private var lastTapStart: TimeInterval?
    public var startInputTaps: (() -> Void)?
    public var stopInputTaps: (() -> Void)?

    /// Called at launch and every second, including while disconnected.
    public func refreshLocalState() {
        let ax = deps.permissions.axTrusted
        let screen = deps.permissions.screenCaptureOK
        let allowed = autopilotAllowed
        if !ax && accessibilityGranted {
            stopInputTaps?()
            deps.probe.latch.setAvailable(false)
            lastTapStart = nil
        }
        let now = deps.clock.now()
        let retryDue = lastTapStart.map { now - $0 >= 5 } == true && !deps.probe.latch.isAvailable
        if ax, let startInputTaps, lastTapStart == nil || retryDue {
            lastTapStart = now
            startInputTaps()
        }
        guard ax != accessibilityGranted || screen != screenRecordingGranted || allowed != lastAllowed else { return }
        accessibilityGranted = ax
        screenRecordingGranted = screen
        lastAllowed = allowed
        if isConnected { send(.hello(helloPayload())) }
        onStatusChange?()
    }

    /// Called whenever something the menu bar shows changes.
    public var onStatusChange: (@MainActor () -> Void)?
    /// Called when the user double-taps Option.
    public var onQuickPromptRequested: (@MainActor () -> Void)?

    public init(dependencies: Dependencies, config: Config = Config(), shortcuts: HotkeySettings = HotkeySettings(),
                preference: any AutopilotPreference = UserDefaults.standard) {
        self.preference = preference
        lastAllowed = config.benchmarkAutopilot || preference.autopilotAllowed
        accessibilityGranted = dependencies.permissions.axTrusted
        screenRecordingAtLaunch = dependencies.permissions.screenCaptureOK
        screenRecordingGranted = screenRecordingAtLaunch
        recorder = RecorderCore(shortcuts: shortcuts)
        deps = dependencies
        self.config = config
    }

    public var isRecording: Bool { recorder.isRecording }
    public var isPreviewing: Bool { preview != nil }
    public var activePreviewPlanID: String? { preview?.payload.planID }
    public var executingPlanID: String? { session?.planID }

    // MARK: - Sending

    func send(_ message: OutboundMessage, replyTo: String? = nil) {
        if case .userConfirmPlan(let decision) = message {
            let metadata = planMetadata[decision.planID]
            let status = decision.approved ? "confirmed" : "cancelled"
            HandiworkLog.info("plan \(status) id=\(decision.planID) steps=\(metadata?.steps.description ?? "unknown") source=\(metadata?.source.rawValue ?? "unknown") reason=\(decision.reason?.rawValue ?? "unknown")")
        }
        deps.sink.send(OutboundEnvelope(replyTo: replyTo, message: message))
    }

    public func helloPayload() -> HelloPayload {
        let mapper = CoordinateMapper(screens: deps.screens.screens())
        let infos = zip(mapper.screens, mapper.cgScreenFrames).map { s, f in
            ScreenInfo(frame: IPCRect(f), scale: Double(s.scale), isMain: s.isPrimary)
        }
        return HelloPayload(daemonVersion: DaemonInfo.version, axTrusted: deps.permissions.axTrusted,
                            screenCaptureOK: deps.permissions.screenCaptureOK, screens: infos, autopilotAllowed: autopilotAllowed)
    }

    // MARK: - Connection

    public func connectionDidOpen() {
        if isConnected { connectionDidClose() }
        isConnected = true
        send(.hello(helloPayload()))
        lastTick = nil
        onStatusChange?()
    }

    public func connectionDidClose() {
        isConnected = false
        connectionGeneration = UUID()
        clearRecordingConsent()
        loggedSyntheticSpace.removeAll()
        endPreview()
        endSession()
        clearOverlay(.all)
        groundedFocus = nil
        clickedFocus = nil
        clickedField = nil
        seenPlans.removeAll()
        seenPreviews.removeAll()
        _ = recorder.stop()
        deps.overlay.setRecordingDisplay(.hidden)
        pendingRecordStart = nil
        recorderFlush?.cancel()
        for task in contextTasks.values { task.cancel() }
        contextTasks.removeAll()
        onStatusChange?()
    }

    // MARK: - Inbound

    /// Decodes and handles one text frame from the core.
    public func receive(_ data: Data) {
        do {
            handle(try IPCCodec.decodeInbound(data))
        } catch {
            HandiworkLog.error("inbound: \(error.description)")
            if case .badPayload(let id, "execute_step", _, let fields) = error,
               let plan = fields["plan_id"], let step = fields["step_id"] {
                if session?.planID == plan {
                    endSession()
                    deps.overlay.clearFlightPath()
                }
                // Every execute_step gets exactly one execution_result, and nothing else.
                send(.executionResult(ExecutionResultPayload(planID: plan, stepID: step, ok: false,
                                                             errorCode: .badRequest, postAXHash: nil, elapsedMs: 0)),
                     replyTo: id)
                return
            }
            // `error` only for messages whose ids cannot be read as a step.
            send(.error(ErrorPayload(code: "BAD_REQUEST", message: error.description)), replyTo: error.messageID)
        }
    }

    public func handle(_ env: InboundEnvelope) {
        guard isConnected else { return }
        switch env.message {
        case .hudTooltip(let t):
            showTooltip(t)
        case .flightPathPreview(let p):
            finishRecordingConsent(.busy)
            showPreview(p, id: env.id)
        case .executeStep(let s):
            enqueueStep(s, envelopeID: env.id)
        case .ghostGuideStep(let g):
            ghost = g
            ghostInputReported = false
            deps.overlay.showGhostGuide(g)
        case .cursorHaloState(let h):
            coreHalo = h.state
            updateHalo()
        case .observeRequest(let r):
            let connection = connectionGeneration
            let focus = deps.probe.focus(at: nil)
            Task { [weak self] in
                guard let self else { return }
                let obs = await self.deps.observer.observe(include: r.includeSet, maxDepth: r.maxDepth, maxNodes: r.maxNodes)
                guard self.connectionGeneration == connection else { return }
                // The newest look at the screen wins over a focus remembered from an earlier click.
                self.groundedFocus = focus
                self.clickedFocus = nil
                self.send(.observation(obs), replyTo: env.id)
            }
        case .clearOverlay(let c):
            clearOverlay(c.what)
        case .recordControl(let r):
            switch r.command {
            case .start:
                if r.askConsent == true || pendingRecordStart == nil {
                    requestRecordingConsent(id: env.id)
                    return
                }
                finishRecordingConsent(.busy)
                // The core accepted the recording.
                pendingRecordStart = nil
                startRecording()
            case .stop:
                finishRecordingConsent(.busy)
                stopRecording()
            }
        case .error(let e):
            HandiworkLog.error("core error \(e.code): \(e.message)")
            if let start = pendingRecordStart, env.replyTo == start {
                refuseRecording(code: e.code)
            }
        }
    }

    /// Shows a tooltip and hides it after `tooltipDuration`.
    private func showTooltip(_ t: HUDTooltipPayload) {
        deps.overlay.showTooltip(t)
        tooltipHide?.cancel()
        let d = config.tooltipDuration
        tooltipHide = Task { [weak self] in
            await self?.deps.clock.sleep(d)
            guard !Task.isCancelled else { return }
            self?.deps.overlay.clearTooltip()
        }
    }

    private func clearOverlay(_ what: ClearTarget) {
        if what == .all || what == .flightPath {
            // A preview still waiting is answered `cleared`; an approved plan gets nothing.
            // For an executing plan this is the plan-finished signal.
            if let pv = preview {
                endPreview()
                abortedPlans.insert(pv.payload.planID)
                send(.userConfirmPlan(UserConfirmPlanPayload(planID: pv.payload.planID, approved: false, reason: .cleared)))
            }
            endSession()
            groundedFocus = nil
            clickedFocus = nil
            clickedField = nil
            deps.overlay.clearFlightPath()
        }
        if what == .all || what == .ghostGuide {
            ghost = nil
            deps.overlay.clearGhostGuide()
        }
        if what == .all || what == .tooltip {
            tooltipHide?.cancel()
            deps.overlay.clearTooltip()
        }
    }

    // MARK: - Flight path preview and confirmation

    private func rememberRisks(_ p: FlightPathPreviewPayload) {
        var risks: [String: RiskLevel] = [:]
        for s in p.steps { risks[s.stepID] = max(risks[s.stepID] ?? .safe, s.riskLevel) }
        planMetadata[p.planID] = (p.steps.count, p.source, risks)
        planOrder.removeAll { $0 == p.planID }
        planOrder.append(p.planID)
        while planOrder.count > 64 {
            let old = planOrder.removeFirst()
            planMetadata[old] = nil
            spaceApprovedPlans.remove(old)
            abortedPlans.remove(old)
            loggedSyntheticSpace.remove(old)
            takeoverReported.remove(old)
        }
    }

    func showPreview(_ incoming: FlightPathPreviewPayload, id: String) {
        var p = incoming
        // A new plan replaces whatever was on screen. A preview still waiting is answered
        // `superseded`; an approved plan gets nothing.
        if let old = preview {
            endPreview()
            abortedPlans.insert(old.payload.planID)
            send(.userConfirmPlan(UserConfirmPlanPayload(planID: old.payload.planID, approved: false, reason: .superseded)))
        }
        endSession()
        requiresPreviewID = !seenPlans.insert(p.planID).inserted
        previewID = id
        let indices = p.steps.map(\.index)
        let aligned = p.steps.allSatisfy { step in
            guard let box = step.bbox, let x = step.x, let y = step.y else { return true }
            return box.cgRect.contains(CGPoint(x: x, y: y))
        }
        guard seenPreviews.insert(id).inserted, Set(p.steps.map(\.stepID)).count == p.steps.count,
              zip(indices, indices.dropFirst()).allSatisfy({ $0 < $1 }), aligned else {
            deps.overlay.clearFlightPath()
            send(.userConfirmPlan(.init(planID: p.planID, approved: false, reason: .cleared)))
            return
        }
        deps.probe.latch.arm()
        var why: [String] = []
        for i in p.steps.indices {
            let step = p.steps[i]
            // A scroll never activates what it passes over (full-haiku-39: a scroll down Chrome's
            // menu waited for Space because it began over "Delete browsing data…"). Its own label
            // and the core's risk still count.
            // The walk under a web page's point is cut short after the first step (fifth Gemini review:
            // this runs on the main actor). A later step's point is read before the earlier steps
            // run, and every step is judged again in full before its press.
            let limit: Duration = i == p.steps.startIndex ? .milliseconds(40) : .milliseconds(10)
            let focus = step.action == .scroll ? nil : step.targetPoint.flatMap { deps.probe.focus(at: $0.cgPoint, within: limit) }
            let name = focus?.said ?? ""
            // A live Replace under a click waits for Space here, rather than failing at dispatch with
            // no chance to approve it (third Gemini review).
            let replaces = [.click, .doubleClick, .rightClick].contains(step.action)
                && focus.map(DestructiveGate.replacesSomething) == true
            // A line break in typed text is a Return press (the actuator sends the key), judged so.
            let typedReturn = step.action == .type && DestructiveGate.typesReturn(step.text)
            let key = step.action == .hotkey ? step.key : typedReturn ? "return" : nil
            // Only the first step's keys are judged now (below); only it pays for the reads.
            let first = i == p.steps.startIndex
            let presses = first && KeyCodes.pressesReturn(key, modifiers: step.modifiers ?? [])
            let live = first && (step.action == .hotkey || typedReturn) ? deps.probe.focus(at: nil) : nil
            // A Return's target carries the default button it would press (read only for Return).
            let keyTarget = presses ? deps.probe.returnTarget(live) : live
            let caretTarget = presses ? caretField(current: live).flatMap { deps.probe.returnTarget($0) } : nil
            let what = step.awaitingSummary
            if step.riskLevel == .destructive { why.append("\(what) marked by the core") }
            // Only the first step's Return can be judged now. A later one (New Folder, type the
            // name, Return) lands wherever the earlier steps put the focus; it is judged against
            // the live focus just before it runs, and refused there without Space if risky.
            else if replaces || DestructiveGate.consequential(label: step.label + " " + name, text: step.text, key: key,
                                                              modifiers: step.modifiers, keyTarget: keyTarget,
                                                              caretTarget: caretTarget, judgeReturn: i == p.steps.startIndex) {
                p.steps[i].riskLevel = .destructive
                why.append("\(what) at '\(name)', focus [\(keyTarget?.summary ?? "none")]")
            }
        }
        rememberRisks(p)
        HandiworkLog.info("plan preview id=\(p.planID) steps=\(p.steps.count) source=\(p.source.rawValue) reason=received")
        abortedPlans.remove(p.planID)
        takeoverReported.remove(p.planID)
        let (policy, bar) = confirmation(for: p)
        if policy.heldFor != nil {
            // One line per plan that waits for Space, naming each step that needs it (the benchmark's
            // stand-in user reads this line; so does whoever diagnoses a confirmation timeout).
            HandiworkLog.info("plan awaiting Space id=\(p.planID): \(why.isEmpty ? "manual confirmation required" : why.joined(separator: "; "))")
        }
        preview = PreviewState(payload: p, policy: policy, anchor: deps.probe.cursorLocation(), expectedFocus: clickedFocus ?? groundedFocus ?? deps.probe.focus(at: nil), shownAt: deps.clock.now())
        if deps.overlay is NullOverlay && policy.heldFor != nil {
            HandiworkLog.info("headless manual preview declined id=\(p.planID)")
            resolvePreview(approved: false, reason: .timeout)
            return
        }
        deps.overlay.showFlightPath(p, confirmBar: bar)
        registerPreviewHotkeys(deps.overlay is NullOverlay ? [] : policy.hotkeys)
        let planID = p.planID
        previewWatch = Task { [weak self] in await self?.watchPreview(planID) }
        onStatusChange?()
    }

    private func registerPreviewHotkeys(_ keys: Set<PlanHotkey>) {
        deps.hotkeys.setPlanHotkeys(keys)
        preview?.awaitingSince = keys.contains(.space) ? deps.clock.now() : nil
    }

    private func confirmation(for preview: FlightPathPreviewPayload) -> (ConfirmationPolicy, ConfirmBar) {
        let app = deps.observer.frontmostApp
        let policy = ConfirmationPolicy.decide(preview, autopilotAllowed: autopilotAllowed,
                                               frontmostBundleID: app?.bundleID, benchmark: config.benchmarkAutopilot,
                                               autopilotDelay: config.autoConfirmDelay)
        var reasons = [String]()
        if let notice = preview.notice, !notice.isEmpty { reasons.append(notice) }
        if let app, ConfirmationPolicy.isSensitive(app.bundleID, benchmark: config.benchmarkAutopilot) {
            reasons.append("Waiting for Space: " + (app.name ?? app.bundleID) + " is a sensitive app")
        }
        return (policy, ConfirmBar(automatic: policy.heldFor == nil, message: reasons.joined(separator: "\n")))
    }

    private func watchPreview(_ planID: String) async {
        while !Task.isCancelled {
            await deps.clock.sleep(config.pollInterval)
            guard !Task.isCancelled, let pv = preview, pv.payload.planID == planID else { return }
            if let reason = deps.probe.latch.abort {
                HandiworkLog.info("preview cancelled: takeover latch \(reason)")
                resolvePreview(approved: false, reason: reason.confirmReason)
                return
            }
            if KillSwitch.shouldAbort(expected: pv.anchor, actual: deps.probe.cursorLocation(), threshold: config.jiggleThreshold) {
                logCursorMoved("preview", expected: pv.anchor)
                resolvePreview(approved: false, reason: .mouseJiggle)
                return
            }
            let age = deps.clock.now() - pv.shownAt
            if case .autoConfirm(let delay) = pv.policy, age >= delay {
                let (policy, bar) = confirmation(for: pv.payload)
                if policy.heldFor == nil {
                    resolvePreview(approved: true, reason: .autopilot)
                    return
                }
                if deps.overlay is NullOverlay {
                    resolvePreview(approved: false, reason: .timeout)
                    return
                }
                preview?.policy = .awaitUser(.changed)
                deps.overlay.showFlightPath(pv.payload, confirmBar: bar)
                registerPreviewHotkeys(policy.hotkeys)
            }
            if age >= config.previewTimeout {
                resolvePreview(approved: false, reason: .timeout)
                return
            }
        }
    }

    /// Ends the preview phase: watchdog stopped, Space/Esc unregistered.
    private func endPreview() {
        spaceRetry?.cancel()
        spaceRetry = nil
        preview = nil
        previewWatch?.cancel()
        previewWatch = nil
        deps.hotkeys.setPlanHotkeys([])
    }

    func resolvePreview(approved: Bool, reason: ConfirmReason) {
        guard let pv = preview else { return }
        if approved, let abort = deps.probe.latch.abort {
            resolvePreview(approved: false, reason: abort.confirmReason)
            return
        }
        let planID = pv.payload.planID
        endPreview()
        if approved {
            if reason == .space { spaceApprovedPlans.insert(planID) }
            deps.overlay.showFlightPath(pv.payload, confirmBar: nil)
            beginSession(pv)
        } else {
            endSession()
            abortedPlans.insert(planID)
            clickedField = nil
            deps.overlay.clearFlightPath()
        }
        send(.userConfirmPlan(UserConfirmPlanPayload(planID: planID, approved: approved, reason: reason,
                                                     heldFor: reason == .space ? pv.policy.heldFor : nil)))
        onStatusChange?()
    }

    /// Space / Esc pressed (only delivered while registered).
    public func hotkeyPressed(_ key: PlanHotkey) {
        if let consent = recordingConsent {
            if key == .escape { finishRecordingConsent(.esc) }
            else if deps.clock.now() - consent.awaitingSince >= config.consentTimeout { finishRecordingConsent(.timeout) }
            else {
                whenPhysicalSpace(since: consent.awaitingSince, label: "consent",
                                  stillWaiting: { [weak self] in self?.recordingConsent?.id == consent.id },
                                  then: { [weak self] in
                                      guard let self else { return }
                                      let expired = deps.clock.now() - consent.awaitingSince >= config.consentTimeout
                                      finishRecordingConsent(expired ? .timeout : .space)
                                  })
            }
            return
        }
        guard let pv = preview else { return }
        switch key {
        case .space:
            guard let awaitingSince = pv.awaitingSince else { return }
            let planID = pv.payload.planID
            whenPhysicalSpace(since: awaitingSince, label: planID,
                              stillWaiting: { [weak self] in
                                  self?.preview?.payload.planID == planID && self?.preview?.policy.heldFor != nil
                              },
                              then: { [weak self] in
                                  self?.clickedField?.spaces += 1  // this key press approves; it does not move the caret
                                  self?.resolvePreview(approved: true, reason: .space)
                              })
        case .escape:
            resolvePreview(approved: false, reason: .esc)
        }
    }

    /// Runs `then` if a physical Space backs this hot key. Otherwise it checks again for
    /// `physicalSpaceGrace` (the tap may report the key a moment late), then ignores the press.
    private func whenPhysicalSpace(since awaitingSince: TimeInterval, label: String,
                                   stillWaiting: @escaping @MainActor () -> Bool,
                                   then approve: @escaping @MainActor () -> Void) {
        spaceRetry?.cancel()
        if acceptsSpace(since: awaitingSince) { approve(); return }
        let deadline = deps.clock.now() + min(config.physicalSpaceGrace, config.physicalSpaceWindow)
        spaceRetry = Task { [weak self] in
            guard let self else { return }
            while !Task.isCancelled && stillWaiting() {
                let remaining = deadline - deps.clock.now()
                guard remaining > 0 else { break }
                await deps.clock.sleep(min(0.025, remaining))
                guard !Task.isCancelled && stillWaiting() else { return }
                if deps.clock.now() <= deadline, acceptsSpace(since: awaitingSince) { approve(); return }
            }
            guard !Task.isCancelled && stillWaiting() else { return }
            if loggedSyntheticSpace.insert(label).inserted {
                HandiworkLog.info("ignored synthetic Space id=\(label)")
            }
        }
    }

    // MARK: - Execution session (kill switch between steps)

    private func beginSession(_ pv: PreviewState) {
        let planID = pv.payload.planID
        session = ExecSession(remaining: pv.payload.steps, expectedFocus: pv.expectedFocus,
                              keyAnchor: deps.probe.focus(at: nil) ?? pv.expectedFocus,
                              planID: planID, rest: pv.anchor, actuating: false, lastActivity: deps.clock.now())
        sessionWatch = Task { [weak self] in await self?.watchSession(planID) }
    }

    private func endSession() {
        generation = UUID()
        cancelWorker?()
        cancelWorker = nil
        spaceApprovedPlans.removeAll()
        session = nil
        sessionWatch?.cancel()
        sessionWatch = nil
    }

    private func watchSession(_ planID: String) async {
        while !Task.isCancelled {
            await deps.clock.sleep(config.pollInterval)
            guard !Task.isCancelled, let s = session, s.planID == planID else { return }
            if let reason = deps.probe.latch.abort {
                HandiworkLog.info("plan aborted between steps: takeover latch \(reason)")
                abortPlan(planID, reason: reason.confirmReason)
                return
            }
            if s.actuating { continue }
            if deps.clock.now() >= s.ownEscapeUntil, deps.probe.isEscapeDown() {
                abortPlan(planID, reason: .esc)
                return
            }
            if KillSwitch.shouldAbort(expected: s.rest, actual: deps.probe.cursorLocation(), threshold: config.jiggleThreshold) {
                logCursorMoved("between steps", expected: s.rest)
                abortPlan(planID, reason: .mouseJiggle)
                return
            }
            if deps.clock.now() - s.lastActivity > config.sessionIdleTimeout {
                abortPlan(planID, reason: .timeout)
                return
            }
        }
    }

    /// The kill switch fired on cursor position: say where the cursor was and where it should
    /// have been, so a log can tell a hand on the mouse from something else moving the pointer.
    private func logCursorMoved(_ when: String, expected: CGPoint) {
        let actual = deps.probe.cursorLocation()
        HandiworkLog.info("cursor moved \(when): expected \(Self.text(expected)), found \(Self.text(actual)), \(Int(KillSwitch.distance(expected, actual))) pt")
    }

    /// How long after its own Escape the session ignores the polled Esc key state.
    static let ownEscapeGrace: TimeInterval = 0.5

    static func text(_ p: CGPoint) -> String { "(\(Int(p.x.rounded())), \(Int(p.y.rounded())))" }

    /// Local abort: never waits on the core. Later steps of this plan are refused with USER_ABORT.
    /// The core is told at once with `user_confirm_plan(approved: false)`, at most once per plan.
    private func abortPlan(_ planID: String, reason: ConfirmReason) {
        abortedPlans.insert(planID)
        clickedField = nil
        if !takeoverReported.contains(planID) {
            takeoverReported.insert(planID)
            send(.userConfirmPlan(UserConfirmPlanPayload(planID: planID, approved: false, reason: reason)))
        }
        if session?.planID == planID { endSession() }
        deps.overlay.clearFlightPath()
        locallyExecuting = false
        updateHalo()
        onStatusChange?()
    }

    // MARK: - execute_step

    private func enqueueStep(_ step: ExecuteStepPayload, envelopeID: String) {
        let received = deps.clock.now()
        let admitted = session?.planID == step.planID
        let ticket = generation
        let connection = connectionGeneration
        let prev = stepTail
        stepTail = Task { [weak self] in
            await prev?.value
            guard let self, self.connectionGeneration == connection else { return }
            await self.executeStep(step, envelopeID: envelopeID, received: received, ticket: ticket, connection: connection, admitted: admitted)
        }
    }

    /// Runs `work` but gives up after `timeout` seconds, cancelling it. Nil on timeout.
    private func withDeadline<T: Sendable>(_ timeout: TimeInterval, _ work: @escaping @MainActor @Sendable () async -> T) async -> T? {
        let clock = deps.clock
        let once = OnceFlag()
        return await withCheckedContinuation { (cont: CheckedContinuation<T?, Never>) in
            let worker = Task { @MainActor in
                let v = await work()
                if !once.claim() { cont.resume(returning: v) }
            }
            cancelWorker = { worker.cancel() }
            Task {
                await clock.sleep(max(0, timeout))
                if !once.claim() {
                    worker.cancel()
                    cont.resume(returning: nil)
                }
            }
        }
    }

    func executeStep(_ step: ExecuteStepPayload, envelopeID: String, received: TimeInterval, ticket: UUID, connection: UUID, admitted: Bool) async {
        var replied = false
        func reply(ok: Bool, code: ExecutionErrorCode?, hash: String? = nil) {
            guard connectionGeneration == connection, !replied else { return }
            replied = true
            if !ok && generation == ticket && session?.planID == step.planID {
                endSession()
                deps.overlay.clearFlightPath()
            }
            let elapsed = (deps.clock.now() - received) * 1000
            send(.executionResult(ExecutionResultPayload(planID: step.planID, stepID: step.stepID, ok: ok,
                                                         errorCode: code, postAXHash: hash, elapsedMs: elapsed)),
                 replyTo: envelopeID)
        }

        if let code = DestructiveGate.refusal(for: step, previewRisk: planMetadata[step.planID]?.risks[step.stepID],
                                              spaceApprovedPlans: spaceApprovedPlans) {
            return reply(ok: false, code: code)
        }
        if let problem = StepValidator.problem(with: step) {
            HandiworkLog.error("execute_step \(step.stepID): \(problem)")
            return reply(ok: false, code: .badRequest)
        }
        guard deps.permissions.axTrusted else { return reply(ok: false, code: .notTrusted) }
        if abortedPlans.contains(step.planID) { return reply(ok: false, code: .userAbort) }
        if preview?.payload.planID == step.planID {
            // The core sent a step before the user confirmed its plan.
            return reply(ok: false, code: .badRequest)
        }

        guard admitted, ticket == generation, let active = session, active.planID == step.planID else {
            return reply(ok: false, code: .userAbort)
        }
        // The core may skip approved steps that are already done (a checkbox already set): any step
        // still remaining may run, and the ones before it are dropped for good.
        guard let position = StepOrder.admit(step, remaining: active.remaining),
              step.previewID == previewID || (step.previewID == nil && !requiresPreviewID) else {
            endSession()
            deps.overlay.clearFlightPath()
            return reply(ok: false, code: .badRequest)
        }
        let planned = active.remaining[position]
        if position > 0 {
            HandiworkLog.info("step \(step.stepID) runs after skipping \(active.remaining[..<position].map(\.stepID).joined(separator: ", "))")
        }
        session?.remaining.removeFirst(position + 1)
        if let why = deps.probe.latch.abort {
            HandiworkLog.info("step \(step.stepID) refused: takeover latch \(why)")
            abortPlan(step.planID, reason: why.confirmReason)
            return reply(ok: false, code: .userAbort)
        }
        if KillSwitch.shouldAbort(expected: active.rest, actual: deps.probe.cursorLocation()) {
            logCursorMoved("before step \(step.stepID)", expected: active.rest)
            abortPlan(step.planID, reason: .mouseJiggle)
            return reply(ok: false, code: .userAbort)
        }
        var focus = active.expectedFocus
        if step.action == .type {
            // Apps often move focus inside the window a moment after the last look (Finder opens a
            // new folder's name field late). Typing goes only into an editable text field that has
            // focus in the same app and window, waiting briefly for one to appear; a list, a canvas,
            // another window or another app is refused (letters there are shortcuts or type-select).
            // The actuator then holds typing to that field and stops if focus moves while it types.
            // When the expected focus was itself a text field (the user or the agent put the caret
            // there), typing goes only into that field: another field that grabbed focus is a decoy.
            // A menu command or a button that opened a sheet or dialog of the same app (File > Save…)
            // moves the focus into that dialog's field, which lives in another AX window.
            // When the core names the field it verified in its last look (`field`), the keys must
            // reach exactly that element: its identifier, role, subrole, title, description and
            // frame. That look is newer than the expected focus here (which can predate it), so the
            // identity, not the expected field, decides which field; the expected focus still
            // decides the app and window.
            let expectedFocus = focus
            let clicked = clickedField
            let identity = step.field
            func intoClickedField(_ now: InputFocus, expected: InputFocus) -> Bool {
                guard let clicked, now.sameWindow(as: expected), clickStillHolds(clicked) else { return false }
                let stillThere = deps.probe.focus(at: clicked.point)
                if let identity, !identity.reaches(stillThere) { return false }
                return UnreportedFieldFocus.allows(current: now, clicked: clicked.focus, clickedAt: clicked.at,
                                                   now: deps.clock.now(), stillThere: stillThere)
            }
            func intended(_ candidate: InputFocus?) -> Bool {
                guard let now = candidate, let expected = expectedFocus else { return false }
                guard now.editable else { return intoClickedField(now, expected: expected) }
                if let identity {
                    return identity.reaches(now) && (now.opened(from: expected) || now.sameWindow(as: expected))
                }
                if now.opened(from: expected) { return true }
                guard now.sameWindow(as: expected) else { return false }
                // A spin box approved with one text field inside is not the same box holding another
                // (Codex, round 27: swapped between approval and dispatch).
                return expected.editable
                    ? (now.sameField(as: expected) && now.sameSpinBoxChild(as: expected))
                        || (now.isSpinBox(holding: expected) && now.stillHolds(expected))
                    : true
            }
            var current = deps.probe.focus(at: nil)
            let waitUntil = deps.clock.now() + config.editableWait
            while !intended(current), deps.clock.now() < waitUntil {
                await deps.clock.sleep(0.05)
                guard ticket == generation else { return reply(ok: false, code: .userAbort) }
                current = deps.probe.focus(at: nil)
            }
            guard intended(current), let now = current else {
                let named = identity.map { ", the core verified [\($0.summary)]" } ?? ""
                HandiworkLog.info("typing refused: expected [\(focus?.summary ?? "none")], found [\(deps.probe.focus(at: nil)?.summary ?? "none")]\(named)")
                abortPlan(step.planID, reason: .focusChanged)
                return reply(ok: false, code: .userAbort)
            }
            var accepted = now
            if !now.editable, let clicked {
                HandiworkLog.info("typing into the clicked field [\(clicked.focus.summary)]: the app names only its window as focused")
                // Counted from the click plus the Space presses that approved plans since: any other
                // input, even one that lands while this is checked, stops the typing (Codex).
                accepted.caret = ClickedCaret(point: clicked.point, field: clicked.focus, inputs: clicked.inputs + clicked.spaces)
            }
            focus = accepted
        }
        let pressesReturnNow = (step.action == .hotkey && KeyCodes.pressesReturn(step.key, modifiers: step.modifiers))
            || (step.action == .type && DestructiveGate.typesReturn(step.text))
        // One reading of the focus for the shortcut's window check and the Return check (Codex: two
        // reads could approve one window and judge another). Physical input is counted from before
        // it: a Tab during the read itself may move the focus (Codex).
        let inputsBeforeDispatch = deps.probe.latch.inputs
        let dispatchFocus = step.action == .hotkey || pressesReturnNow ? deps.probe.focus(at: nil) : nil
        if step.action == .hotkey {
            // Key events go to whatever has focus. A window or app that took focus since approval
            // (without the pointer moving) must not receive the approved shortcut.
            let now = dispatchFocus
            if !HotkeyTarget.allows(anchor: active.keyAnchor, current: now, afterCompletedStep: active.stepsCompleted) {
                HandiworkLog.info("shortcut refused: focus was [\(active.keyAnchor?.summary ?? "none")], now [\(now?.summary ?? "none")]")
                abortPlan(step.planID, reason: .focusChanged)
                return reply(ok: false, code: .userAbort)
            }
        }
        // Return was judged against the focus at preview time; judge it again where it will land.
        // Typed text with a line break presses Return too. Where the app names only its window
        // as focused, the keys reach the clicked field, which is judged as well.
        let spaceApproved = step.confirmed && spaceApprovedPlans.contains(step.planID)
        if pressesReturnNow {
            // The recipient: the focused element, and the clicked field as it is now under its point,
            // each with the default button Return would press (Codex: the click-time field kept a
            // name it no longer had). An unreadable focus is unknown and needs Space.
            let clickedNow = caretField(current: dispatchFocus)
            let caret = (clickedNow ?? focus?.caret?.field).flatMap { deps.probe.returnTarget($0) }
            if DestructiveGate.returnNeedsConfirmation(dispatchFocus.flatMap { deps.probe.returnTarget($0) }, caret: caret),
               !spaceApproved {
                HandiworkLog.info("return refused without Space: focus [\(dispatchFocus?.summary ?? "unreadable")]")
                endSession()
                deps.overlay.clearFlightPath()
                return reply(ok: false, code: .destructiveNotConfirmed)
            }
            if step.action == .hotkey, var target = dispatchFocus ?? focus {
                // The actuator stops if any physical input lands before the key goes down (a Tab
                // may move the focus or the caret; Codex): counted from this judgement, or for a
                // clicked field from the click.
                target.inputsAtJudgement = inputsBeforeDispatch
                if clickedNow != nil, let clicked = clickedField {
                    target.caret = ClickedCaret(point: clicked.point, field: clicked.focus, inputs: clicked.inputs + clicked.spaces)
                }
                focus = target
            }
        }
        // A Delete key, likewise, where it will land: text in a focused field, or an item.
        if step.action == .hotkey, DestructiveGate.isDeleteKey(step.key),
           !DestructiveGate.deleteEditsText(deps.probe.focus(at: nil), modifiers: step.modifiers),
           !(step.confirmed && spaceApprovedPlans.contains(step.planID)) {
            HandiworkLog.info("delete refused without Space: focus [\(deps.probe.focus(at: nil)?.summary ?? "none")]")
            endSession()
            deps.overlay.clearFlightPath()
            return reply(ok: false, code: .destructiveNotConfirmed)
        }
        let isClick = [.click, .doubleClick, .rightClick].contains(step.action)
        var targetFocus = isClick ? deps.probe.focus(at: step.point?.cgPoint) : nil
        if isClick, groundedFocus != nil, targetFocus == nil, let point = step.point?.cgPoint {
            let until = deps.clock.now() + config.unreadableTargetWait
            while targetFocus == nil, deps.clock.now() < until {
                await deps.clock.sleep(0.05)
                guard ticket == generation else { return reply(ok: false, code: .userAbort) }
                targetFocus = deps.probe.focus(at: point)
            }
        }
        if let targetFocus, DestructiveGate.consequential(label: targetFocus.said, text: step.text,
                                                          key: step.action == .hotkey ? step.key : nil)
            || (isClick && DestructiveGate.replacesSomething(targetFocus)),
           !(step.confirmed && spaceApprovedPlans.contains(step.planID)) {
            endSession()
            deps.overlay.clearFlightPath()
            return reply(ok: false, code: .destructiveNotConfirmed)
        }
        if isClick, let intended = groundedFocus, targetFocus?.pid != intended.pid {
            // Something else covers the target (a notification banner, another app's window).
            HandiworkLog.info("click refused: under the target [\(targetFocus?.summary ?? "unreadable")], expected pid \(intended.pid)")
            abortPlan(step.planID, reason: .focusChanged)
            return reply(ok: false, code: .userAbort)
        }
        session?.actuating = true
        session?.lastActivity = deps.clock.now()
        locallyExecuting = true
        updateHalo()
        deps.overlay.setActiveStep(step.stepID)
        defer {
            locallyExecuting = false
            updateHalo()
        }

        let deadline = received + config.stepTimeout - config.stepMargin
        let shortcut = step.action == .hotkey && !Set(step.modifiers).isDisjoint(with: [.cmd, .ctrl])
        let settle = config.settleDelay + (isClick && targetFocus?.role == "AXMenuItem" ? config.menuItemSettleDelay : 0)
            + (shortcut ? config.shortcutSettleDelay : 0)
        let budget = deadline - deps.clock.now() - settle
        let actuator = deps.actuator
        guard budget > 0 else {
            abortPlan(step.planID, reason: .timeout)
            return reply(ok: false, code: .timeout)
        }
        // An approved menu-bar title is opened through accessibility: a glide along the menu bar
        // would switch the open menu on the way (cua invokes menus this way).
        let pressedMenu = config.pressMenusThroughAccessibility && step.action == .click
            && step.point.map { deps.probe.pressMenuItem(at: $0.cgPoint, label: planned.label) } == true
        if pressedMenu { HandiworkLog.info("opened menu '\(planned.label)' through accessibility") }
        let rest = deps.probe.cursorLocation()
        // Physical input is counted from before the click: a key pressed while the click settles
        // (a Tab that moves a Qt Quick caret) voids the remembered click (Codex).
        let inputsBeforeStep = deps.probe.latch.inputs
        // The actuator judges again each Return that follows typed text; only the person's Space
        // for this plan counts as consent there.
        var acting = step
        acting.confirmed = spaceApproved
        let acted = acting
        // The click's point as judged above, judged again just before the press (Codex, round 31).
        let press = isClick ? PressJudgement(judged: targetFocus, approved: spaceApproved, pid: groundedFocus?.pid) : nil
        let outcome = pressedMenu ? ActuationOutcome.completed(cursor: rest) : await withDeadline(budget) {
            guard !Task.isCancelled else { return ActuationOutcome.aborted(.cancelled) }
            return await actuator.perform(acted, focus: focus, press: press)
        }
        guard ticket == generation else { return reply(ok: false, code: .userAbort) }
        if session?.planID == step.planID {
            session?.actuating = false
            session?.lastActivity = deps.clock.now()
            if step.action == .hotkey, KeyCodes.isEscape(step.key) {
                session?.ownEscapeUntil = deps.clock.now() + Self.ownEscapeGrace
            }
        }

        switch outcome {
        case nil, .aborted(.cancelled)?:
            abortPlan(step.planID, reason: .timeout)
            return reply(ok: false, code: .timeout)
        case .aborted(.consequential)?:
            // As at dispatch: the core ends the run with DESTRUCTIVE_NOT_CONFIRMED (a live test's
            // "Remove account" during the glide had ended as the user's abort).
            endSession()
            deps.overlay.clearFlightPath()
            return reply(ok: false, code: .destructiveNotConfirmed)
        case .aborted(let why)?:
            HandiworkLog.info("step \(step.stepID) aborted while acting: \(why), cursor at \(Self.text(deps.probe.cursorLocation())), target \(step.point.map { Self.text($0.cgPoint) } ?? "none")")
            reply(ok: false, code: .userAbort)
            abortPlan(step.planID, reason: why.confirmReason)
            return
        case .failed(let why)?:
            endSession()
            deps.overlay.clearFlightPath()
            HandiworkLog.error("execute_step \(step.stepID) failed: \(why)")
            return reply(ok: false, code: .actuationFailed)
        case .completed(let cursor)?:
            if session?.planID == step.planID { session?.rest = cursor }
            await deps.clock.sleep(settle)
            guard generation == ticket else { return reply(ok: false, code: .userAbort) }
            if isClick {
                clickedFocus = targetFocus
                session?.expectedFocus = targetFocus
                if UnreportedFieldFocus.setsCaret(action: step.action, modifiers: step.modifiers, target: targetFocus),
                   let field = targetFocus, let point = step.point?.cgPoint {
                    clickedField = (field, point, deps.clock.now(), inputsBeforeStep, 0)
                } else {
                    clickedField = nil
                }
            } else if step.action == .scroll
                        || (step.action == .hotkey && !UnreportedFieldFocus.keepsCaret(key: step.key, modifiers: step.modifiers))
                        || (step.action == .type && DestructiveGate.typesReturn(step.text)) {
                // A typed Return may close the field or move the caret, like the Return key (Codex).
                clickedField = nil
            }
            if step.action == .hotkey, let now = deps.probe.focus(at: nil),
                      let before = session?.expectedFocus ?? groundedFocus, now.pid == before.pid {
                // A shortcut may legitimately move focus inside the same app (Cmd+Shift+N opens a
                // name field). Typing then targets that field. A shortcut that switched apps leaves
                // the expectation alone, so a following type step is still refused.
                clickedFocus = now
                session?.expectedFocus = now
            }
            if session?.planID == step.planID {
                session?.stepsCompleted = true
                if let now = deps.probe.focus(at: nil) { session?.keyAnchor = now }
            }
            let observer = deps.observer
            let remaining = deadline - deps.clock.now()
            let hash = remaining > 0.02 ? (await withDeadline(remaining) { await observer.focusedWindowHash() } ?? nil) : nil
            if session?.planID == step.planID { session?.lastActivity = deps.clock.now() }
            guard generation == ticket else { return reply(ok: false, code: .userAbort) }
            return reply(ok: true, code: nil, hash: hash)
        }
    }

    // MARK: - Halo

    private func updateHalo() {
        let resolved = HaloResolver.resolve(coreState: coreHalo, frustration: frustration.score(at: deps.clock.now()),
                                            wasFrustrated: shownHalo == .frustrated, locallyExecuting: locallyExecuting)
        if resolved != shownHalo {
            if (resolved == .frustrated) != (shownHalo == .frustrated) { triggerTick() }
            shownHalo = resolved
            deps.overlay.setHalo(resolved)
            onStatusChange?()
        }
    }

    // MARK: - Physical input (from the passive tap)

    public func noteTapEvent(_ e: TapEvent) {
        guard !e.isSynthetic else { return }
        switch e.kind {
        case .keyDown:
            if onQuickPromptRequested != nil { doubleTap.keyDown() }
            if e.isUndo { frustration.recordUndo(at: e.timestamp) }
        case .leftDown, .rightDown:
            let pressed = lastHover.flatMap { KillSwitch.distance($0.at, e.location) <= 12 ? $0.node : nil }
            frustration.recordPress(at: e.timestamp, x: Double(e.location.x), y: Double(e.location.y),
                                    disabled: pressed?.enabled == false)
            lastPressed = pressed.map { ($0, e.timestamp) }
        case .flagsChanged:
            if onQuickPromptRequested != nil, doubleTap.flagsChanged(modifiers: e.modifiers, at: e.timestamp) { onQuickPromptRequested?() }
        case .scroll:
            break
        }
        if let g = ghost {
            switch GhostGuideAdvance.report(for: e.kind, location: e.location, step: g, inputReported: ghostInputReported) {
            case .none:
                break
            case .click(let inside):
                send(.ghostGuideAdvanced(GhostGuideAdvancedPayload(stepID: g.stepID, clickedInside: inside,
                                                                   x: Double(e.location.x), y: Double(e.location.y))))
                if inside {
                    ghost = nil
                    deps.overlay.clearGhostGuide()
                }
            case .input:
                // A type, shortcut or scroll step was followed: report it once, at the pointer.
                ghostInputReported = true
                let p = deps.probe.cursorLocation()
                send(.ghostGuideAdvanced(GhostGuideAdvancedPayload(stepID: g.stepID, clickedInside: false,
                                                                   x: Double(p.x), y: Double(p.y))))
            }
        }
        updateHalo()
        handleRecorderEvent(e)
    }

    public func noteAppActivated(bundleID: String) {
        frustration.recordAppSwitch(to: bundleID, at: deps.clock.now())
        updateHalo()
    }

    public var frustrationScore: Double { frustration.score(at: deps.clock.now()) }

    // MARK: - Tick loop

    public func start() {
        guard tickLoop == nil else { return }
        tickLoop = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.tick()
                await self.deps.clock.sleep(self.config.tickInterval)
            }
        }
    }

    public func stop() {
        tickLoop?.cancel()
        tickLoop = nil
    }

    /// "Immediate on trigger": send a tick now instead of waiting for the next 250 ms slot.
    private func triggerTick() {
        forceNextTick = true
        guard isConnected else { return }
        Task { [weak self] in await self?.tick() }
    }

    public func tick() async {
        let p = deps.probe.cursorLocation()
        let connection = connectionGeneration
        let snap = await deps.observer.cursorSnapshot(at: p)
        let now = deps.clock.now()
        if let key = HoverContainer.key(node: snap.hit?.node, ancestors: snap.hit?.ancestors ?? []) {
            frustration.recordHover(container: key, at: now)
        }
        lastHover = (snap.hit?.node, p)
        updateHalo()
        let pressed = lastPressed.flatMap { now - $0.at <= FrustrationScorer.window ? $0.node : nil }
        let payload = CursorContextTickPayload(
            x: Double(p.x), y: Double(p.y), bundleID: snap.bundleID, appName: snap.appName,
            windowTitle: snap.windowTitle, axNodeUnderCursor: snap.hit?.node,
            axAncestors: Array((snap.hit?.ancestors ?? []).prefix(5)), frustrationScore: frustration.score(at: now),
            frustrationSignals: FrustrationSignalsPayload(frustration.signals(at: now)), pressedNode: pressed
        )
        guard connection == connectionGeneration, isConnected else { return }
        if TickPolicy.shouldSend(payload, last: lastTick, sinceLast: now - lastTickAt, forced: forceNextTick) {
            forceNextTick = false
            lastTick = payload
            lastTickAt = now
            send(.cursorContextTick(payload))
        }
    }

    // MARK: - User invocation

    /// Sends `user_invoke` with a fresh observation (none for record modes).
    public func invoke(mode: InvokeMode, prompt: String) async {
        let cursor = IPCPoint(deps.probe.cursorLocation())
        let connection = connectionGeneration
        groundedFocus = deps.probe.focus(at: nil)
        var observation: ObservationPayload?
        if mode != .recordStart && mode != .recordStop {
            observation = await deps.observer.observe(include: Set(ObserveInclude.allCases),
                                                      maxDepth: ObserveRequestPayload.defaultMaxDepth,
                                                      maxNodes: ObserveRequestPayload.defaultMaxNodes)
        }
        guard connection == connectionGeneration, isConnected else { return }
        send(.userInvoke(UserInvokePayload(mode: mode, prompt: prompt, cursor: cursor, autopilot: autopilotAllowed, observation: observation)))
    }

    /// Recording hotkey or menu command.
    public func toggleRecordingFromUser() {
        guard recordingConsent == nil else { return }
        if recorder.isRecording {
            stopRecording()
            let connection = connectionGeneration
            let prev = recordTail
            let cursor = IPCPoint(deps.probe.cursorLocation())
            // record_stop goes after the last recorded_action.
            recordTail = Task { [weak self] in
                await prev?.value
                guard let self, connection == self.connectionGeneration else { return }
                self.send(.userInvoke(UserInvokePayload(mode: .recordStop, prompt: "", cursor: cursor, autopilot: self.autopilotAllowed)))
            }
        } else {
            let start = OutboundEnvelope(message: .userInvoke(UserInvokePayload(mode: .recordStart, prompt: "", cursor: IPCPoint(deps.probe.cursorLocation()), autopilot: autopilotAllowed)))
            deps.sink.send(start)
            startRecording()
            if recorder.isRecording {
                pendingRecordStart = start.id
                recordingRefusal = nil
            }
        }
    }

    /// The core refused the recording the user started: stop capturing at once, drop what was
    /// captured (the core cannot save it), and say so where the user is looking.
    private func refuseRecording(code: String) {
        pendingRecordStart = nil
        guard recorder.isRecording else { return }
        _ = recorder.stop()
        deps.overlay.setRecordingDisplay(.hidden)
        recorderFlush?.cancel()
        recorderFlush = nil
        for task in contextTasks.values { task.cancel() }
        contextTasks.removeAll()
        let why = RecordingRefusal.message(for: code)
        recordingRefusal = why
        HandiworkLog.info("recording refused by the core (\(code)); recorder stopped")
        let cursor = deps.probe.cursorLocation()
        showTooltip(HUDTooltipPayload(x: Double(cursor.x), y: Double(cursor.y), title: "Recording not started", markdownBody: why))
        onStatusChange?()
    }

    private func acceptsSpace(since awaitingSince: TimeInterval) -> Bool {
        deps.probe.latch.acceptsSpace(at: deps.clock.now(), since: awaitingSince, window: config.physicalSpaceWindow,
                                      benchmark: config.benchmarkAutopilot)
    }

    private func requestRecordingConsent(id: String) {
        guard deps.probe.latch.isAvailable else {
            send(.recordConsent(.init(.unavailable)), replyTo: id)
            return
        }
        guard !(deps.overlay is NullOverlay) else {
            send(.recordConsent(.init(.headless)), replyTo: id)
            return
        }
        guard preview == nil, session == nil, !isRecording, recordingConsent == nil else {
            send(.recordConsent(.init(.busy)), replyTo: id)
            return
        }
        deps.overlay.setRecordingDisplay(.consent)
        deps.hotkeys.setPlanHotkeys([.space, .escape])
        recordingConsent = (id, deps.clock.now())
        consentTimeoutTask = Task { [weak self] in
            guard let self else { return }
            await deps.clock.sleep(config.consentTimeout)
            guard !Task.isCancelled, recordingConsent?.id == id else { return }
            finishRecordingConsent(.timeout)
        }
    }

    private func clearRecordingConsent() {
        guard recordingConsent != nil else { return }
        spaceRetry?.cancel()
        spaceRetry = nil
        consentTimeoutTask?.cancel()
        consentTimeoutTask = nil
        recordingConsent = nil
        deps.overlay.setRecordingDisplay(.hidden)
        deps.hotkeys.setPlanHotkeys([])
    }

    private func finishRecordingConsent(_ reason: RecordConsentPayload.Reason) {
        guard let consent = recordingConsent else { return }
        clearRecordingConsent()
        send(.recordConsent(.init(reason)), replyTo: consent.id)
        if reason == .space { startRecording() }
    }

    // MARK: - Recorder

    public func startRecording() {
        guard isConnected, !recorder.isRecording else { return }
        recordingFocus = nil
        recorder.start()
        deps.overlay.setRecordingDisplay(.recording)
        contextTasks.removeAll()
        recorderFlush = Task { [weak self] in
            while !Task.isCancelled {
                guard let self else { return }
                await self.deps.clock.sleep(self.config.recorderFlushInterval)
                guard self.recorder.isRecording else { return }
                _ = self.canReadRecordingCharacters()
                self.emit(self.recorder.flushDue(now: self.deps.clock.now()))
            }
        }
        onStatusChange?()
    }

    public func stopRecording() {
        pendingRecordStart = nil
        guard recorder.isRecording else { return }
        _ = canReadRecordingCharacters()
        emit(recorder.stop())
        deps.overlay.setRecordingDisplay(.hidden)
        recorderFlush?.cancel()
        recorderFlush = nil
        onStatusChange?()
    }

    /// Called before decoding the CGEvent and again before buffering/flushing.
    public func canReadRecordingCharacters() -> Bool {
        guard isRecording else { return false }
        let current = deps.probe.focus(at: nil)
        let sameField = current.flatMap { now in recordingFocus.map { now.sameField(as: $0) } } ?? false
        if current == nil || current?.recordable != true {
            // Focus moved somewhere unreadable or secure: never keep characters near a password.
            if let id = recorder.discardPendingText() {
                contextTasks.removeValue(forKey: id)?.cancel()
                HandiworkLog.info("recorder: dropped pending text; focus is now [\(current?.summary ?? "none")]")
            }
        } else if !sameField {
            // Text typed into a readable field is complete once focus moves to another readable one.
            emit(recorder.finishPendingText())
        }
        recordingFocus = current
        if current?.recordable != true {
            HandiworkLog.info("recorder: not reading characters in [\(current?.summary ?? "no focus")]\(current == nil ? "" : " (secure or unknown field)")")
        }
        return current?.recordable == true
    }

    private func handleRecorderEvent(_ e: TapEvent) {
        guard recorder.isRecording else { return }
        let safe = canReadRecordingCharacters()
        guard safe else { return }
        if [.leftDown, .rightDown, .scroll].contains(e.kind), deps.probe.focus(at: e.location)?.recordable != true { return }
        let out = recorder.handle(e)
        if let capture = out.capture {
            let observer = deps.observer
            contextTasks[e.id] = Task { await observer.recordingContext(for: capture) }
        }
        emit(out.finalized)
    }

    private func emit(_ drafts: [RecorderCore.Draft]) {
        for d in drafts {
            let ctxTask = contextTasks.removeValue(forKey: d.contextEventID)
            let connection = connectionGeneration
            let prev = recordTail
            recordTail = Task { [weak self] in
                await prev?.value
                let ctx = await ctxTask?.value
                guard let self, connection == self.connectionGeneration else { return }
                let action = RecordedActionPayload(
                    seq: d.seq, actionType: d.actionType, x: d.x, y: d.y, key: d.key, text: d.text,
                    modifiers: d.modifiers, dx: d.dx, dy: d.dy, axSelector: ctx?.selector, axNode: ctx?.node,
                    anchorCropB64: ctx?.anchorCropB64, bundleID: ctx?.bundleID ?? "", windowTitle: ctx?.windowTitle,
                    windowFrame: ctx?.windowFrame, pageOrigin: ctx?.pageOrigin
                )
                self.send(.recordedAction(action))
            }
        }
    }
}
