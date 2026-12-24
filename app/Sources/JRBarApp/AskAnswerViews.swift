import JRBarUI
import JRBarCore
import SwiftUI

/// The pieces every ask row shares, whatever surface draws it: the
/// destructive mark, the preview line, the hold's ring, and the menu a
/// held question's options live in when they do not fit as buttons. Each surface keeps
/// its own buttons and its own type; these only say the same thing the
/// same way.

/// The daemon's `risk: "destructive"` — a mark, never a block: the
/// command is the kind that loses work if it runs by mistake.
struct AskRiskMark: View {
    var size: CGFloat = 10

    static let help = "Destructive — this command can lose work if it runs by mistake"

    var body: some View {
        Image(systemName: "exclamationmark.triangle.fill")
            .font(.system(size: size, weight: .semibold))
            .foregroundStyle(Tone.failure.color)
            .help(Self.help)
            .accessibilityLabel("Destructive")
    }
}

/// The decide lane's hold, drawn: a ring that drains as the window the
/// hook holds the ask for runs out (`AskHold`). A second's step glides;
/// under Reduce Motion it steps in ninths and never animates. The
/// seconds live in the tooltip, not on the ring.
struct AskHoldRing: View {
    /// What is left of the hold, 1 → 0.
    let fraction: Double
    let reduced: Bool
    var size: CGFloat = 12

    var body: some View {
        let shown = reduced ? AskHold.stepped(fraction) : fraction
        ZStack {
            Circle()
                .stroke(Color.primary.opacity(0.12), lineWidth: 1.5)
            Circle()
                .trim(from: 0, to: shown)
                .stroke(Tone.ask.color, style: StrokeStyle(lineWidth: 1.5, lineCap: .round))
                .rotationEffect(.degrees(-90))
        }
        .frame(width: size, height: size)
        .animation(reduced ? nil : JRBarTokens.Motion.countdown, value: shown)
    }
}

/// The hold's ring with its words: "40s left" says what the ring counts, and
/// the tooltip and VoiceOver say what happens when it runs out.
struct AskHoldCountdown: View {
    let ask: CoreAsk
    let fraction: Double
    let now: Date
    let reduced: Bool

    var body: some View {
        HStack(spacing: 4) {
            AskHoldRing(fraction: fraction, reduced: reduced)
            if let words = AskHold.words(ask, at: now) {
                Text(words)
                    .font(JRBarTokens.TypeStyle.caption.font).monospacedDigit()
                    .foregroundStyle(JRBarTokens.Ink.secondary).lineLimit(1).fixedSize()
            }
        }
        .help(AskHold.help(ask, at: now) ?? "")
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(AskHold.help(ask, at: now) ?? "")
    }
}

/// The countdown as the ask card mounts it.
struct AskHoldReadout: View {
    let ask: CoreAsk
    @Bindable var store: PanelStore
    let now: Date

    var body: some View {
        ClockedReadout(clock: store.readoutClock) { tick in
            let shown = max(tick, now)
            if let left = AskHold.remaining(ask, at: shown) {
                AskHoldCountdown(ask: ask, fraction: left, now: shown, reduced: store.reduceMotion)
            }
        }
    }
}

/// What a card says about its keys, in its tooltips and to VoiceOver.
enum AskKeyHints {
    static func option(_ label: String, index: Int, owns: Bool) -> String {
        let key = owns ? " (⌘\(index + 1))" : ""
        return "Answer “\(label)” through the agent's own hook\(key)"
    }

    static func choosing(ownsOption: Bool, ownsDeny: Bool) -> String {
        let keys = ownsOption ? " with ⌘1 and up" : ""
        let deny = ownsDeny ? " with ⌘D" : ""
        return "Pick one of its options\(keys), or deny\(deny)"
    }

    static func verdict(ownsApprove: Bool, ownsDeny: Bool) -> String {
        switch (ownsApprove, ownsDeny) {
        case (true, true): "Approve with ⌘Return, deny with ⌘D"
        case (true, false): "Approve with ⌘Return"
        case (false, true): "Deny with ⌘D"
        case (false, false): "Select this ask with the arrow keys to answer it with the keyboard"
        }
    }
}

/// Always Allow, the same on every surface: plain text at the left edge,
/// away from Deny and Approve, and never on a key. The agent remembers the
/// rule and stops asking.
struct AlwaysAllowButton: View {
    var agent = "the agent"
    let action: () -> Void

    var body: some View {
        Button(action: action) {
            Text(AskVerb.always.title)
                .font(JRBarTokens.TypeStyle.callout.font)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .lineLimit(1)
                .padding(.vertical, 4)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .fixedSize()
        .help("Approve, and let \(agent) remember the rule it offered")
    }
}

/// What the agent wants to run, one line: the command, the file, the
/// URL. Monospaced, cut in the middle so both ends of a path survive.
/// `well` sets the line in a small code well — the panel's ask card,
/// where it sits under the question and should read as the thing that
/// runs rather than more of the sentence.
struct AskPreviewLine: View {
    let text: String
    let ask: CoreAsk
    var size: CGFloat = 11
    var well = false
    var showsDetailBelow = true
    var allowsDisclosure = true
    /// The width an open command wraps at, for its height.
    var detailWidth: CGFloat = 220
    var onDetailChange: (@MainActor () -> Void)?
    @ViewState private var localExpansion = AskExpansion()

    var body: some View {
        if allowsDisclosure {
            disclosablePreview
        } else {
            preview
        }
    }

    private var disclosablePreview: some View {
        let expansion = showsDetailBelow ? localExpansion : AskExpansion.shared
        let open = expansion.isShowing(ask, includingPreview: true)
        return VStack(alignment: .leading, spacing: 4) {
            if showsDetailBelow && open {
                AskDetailToggle(ask: ask, labelled: true, expansion: expansion, includingPreview: true)
            } else if ask.hasDetail || open {
                disclosedLine(expansion)
            } else {
                ViewThatFits(in: .horizontal) {
                    preview.fixedSize(horizontal: true, vertical: false)
                    disclosedLine(expansion)
                }
            }
            if showsDetailBelow && open {
                AskDetailView(ask: ask, height: ask.detailHeight(width: detailWidth), includingPreview: true)
            }
        }
        .onChange(of: open) { _, _ in onDetailChange?() }
    }

    private func disclosedLine(_ expansion: AskExpansion) -> some View {
        HStack(spacing: 2) {
            preview
            AskDetailToggle(ask: ask, expansion: expansion, includingPreview: true)
        }
    }

    private var preview: some View {
        Text(text)
            .font(.system(size: size, design: .monospaced))
            .foregroundStyle(JRBarTokens.Ink.label)
            .lineLimit(1)
            .truncationMode(.middle)
            .padding(.horizontal, well ? 6 : 0)
            .padding(.vertical, well ? 1.5 : 0)
            .background {
                if well {
                    RoundedRectangle(cornerRadius: 4, style: .continuous)
                        .fill(Color.primary.opacity(0.06))
                        .overlay(RoundedRectangle(cornerRadius: 4, style: .continuous)
                            .strokeBorder(Color.primary.opacity(0.07), lineWidth: 0.5))
                }
            }
            .help(text)
            .accessibilityLabel("Runs \(text)")
    }
}

extension CoreAsk {
    var previewLine: String? {
        guard let preview = preview?.trimmingCharacters(in: .whitespacesAndNewlines), !preview.isEmpty,
              preview != summary?.trimmingCharacters(in: .whitespacesAndNewlines) else { return nil }
        return preview
    }
}

/// The items of a held question's menu. One single-pick question is a
/// list whose click is the answer; anything more lists every question
/// with its options as checkmarks — a click only picks — and Send
/// Answers once each question has one.
struct AskChoiceMenuItems: View {
    let choices: [CoreAskChoice]
    let picks: AskChoicePicks
    /// A click on an option: `AskChoicePicks.oneClick` says whether it
    /// is the whole answer or one pick among several.
    let pick: (String, CoreAskChoice) -> Void
    let send: () -> Void

    var body: some View {
        if choices.count == 1, let choice = choices.first, !choice.multi {
            Section(choice.header ?? choice.question) {
                ForEach(choice.options, id: \.self) { label in
                    Button(label) { pick(label, choice) }
                }
            }
        } else {
            ForEach(choices, id: \.question) { choice in
                Section(choice.header.map { "\($0) — \(choice.question)" } ?? choice.question) {
                    ForEach(choice.options, id: \.self) { label in
                        Toggle(label, isOn: Binding(
                            get: { picks.isPicked(label, in: choice) },
                            set: { _ in pick(label, choice) }))
                    }
                }
            }
            Divider()
            Button("Send Answers") { send() }
                .disabled(!picks.isComplete(choices))
        }
    }
}

extension AskAnswerDesk {
    /// A click on an option from any surface's menu or button: the whole
    /// answer when it is one (`oneClick`), else one more pick.
    @discardableResult
    func pick(_ label: String, in choice: CoreAskChoice, of ask: CoreAsk,
              whileCurrent: @escaping @MainActor () -> Bool = { true }) -> Task<Void, Never>? {
        let choices = ask.decision?.choices ?? []
        if let verdict = AskChoicePicks.oneClick(label, choices: choices) {
            return Task {
                guard whileCurrent() else { return }
                _ = await self.answer(ask, verdict)
            }
        }
        toggle(label, in: choice, of: ask)
        return nil
    }
}
