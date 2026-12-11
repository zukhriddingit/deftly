import Observation
import SwiftUI

@MainActor
@Observable
public final class HUDModel {
    public enum Content: Equatable {
        case hidden
        case tooltip(HUDTooltipPayload)
        case prompt
    }

    public var content: Content = .hidden
    public var promptText = ""
    public var promptMode: InvokeMode = .act

    public init() {}
}

/// Glassmorphic pill: Hover-Ask tooltip, or the quick-prompt input.
struct CursorHUDView: View {
    let model: HUDModel
    let onSubmit: (InvokeMode, String) -> Void
    let onCancel: () -> Void
    /// The quick prompt is opened by a hotkey; typing must land in it without a click.
    @FocusState private var promptFocused: Bool

    var body: some View {
        Group {
            switch model.content {
            case .hidden:
                EmptyView()
            case .tooltip(let t):
                tooltip(t)
            case .prompt:
                prompt
            }
        }
        .padding(14)
        .frame(width: 360, alignment: .leading)
        .background(.ultraThinMaterial, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.white.opacity(0.18), lineWidth: 1))
        .fixedSize(horizontal: false, vertical: true)
    }

    private func markdown(_ s: String) -> AttributedString {
        (try? AttributedString(markdown: s, options: .init(interpretedSyntax: .inlineOnlyPreservingWhitespace))) ?? AttributedString(s)
    }

    @ViewBuilder
    private func tooltip(_ t: HUDTooltipPayload) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack(spacing: 8) {
                Text(t.title).font(.system(size: 14, weight: .semibold, design: .rounded))
                Spacer(minLength: 4)
                if let c = t.confidence, c.isFinite {
                    Text("\(Int((c * 100).rounded()))%")
                        .font(.system(size: 11, weight: .medium, design: .monospaced))
                        .foregroundStyle(.secondary)
                }
            }
            Text(markdown(t.markdownBody)).font(.system(size: 12.5)).fixedSize(horizontal: false, vertical: true)
            if let hint = t.memoryHint, !hint.isEmpty {
                Label(hint, systemImage: "clock.arrow.circlepath")
                    .font(.system(size: 11))
                    .foregroundStyle(.secondary)
            }
        }
    }

    @ViewBuilder
    private var prompt: some View {
        @Bindable var m = model
        VStack(alignment: .leading, spacing: 8) {
            Picker("", selection: $m.promptMode) {
                Text("Act").tag(InvokeMode.act)
                Text("Guide").tag(InvokeMode.guide)
                Text("Explain").tag(InvokeMode.explain)
            }
            .pickerStyle(.segmented)
            .labelsHidden()
            TextField("Ask Handiwork…", text: $m.promptText)
                .textFieldStyle(.plain)
                .font(.system(size: 15))
                .focused($promptFocused)
                .onSubmit { onSubmit(model.promptMode, model.promptText) }
                .onExitCommand { onCancel() }
        }
        .onAppear { promptFocused = true }
    }
}
