import SwiftUI

/// Only pass proven members. The caller owns expansion and the elapsed clock.
/// The chevron shows the members; the rest of the row opens the agent.
public struct AgentGroupRow<Members: View>: View {
    @Environment(\.jrbarInk) private var neutralInk
    public let provider: String
    public let name: String
    public let project: String?
    public let subtitle: String?
    public let elapsed: String?
    public let state: StateDot.State
    /// The dot's spoken word when the state alone is ambiguous ("Idle").
    public let stateLabel: String?
    public let memberMarks: [String]
    public let unlinked: Bool
    private let expandable: Bool
    private let onOpen: () -> Void
    @Binding private var expanded: Bool
    @Environment(\.accessibilityReduceMotion) private var systemReduceMotion
    @Environment(\.jrbarReduceMotion) private var motionOverride
    private var reduceMotion: Bool { motionOverride ?? systemReduceMotion }
    @UIState private var hovering = false
    @FocusState private var focused: Bool
    private var proofFocused = false
    private let members: Members

    public init(provider: String, name: String, project: String? = nil, subtitle: String? = nil,
                elapsed: String? = nil, state: StateDot.State = .working, stateLabel: String? = nil,
                memberMarks: [String] = [],
                unlinked: Bool = false, expandable: Bool = true, expanded: Binding<Bool>,
                onOpen: @escaping () -> Void = {}, @ViewBuilder members: () -> Members) {
        self.provider = provider
        self.name = name
        self.project = project
        self.subtitle = subtitle
        self.elapsed = elapsed
        self.state = state
        self.stateLabel = stateLabel
        self.memberMarks = memberMarks
        self.unlinked = unlinked
        self.expandable = expandable && !unlinked
        self.onOpen = onOpen
        self._expanded = expanded
        self.members = members()
    }

    /// Render interaction styling without posting input.
    func proofInteraction(hovered: Bool = false, focused: Bool = false) -> Self {
        var row = self
        row._hovering = UIState(initialValue: hovered)
        row.proofFocused = focused
        return row
    }

    public var body: some View {
        VStack(spacing: 0) {
            header
            if expanded && expandable {
                members.transition(.opacity.animation(JRBarTokens.Motion.panelEntrance.animation(reduceMotion: reduceMotion)))
            }
        }
        .foregroundStyle(neutralInk.label)
        .opacity(unlinked ? 0.55 : 1)
    }

    private var taskSubtitle: String? {
        unlinked ? "No parent found · no share of the strip" : subtitle
    }

    @ViewBuilder private var leading: some View {
        let glyph = Image(systemName: unlinked ? "info.circle" : "chevron.right")
            .font(JRBarTokens.TypeStyle.caption.font)
            .foregroundStyle(neutralInk.tertiary)
            .rotationEffect(.degrees(expandable && expanded ? 90 : 0))
            .animation(reduceMotion ? nil : JRBarTokens.Motion.panelEntrance.animation, value: expanded)
            .frame(width: 14).padding(.leading, 6).padding(.trailing, 8)
            .frame(height: 40).contentShape(Rectangle())
        if expandable {
            Button {
                if reduceMotion { expanded.toggle() }
                else { withAnimation(JRBarTokens.Motion.panelEntrance.animation) { expanded.toggle() } }
            } label: { glyph }
            .buttonStyle(.plain)
            .focusable()
            .focusEffectDisabled()
            .focused($focused)
            .help(expanded ? "Hide sub-agents" : "Show sub-agents")
            .accessibilityLabel("Sub-agents of \(name)")
            .accessibilityValue(expanded ? "Expanded" : "Collapsed")
        } else {
            glyph.opacity(unlinked ? 1 : 0).accessibilityHidden(true)
        }
    }

    private var header: some View {
        HStack(spacing: 0) {
            leading
            Button(action: onOpen) { agentLabel.contentShape(Rectangle()) }.buttonStyle(.plain)
        }
        .padding(.trailing, JRBarTokens.Space.md)
        .frame(minHeight: 40)
        .background(hovering ? neutralInk.hover : .clear, in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.control))
        .overlay { if focused || proofFocused { RoundedRectangle(cornerRadius: JRBarTokens.Radius.control).strokeBorder(JRBarTokens.Ink.accent, lineWidth: 2) } }
        .onHover { hovering = $0 }
    }

    private var agentLabel: some View {
        HStack(spacing: 8) {
            ProviderLogoTile(provider: provider, dim: unlinked)
            VStack(alignment: .leading, spacing: 1) {
                let title = Text(name).font(JRBarTokens.TypeStyle.headline.font).lineLimit(1)
                if let context = unlinked ? ProviderPalette.displayName(for: provider) : project {
                    // A long name takes the whole line.
                    ViewThatFits(in: .horizontal) {
                        HStack(spacing: 6) {
                            title
                            Text(context).font(JRBarTokens.TypeStyle.body.font)
                                .foregroundStyle(neutralInk.secondary).lineLimit(1)
                        }
                        title
                    }
                } else {
                    title
                }
                if let task = taskSubtitle {
                    Text(task).font(JRBarTokens.TypeStyle.caption.font)
                        .foregroundStyle(neutralInk.secondary).lineLimit(1).truncationMode(.tail)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if !unlinked { trailing }
        }
        .padding(.vertical, 6)
    }

    private var trailing: some View {
        HStack(spacing: 8) {
            if !memberMarks.isEmpty {
                HStack(spacing: -4) {
                    ForEach(Array(memberMarks.enumerated()), id: \.offset) { _, provider in
                        ProviderLogoTile(provider: provider, size: 16)
                    }
                }
            }
            if let word = OutcomeWord(state) { word }
            if let elapsed { Text(elapsed).monospacedDigit().font(JRBarTokens.TypeStyle.callout.font).foregroundStyle(neutralInk.secondary) }
            stateLabel.map { StateDot(state, label: $0) } ?? StateDot(state)
        }
    }
}

/// "Done" or "Failed" beside a row's time, in the same words and tones as
/// a plain agent row; nothing for the other states.
struct OutcomeWord: View {
    let failed: Bool

    init?(_ state: StateDot.State) {
        guard state == .done || state == .failed else { return nil }
        failed = state == .failed
    }

    var body: some View {
        Text(failed ? "Failed" : "Done")
            .font(JRBarTokens.TypeStyle.caption.font)
            .foregroundStyle(failed ? JRBarTokens.Ink.failureText : JRBarTokens.Ink.doneText)
    }
}

/// Use inside AgentGroupRow's member builder, one row per proven worker.
public struct AgentMemberRow: View {
    @Environment(\.jrbarInk) private var neutralInk
    public let provider: String
    public let name: String
    public let role: String?
    public let elapsed: String?
    public let state: StateDot.State
    public let stateLabel: String?
    public let isLast: Bool

    public init(provider: String, name: String, role: String? = nil, elapsed: String? = nil,
                state: StateDot.State = .working, stateLabel: String? = nil, isLast: Bool = false) {
        self.provider = provider
        self.name = name
        self.role = role
        self.elapsed = elapsed
        self.state = state
        self.stateLabel = stateLabel
        self.isLast = isLast
    }

    public var body: some View {
        HStack(spacing: 8) {
            ProviderLogoTile(provider: provider, size: 16)
            Text(name).lineLimit(1)
            if let role { Text(role).foregroundStyle(neutralInk.secondary).lineLimit(1).truncationMode(.tail) }
            Spacer(minLength: 0)
            if state == .done { Text("Done").foregroundStyle(JRBarTokens.Ink.doneText) }
            if state == .failed { Text("Failed").foregroundStyle(JRBarTokens.Ink.failureText) }
            if let elapsed { Text(elapsed).foregroundStyle(neutralInk.secondary).monospacedDigit() }
            stateLabel.map { StateDot(state, label: $0) } ?? StateDot(state)
        }
        .font(JRBarTokens.TypeStyle.callout.font)
        .foregroundStyle(neutralInk.label)
        .padding(.trailing, JRBarTokens.Space.md)
        .frame(minHeight: 28)
        .overlay(alignment: .leading) {
            GeometryReader { geometry in
                Path { path in
                    path.move(to: CGPoint(x: -12, y: 0))
                    path.addLine(to: CGPoint(x: -12, y: isLast ? geometry.size.height / 2 : geometry.size.height))
                    path.move(to: CGPoint(x: -12, y: geometry.size.height / 2))
                    path.addLine(to: CGPoint(x: -4, y: geometry.size.height / 2))
                }.stroke(neutralInk.strongSeparator, lineWidth: 1)
            }
        }
        .padding(.leading, 34)
    }
}
