import JRBarUI
import Charts
import JRBarCore
import SwiftUI

/// The History window: an away banner, a filter bar, and the rows grouped
/// by day with a monospaced elapsed column — each row able to open its
/// session's timeline in place — and, one tab over, the daemon's event
/// journal (Event Replay's list, now filterable and clickable).
struct HistoryView: View {
    @Bindable var store: HistoryStore

    var body: some View {
        Group {
            switch store.mode {
            case .activity: activity
            case .events: EventLogView(store: store)
            case .review, .outcomes:
                OutcomeHistory(core: store.core, review: store.mode == .review)
                    .id(store.mode)
            }
        }
        .frame(minWidth: 560, minHeight: 360)
        .jrbarType(.body)
        .toolbar {
            ToolbarItem(placement: .principal) {
                Picker("View", selection: $store.mode) {
                    ForEach(HistoryStore.Mode.allCases) { Text($0 == .activity ? "Sessions" : $0.rawValue).tag($0) }
                }
                .pickerStyle(.segmented)
                .help("Browse sessions and events, say which finished sessions you kept, or see the totals")
            }
        }
    }

    private var undoTitle: String {
        if store.pendingAction == .undo { return "Undoing…" }
        return store.undoRemaining.map { "Undo (\($0))" } ?? "Undo"
    }

    @ViewBuilder
    private var activity: some View {
        VStack(spacing: 0) {
            if let away = store.away {
                AwayBanner(summary: away, store: store)
            }
            HistoryFilterBar(store: store)
            if let error = store.error, !store.rows.isEmpty {
                // A failed refresh keeps the stale rows and says so in one
                // line, rather than only in the empty state nobody sees.
                WindowNoticeRow(symbol: "exclamationmark.triangle.fill", tint: Tone.failure.color, text: error) {
                    Button("Retry") { store.reload() }
                        .buttonStyle(.link)
                }
                .padding(.horizontal, 12)
                .padding(.bottom, 6)
            }
            if let notice = store.notice {
                // Resume's or Open's outcome, in the background service's words.
                WindowNoticeRow(symbol: notice.isError ? "exclamationmark.triangle.fill" : "arrow.uturn.forward.circle.fill",
                                tint: notice.isError ? Tone.failure.color : .accentColor, text: notice.text)
                    .padding(.horizontal, 12)
                    .padding(.bottom, 6)
                    .transition(.opacity)
            }
            Divider()
            if store.rows.isEmpty {
                HistoryEmptyState(store: store)
            } else if store.filtered.isEmpty {
                VStack(spacing: 0) {
                    WindowEmptyState(symbol: "magnifyingglass", title: "Nothing matches",
                                     text: "No row fits this search and these filters.",
                                     actionTitle: "Clear search", action: { store.clearFilter() })
                        .frame(maxHeight: 260)
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollViewReader { proxy in
                    SnapshotScrollView {
                        LazyVStack(alignment: .leading, spacing: 0, pinnedViews: [.sectionHeaders]) {
                            ForEach(store.days) { day in
                                Section {
                                    ForEach(Array(day.rows.enumerated()), id: \.element.id) { index, row in
                                        HistoryRowView(row: row, folded: day.folded[row.id] ?? [], store: store,
                                                       isLast: index == day.rows.count - 1)
                                    }
                                } header: {
                                    DayHeader(title: day.title, count: day.rows.count)
                                }
                            }
                        }
                        .padding(.bottom, 12)
                    }
                    // ↑/↓ and a palette hit move the selection; the list
                    // follows it instead of leaving it below the fold.
                    .onChange(of: store.selectedID) {
                        guard let id = store.selectedID else { return }
                        proxy.scrollTo(id)
                    }
                }
            }
        }
        .toolbar {
            ToolbarItem(placement: .primaryAction) {
                Button {
                    store.undo()
                } label: {
                    Label(undoTitle, systemImage: "arrow.uturn.backward")
                        .labelStyle(.titleAndIcon)
                }
                .help(store.canUndo ? "Put the last cleared completions back" : "Nothing to undo")
                .disabled(!store.isLive || !store.canUndo || store.pendingAction != nil)
            }
            ToolbarItem(placement: .primaryAction) {
                Button {
                    store.clearCompleted()
                } label: {
                    Label(store.pendingAction == .clear ? "Clearing…" : "Clear completed", systemImage: "checkmark.circle")
                        .labelStyle(.titleAndIcon)
                }
                .help("Acknowledge every finished session (undo within 5 minutes)")
                .disabled(!store.isLive || store.completedCount == 0 || store.pendingAction != nil)
            }
            ToolbarItem(placement: .automatic) {
                Button {
                    store.reload()
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
                .help("Fetch the latest rows")
                .disabled(!store.isLive || store.loading)
            }
        }
    }
}

/// "While you were away": what happened since the last visit, as a
/// card across the top, with a way straight to the newest thing still
/// live.
struct AwayBanner: View {
    let summary: AwaySummary
    @Bindable var store: HistoryStore

    var body: some View {
        let gap = summary.gap?.gapLine()
        let since = "Since \(HistoryStore.clock(summary.since))"
        // Nothing but the gap happened: the banner is that one sentence.
        let alone = summary.sessions == 0 ? gap : nil
        StatusBanner(alone ?? summary.text, detail: alone == nil ? gap ?? since : nil) {
            if let first = summary.rows.first(where: { $0.kind == "asked" && store.isLiveSession($0.session) })
                ?? summary.rows.first(where: { store.isLiveSession($0.session) }) {
                Button("Open latest") { store.open(first) }
            }
        }
        .padding(.horizontal, JRBarTokens.Space.md).padding(.top, JRBarTokens.Space.md)
    }
}

struct HistoryFilterBar: View {
    @Bindable var store: HistoryStore
    /// The rhythm's day under the pointer: while there is one, the caption
    /// beside the strip reads it instead of the counts.
    @ViewState private var hoveredDay: HistoryRhythm.Day?

    private var today: Date { Calendar.current.startOfDay(for: store.now) }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .center, spacing: 12) {
                WindowSearchField(prompt: "Search sessions, details…",
                                  text: $store.filter.text)
                    .frame(maxWidth: 300)
                Spacer(minLength: 8)
                if let hoveredDay {
                    caption(hoveredDay.title, hoveredDay.detail)
                } else if let loadedAt = store.loadedAt {
                    caption("\(store.filtered.count) of \(store.rows.count)", freshness(loadedAt))
                }
                if HistoryRhythm.draws(store.rows, today: today) {
                    HistoryRhythm(store: store, today: today, hovered: $hoveredDay)
                        .frame(width: 190, height: 34)
                }
            }
            SnapshotScrollView(axes: .horizontal, showsIndicators: false) {
            HStack(spacing: 6) {
                if let day = store.filter.day {
                    // A day the Overview's heatmap or the rhythm sent here:
                    // one chip, and clicking it lets every day back in.
                    FilterChip(selected: true, accent: .accentColor) {
                        HStack(spacing: 4) {
                            Image(systemName: "calendar").jrbarType(.caption).fontWeight(.bold)
                            Text(HistoryDayParse.title(day))
                            Image(systemName: "xmark").jrbarType(.caption).fontWeight(.bold)
                        }
                    } action: { store.filter.day = nil }
                    .help("Showing one day. Click to show every day")
                }
                ForEach(store.providers, id: \.self) { provider in
                    let style = ProviderStyle.style(for: provider, document: store.document)
                    FilterChip(selected: store.filter.providers.contains(provider), accent: style.accent) {
                        HStack(spacing: 5) {
                            ProviderTile(style: style, size: 14)
                            Text(style.name)
                        }
                    } action: { store.toggleProvider(provider) }
                }
                if !store.providers.isEmpty, !store.kinds.isEmpty {
                    Rectangle().fill(.primary.opacity(0.12)).frame(width: 1, height: 14).padding(.horizontal, 2)
                }
                ForEach(store.kinds, id: \.self) { kind in
                    FilterChip(selected: store.filter.kinds.contains(kind), accent: HistoryKindStyle.color(kind)) {
                        HStack(spacing: 4) {
                            Image(systemName: HistoryKindStyle.symbol(kind)).jrbarType(.caption).fontWeight(.bold)
                            Text(HistoryKindStyle.word(kind))
                        }
                    } action: { store.toggleKind(kind) }
                }
                if !store.filter.isEmpty {
                    Button("Clear") { store.clearFilter() }.buttonStyle(.link).jrbarType(.caption)
                }
            }
            .padding(.vertical, 1)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .padding(.horizontal, 16)
        .padding(.top, 12)
        .padding(.bottom, 10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .clipped()
    }

    /// Two right-aligned lines beside the rhythm: the counts and their
    /// age, or the hovered day and what happened in it.
    private func caption(_ title: String, _ detail: String) -> some View {
        VStack(alignment: .trailing, spacing: 1) {
            Text(title)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption).fontWeight(.medium)
            Text(detail)
                .foregroundStyle(JRBarTokens.Ink.tertiary)
                .jrbarType(.caption)
        }
        .monospacedDigit()
    }

    private func freshness(_ loadedAt: Date) -> String {
        if store.loading { return "Refreshing…" }
        return "Updated \(UsageTime.ago(store.now.timeIntervalSince(loadedAt)))"
    }
}

/// Up to the last two weeks of History as one smooth line: how busy
/// each day was across the rows the chips let through, today a dot at
/// its end and a red dot on a day with a failure. It starts no earlier
/// than the oldest row History loaded, so a day it never read never
/// passes for a quiet one, and it waits for three days of rows before it
/// draws at all: a line through two points says nothing the day headers
/// do not. Hover a day to read it beside the strip; click it to show
/// only that day, and again to show every day.
struct HistoryRhythm: View {
    @Bindable var store: HistoryStore
    /// The start of today. The strip moves with the date, never with the
    /// window's one-second clock.
    let today: Date
    /// The day under the pointer, read out beside the strip.
    @Binding var hovered: Day?

    /// One day of the strip.
    struct Day: Identifiable, Equatable {
        let date: Date
        let rows: Int
        let failed: Int
        var id: Date { date }

        private static let titleFormat: DateFormatter = {
            let formatter = DateFormatter()
            formatter.setLocalizedDateFormatFromTemplate("EEE d MMM")
            return formatter
        }()

        /// "Tue 22 Sep".
        var title: String { Self.titleFormat.string(from: date) }

        /// "12 rows · 1 failed".
        var detail: String {
            let count = "\(rows) row\(rows == 1 ? "" : "s")"
            return failed > 0 ? "\(count) · \(failed) failed" : count
        }
    }

    static let span = 14
    /// The fewest days the strip draws.
    static let minimumDays = 3

    /// Rows per local day from the day of `loadedFrom` (the oldest row
    /// loaded) to today — at most `span` days — oldest first. Empty days
    /// inside that range count as zero, so a quiet weekend stays on the
    /// floor.
    static func days(_ rows: [CoreHistoryRow], loadedFrom: Date?, now: Date, span: Int = HistoryRhythm.span,
                     calendar: Calendar = .current) -> [Day] {
        let today = calendar.startOfDay(for: now)
        let back = min(span - 1, reach(from: loadedFrom, to: today, calendar: calendar))
        var counts: [Date: (rows: Int, failed: Int)] = [:]
        for row in rows {
            let day = calendar.startOfDay(for: row.date)
            var count = counts[day] ?? (0, 0)
            count.rows += 1
            if row.kind == "failed" { count.failed += 1 }
            counts[day] = count
        }
        return (0...back).reversed().compactMap { offset in
            guard let day = calendar.date(byAdding: .day, value: -offset, to: today) else { return nil }
            let count = counts[day] ?? (0, 0)
            return Day(date: day, rows: count.rows, failed: count.failed)
        }
    }

    /// Whole days from the oldest loaded row's day to today.
    private static func reach(from oldest: Date?, to today: Date, calendar: Calendar) -> Int {
        guard let oldest else { return 0 }
        let first = calendar.startOfDay(for: oldest)
        return max(0, calendar.dateComponents([.day], from: first, to: today).day ?? 0)
    }

    static func draws(_ rows: [CoreHistoryRow], today: Date, calendar: Calendar = .current) -> Bool {
        reach(from: rows.map(\.date).min(), to: calendar.startOfDay(for: today), calendar: calendar) >= minimumDays - 1
    }

    /// The rows the chips let through, whatever day is picked: the strip
    /// is the map the day filter is chosen from.
    private var days: [Day] {
        var filter = store.filter
        filter.day = nil
        filter.text = ""
        return Self.days(filter.apply(store.rows), loadedFrom: store.rows.map(\.date).min(), now: today)
    }

    /// The day whose point is nearest `date`: the points sit at each
    /// day's start, so the pointer snaps to the closer of two.
    static func nearestDay(_ date: Date) -> Date {
        Calendar.current.startOfDay(for: date.addingTimeInterval(12 * 3600))
    }

    /// First day to today, edge to edge.
    static func span(_ days: [Day]) -> ClosedRange<Date> {
        let first = days.first?.date ?? Date()
        return first...max(first, days.last?.date ?? first)
    }

    private static func day(at location: CGPoint, in days: [Day], proxy: ChartProxy, geometry: GeometryProxy) -> Day? {
        guard let plot = proxy.plotFrame.map({ geometry[$0] }),
              let date: Date = proxy.value(atX: location.x - plot.origin.x) else { return nil }
        let nearest = nearestDay(date)
        return days.first { $0.date == nearest }
    }

    /// A failure's mark on the line: a red dot ringed in the window's
    /// colour so it sits on the line rather than in it.
    private static var failureDot: some View {
        Circle()
            .fill(Tone.failure.color)
            .frame(width: 5, height: 5)
            .padding(1.25)
            .background(Circle().fill(Color(nsColor: .windowBackgroundColor)))
    }

    var body: some View {
        let days = self.days
        let peak = Double(max(1, days.map(\.rows).max() ?? 1))
        Chart {
            ForEach(days) { day in
                AreaMark(x: .value("Day", day.date), y: .value("Rows", day.rows))
                    .foregroundStyle(LinearGradient(colors: [Color.accentColor.opacity(0.30), Color.accentColor.opacity(0.02)],
                                                    startPoint: .top, endPoint: .bottom))
                    .interpolationMethod(.monotone)
                LineMark(x: .value("Day", day.date), y: .value("Rows", day.rows))
                    .foregroundStyle(Color.accentColor)
                    .lineStyle(StrokeStyle(lineWidth: 1.4, lineCap: .round, lineJoin: .round))
                    .interpolationMethod(.monotone)
            }
            if let picked = store.filter.day ?? hovered?.date {
                RuleMark(x: .value("Day", picked))
                    .foregroundStyle(Color.primary.opacity(store.filter.day == nil ? 0.2 : 0.45))
                    .lineStyle(StrokeStyle(lineWidth: 1))
            }
            if let last = days.last {
                PointMark(x: .value("Day", last.date), y: .value("Rows", last.rows))
                    .symbolSize(18)
                    .foregroundStyle(Color.accentColor)
            }
            ForEach(days.filter { $0.failed > 0 }) { day in
                PointMark(x: .value("Day", day.date), y: .value("Rows", day.rows))
                    .symbol { Self.failureDot }
            }
        }
        .chartXAxis(.hidden)
        .chartYAxis(.hidden)
        .chartYScale(domain: 0...(peak * 1.25), range: .plotDimension(startPadding: 4, endPadding: 4))
        .chartXScale(domain: Self.span(days), range: .plotDimension(padding: 6))
        .chartLegend(.hidden)
        .chartOverlay { proxy in
            GeometryReader { geometry in
                Rectangle().fill(.clear).contentShape(Rectangle())
                    .onContinuousHover { phase in
                        var day: Day?
                        if case .active(let location) = phase {
                            day = Self.day(at: location, in: days, proxy: proxy, geometry: geometry)
                        }
                        if hovered != day { hovered = day }
                    }
                    .onTapGesture { location in
                        guard let day = Self.day(at: location, in: days, proxy: proxy, geometry: geometry) else { return }
                        let picked = store.filter.day.map { Calendar.current.isDate($0, inSameDayAs: day.date) } ?? false
                        store.filter.day = picked ? nil : day.date
                    }
            }
        }
        .background(RoundedRectangle(cornerRadius: WindowMetrics.controlRadius, style: .continuous)
            .fill(Color.primary.opacity(0.03)))
        .help("Click a day to show only that day")
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("Activity over the last \(days.count) days")
        .accessibilityValue(summary(days))
    }

    private func summary(_ days: [Day]) -> String {
        let total = days.reduce(0) { $0 + $1.rows }
        let busiest = days.max { $0.rows < $1.rows }
        return "\(total) rows" + (busiest.map { $0.rows > 0 ? ", busiest \($0.title)" : "" } ?? "")
    }
}

struct FilterChip<Label: View>: View {
    let selected: Bool
    let accent: Color
    @ViewBuilder let label: () -> Label
    let action: () -> Void
    @ViewState private var hovering = false

    var body: some View {
        Button(action: action) {
            label()
                .foregroundStyle(selected ? (Tone.textColor(matching: accent) ?? accent) : .primary.opacity(0.8))
                .jrbarType(.caption).fontWeight(.medium)
                .lineLimit(1)
                .fixedSize()
                .padding(.horizontal, 8)
                .padding(.vertical, 3.5)
                .background(Capsule().fill(selected ? accent.opacity(0.16) : Color.primary.opacity(hovering ? 0.08 : 0.05)))
                .overlay(Capsule().strokeBorder(selected ? accent.opacity(0.4) : Color.primary.opacity(0.08), lineWidth: 0.5))
                .contentShape(Capsule())
        }
        .buttonStyle(.plain)
        .onHover { hovering = $0 }
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}

struct DayHeader: View {
    let title: String
    let count: Int

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 6) {
            Text(title).jrbarType(.callout).fontWeight(.semibold)
            Text("\(count)")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption).fontWeight(.semibold)
                .monospacedDigit()
                .padding(.horizontal, 6)
                .padding(.vertical, 1)
                .background(Capsule().fill(Color.primary.opacity(0.07)))
            Spacer()
        }
        .padding(.horizontal, 20)
        .padding(.top, 14)
        .padding(.bottom, 6)
        .background(Color(nsColor: .windowBackgroundColor))
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isHeader)
    }
}

enum HistoryKindStyle {
    static func symbol(_ kind: String) -> String {
        switch kind {
        case "started": return "play.fill"
        case "completed": return "checkmark"
        case "asked": return "questionmark"
        case "answered": return "arrowshape.turn.up.left.fill"
        case "failed": return "xmark"
        case "ended": return "stop.fill"
        case "quota_crossed": return "percent"
        case "ask_expired": return "hourglass"
        case "not_running": return "powersleep"
        default: return "circle.fill"
        }
    }

    static func color(_ kind: String) -> Color {
        switch kind {
        case "completed": return Tone.done.color
        case "asked", "ask_expired": return Tone.ask.color
        case "answered": return Tone.working.color
        case "failed": return Tone.failure.color
        case "quota_crossed": return Tone.reset.color
        case "started": return .secondary
        default: return .secondary
        }
    }

    static func word(_ kind: String) -> String {
        CoreHistoryRow(at: 0, kind: kind).kindWord
    }
}

struct HistoryRowView: View {
    let row: CoreHistoryRow
    /// The session's older rows folded under this one, newest first.
    var folded: [CoreHistoryRow] = []
    @Bindable var store: HistoryStore
    let isLast: Bool
    @ViewState private var hovering = false

    private var style: ProviderStyle { ProviderStyle.style(for: row.provider ?? "", document: store.document) }
    private var selected: Bool { store.selectedID == row.id }
    /// Only a session still live in the daemon's state can be opened; an
    /// ended row keeps its history but loses the affordance.
    private var openable: Bool { store.isLiveSession(row.session) }
    private var expandable: Bool { store.canExpand(row) }
    /// An ended run whose agent can pick it back up.
    private var resumable: Bool { store.canResume(row) }
    private var expanded: Bool { store.expandedID == row.id }

    var body: some View {
        VStack(spacing: 0) {
            header
            if expanded {
                timeline
                    .padding(.leading, 96)
                    .padding(.trailing, 20)
                    .padding(.vertical, 6)
                    .transition(.opacity)
            }
            if !isLast {
                Rectangle().fill(.primary.opacity(0.06)).frame(height: 1).padding(.leading, 96).padding(.trailing, 16)
            }
        }
        .task(id: expanded && store.timeline(for: row) == nil) {
            await store.loadMissingExpandedTimeline(for: row)?.value
        }
    }

    /// The row's session timeline — the same view the Overview inspector
    /// mounts — capped in height with its own scroll,
    /// so one long run never pushes the rest of the day out of reach.
    @ViewBuilder
    private var timeline: some View {
        if let reconstruction = store.timeline(for: row) {
            VStack(alignment: .leading, spacing: 6) {
                ReconstructedTimelineView(reconstruction: reconstruction, viewState: store.expandedViewState,
                                          landOnFailure: row.kind == "failed")
                    .frame(height: 280)
                if let session = row.session, store.onRevealSession != nil {
                    Button("Open in Agents") { store.onRevealSession?(session) }
                        .buttonStyle(.link)
                        .jrbarType(.caption)
                        .help("The session's inspector: model, tokens, cost, the full timeline with older pages")
                }
            }
        } else if store.isLoadingTimeline(row) {
            HStack(spacing: 6) {
                DelayedWait(size: 12)
                Text("Reading the transcript…").foregroundStyle(JRBarTokens.Ink.tertiary).jrbarType(.caption)
            }
        }
    }

    private var header: some View {
        VStack(spacing: 0) {
            HStack(alignment: .center, spacing: 10) {
                Text(HistoryStore.clock(row.date))
                    .foregroundStyle(JRBarTokens.Ink.tertiary).jrbarType(.caption).monospacedDigit()
                    .lineLimit(1)
                    // Room for "12:35 PM" on a 12-hour clock.
                    .frame(width: 56, alignment: .trailing)
                ProviderTile(style: style, size: 22)
                    // No agent on this row: keep the column, draw no "?".
                    .opacity(row.isGap ? 0 : 1)
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 6) {
                        Text(row.displayTitle(privacyMode: store.core.state?.usage?.privacyMode)).fontWeight(.medium).lineLimit(1)
                        KindBadge(kind: row.kind)
                        if row.kind == "started", store.isLiveSession(row.session) {
                            Text("still running")
                                .foregroundStyle(JRBarTokens.Ink.secondary)
                                .jrbarType(.caption).fontWeight(.semibold)
                        }
                        if !folded.isEmpty {
                            Text("+\(folded.count)")
                                .foregroundStyle(JRBarTokens.Ink.tertiary)
                                .jrbarType(.caption).fontWeight(.medium).monospacedDigit()
                                .help(Self.foldedHelp(folded))
                        }
                        if store.isUnseen(row) {
                            UnseenDot().help("Newer than your last visit here")
                        }
                    }
                    if let detail = row.gapDetail() ?? row.displayDetail {
                        Text(detail).foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption).lineLimit(1).truncationMode(.middle)
                    } else {
                        Text(style.name).foregroundStyle(JRBarTokens.Ink.tertiary).jrbarType(.caption)
                    }
                }
                Spacer(minLength: 8)
                Text(HistoryStore.duration(row.duration) ?? "")
                    .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption).fontWeight(.medium).monospacedDigit()
                    .frame(width: 58, alignment: .trailing)
                    .help(row.isGap ? "" : row.duration.map { "Took \(Int(saturating: $0.rounded())) s" } ?? "")
                if resumable, hovering || selected {
                    // An ended run picks back up where it ran.
                    Button("Resume") { store.resume(row) }
                        .controlSize(.mini)
                        .help("Resume this session in the terminal it ran in")
                } else {
                    Image(systemName: "arrow.up.forward.square")
                        .foregroundStyle(JRBarTokens.Ink.decorative).jrbarType(.caption)
                        .opacity(hovering && openable ? 1 : 0)
                }
                if expandable {
                    Button {
                        store.toggleExpanded(row)
                    } label: {
                        Image(systemName: "chevron.right")
                            .foregroundStyle(expanded ? JRBarTokens.Ink.secondary : JRBarTokens.Ink.tertiary)
                            .jrbarType(.caption).fontWeight(.semibold)
                            .rotationEffect(.degrees(expanded ? 90 : 0))
                            .frame(width: 16, height: 16)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .help(expanded ? "Close the timeline (←)" : "Show what the session did (→ or Space)")
                    .accessibilityLabel(expanded ? "Hide timeline" : "Show timeline")
                } else {
                    Color.clear.frame(width: 16, height: 16)
                }
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 7)
            .background(
                RoundedRectangle(cornerRadius: 7, style: .continuous)
                    .fill(selected ? Color.accentColor.opacity(0.12)
                                   : (hovering && (openable || expandable) ? Color.primary.opacity(0.05) : Color.clear))
            )
            .padding(.horizontal, 8)
        }
        .contentShape(Rectangle())
        .onHover { hovering = $0 }
        // A live session opens in its terminal; an ended one that kept a
        // transcript opens its timeline in place instead of doing nothing.
        .onTapGesture {
            if openable { store.open(row) } else if expandable { store.toggleExpanded(row) }
        }
        .contextMenu {
            if let session = row.session {
                Button("Copy session ID") { NSPasteboard.general.clearContents(); NSPasteboard.general.setString(session, forType: .string) }
            }
            if openable {
                Button("Open Session") { store.open(row) }
            }
            if resumable {
                Button("Resume Session") { store.resume(row) }
            }
            if expandable {
                Button(expanded ? "Hide Timeline" : "Show Timeline") { store.toggleExpanded(row) }
            }
            if let session = row.session, store.onRevealSession != nil {
                Button("Open in Agents") { store.onRevealSession?(session) }
            }
        }
        .help(row.isGap ? "" : openable
              ? "Open the session"
              : (expandable ? "Ended: click to see what it did"
                            : (resumable ? "Ended: Resume picks it back up where it ran"
                                         : "Ended; the session is gone from the background service so there is nothing to open")))
        .accessibilityElement(children: .combine)
        .accessibilityLabel("\(row.displayTitle(privacyMode: store.core.state?.usage?.privacyMode)) \(row.kindWord) at \(HistoryStore.clock(row.date))"
                            + (folded.isEmpty ? "" : ", and \(folded.count) earlier"))
        .accessibilityCustomContent("Session ID", row.session ?? "")
    }

    /// "3 earlier: Finished ×2 · Started".
    static func foldedHelp(_ folded: [CoreHistoryRow]) -> String {
        "\(folded.count) earlier: \(HistoryGrouping.foldedSummary(folded))"
    }
}

/// The daemon's event journal for this run — Event Replay's list, folded
/// into History: category chips (asks, runs, failures, escalation, quota,
/// devices), a search, and click-through to the session in the Overview.
/// It stays read-only and says so: nothing here re-fires an event, and the
/// live attention count is its own labeled fact, never implied by a row.
struct EventLogView: View {
    @Bindable var store: HistoryStore

    var body: some View {
        VStack(spacing: 0) {
            banner
            chips
            Divider()
            if store.replay.events.isEmpty {
                WindowEmptyState(
                    symbol: store.isLive ? "list.bullet.rectangle" : "antenna.radiowaves.left.and.right.slash",
                    title: store.isLive ? (store.replay.loading ? "Reading the journal…" : "No events yet") : "No events to show",
                    text: store.isLive
                        ? "The journal holds the events the background service published since it started."
                        : MonitorWords.waitingFor("Events"),
                    tint: store.isLive ? .secondary : Tone.neutral.color)
            } else if store.events.isEmpty {
                WindowEmptyState(symbol: "magnifyingglass", title: "Nothing matches",
                                 text: "No event in the journal fits this search and these categories.",
                                 actionTitle: "Clear filter", action: { store.eventFilter = EventLogFilter() })
            } else {
                List(store.events) { event in
                    EventLogRow(event: event, store: store)
                }
                .listStyle(.inset)
            }
        }
        .toolbar {
            ToolbarItem(placement: .automatic) {
                Button {
                    Task { await store.replay.load() }
                } label: {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
                .help("Re-read the journal")
                .disabled(!store.isLive || store.replay.loading)
            }
        }
    }

    private var banner: some View {
        HStack(spacing: 10) {
            Label("Read only", systemImage: "lock.fill")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption).fontWeight(.semibold)
                .padding(.horizontal, 7).padding(.vertical, 3)
                .background(Color.secondary.opacity(0.14), in: .capsule)
                .accessibilityLabel("Events: historical, read only")
            Text(EventLogWords.banner(kept: store.replay.retained, dropped: store.replay.dropped,
                                      incomplete: store.replay.resyncRequired))
                .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption)
            Spacer()
            if store.replay.liveAttention > 0 {
                Label(EventLogWords.needYou(store.replay.liveAttention), systemImage: "exclamationmark.bubble")
                    .foregroundStyle(Tone.neutral.textColor)
                    .jrbarType(.caption).fontWeight(.medium)
            }
            if let error = store.replay.error {
                Text(error).foregroundStyle(Tone.failure.textColor).jrbarType(.caption).lineLimit(1)
            }
        }
        .padding(.horizontal, 16)
        .padding(.top, 12)
        .padding(.bottom, 8)
    }

    private var chips: some View {
        HStack(spacing: 10) {
            WindowSearchField(prompt: "Search events…", text: $store.eventFilter.text)
                .frame(maxWidth: 240)
            SnapshotScrollView(axes: .horizontal, showsIndicators: false) {
                HStack(spacing: 6) {
                    ForEach(store.eventCategories) { category in
                        FilterChip(selected: store.eventFilter.categories.contains(category),
                                   accent: EventLogStyle.color(category)) {
                            HStack(spacing: 4) {
                                Image(systemName: EventLogStyle.symbol(category)).jrbarType(.caption).fontWeight(.bold)
                                Text("\(category.word) \(store.eventCount(category))").monospacedDigit()
                            }
                        } action: { store.toggleEventCategory(category) }
                    }
                    if !store.eventFilter.isEmpty {
                        Button("Clear") { store.eventFilter = EventLogFilter() }.buttonStyle(.link).jrbarType(.caption)
                    }
                }
                .padding(.vertical, 1)
            }
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 10)
    }
}

struct EventLogRow: View {
    let event: CoreEvent
    @Bindable var store: HistoryStore

    private var category: EventLogCategory { EventLogCategory.of(event.kind) }
    private var headline: String {
        LightLog.text(for: event, privacyMode: store.core.state?.usage?.privacyMode)
    }

    /// The kind's words for the right-hand column, or nil when the headline
    /// already starts with them ("Device connected · Test light").
    static func kindColumn(kind: String, headline: String) -> String? {
        let title = EventKindWords.title(kind)
        return headline.localizedCaseInsensitiveContains(title) ? nil : title
    }

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(event.at.map { UsageTime.eventStamp($0, now: Date().timeIntervalSince1970) } ?? "—")
                .foregroundStyle(JRBarTokens.Ink.tertiary)
                .jrbarType(.caption).monospacedDigit()
                .lineLimit(1)
                .fixedSize()
            Image(systemName: EventLogStyle.symbol(category))
                .foregroundStyle(EventLogStyle.color(category))
                .jrbarType(.caption)
                .frame(width: 14)
            VStack(alignment: .leading, spacing: 1) {
                Text(headline)
                    .jrbarType(.callout).fontWeight(.medium)
                    .lineLimit(1)
                if let detail = event.detail ?? event.message, !detail.isEmpty, detail != event.label {
                    Text(detail).foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption).lineLimit(2)
                }
            }
            Spacer()
            // The kind only earns its own column when the headline doesn't already say it.
            if let kindTitle = Self.kindColumn(kind: event.kind, headline: headline) {
                Text(kindTitle).foregroundStyle(JRBarTokens.Ink.tertiary).jrbarType(.caption).lineLimit(1)
            }
            if store.canReveal(event) {
                Button {
                    store.reveal(event)
                } label: {
                    Image(systemName: "arrow.up.forward.square").jrbarType(.caption)
                }
                .buttonStyle(.plain)
                .foregroundStyle(JRBarTokens.Ink.tertiary)
                .help("Show this session in the \(SurfaceWords.agents) window")
                .accessibilityLabel("Show in \(SurfaceWords.agents)")
            }
        }
        .accessibilityElement(children: .combine)
    }
}

enum EventLogStyle {
    static func symbol(_ category: EventLogCategory) -> String {
        switch category {
        case .asks: return "questionmark.bubble"
        case .runs: return "checkmark.circle"
        case .failures: return "xmark.octagon"
        case .escalation: return "bell.badge"
        case .quota: return "gauge.with.dots.needle.67percent"
        case .devices: return "cable.connector"
        case .other: return "circle"
        }
    }

    static func color(_ category: EventLogCategory) -> Color {
        switch category {
        case .asks: return Tone.ask.color
        case .runs: return Tone.done.color
        case .failures: return Tone.failure.color
        case .escalation: return Tone.ask.color
        case .quota: return .purple
        case .devices: return .blue
        case .other: return .secondary
        }
    }

}

struct KindBadge: View {
    let kind: String

    var body: some View {
        StatusBadge(HistoryKindStyle.word(kind), tint: HistoryKindStyle.color(kind), symbol: HistoryKindStyle.symbol(kind))
    }
}

struct HistoryEmptyState: View {
    @Bindable var store: HistoryStore

    var body: some View {
        if !store.isLive {
            WindowEmptyState(symbol: "antenna.radiowaves.left.and.right.slash", title: "No history to show",
                             text: MonitorWords.waitingFor("History"),
                             tint: Tone.neutral.color)
        } else if store.loading {
            WindowEmptyState(symbol: "clock.arrow.circlepath", title: "Loading history…",
                             text: "Reading what finished, failed and asked for you.")
        } else if let error = store.error {
            WindowEmptyState(symbol: "exclamationmark.triangle", title: "Could not load history",
                             text: error.replacingOccurrences(of: HistoryStore.loadFailurePrefix, with: ""), actionTitle: "Try again", action: { store.reload() })
        } else {
            WindowEmptyState(symbol: "clock.arrow.circlepath", title: "Nothing yet",
                             text: "Sessions that finish, fail or ask for you show up here.")
        }
    }
}

/// The Events tab's words: what the journal holds, in counts a person reads.
enum EventLogWords {
    /// "Events since the background service started · 120 kept · 3 dropped"; an
    /// incomplete journal says so instead of "resync required".
    static func banner(kept: Int, dropped: Int, incomplete: Bool) -> String {
        var parts = ["Events since the background service started", "\(kept) kept"]
        if dropped > 0 { parts.append("\(dropped) dropped") }
        if incomplete { parts.append("some may be missing; Refresh reloads them") }
        return parts.joined(separator: " · ")
    }

    static func needYou(_ count: Int) -> String {
        count == 1 ? "1 needs you now" : "\(count) need you now"
    }
}
