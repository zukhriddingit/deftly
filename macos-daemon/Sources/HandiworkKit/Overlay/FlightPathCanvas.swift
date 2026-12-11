import Observation
import SwiftUI

/// Shared overlay state. All coordinates are CoreGraphics global points; each screen's view converts
/// them to its own local space through `mapper`.
@MainActor
@Observable
public final class OverlayModel {
    public var mapper: CoordinateMapper
    public var preview: FlightPathPreviewPayload?
    /// When the plan on screen first appeared (a new plan id restarts the entrance animation).
    public var previewSince: Date = .distantPast
    var recordingDisplay: RecordingDisplay = .hidden
    public var confirmBar: ConfirmBar?
    public var activeStepID: String?
    public var activeSince: Date = .distantPast
    public var ghost: GhostGuideStepPayload?
    public var halo: HaloState = .idle
    public var haloSince: Date = .distantPast
    /// Live pointer, CoreGraphics points (tracked while the overlay has content).
    public var cursor: CGPoint = .zero
    /// Where the pointer's tag is drawn: it follows `cursor` with a short lag.
    public var tagPoint: CGPoint = .zero
    /// Recent click ripples.
    public var pulses: [ClickPulse] = []
    /// Source of the most recent plan, kept between plans so the tag does not flicker.
    public var lastSource: PlanSource?

    public init(mapper: CoordinateMapper) {
        self.mapper = mapper
    }

    public var hasContent: Bool { recordingDisplay != .hidden || preview != nil || ghost != nil || halo != .idle }

    var agentState: AgentState? {
        AgentState.from(halo: halo, source: preview?.source ?? (halo == .executing ? lastSource : nil))
    }
}

/// Everything drawn on one screen's FlightPathPanel, animated at up to 60 fps.
struct ScreenOverlayView: View {
    let model: OverlayModel
    let screenIndex: Int

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 60)) { timeline in
            ScreenOverlayContent(model: model, screenIndex: screenIndex, now: timeline.date)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .ignoresSafeArea()
        .allowsHitTesting(false)
    }
}

/// One frame of the overlay at time `now` (also used to render design snapshots).
struct ScreenOverlayContent: View {
    let model: OverlayModel
    let screenIndex: Int
    let now: Date

    var body: some View {
        GeometryReader { geo in
            ZStack {
                Canvas { ctx, size in
                    var renderer = OverlayRenderer(model: model, screenIndex: screenIndex, now: now, size: size)
                    renderer.draw(&ctx)
                }
                if screenValid, model.mapper.screens[screenIndex].isPrimary, model.recordingDisplay != .hidden {
                    let consent = model.recordingDisplay == .consent
                    Text(consent
                         ? "An agent asked Handiwork to record what you do next: clicks, keys and typed text (never passwords). Space: start recording · Esc: decline"
                         : "● Handiwork is recording. ⌥⇧R or the menu stops it.")
                        .foregroundStyle(.white).multilineTextAlignment(.center)
                        .padding(.horizontal, 16).padding(.vertical, 9)
                        .background(.black.opacity(0.9), in: RoundedRectangle(cornerRadius: 12))
                        .frame(maxWidth: 620)
                        .padding(.top, 42).padding(.bottom, 88)
                        .frame(maxHeight: .infinity, alignment: consent ? .bottom : .top)
                }
                if let ghost = model.ghost, screenValid,
                   screenIndex == model.mapper.screenIndex(containingCG: ghost.bbox.center.cgPoint) {
                    ghostLabel(ghost)
                }
                if let bar = model.confirmBar, let preview = model.preview, screenValid,
                   FlightPathLayout.confirmBarScreen(for: preview, mapper: model.mapper, cursor: model.cursor) == screenIndex {
                    let top = barAtTop(preview, height: geo.size.height)
                    VStack {
                        if !top { Spacer() }
                        ConfirmBarView(bar: bar, preview: preview)
                            .transition(.opacity)
                        if top { Spacer() }
                    }
                    .padding(.bottom, top ? 0 : 88)
                    .padding(.top, top ? 40 : 0)
                    .frame(maxWidth: .infinity)
                }
            }
        }
    }

    private var screenValid: Bool { model.mapper.screens.indices.contains(screenIndex) }

    /// The pointer, when it is on this display: a leading keyboard step's chip is drawn there and
    /// on no other display (Codex: one chip per display, clamped to each edge).
    private var pointerHere: CGPoint? {
        model.mapper.screenIndex(containingCG: model.cursor) == screenIndex ? model.cursor : nil
    }

    /// The bar moves to the top when a step's target sits in the bottom band it would cover.
    private func barAtTop(_ preview: FlightPathPreviewPayload, height: CGFloat) -> Bool {
        // The markers as drawn, a leading keyboard step's at the pointer.
        FlightPathLayout.markers(for: preview, mapper: model.mapper, screenIndex: screenIndex, fallback: pointerHere)
            .contains { ($0.bbox?.maxY ?? $0.point.y) > height - 150 }
    }

    @ViewBuilder
    private func ghostLabel(_ ghost: GhostGuideStepPayload) -> some View {
        let rect = model.mapper.localRect(ghost.bbox.cgRect, inScreenAt: screenIndex)
        Text(ghost.instruction)
            .font(.system(size: 13, weight: .medium))
            .foregroundStyle(.white)
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(Capsule().fill(OverlayPalette.ink.opacity(0.94)))
            .overlay(Capsule().stroke(OverlayPalette.indigo.opacity(0.7), lineWidth: 1))
            .fixedSize()
            .position(x: rect.midX, y: rect.maxY + 30)
    }
}

/// Draws the screen-edge glow, the plan, click ripples, the ghost guide and the pointer's tag.
@MainActor
struct OverlayRenderer {
    let model: OverlayModel
    let screenIndex: Int
    let now: Date
    let size: CGSize

    /// Chips and targets drawn this frame; the pointer's tag avoids them.
    private var occupied: [CGRect] = []
    private var t: TimeInterval { now.timeIntervalSinceReferenceDate }
    private var screen: CGRect { CGRect(origin: .zero, size: size) }

    init(model: OverlayModel, screenIndex: Int, now: Date, size: CGSize) {
        self.model = model
        self.screenIndex = screenIndex
        self.now = now
        self.size = size
    }

    mutating func draw(_ ctx: inout GraphicsContext) {
        guard model.mapper.screens.indices.contains(screenIndex) else { return }
        let state = model.agentState
        if let state, state.showsEdge, model.preview != nil || model.halo != .idle {
            drawEdge(&ctx, state: state)
        }
        drawGhost(&ctx)
        drawPlan(&ctx)
        drawPulses(&ctx)
        if let state { drawCompanion(&ctx, state: state) }
    }

    // MARK: Screen edge

    /// A soft border swept by a slowly turning gradient: "the agent is in control of this screen".
    private func drawEdge(_ ctx: inout GraphicsContext, state: AgentState) {
        let since = now.timeIntervalSince(model.haloSince)
        let fadeIn = min(1, max(0, since / 0.35))
        let breath = state.breathes ? 0.72 + 0.28 * sin(t * 2.6) : 1.0
        let strength = fadeIn * breath
        let center = CGPoint(x: screen.midX, y: screen.midY)
        let shading = GraphicsContext.Shading.conicGradient(
            Gradient(colors: state.gradient), center: center, angle: .radians(t * 0.55))
        let layers = 9
        for i in 0..<layers {
            let inset = 3 + CGFloat(i) * 3.2
            let rect = screen.insetBy(dx: inset, dy: inset)
            var layer = ctx
            layer.opacity = 0.26 * pow(1 - Double(i) / Double(layers), 1.5) * strength
            layer.stroke(Path(roundedRect: rect, cornerRadius: 16), with: shading, lineWidth: 3.6)
        }
        var rim = ctx
        rim.opacity = 0.9 * strength
        rim.stroke(Path(roundedRect: screen.insetBy(dx: 2, dy: 2), cornerRadius: 12), with: shading, lineWidth: 4)
    }

    // MARK: Plan

    private mutating func drawPlan(_ ctx: inout GraphicsContext) {
        guard let preview = model.preview else { return }
        // A leading keyboard step has no target: its chip sits at the pointer, so the person sees what
        // Space approves (Codex: a one-step typed Return showed no wording at all).
        let pointerHere = model.mapper.screenIndex(containingCG: model.cursor) == screenIndex ? model.cursor : nil
        let markers = FlightPathLayout.markers(for: preview, mapper: model.mapper, screenIndex: screenIndex, fallback: pointerHere)
        guard !markers.isEmpty else { return }
        let steps = Dictionary(preview.steps.map { ($0.stepID, $0) }, uniquingKeysWith: { a, _ in a })
        let accent = preview.source == .compiledSkill ? OverlayPalette.mint : OverlayPalette.indigo
        let active = markers.firstIndex { $0.stepID == model.activeStepID }
        // Each step's anchor box: its own target, or the previous target for keys and typing.
        var anchors: [CGRect] = []
        var last: CGRect?
        for m in markers {
            if !m.inherited { last = m.bbox ?? CGRect(x: m.point.x - 8, y: m.point.y - 8, width: 16, height: 16) }
            anchors.append(last ?? CGRect(x: m.point.x - 8, y: m.point.y - 8, width: 16, height: 16))
        }
        func color(_ m: FlightPathLayout.Marker) -> Color {
            m.risk == .destructive ? OverlayPalette.danger : (m.risk == .caution && preview.source != .compiledSkill ? OverlayPalette.amber : accent)
        }
        var obstacles = markers.enumerated().filter { !$0.element.inherited }.map { anchors[$0.offset] }
        let age = now.timeIntervalSince(model.previewSince)

        if let active, model.halo == .thinking {
            // The model is choosing the next step: this plan's steps so far read as done.
            for (i, m) in markers.enumerated() where i <= active && !m.inherited {
                drawCheck(&ctx, at: dotCenter(anchors[i]), color: color(m))
            }
            occupied = obstacles
            return
        }
        if let active {
            // Running: finished steps get a small check, the active target its brackets and chip,
            // the next target a faint number.
            for (i, m) in markers.enumerated() where i < active && !m.inherited {
                drawCheck(&ctx, at: dotCenter(anchors[i]), color: color(m))
            }
            if let next = markers.indices.first(where: { $0 > active && !markers[$0].inherited }) {
                var faint = ctx
                faint.opacity = 0.55
                drawNumberDot(&faint, index: markers[next].index, at: dotCenter(anchors[next]), color: color(markers[next]), scale: 0.85)
            }
            let m = markers[active]
            let snap = min(1, max(0, now.timeIntervalSince(model.activeSince) / 0.2))
            if !m.inherited {
                drawTarget(&ctx, anchors[active], color: color(m), snap: snap)
            }
            if let step = steps[m.stepID] {
                obstacles.removeAll { $0 == anchors[active] }
                drawChip(&ctx, index: m.index, text: StepWording.chip(for: step), color: color(m), target: anchors[active],
                         obstacles: &obstacles, opacity: snap)
            }
            occupied = obstacles + [anchors[active].insetBy(dx: -6, dy: -6)]
            return
        }

        // Preview: every target outlined and numbered, joined by a thin static line, with chips
        // placed where they cover nothing the plan touches. Entrances are staggered by step.
        var previous: CGPoint?
        for (i, m) in markers.enumerated() where !m.inherited {
            let dot = dotCenter(anchors[i])
            let appear = min(1, max(0, (age - Double(i) * 0.06) / 0.22))
            if let a = previous {
                var line = ctx
                line.opacity = 0.45 * appear
                line.stroke(connector(from: a, to: dot), with: .color(accent), style: StrokeStyle(lineWidth: 1.5, lineCap: .round))
            }
            previous = dot
        }
        // A target-less step (typing, keys) joins the chip of the step before it.
        var chipText: [Int: String] = [:]
        var owner: Int?
        for (i, m) in markers.enumerated() {
            guard let step = steps[m.stepID] else { continue }
            if m.inherited, let o = owner, let text = chipText[o] {
                chipText[o] = text + " · " + StepWording.chip(for: step)
            } else {
                chipText[i] = StepWording.chip(for: step)
                owner = i
            }
        }
        for (i, m) in markers.enumerated() {
            let appear = min(1, max(0, (age - Double(i) * 0.06) / 0.22))
            var layer = ctx
            layer.opacity = appear
            if !m.inherited {
                let box = anchors[i].insetBy(dx: -3, dy: -3)
                layer.fill(Path(roundedRect: box, cornerRadius: 7), with: .color(color(m).opacity(0.07)))
                layer.stroke(Path(roundedRect: box, cornerRadius: 7), with: .color(color(m).opacity(0.6)), lineWidth: 1.25)
                drawNumberDot(&layer, index: m.index, at: dotCenter(anchors[i]), color: color(m), scale: 0.6 + 0.4 * appear)
            }
            if let text = chipText[i] {
                drawChip(&layer, index: m.inherited ? m.index : nil, text: text, color: color(m),
                         target: anchors[i], obstacles: &obstacles, opacity: 1)
            }
        }
        occupied = obstacles
    }

    /// The numbered dot sits just outside the target's top-left corner.
    private func dotCenter(_ box: CGRect) -> CGPoint {
        let r: CGFloat = 9
        return CGPoint(x: min(max(box.minX - 2, screen.minX + r), screen.maxX - r),
                       y: min(max(box.minY - 2, screen.minY + r), screen.maxY - r))
    }

    /// A straight connector trimmed so it starts and ends at the dots' rims.
    private func connector(from a: CGPoint, to b: CGPoint) -> Path {
        let d = hypot(b.x - a.x, b.y - a.y)
        var p = Path()
        guard d > 24 else { return p }
        let ux = (b.x - a.x) / d, uy = (b.y - a.y) / d
        p.move(to: CGPoint(x: a.x + ux * 11, y: a.y + uy * 11))
        p.addLine(to: CGPoint(x: b.x - ux * 11, y: b.y - uy * 11))
        return p
    }

    private func drawNumberDot(_ ctx: inout GraphicsContext, index: Int, at c: CGPoint, color: Color, scale: CGFloat = 1) {
        let r = 9 * scale
        let circle = Path(ellipseIn: CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r))
        ctx.fill(circle, with: .color(color))
        ctx.stroke(circle, with: .color(.white.opacity(0.9)), lineWidth: 1.5)
        ctx.draw(Text("\(index)").font(.system(size: 11 * scale, weight: .bold)).monospacedDigit()
            .foregroundColor(OverlayPalette.ink), at: c)
    }

    private func drawCheck(_ ctx: inout GraphicsContext, at c: CGPoint, color: Color) {
        let r: CGFloat = 7
        ctx.fill(Path(ellipseIn: CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r)), with: .color(color.opacity(0.9)))
        var tick = Path()
        tick.move(to: CGPoint(x: c.x - 3.2, y: c.y + 0.2))
        tick.addLine(to: CGPoint(x: c.x - 0.8, y: c.y + 2.6))
        tick.addLine(to: CGPoint(x: c.x + 3.4, y: c.y - 2.6))
        ctx.stroke(tick, with: .color(OverlayPalette.ink), style: StrokeStyle(lineWidth: 1.8, lineCap: .round, lineJoin: .round))
    }

    /// Corner brackets that snap in from slightly outside the target, over a faint tint.
    private func drawTarget(_ ctx: inout GraphicsContext, _ box: CGRect, color: Color, snap: Double) {
        let ease = 1 - pow(1 - snap, 3)
        let out = 4 + 10 * (1 - ease)
        let r = box.insetBy(dx: -out, dy: -out)
        ctx.fill(Path(roundedRect: box.insetBy(dx: -3, dy: -3), cornerRadius: 6), with: .color(color.opacity(0.08 * ease)))
        let arm = min(12, r.width / 3, r.height / 3)
        var p = Path()
        p.move(to: CGPoint(x: r.minX, y: r.minY + arm)); p.addLine(to: CGPoint(x: r.minX, y: r.minY)); p.addLine(to: CGPoint(x: r.minX + arm, y: r.minY))
        p.move(to: CGPoint(x: r.maxX - arm, y: r.minY)); p.addLine(to: CGPoint(x: r.maxX, y: r.minY)); p.addLine(to: CGPoint(x: r.maxX, y: r.minY + arm))
        p.move(to: CGPoint(x: r.maxX, y: r.maxY - arm)); p.addLine(to: CGPoint(x: r.maxX, y: r.maxY)); p.addLine(to: CGPoint(x: r.maxX - arm, y: r.maxY))
        p.move(to: CGPoint(x: r.minX + arm, y: r.maxY)); p.addLine(to: CGPoint(x: r.minX, y: r.maxY)); p.addLine(to: CGPoint(x: r.minX, y: r.maxY - arm))
        var layer = ctx
        layer.opacity = 0.35 + 0.65 * ease
        // A dark keyline under the colored stroke keeps the brackets visible on light and dark apps.
        layer.stroke(p, with: .color(OverlayPalette.ink.opacity(0.55)), style: StrokeStyle(lineWidth: 4.5, lineCap: .round, lineJoin: .round))
        layer.stroke(p, with: .color(color), style: StrokeStyle(lineWidth: 2.5, lineCap: .round, lineJoin: .round))
    }

    /// A dark capsule with an optional numbered badge, placed beside its target.
    private func drawChip(_ ctx: inout GraphicsContext, index: Int?, text: String, color: Color, target: CGRect,
                          obstacles: inout [CGRect], opacity: Double) {
        let label = ctx.resolve(Text(text).font(.system(size: 12, weight: .semibold)).foregroundColor(.white))
        let textSize = label.measure(in: CGSize(width: 360, height: 30))
        let badge: CGFloat = index == nil ? 0 : 20
        let size = CGSize(width: textSize.width + 20 + badge, height: 24)
        guard let frame = ChipPlacement.place(size: size, target: target, obstacles: obstacles, screen: screen) else { return }
        obstacles.append(frame)
        var layer = ctx
        layer.opacity = opacity
        let capsule = Path(roundedRect: frame, cornerRadius: frame.height / 2)
        layer.fill(capsule, with: .color(OverlayPalette.ink.opacity(0.92)))
        layer.stroke(capsule, with: .color(color.opacity(0.7)), lineWidth: 1)
        if let index {
            let c = CGPoint(x: frame.minX + 13, y: frame.midY)
            layer.fill(Path(ellipseIn: CGRect(x: c.x - 8, y: c.y - 8, width: 16, height: 16)), with: .color(color))
            layer.draw(Text("\(index)").font(.system(size: 10, weight: .bold)).monospacedDigit().foregroundColor(OverlayPalette.ink), at: c)
        }
        layer.draw(label, at: CGPoint(x: frame.minX + 10 + badge, y: frame.midY), anchor: .leading)
    }

    // MARK: Click ripples

    private func drawPulses(_ ctx: inout GraphicsContext) {
        for pulse in model.pulses {
            guard let p = pulse.progress(at: now),
                  model.mapper.screenIndex(containingCG: pulse.point) == screenIndex else { continue }
            let c = model.mapper.localPoint(pulse.point, inScreenAt: screenIndex)
            let color = pulse.destructive ? OverlayPalette.danger : (pulse.replay ? OverlayPalette.mint : OverlayPalette.indigo)
            let ease = 1 - pow(1 - p, 3)
            let r = 5 + 24 * ease
            ctx.stroke(Path(ellipseIn: CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r)),
                       with: .color(color.opacity(0.95 * (1 - p))), lineWidth: 0.8 + 2.4 * (1 - p))
            let dot = max(0, 1 - p * 2.5)
            if dot > 0 {
                ctx.fill(Path(ellipseIn: CGRect(x: c.x - 4.5, y: c.y - 4.5, width: 9, height: 9)), with: .color(color.opacity(0.9 * dot)))
            }
        }
    }

    // MARK: Ghost guide

    private func drawGhost(_ ctx: inout GraphicsContext) {
        guard let ghost = model.ghost else { return }
        let rect = model.mapper.localRect(ghost.bbox.cgRect, inScreenAt: screenIndex)
        let pulse = 0.5 + 0.5 * sin(t * 3.0)
        ctx.fill(Path(roundedRect: rect.insetBy(dx: -3, dy: -3), cornerRadius: 7), with: .color(OverlayPalette.indigo.opacity(0.08 + 0.06 * pulse)))
        drawTarget(&ctx, rect, color: OverlayPalette.indigo, snap: 0.6 + 0.4 * pulse)
    }

    // MARK: Pointer companion

    /// A ring at the pointer and a tag beside it saying what Handiwork is doing. The real pointer keeps
    /// its native shape; the tag follows it with a short lag.
    private func drawCompanion(_ ctx: inout GraphicsContext, state: AgentState) {
        guard model.mapper.screenIndex(containingCG: model.cursor) == screenIndex else { return }
        let c = model.mapper.localPoint(model.cursor, inScreenAt: screenIndex)
        let since = now.timeIntervalSince(model.haloSince)
        let fade = min(1, max(0, since / 0.2))
        let color = state.color

        let r: CGFloat = 15
        let ring = Path(ellipseIn: CGRect(x: c.x - r, y: c.y - r, width: 2 * r, height: 2 * r))
        if state == .frustrated {
            let breath = 0.5 + 0.5 * sin(t * 2.4)
            ctx.stroke(ring.applying(.init(translationX: 0, y: 0)), with: .color(color.opacity(0.35 + 0.45 * breath)), lineWidth: 2)
            return
        }
        var ringLayer = ctx
        ringLayer.opacity = fade
        ringLayer.stroke(ring, with: .color(OverlayPalette.ink.opacity(0.35)), lineWidth: 3.5)
        ringLayer.stroke(ring, with: .color(color.opacity(0.45)), lineWidth: 1.5)
        if state.breathes {
            var arc = Path()
            let start = Angle(radians: t * 3.2)
            arc.addArc(center: c, radius: r, startAngle: start, endAngle: start + .degrees(110), clockwise: false)
            ringLayer.stroke(arc, with: .color(color), style: StrokeStyle(lineWidth: 2.5, lineCap: .round))
        }

        guard let words = state.tagText else { return }
        let name = ctx.resolve(Text("Handiwork").font(.system(size: 11, weight: .heavy)).kerning(0.6).foregroundColor(.white))
        let status = ctx.resolve(Text(words).font(.system(size: 11, weight: .semibold)).foregroundColor(color))
        let nameSize = name.measure(in: CGSize(width: 200, height: 20))
        let statusSize = status.measure(in: CGSize(width: 240, height: 20))
        let size = CGSize(width: 12 + 8 + 6 + nameSize.width + 8 + statusSize.width + 12, height: 24)
        let anchor = model.mapper.localPoint(model.tagPoint, inScreenAt: screenIndex)
        let frame = TagPlacement.frame(pointer: anchor, size: size, screen: screen, avoiding: occupied)
        guard frame.width > 0 else { return }
        var tag = ctx
        tag.opacity = fade
        let capsule = Path(roundedRect: frame, cornerRadius: frame.height / 2)
        tag.fill(capsule, with: .color(OverlayPalette.ink.opacity(0.92)))
        tag.stroke(capsule, with: .color(color.opacity(0.6)), lineWidth: 1)
        let dotPulse = state.breathes ? 0.6 + 0.4 * sin(t * 5) : 1
        let dc = CGPoint(x: frame.minX + 16, y: frame.midY)
        tag.fill(Path(ellipseIn: CGRect(x: dc.x - 4, y: dc.y - 4, width: 8, height: 8)), with: .color(color.opacity(dotPulse)))
        tag.draw(name, at: CGPoint(x: frame.minX + 26, y: frame.midY), anchor: .leading)
        tag.draw(status, at: CGPoint(x: frame.minX + 26 + nameSize.width + 8, y: frame.midY), anchor: .leading)
    }
}

/// The plan confirmation bar: what will run, and the keys that run or cancel it.
struct ConfirmBarView: View {
    let bar: ConfirmBar
    let preview: FlightPathPreviewPayload

    private var destructive: Bool { preview.hasDestructiveStep }
    private var replay: Bool { preview.source == .compiledSkill }
    private var tint: Color { destructive ? OverlayPalette.danger : (replay ? OverlayPalette.mint : OverlayPalette.indigo) }

    private var title: String {
        let n = preview.steps.count
        let steps = "\(n) step" + (n == 1 ? "" : "s")
        return replay ? "Replay skill · \(steps)" : "AI plan · \(steps)"
    }

    private var detail: String? {
        if destructive { return "Includes a step that can't be undone" }
        if replay { return "No AI calls" }
        if let ms = preview.estimatedMs, ms.isFinite, ms >= 100 {
            return String(format: "about %.1f s", locale: Locale(identifier: "en_US_POSIX"), ms / 1000)
        }
        return nil
    }

    var body: some View {
        VStack(spacing: 6) {
            if !bar.message.isEmpty {
                Text(verbatim: bar.message)
                    .font(.system(size: 13, weight: .medium))
                    .foregroundStyle(.white)
                    .multilineTextAlignment(.center)
                    .frame(maxWidth: 560)
                    .fixedSize(horizontal: false, vertical: true)
            }
            controls
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 9)
        .background(RoundedRectangle(cornerRadius: 18).fill(OverlayPalette.ink.opacity(0.95)))
        .overlay(RoundedRectangle(cornerRadius: 18).stroke(tint.opacity(0.6), lineWidth: 1))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(Text(verbatim: ConfirmBar.text(for: preview, bar: bar)))
    }

    private var controls: some View {
        HStack(spacing: 10) {
            Circle().fill(tint).frame(width: 8, height: 8)
            Text(title).font(.system(size: 13, weight: .semibold)).foregroundStyle(.white)
            if let detail {
                Text(detail).font(.system(size: 12)).foregroundStyle(.white.opacity(destructive ? 0.9 : 0.6))
            }
            Rectangle().fill(.white.opacity(0.16)).frame(width: 1, height: 16)
            if bar.automatic {
                Text("Autopilot").font(.system(size: 12, weight: .semibold)).foregroundStyle(tint)
                KeyCap(key: "esc")
                Text("Stop").font(.system(size: 12)).foregroundStyle(.white.opacity(0.8))
            } else {
                KeyCap(key: "space")
                Text("Run").font(.system(size: 12)).foregroundStyle(.white.opacity(0.8))
                KeyCap(key: "esc")
                Text("Cancel").font(.system(size: 12)).foregroundStyle(.white.opacity(0.8))
            }
        }
        .fixedSize()
    }
}

struct KeyCap: View {
    let key: String

    var body: some View {
        Text(key)
            .font(.system(size: 11, weight: .semibold))
            .foregroundStyle(.white)
            .padding(.horizontal, 7)
            .padding(.vertical, 2)
            .background(RoundedRectangle(cornerRadius: 5).fill(OverlayPalette.keycap))
            .overlay(RoundedRectangle(cornerRadius: 5).stroke(.white.opacity(0.22), lineWidth: 1))
    }
}
