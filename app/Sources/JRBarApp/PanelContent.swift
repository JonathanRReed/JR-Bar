import JRBarCore
import JRBarUI
import SwiftUI
import UniformTypeIdentifiers

extension SessionRow {
    @MainActor var showsAskDetailInPanel: Bool {
        AskExpansion.shared.isShowing(ask, includingPreview: true)
    }

    /// The open detail's height on the panel's card; zero while it is shut.
    @MainActor var askDetailHeightInPanel: CGFloat {
        guard showsAskDetailInPanel, let ask else { return 0 }
        return ask.detailHeight(width: PanelComposition.width - 28)
    }
}

/// The panel uses complete usage rows. Extra providers open in Usage Center.
@MainActor
struct PanelComposition {
    static let sectionOrder = [NeedsYou.word, SurfaceWords.agents, "Usage"]
    static let width: CGFloat = 372
    static let rowHeight: CGFloat = 44
    static let memberHeight: CGFloat = 28
    static let sectionHeight: CGFloat = 28
    static let footerHeight: CGFloat = 44
    /// The stopped-service notice: a headline, up to two lines of cause and
    /// the restart under them.
    static let offlineBannerHeight: CGFloat = 104
    let showsAgentHeading: Bool
    let asksHeight: CGFloat
    let askDetailHeight: CGFloat
    let usageLimit: Int
    let agentsHeight: CGFloat
    /// The line under a list with agents out of view; zero when all fit.
    let agentsMoreHeight: CGFloat
    /// The agents below the part of the list in view, sub-agents included.
    let agentsBelow: [SessionRow]
    let totalHeight: CGFloat
    /// The row a message to read takes above the footer; zero without one.
    let toastHeight: CGFloat

    static func askRowHeight(_ row: SessionRow) -> CGFloat {
        CGFloat(PanelLayout.askRowHeight) + (row.ask?.isQuieted == true ? 18 : 0)
    }

    /// `grown` asks for one size of the agents list; nil takes the person's.
    init(store: PanelStore, grown: Bool? = nil) {
        let grown = grown ?? store.agentsGrown
        // A taller list takes free screen, never a usage row already shown.
        let compact = grown ? PanelComposition(store: store, grown: false) : nil
        let agents = store.currentPanelAgents + (store.earlierExpanded ? store.earlierPanelAgents : [])
        let memberCount = agents.filter { store.expandedAgentGroups.contains($0.id) }.reduce(0) { $0 + $1.members.count }
        let emptyLine: CGFloat = store.showsEmptyAgentsLine ? Self.sectionHeight : 0
        let naturalAgents = agents.isEmpty ? emptyLine : CGFloat(agents.count) * Self.rowHeight + CGFloat(memberCount) * Self.memberHeight
        var agentHeight = grown ? naturalAgents : min(naturalAgents, Self.rowHeight * 5)
        let asks = [store.demoRow].compactMap { $0 } + store.visibleAskRows
        var detailHeight = CGFloat(PanelLayout.askDetailHeight)
        func cardHeight(_ row: SessionRow) -> CGFloat {
            Self.askRowHeight(row) + min(detailHeight, row.askDetailHeightInPanel)
        }
        let askLimit = CGFloat(store.screenHeight) * 0.35
        var askHeight = min(asks.map(cardHeight).reduce(0, +), askLimit)
        var minimumAsks = asks.first.map(cardHeight) ?? 0
        let earlier = store.earlierPanelAgents.isEmpty && store.hiddenCount == 0 ? 0 : Self.sectionHeight
        let otherBanner: CGFloat = !store.isLive || store.providerList.failure != nil ? 70 : 0
        let banner: CGFloat = store.offlineNotice == nil ? otherBanner : Self.offlineBannerHeight
        let rows = store.editingProviders ? store.panelEditProviders.count : store.panelUsage.count
        let header: CGFloat = store.editingProviders ? 20 : 0
        let live = store.isLive
        let usageHeights = store.panelUsage.map {
            Self.usageHeight($0, connected: live, now: store.now.timeIntervalSince1970) + (store.localProviderHealth($0, at: store.now.timeIntervalSince1970) == nil ? 0 : JRBarTokens.Space.xl)
        }
        showsAgentHeading = !agents.isEmpty || earlier > 0
        let askLabel = asks.isEmpty ? 0 : Self.sectionHeight
        let agentLabel = showsAgentHeading ? Self.sectionHeight : 0
        let sectionLabels = askLabel + agentLabel + Self.sectionHeight
        toastHeight = store.readerToast.map {
            // Measured for the narrowest panel, so it fits every width.
            ToastView.rowHeight($0, actionTitle: store.toastAction?.title, width: 320)
        } ?? 0
        let chrome = Self.rowHeight + banner + Self.footerHeight + sectionLabels + earlier + toastHeight + 3
        let share = CGFloat(store.screenHeight) * (grown ? 1 : 0.85)
        let around = chrome + header + minimumAsks + Self.rowHeight
        var keptUsage = compact?.usageLimit ?? 1
        // A long list of agents gives up a row before the second provider does.
        if compact == nil, usageHeights.count > 1, !store.editingProviders,
           around + usageHeights[0] + usageHeights[1] + Self.sectionHeight <= share { keptUsage = 2 }
        let minimumUsage = store.editingProviders || usageHeights.isEmpty
            ? Self.rowHeight : usageHeights.prefix(keptUsage).reduce(0, +)
        let moreRoom: CGFloat = rows > keptUsage ? Self.sectionHeight : 0
        let minimum = around + minimumUsage + moreRoom
        let target = max(share, minimum)
        let cap = min(CGFloat(store.screenHeight) - JRBarTokens.Space.md, target)
        if let first = asks.first, first.showsAskDetailInPanel {
            let fixed = chrome + header + minimumUsage + moreRoom + Self.rowHeight + Self.askRowHeight(first)
            detailHeight = min(detailHeight, max(JRBarTokens.Space.xl, cap - fixed))
            minimumAsks = cardHeight(first)
            askHeight = min(asks.map(cardHeight).reduce(0, +), askLimit)
        }
        askDetailHeight = detailHeight
        let wanted = chrome + header + minimumUsage + moreRoom + askHeight + agentHeight
        let listIsCut = agentHeight < naturalAgents || (wanted > cap && agentHeight > Self.rowHeight)
        let moreHeight = compact?.agentsMoreHeight ?? (listIsCut ? Self.sectionHeight : 0)
        var excess = max(0, wanted + moreHeight - cap)
        let agentReduction = min(excess, max(0, agentHeight - Self.rowHeight))
        agentHeight -= agentReduction
        excess -= agentReduction
        askHeight -= min(excess, askHeight - minimumAsks)
        // A scroll viewport ends after a whole card, including its open detail.
        var wholeAsks: CGFloat = 0
        for row in asks {
            let height = cardHeight(row)
            if wholeAsks + height > askHeight { break }
            wholeAsks += height
        }
        askHeight = asks.isEmpty ? 0 : max(minimumAsks, wholeAsks)
        // The agents viewport also ends after a whole row, so the last
        // worker in view is never cut through its text.
        if naturalAgents > agentHeight {
            let rows = Self.agentRowHeights(store: store, earlier: earlier)
            agentHeight = max(Self.rowHeight, Self.wholeRows(rows, within: agentHeight + earlier) - earlier)
        }
        agentsHeight = agentHeight
        agentsMoreHeight = moreHeight
        agentsBelow = moreHeight > 0 ? Self.rowsBelow(agentHeight + earlier, store: store, earlier: earlier) : []
        asksHeight = askHeight
        let fixed = chrome + agentHeight + moreHeight + asksHeight
        let room = cap - fixed - header - moreRoom
        let candidates = store.editingProviders
            ? Array(repeating: Self.rowHeight, count: rows)
            : usageHeights
        var used: CGFloat = 0
        var capacity = 0
        for height in candidates.prefix(4) {
            if used + height > room { break }
            used += height
            capacity += 1
        }
        capacity = max(1, capacity)
        usageLimit = capacity
        let heights = store.editingProviders
            ? CGFloat(min(rows, capacity)) * Self.rowHeight
            : usageHeights.prefix(capacity).reduce(CGFloat.zero, +)
        let overflow = rows > capacity ? Self.sectionHeight : 0
        let emptyUsageHeight: CGFloat = store.editingProviders ? Self.rowHeight : 0
        let usageContentHeight = rows == 0 ? emptyUsageHeight : max(Self.rowHeight, heights)
        totalHeight = fixed + header + usageContentHeight + overflow
    }

    /// The agents list's rows top to bottom as the scroll view stacks
    /// them: each agent and its open members, the Earlier disclosure, then
    /// the earlier agents while they are shown.
    static func agentRowHeights(store: PanelStore, earlier: CGFloat) -> [CGFloat] {
        agentRows(store: store, earlier: earlier).map(\.height)
    }

    private static func agentRows(store: PanelStore, earlier: CGFloat) -> [(row: SessionRow?, height: CGFloat)] {
        func rows(_ agents: [PanelAgent]) -> [(row: SessionRow?, height: CGFloat)] {
            agents.flatMap { agent in
                let members = store.expandedAgentGroups.contains(agent.id) ? agent.members : []
                return [(agent.row, rowHeight)] + members.map { ($0, memberHeight) }
            }
        }
        return rows(store.currentPanelAgents) + (earlier > 0 ? [(nil, earlier)] : [])
            + (store.earlierExpanded ? rows(store.earlierPanelAgents) : [])
    }

    private static func rowsBelow(_ height: CGFloat, store: PanelStore, earlier: CGFloat) -> [SessionRow] {
        var bottom: CGFloat = 0
        return agentRows(store: store, earlier: earlier).compactMap { entry in
            bottom += entry.height
            return bottom > height + 0.5 ? entry.row : nil
        }
    }

    /// "15 more · 9 working": how many agents are out of view, and what of
    /// them a person would want to know.
    static func moreText(_ rows: [SessionRow]) -> String {
        let failed = rows.filter { $0.activity == .failed }.count
        let working = rows.filter { $0.activity == .working }.count
        return ["\(rows.count) more", failed > 0 ? "\(failed) failed" : nil, working > 0 ? "\(working) working" : nil]
            .compactMap(\.self).joined(separator: " · ")
    }

    static func wholeRows(_ rows: [CGFloat], within height: CGFloat) -> CGFloat {
        var used: CGFloat = 0
        for row in rows {
            if used + row > height + 0.5 { break }
            used += row
        }
        return used
    }

    /// Stale ages occupy the reset slot. Only recovery messages and actions add height.
    static func usageHeight(_ usage: CoreProviderUsage, connected: Bool = true,
                            now: Double = Date.now.timeIntervalSince1970) -> CGFloat {
        if UsageGaugeRow.isSignedOutRow(usage, now: now) { return UsageGaugeRow.signedOutRowHeight }
        let additional = UsageGaugeRow.panelAdditionalHeight(usage)
        if usage.signsInWithOneClick { return 66 + additional }
        if usage.availability == "not_found" { return UsageGaugeRow.compactRowHeight }
        let action = usage.action?.isEmpty == false
        // Custom recovery messages keep two lines. Their full text is in the tooltip.
        if action || usage.availability == "failing" {
            return (usage.statusText == nil ? 66 : 96) + additional
        }
        // A provider with no quota source draws "No quota source" under its
        // name even when the daemon sends no status text (UsageGaugeRow).
        let saysStatus = usage.statusText != nil || !usage.quotaSource
        let statusRoom: CGFloat = saysStatus ? 32 : 0
        return UsageGaugeRow.compactRowHeight + additional + statusRoom
    }
}

struct PanelAgentsSection: View {
    @Bindable var store: PanelStore
    let composition: PanelComposition

    private var hasEarlier: Bool { !store.earlierPanelAgents.isEmpty || store.hiddenCount > 0 }

    var body: some View {
        VStack(spacing: 0) {
            if composition.showsAgentHeading { panelSectionTitle(SurfaceWords.agents, trailing: store.findSummary) }
            ScrollViewReader { proxy in
                SnapshotScrollView {
                    VStack(spacing: 0) {
                        if store.showsEmptyAgentsLine {
                            HStack(spacing: JRBarTokens.Space.sm) {
                                if let summary = store.findSummary {
                                    Text("No matching agents")
                                    Spacer(minLength: JRBarTokens.Space.sm)
                                    Text(summary).truncationMode(.middle)
                                } else {
                                    Button("Connect a Provider…") { store.openSettings(page: .agents) }
                                        .buttonStyle(.plain).font(JRBarTokens.TypeStyle.body.font)
                                        .foregroundStyle(JRBarTokens.Ink.accent)
                                }
                            }
                            .font(JRBarTokens.TypeStyle.caption.font)
                            .foregroundStyle(JRBarTokens.Ink.secondary).lineLimit(1)
                            .frame(maxWidth: .infinity, minHeight: PanelComposition.sectionHeight, alignment: .leading)
                            .padding(.horizontal, JRBarTokens.Space.md)
                        }
                        agentRows(store.currentPanelAgents)
                        if hasEarlier { earlierDisclosure.id(PanelStore.earlierSelectionID) }
                        if store.earlierExpanded {
                            agentRows(store.earlierPanelAgents)
                        }
                    }
                }
                .frame(height: composition.agentsHeight + (hasEarlier ? PanelComposition.sectionHeight : 0))
                .onChange(of: store.selectedID) { _, selected in
                    if let selected { proxy.scrollTo(selected, anchor: .center) }
                }
            }
            if composition.agentsMoreHeight > 0 { moreAgents }
        }
        .animation(store.reduceMotion ? nil : JRBarTokens.Motion.panelEntrance.animation, value: store.earlierExpanded)
    }

    private func agentRows(_ agents: [PanelAgent]) -> some View {
        let rowsOnScreen = Int(CGFloat(store.screenHeight) / PanelComposition.rowHeight) + 1
        return ForEach(Array(agents.enumerated()), id: \.element.id) { index, agent in
            // Closing Earlier pulls a scrolled list back to its end faster
            // than rows can follow, so the last ones are always there.
            PanelAgentPlace(agent: agent, store: store, opensInView: index < rowsOnScreen,
                            isNearEnd: index >= agents.count - rowsOnScreen).id(agent.id)
        }
    }

    /// Says how many agents are out of view; a click makes the list as tall
    /// as the screen allows, and a second one puts it back.
    private var moreAgents: some View {
        let below = composition.agentsBelow
        let grown = store.agentsGrown
        return Button { store.agentsGrown.toggle() } label: {
            HStack(spacing: JRBarTokens.Space.sm) {
                Label(grown ? "Show fewer" : PanelComposition.moreText(below),
                      systemImage: grown ? "chevron.up" : "chevron.down")
                Spacer(minLength: 0)
                if grown, !below.isEmpty { Text("\(below.count) more below") }
            }
            .monospacedDigit()
            .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary)
            .padding(.horizontal, JRBarTokens.Space.md).frame(height: PanelComposition.sectionHeight)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityHint(grown ? "Makes the list shorter" : "Shows more of the list")
    }

    private var earlierDisclosure: some View {
        HStack {
            Button {
                store.earlierExpanded.toggle()
            } label: {
                Label("Earlier · \(store.earlierPanelAgents.count + store.hiddenCount)",
                      systemImage: store.earlierExpanded ? "chevron.down" : "chevron.right")
            }
            .buttonStyle(.plain)
            Spacer()
            if store.earlierExpanded && store.hiddenCount > 0 {
                Button(SurfaceWords.history + "…") { store.openHistory() }.buttonStyle(.plain)
            }
        }
        .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary)
        .padding(.horizontal, JRBarTokens.Space.md).frame(height: PanelComposition.sectionHeight)
        .background(store.selectedID == PanelStore.earlierSelectionID ? JRBarTokens.Ink.accentSoft : .clear)
    }
}

/// One agent's place in the list. A long list costs as much as the part of it
/// a person can reach: a plain row more than one view away is an empty space of
/// the same height. Everything else is always built: agents with sub-agents,
/// whose height depends on their text, agents whose dot breathes, because a new
/// dot would be out of step with the others, the last rows, and every row while
/// VoiceOver or Switch Control uses the list or a picture is taken of it.
private struct PanelAgentPlace: View {
    let agent: PanelAgent
    let store: PanelStore
    let isNearEnd: Bool
    @ViewState private var inReach: Bool
    @Environment(\.accessibilityVoiceOverEnabled) private var voiceOver
    @Environment(\.accessibilitySwitchControlEnabled) private var switchControl
    @Environment(\.renderSnapshot) private var snapshot

    /// `opensInView`: whether a new row can be on screen before the list has
    /// said where it is, so the first picture is already whole.
    init(agent: PanelAgent, store: PanelStore, opensInView: Bool, isNearEnd: Bool) {
        self.agent = agent
        self.store = store
        self.isNearEnd = isNearEnd
        _inReach = ViewState(initialValue: opensInView)
    }

    private var built: Bool {
        inReach || isNearEnd || !agent.isOneRow || agent.row.panelState.breathDuration != nil
            || voiceOver || switchControl || snapshot
    }

    var body: some View {
        Group {
            if built {
                PanelAgentView(agent: agent, store: store)
            } else {
                Color.clear.frame(height: PanelComposition.rowHeight)
            }
        }
        .onGeometryChange(for: Bool.self) { place in
            guard let view = place.bounds(of: .scrollView) else { return true }
            return view.insetBy(dx: 0, dy: -view.height).intersects(CGRect(origin: .zero, size: place.size))
        } action: { inReach = $0 }
    }
}

struct PanelAgentView: View {
    let agent: PanelAgent
    @Bindable var store: PanelStore
    @ViewState private var hovering = false
    @ViewState private var contextFrame = CGRect.zero

    private var expanded: Binding<Bool> {
        Binding(get: { store.expandedAgentGroups.contains(agent.id) }, set: { value in
            if value { store.expandedAgentGroups.insert(agent.id) }
            else { store.expandedAgentGroups.remove(agent.id) }
        })
    }

    var body: some View {
        Group {
            if agent.unlinked {
                AgentGroupRow(provider: agent.row.style.id, name: agent.row.label, unlinked: true, expandable: false,
                              expanded: .constant(false), onOpen: { store.open(agent.row) }) { EmptyView() }
                .contextMenu { SessionContextMenu(row: agent.row, store: store, anchor: contextFrame) }
            } else if !agent.members.isEmpty || agent.workerCount > 0 {
                ClockedReadout(clock: store.readoutClock) { _ in
                    AgentGroupRow(provider: agent.row.style.id, name: agent.row.label,
                                  project: agent.row.distinctFolder, subtitle: groupSubtitle,
                                  elapsed: agent.row.elapsedText(now: store.now), state: agent.row.panelState,
                                  stateLabel: agent.row.dotLabel,
                                  memberMarks: agent.otherProviders, expandable: !agent.members.isEmpty, expanded: expanded,
                                  onOpen: { store.open(agent.row) }) {
                        ForEach(Array(agent.members.enumerated()), id: \.element.id) { index, member in
                            Button { store.open(member) } label: {
                                AgentMemberRow(provider: member.style.id, name: member.label, role: memberRole(member),
                                               elapsed: member.elapsedText(now: store.now), state: member.panelState,
                                               stateLabel: member.dotLabel, isLast: index == agent.members.count - 1)
                            }
                            .buttonStyle(.plain)
                            .background(store.selectedID == member.id ? JRBarTokens.Ink.accentSoft : .clear,
                                        in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.control))
                        }
                    }
                }
                .contextMenu { SessionContextMenu(row: agent.row, store: store, anchor: contextFrame) }
            } else {
                Button { store.open(agent.row) } label: {
                    HStack(spacing: JRBarTokens.Space.sm) {
                        ProviderLogoTile(provider: agent.row.style.id, accent: agent.row.style.accent, dim: agent.unlinked)
                        VStack(alignment: .leading, spacing: 0) {
                            HStack(spacing: JRBarTokens.Space.xs) {
                                Text(agent.row.label).font(JRBarTokens.TypeStyle.headline.font).lineLimit(1)
                                if agent.row.activity == .done, store.unseenCompletionIDs.contains(agent.row.id) {
                                    UnseenDot().help("Finished since you last looked")
                                }
                            }
                            if agent.unlinked {
                                captionText("No parent found · no share of the strip", warning: false)
                            } else {
                                ClockedReadout(clock: store.readoutClock) { now in
                                    if let caption = agent.row.caption(now: now, feedQuiet: store.quietFeedText(for: agent.row)) {
                                        captionText(caption.text, warning: caption.warning)
                                    }
                                }
                            }
                        }
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .overlay(alignment: .bottom) {
                            if let fraction = agent.row.contextBarFraction {
                                ContextHairline(fraction: fraction, accent: agent.row.style.accent).offset(y: 5)
                            }
                        }
                        if !agent.row.activity.isClearable && !agent.row.isRemote {
                            DoneBell(watched: store.isWatchedForDone(agent.row), revealed: hovering || store.selectedID == agent.id) {
                                store.toggleDoneWatch(agent.row)
                            }
                        }
                        if agent.row.activity == .done || agent.row.activity == .failed {
                            Text(agent.row.activity.word).font(JRBarTokens.TypeStyle.caption.font)
                                .foregroundStyle(agent.row.activity == .failed ? JRBarTokens.Ink.failureText : JRBarTokens.Ink.doneText)
                        }
                        ClockedReadout(clock: store.readoutClock) { now in
                            if let elapsed = agent.row.elapsedText(now: now) {
                                Text(elapsed).font(JRBarTokens.TypeStyle.callout.font).monospacedDigit()
                                    .foregroundStyle(agent.row.quiet ? AnyShapeStyle(SessionRow.warningTint)
                                                                     : AnyShapeStyle(JRBarTokens.Ink.secondary))
                            }
                        }
                        StateDot(agent.row.panelState, label: agent.row.dotLabel)
                    }
                    .padding(.horizontal, JRBarTokens.Space.md)
                    .frame(height: PanelComposition.rowHeight)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .opacity(agent.unlinked ? 0.55 : 1)
                .contextMenu { SessionContextMenu(row: agent.row, store: store, anchor: contextFrame) }
            }
        }
        .background(store.selectedID == agent.row.id ? JRBarTokens.Ink.accentSoft : .clear,
                    in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.control))
        .animation(store.reduceMotion ? nil : JRBarTokens.Motion.panelEntrance.animation, value: store.expandedAgentGroups.contains(agent.id))
        .help(agent.row.help(now: store.now) ?? "")
        .accessibilityValue(agent.row.observedFacts ?? "")
        .onHover { hovering = $0 }
        .onGeometryChange(for: CGRect.self) { $0.frame(in: .global) } action: { contextFrame = $0 }
    }

    /// The group's second line: its sub-agents, then the agent's own caption
    /// (its folder is already beside the title).
    private var groupSubtitle: String {
        let caption = agent.row.caption(now: store.now, feedQuiet: store.quietFeedText(for: agent.row))
        guard let caption, caption.text != agent.row.distinctFolder else { return agent.subAgentLine }
        return "\(agent.subAgentLine) · \(caption.text)"
    }

    /// What a sub-agent is doing, else its state. The row itself says Done or Failed.
    private func memberRole(_ member: SessionRow) -> String? {
        let caption = member.caption(now: store.now, feedQuiet: store.quietFeedText(for: member))
        if let caption, caption.text != member.distinctFolder { return caption.text }
        return [.done, .failed].contains(member.activity) ? nil : member.dotLabel
    }

    private func captionText(_ text: String, warning: Bool) -> some View {
        Text(text).font(JRBarTokens.TypeStyle.caption.font)
            .foregroundStyle(warning ? AnyShapeStyle(SessionRow.warningTint) : AnyShapeStyle(JRBarTokens.Ink.secondary))
            .lineLimit(1).truncationMode(.tail)
    }
}

struct PanelProviderSection: View {
    @Bindable var store: PanelStore
    let composition: PanelComposition
    @ViewState private var draggedProvider: String?
    @ViewState private var editPage = 0

    var body: some View {
        VStack(spacing: 0) {
            HStack(spacing: JRBarTokens.Space.sm) {
                if store.panelUsage.isEmpty && !store.editingProviders {
                    Text("No usage readings").font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary)
                } else { SectionHeader("Usage") }
                if !store.editingProviders, !store.panelUsage.isEmpty, let updated = store.usageUpdatedText {
                    Text(updated).font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.tertiary)
                        .lineLimit(1).monospacedDigit()
                }
                Spacer()
                if !store.editingProviders && store.isLive {
                    Button { store.refreshAllUsage() } label: {
                        Image(systemName: "arrow.clockwise").font(JRBarTokens.TypeStyle.caption.font)
                    }
                    .buttonStyle(.plain).foregroundStyle(JRBarTokens.Ink.secondary)
                    .help("Refresh usage (⌘R)").accessibilityLabel("Refresh usage")
                }
                Button(store.editingProviders ? "Done" : "Providers…") { store.editingProviders.toggle(); editPage = 0 }
                    .buttonStyle(.plain).font(JRBarTokens.TypeStyle.caption.font)
                    .help("Choose which providers show here")
            }
            .padding(.horizontal, JRBarTokens.Space.md).frame(height: PanelComposition.sectionHeight)
            if store.editingProviders { editor }
            else {
                ForEach(Array(store.panelUsage.prefix(composition.usageLimit)), id: \.identity) { usage in
                    ClockedReadout(clock: store.readoutClock) { now in
                        VStack(alignment: .leading, spacing: 0) {
                            gauge(usage)
                            if let health = store.localProviderHealth(usage, at: now.timeIntervalSince1970) {
                                Text(health).font(JRBarTokens.TypeStyle.caption.font)
                                    .foregroundStyle(JRBarTokens.Ink.failureText).lineLimit(1).truncationMode(.tail)
                                    .padding(.horizontal, JRBarTokens.Space.md)
                                    .accessibilityLabel(health)
                            }
                        }
                    }
                        .frame(height: PanelComposition.usageHeight(usage, connected: store.isLive, now: store.now.timeIntervalSince1970) +
                            (store.localProviderHealth(usage, at: store.now.timeIntervalSince1970) == nil ? 0 : JRBarTokens.Space.xl))
                }
                let more = store.panelUsage.count - composition.usageLimit
                if more > 0 {
                    Button("+\(more) more") { store.openUsageCenter() }
                        .buttonStyle(.plain).font(JRBarTokens.TypeStyle.caption.font)
                        .frame(maxWidth: .infinity, minHeight: PanelComposition.sectionHeight)
                }
            }
        }
        .popover(isPresented: WindowPresenter.presentation(store.popoverBinding(
            get: { store.accountToName != nil }, set: { if !$0 { store.accountToName = nil } }))) { accountEditor }
    }


    private var accountEditor: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.md) {
            TextField("Account name", text: $store.accountName)
            if let error = store.accountNameError { Text(error).foregroundStyle(Tone.failure.textColor) }
            HStack {
                Button("Cancel") { store.accountToName = nil }
                Spacer()
                Button("Save") { saveAccountName() }
                    .disabled(store.savingAccountName || store.accountName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || store.accountName.count > 128)
            }
        }
        .padding(JRBarTokens.Space.lg)
        .frame(width: 280)
    }

    private func saveAccountName() {
        guard let account = store.accountToName else { return }
        let requestedName = store.accountName
        store.savingAccountName = true
        _ = Task { @MainActor in
            defer { store.savingAccountName = false }
            do {
                _ = try await store.core.setProviderOptions(account.id, options: ["label": requestedName], instance: account.instance ?? "default")
                await store.providerList.refresh()
                store.refreshAllUsage()
                if store.accountToName?.identity == account.identity { store.accountToName = nil }
            } catch {
                let message = MonitorWords.reason(error)
                if store.accountToName?.identity == account.identity { store.accountNameError = message }
                else { store.show(toast: message) }
            }
        }
    }

    func gauge(_ usage: CoreProviderUsage) -> UsageGaugeRow {
        let style = ProviderStyle.style(for: usage.id, document: store.settingsDocument)
        let retry: (() -> Void)? = usage.availability == "failing" && !(["Retry", "Retry later"].contains(usage.action ?? ""))
            ? { store.retryPanelUsage(usage) } : nil
        let peers = store.panelUsage.filter { $0.id == usage.id }
        let account = usage.instanceLabel ?? "Account \((peers.firstIndex(where: { $0.identity == usage.identity }) ?? 0) + 1)"
        let providerName = ProviderPalette.displayName(for: usage.id)
        let name = peers.count > 1 ? providerName + " · " + account : providerName
        return UsageGaugeRow(provider: usage, name: name, now: store.now.timeIntervalSince1970,
                             connected: store.isLive, accent: style.accent, style: .panel,
                             windowNames: store.panelWindowNames, snapshotReceivedAt: store.usageSnapshotReceivedAt, suppressDisconnectedStatus: true,
                             forecasts: Dictionary(usage.windows.map { window in
                                 (window.id, UsageCenterStore.forecast(for: usage, window: window, core: store.core, now: store.now))
                             }, uniquingKeysWith: { first, _ in first }),
                             onOpen: { store.openUsageCenter(provider: usage.identity) },
                             onAction: { store.panelUsageAction(usage) }, onRetry: retry,
                             signInHelp: FixSignInButton.help(for: usage.id),
                             onEditAccount: peers.count > 1 ? {
                                 store.accountName = usage.instanceLabel ?? ""
                                 store.accountNameError = nil
                                 store.accountToName = usage
                             } : nil)
    }

    private var editor: some View {
        VStack(spacing: 0) {
            HStack {
                Spacer()
                Text("Menu bar").frame(width: 58)
                Text(SurfaceWords.panel).frame(width: 48)
            }
            .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary)
            .padding(.horizontal, JRBarTokens.Space.md).frame(height: 20)
            let providers = store.panelEditProviders
            let start = min(editPage * composition.usageLimit, max(0, providers.count - 1))
            ForEach(Array(providers.dropFirst(start).prefix(composition.usageLimit)), id: \.identity) { row in
                let name = row.label == row.id ? ProviderPalette.displayName(for: row.id) : row.label
                HStack(spacing: JRBarTokens.Space.sm) {
                    Image(systemName: "line.3.horizontal").foregroundStyle(JRBarTokens.Ink.tertiary)
                        .help("Drag to reorder providers")
                        .onDrag { draggedProvider = row.id; return NSItemProvider(object: row.id as NSString) }
                        .accessibilityLabel("Reorder \(name)")
                    ProviderLogoTile(provider: row.id, dim: !row.enabled)
                    VStack(alignment: .leading, spacing: 0) {
                        Text(name).font(JRBarTokens.TypeStyle.headline.font).lineLimit(1)
                        if !row.enabled {
                            Text("Watching is off in \(SettingsPageNames.path(SettingsPageNames.agents))").font(JRBarTokens.TypeStyle.caption.font)
                                .foregroundStyle(JRBarTokens.Ink.secondary).lineLimit(2)
                                .fixedSize(horizontal: false, vertical: true)
                        }
                    }
                    Spacer(minLength: 0)
                    eye(store.providerList.showsInMenuBar(row.id), label: "\(name) in menu bar", width: 58) {
                        try? await store.providerList.setMenuBarVisible(row.id, !store.providerList.showsInMenuBar(row.id))
                    }
                    eye(store.providerList.showsInPanel(row), label: "\(name) in panel", width: 48) {
                        try? await store.providerList.setPanelVisible(row, !store.providerList.showsInPanel(row))
                    }
                }
                .padding(.horizontal, JRBarTokens.Space.md).frame(height: PanelComposition.rowHeight)
                .disabled(!row.enabled || store.providerList.busy.contains(row.identity) || store.providerList.writingPresentation)
                .onDrop(of: [UTType.text], isTargeted: nil) { _ in
                    guard let source = draggedProvider else { return false }
                    draggedProvider = nil
                    Task { await store.movePanelProvider(source, before: row.id) }
                    return true
                }
                .contextMenu {
                    Button("Move up") { _ = Task { await store.shiftPanelProvider(row, by: -1) } }
                    Button("Move down") { _ = Task { await store.shiftPanelProvider(row, by: 1) } }
                }
                .accessibilityAction(named: "Move up") { _ = Task { await store.shiftPanelProvider(row, by: -1) } }
                .accessibilityAction(named: "Move down") { _ = Task { await store.shiftPanelProvider(row, by: 1) } }
            }
            if providers.isEmpty {
                Button("Add providers…") { store.openSettings(page: .agents) }
                    .frame(height: PanelComposition.rowHeight)
            }
            if providers.count > composition.usageLimit {
                Button(start + composition.usageLimit < providers.count ? "+\(providers.count - start - composition.usageLimit) more" : "Back to first") {
                    editPage = start + composition.usageLimit < providers.count ? editPage + 1 : 0
                }
                .buttonStyle(.plain).font(JRBarTokens.TypeStyle.caption.font)
                .frame(height: PanelComposition.sectionHeight)
            }
        }
    }

    private func eye(_ visible: Bool, label: String, width: CGFloat, action: @escaping @MainActor () async -> Void) -> some View {
        Button { _ = Task { await action() } } label: {
            Image(systemName: visible ? "eye" : "eye.slash").foregroundStyle(visible ? JRBarTokens.Ink.accent : JRBarTokens.Ink.tertiary)
                .frame(width: width)
        }
        .buttonStyle(.plain).accessibilityLabel(label).accessibilityValue(visible ? "Shown" : "Hidden")
    }
}

struct PanelActionsFooter: View {
    @Bindable var store: PanelStore

    var body: some View {
        controls
        .font(JRBarTokens.TypeStyle.callout.font)
        .foregroundStyle(JRBarTokens.Ink.label)
        .buttonStyle(PanelFooterButtonStyle())
        .controlSize(.small)
        .frame(height: PanelComposition.footerHeight)
        .padding(.horizontal, JRBarTokens.Space.md)
    }

    private var controls: some View {
        HStack(spacing: JRBarTokens.Space.xs) {
            Button { store.openUsageCenter() } label: {
                Text(SurfaceWords.usageCenter)
            }
            .fixedSize().help("\(SurfaceWords.usageCenter) (⌘U)").accessibilityLabel(SurfaceWords.usageCenter)
            Spacer(minLength: JRBarTokens.Space.xs)
            HStack(spacing: JRBarTokens.Space.xs) {
                Menu {
                    QuietMenuItems(store: store)
                } label: {
                    Label("Quiet", systemImage: store.quiet == nil ? "moon" : "moon.fill")
                        .foregroundStyle(store.quiet == nil ? JRBarTokens.Ink.label : Color.accentColor)
                }
                .menuStyle(.button).menuIndicator(.hidden)
                .help(store.quietLabel ?? "Quiet")
                .accessibilityLabel("Quiet").accessibilityValue(store.quietLabel ?? "Off")
                if let countdown = store.undoCountdown {
                    Button("Undo \(countdown)") { store.undoClear() }
                        .monospacedDigit().fixedSize()
                        .keyboardShortcut("z", modifiers: .command)
                        .help("Undo clear (⌘Z)").accessibilityLabel("Undo clear, \(countdown) remaining")
                } else if store.completedCount > 0 {
                    Button { store.clearCompleted() } label: { Label("Clear", systemImage: "checkmark.circle") }
                        .help("Clear finished").accessibilityLabel("Clear finished")
                }
                Button { store.openSettings() } label: { Image(systemName: "gearshape") }
                    .help("\(SurfaceWords.settings)… (⌘,)").accessibilityLabel(SurfaceWords.settings)
                Menu { PanelMoreMenuItems(store: store, onBrightness: { store.devicesShown = true }) } label: { Image(systemName: "ellipsis") }
                    .menuStyle(.button).menuOrder(.fixed).menuIndicator(.hidden).help("More…").accessibilityLabel("More")
                    .popover(isPresented: WindowPresenter.presentation(store.popoverBinding(
                        get: { store.devicesShown }, set: { store.devicesShown = $0 }))) {
                        PanelDevicesRow(store: store)
                            .frame(width: PanelComposition.width - JRBarTokens.Space.xl)
                            .padding(.vertical, JRBarTokens.Space.sm)
                    }
            }
            .fixedSize()
        }
    }

}

struct PanelTitleBar: View {
    @Bindable var store: PanelStore
    var body: some View {
        HStack(spacing: JRBarTokens.Space.sm) {
            VStack(alignment: .leading, spacing: 0) {
                Text("JR-Bar").font(JRBarTokens.TypeStyle.headline.font)
                ClockedReadout(clock: store.readoutClock) { _ in
                    if let detail = store.titleDetail {
                        Text(detail).font(JRBarTokens.TypeStyle.callout.font)
                    }
                }
                .foregroundStyle(JRBarTokens.Ink.secondary).lineLimit(1)
            }
            Spacer(minLength: 0)
            if let hold = store.awakeHold {
                Button { store.openKeepAwakeSettings() } label: {
                    AwakeMark(symbol: hold.symbol, steam: store.awakeSteam, ink: JRBarTokens.Ink.label)
                        .font(JRBarTokens.TypeStyle.caption.font)
                }
                .buttonStyle(.plain).help(hold.text).accessibilityLabel(hold.text)
                .contextMenu { KeepAwakeMenuItems() }
            }
            if let quiet = store.quietLabel {
                Image(systemName: "moon.zzz.fill").font(JRBarTokens.TypeStyle.caption.font)
                    .foregroundStyle(JRBarTokens.Ink.secondary).help(quiet).accessibilityLabel("Quiet: \(quiet)")
            }
        }
        .padding(.horizontal, JRBarTokens.Space.md).frame(height: PanelComposition.rowHeight)
    }
}

private struct PanelFooterButtonStyle: ButtonStyle {
    @Environment(\.isEnabled) private var isEnabled
    @ViewState private var hovering = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .padding(.horizontal, JRBarTokens.Space.xs)
            .frame(minWidth: JRBarTokens.Space.xxl, minHeight: JRBarTokens.Space.xxl)
            .background {
                RoundedRectangle(cornerRadius: JRBarTokens.Radius.control)
                    .fill(isEnabled && (hovering || configuration.isPressed) ? JRBarTokens.Ink.hover : .clear)
            }
            .contentShape(RoundedRectangle(cornerRadius: JRBarTokens.Radius.control))
            .opacity(isEnabled ? 1 : 0.4)
            .onHover { hovering = $0 }
    }
}

@MainActor
func panelSectionTitle(_ title: String, trailing: String? = nil) -> some View {
    HStack {
        SectionHeader(title)
        Spacer()
        if let trailing {
            Text(trailing).font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary).lineLimit(1)
        }
    }.padding(.horizontal, JRBarTokens.Space.md).frame(height: PanelComposition.sectionHeight)
}

/// The awake hold's glyph: the cup steams while it holds, and only the
/// steam thins as a countdown runs out. Any other mark (the battery, the
/// closed lid) is drawn as it is.
struct AwakeMark<Ink: ShapeStyle>: View {
    let symbol: String
    let steam: KeepAwakeSteam
    let ink: Ink

    var body: some View {
        if symbol == KeepAwakeSteam.none.symbol, steam != .none {
            Image(systemName: steam.symbol)
                .symbolRenderingMode(.palette)
                .foregroundStyle(ink, ink.opacity(steam.opacity))
        } else {
            Image(systemName: symbol).foregroundStyle(ink)
        }
    }
}

/// The footer's Quiet menu. Turning quiet off is the first thing to click
/// while it is on.
struct QuietMenuItems: View {
    @Bindable var store: PanelStore

    var body: some View {
        if store.quiet != nil {
            ForEach(store.quietStatus, id: \.self) { Text($0) }
            if store.quietIsOurs { Button("Turn off quiet") { store.endQuiet() } }
            Divider()
        }
        Button("1 hour") { store.quietFor(seconds: 60 * 60) }
        Button("Until tomorrow") {
            store.quietFor(seconds: PanelStore.secondsUntilTomorrowMorning(from: store.now))
        }
        focusEnds
        Button("Until I turn it off") { store.quietFor(seconds: -1) }
        Divider()
        Toggle("Keep lights on", isOn: Binding(
            get: { store.quietMode == "mute" },
            set: { store.quietMode = $0 ? "mute" : "dark" }
        ))
    }

    @ViewBuilder private var focusEnds: some View {
        switch store.focusChoices {
        case .unknown:
            EmptyView()
        case .named(let focuses):
            Menu("Until a Focus ends") {
                ForEach(focuses, id: \.id) { focus in
                    Button("Until \(focus.name ?? "Focus") ends") { store.quietUntilFocusEnds(focus.id) }
                }
            }
        case .namesOff, .namesBlocked:
            if store.focusIsReadable() {
                Button("Until Focus ends") { store.quietUntilFocusEnds("any") }
            }
            Button(store.focusChoices == .namesOff
                ? "To choose a Focus by name, turn on Named Focus rules…"
                : "To choose a Focus by name, give JR-Bar Full Disk Access…") { store.allowFocusNames() }
        }
    }
}
