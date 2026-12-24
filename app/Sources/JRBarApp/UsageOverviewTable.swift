import AppKit
import Charts
import JRBarCore
import JRBarUI
import SwiftUI

struct UsageOverviewTable: View {
    @Bindable var store: UsageCenterStore
    let showCost: Bool
    let select: (String) -> Void
    /// The room the table has. It starts at the window's first size.
    @ViewState private var width: CGFloat = 851
    private var windows: [String] {
        Self.windowNames(providers: store.providers, now: store.now.timeIntervalSince1970, connected: store.isLive)
    }

    static func windowNames(providers: [CoreProviderUsage], now: Double, connected: Bool) -> [String] {
        UsageGaugeRow.compactWindowNames(providers: providers, now: now, connected: connected)
    }

    var body: some View {
        _ = store.tableBoundary
        let everyWindow = self.windows
        let layout = Self.layout(windows: everyWindow, width: width, showCost: showCost)
        let windows = layout.windows
        let columnWidth = layout.columnWidth
        let quotaWidth = UsageGaugeRow.compactWidth(windowCount: windows.count, columnWidth: columnWidth)
        return VStack(alignment: .leading, spacing: JRBarTokens.Space.xl) {
            Text(SurfaceWords.summary).font(JRBarTokens.TypeStyle.title1.font)
            if let totals = quotaTotalsLine { Text(totals).font(JRBarTokens.TypeStyle.callout.font).foregroundStyle(JRBarTokens.Ink.secondary) }
            ScrollView(.horizontal) {
                Grid(alignment: .leading, horizontalSpacing: JRBarTokens.Space.lg, verticalSpacing: JRBarTokens.Space.lg) {
                    GridRow {
                        HStack {
                            Text("Provider")
                            UsageOverviewHeader(windowNames: windows, columnWidth: columnWidth)
                        }.frame(width: quotaWidth)
                        HStack(spacing: JRBarTokens.Space.xs) {
                            Text("Tokens today")
                            TokenCacheInfo()
                        }.frame(width: Self.numberWidth, alignment: .leading)
                        if showCost { Text("Estimated cost").frame(width: Self.numberWidth, alignment: .leading) }
                    }.font(JRBarTokens.TypeStyle.section.font).foregroundStyle(JRBarTokens.Ink.secondary)
                    Divider().gridCellUnsizedAxes(.horizontal)
                    ForEach(tightestFirst, id: \.identity) { provider in
                        GridRow {
                            let today = today(for: provider)
                            ClockedReadout(clock: store.readoutClock) { now in
                                UsageOverviewProviderRow(provider: provider, name: store.providerTitle(provider),
                                    now: now.timeIntervalSince1970, connected: store.isLive,
                                    windowNames: windows, columnWidth: columnWidth,
                                    snapshotReceivedAt: store.usageSnapshotReceivedAt, today: today, showCost: showCost) {
                                    select(provider.identity)
                                }
                            }
                            .frame(width: quotaWidth)
                            Text(today.map { UsageFormat.tokens($0.totalTokens) } ?? "—").monospacedDigit()
                            if showCost { Text(today.map(Self.costLabel) ?? "—").monospacedDigit() }
                        }
                    }
                }
            }.fixedSize(horizontal: false, vertical: true)
                .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
            if windows.count < everyWindow.count {
                let hidden = everyWindow.filter { !windows.contains($0) }.map { UsageOverviewHeader.title(for: $0) }
                Text("Widen the window to see \(hidden.formatted(.list(type: .and))).")
                    .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary)
            }
            if store.providers.isEmpty { Text("No provider readings yet").foregroundStyle(JRBarTokens.Ink.secondary) }
            Divider()
            HStack(spacing: JRBarTokens.Space.xs) {
                SectionHeader("Tokens, last 30 days")
                TokenCacheInfo()
            }
            if store.tokenHistoryOff {
                StatusBanner("Token history is off") { Button("Turn on") { store.enableTokenHistory() } }
            } else if let graph = store.overviewGraph {
                if graph.series.isEmpty { Text("No token history yet").foregroundStyle(JRBarTokens.Ink.secondary) }
                else { UsageOverviewChart(graph: graph, states: historyStates, cache: store.chartCache) }
                if !graph.partialProviderIds.isEmpty || graph.readingFiles > 0 {
                    Text("Scanning local history. Showing records read so far.")
                        .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary)
                }
                if let error = store.overviewGraphError { StatusBanner("Chart is stale", detail: error) }
            } else if let error = store.overviewGraphError {
                StatusBanner("Token history unavailable", detail: error) { Button("Retry") { store.loadOverviewGraph() } }
            } else {
                Text(store.tokenHistoryWaitLine).foregroundStyle(JRBarTokens.Ink.secondary)
            }
        }
    }

    /// The provider closest to a limit first. One with no current number
    /// keeps its usual place after the ones that have one.
    var tightestFirst: [CoreProviderUsage] {
        let now = store.now.timeIntervalSince1970
        func used(_ provider: CoreProviderUsage) -> Double {
            guard provider.quotaSource, provider.state != "disabled", !provider.usageIsOff, !provider.isSignedOut else { return -1 }
            return provider.windows.filter { $0.bindable && !$0.detail && !$0.elapsed && ($0.resetsAt ?? .infinity) > now }
                .compactMap(\.usedPct).filter(\.isFinite).max() ?? -1
        }
        let ranked = store.providers.enumerated().map { (index: $0.offset, provider: $0.element, used: used($0.element)) }
        return ranked.sorted { ($0.used, -$0.index) > ($1.used, -$1.index) }.map(\.provider)
    }

    static let numberWidth: CGFloat = 104

    /// The windows that fit beside the token and cost columns, and their
    /// width. The bars give way first, then the last window goes. The 5-hour
    /// and 7-day windows always stay.
    static func layout(windows: [String], width: CGFloat, showCost: Bool) -> (windows: [String], columnWidth: CGFloat) {
        let numbers = (numberWidth + JRBarTokens.Space.lg) * (showCost ? 2 : 1)
        var shown = windows
        while true {
            let full = UsageOverviewHeader.columnWidth(for: shown)
            let spare = width - numbers - UsageGaugeRow.compactWidth(windowCount: shown.count, columnWidth: 0)
            let room = (spare / CGFloat(max(1, shown.count))).rounded(.down)
            let readable = min(full, UsageGaugeRow.compactColumnWidth(bar: 24))
            guard room < readable, shown.count > 1, let last = shown.last, !["5h", "7d"].contains(last) else {
                return (shown, min(full, max(room, UsageGaugeRow.compactColumnWidth(bar: 14))))
            }
            shown.removeLast()
        }
    }

    var quotaTotalsLine: String? {
        let tokens = store.providers.reduce(0) { $0.saturatingAdd($1.tokens?.total ?? 0) }
        let cost = UsageNumber.sum(store.providers.compactMap { UsageNumber.nonnegative($0.estimatedCostUSD) })
        var parts: [String] = []
        if tokens > 0 { parts.append("\(UsageFormat.tokens(tokens)) tokens") }
        if showCost, let cost, cost > 0 { parts.append("≈ \(UsageFormat.cost(cost)) estimated") }
        return parts.isEmpty ? nil : parts.joined(separator: " · ") + " across providers at last readings"
    }

    static func costLabel(_ day: UsageHistoryDay) -> String {
        guard let cost = UsageNumber.nonnegative(day.costUsd) else { return "—" }
        return day.totalTokens > 0 && cost == 0 ? "No price" : UsageFormat.cost(cost, currency: "USD")
    }

    private var historyStates: [String: String] {
        Dictionary(grouping: store.providers, by: \.id).mapValues { providers in
            guard store.isLive else { return "stale" }
            if let stale = providers.first(where: { !["ready", "building"].contains($0.tokenHistoryState ?? "unknown") }) {
                return stale.tokenHistoryState ?? "unknown"
            }
            return providers.first?.tokenHistoryState ?? "unknown"
        }
    }

    private func today(for provider: CoreProviderUsage) -> UsageHistoryDay? {
        guard !store.tokenHistoryOff, store.ownsLocalHistory(provider) else { return nil }
        let components = Calendar.current.dateComponents([.year, .month, .day], from: store.now)
        let date = String(format: "%04d-%02d-%02d", components.year ?? 0, components.month ?? 0, components.day ?? 0)
        return store.history(for: provider)?.days.first { $0.date == date }
    }
}

/// Overview includes token history even when a provider has no current quota source.
struct UsageOverviewProviderRow: View {
    let provider: CoreProviderUsage
    let name: String
    let now: Double
    let connected: Bool
    let windowNames: [String]
    let columnWidth: CGFloat
    let snapshotReceivedAt: Double?
    var today: UsageHistoryDay? = nil
    var showCost = false
    let select: () -> Void

    var spokenValue: String {
        var parts = [UsageGaugeRow(provider: provider, name: name, now: now, connected: connected,
            snapshotReceivedAt: snapshotReceivedAt, suppressDisconnectedStatus: true, includeAbsent: true).accessibilityValue]
        if let today {
            parts.append("Today's tokens including cache reads: \(today.totalTokens)")
            if showCost { parts.append("Estimated cost: \(UsageOverviewTable.costLabel(today))") }
        } else {
            parts.append("Today's tokens unavailable")
        }
        return parts.joined(separator: ". ")
    }

    var body: some View {
        Button(action: select) {
            UsageGaugeRow(provider: provider, name: name, now: now, connected: connected, style: .compact,
                windowNames: windowNames, snapshotReceivedAt: snapshotReceivedAt,
                suppressDisconnectedStatus: true, compactColumnWidth: columnWidth, includeAbsent: true)
        }
        .buttonStyle(.plain)
        .accessibilityLabel(name)
        .accessibilityValue(spokenValue)
        .accessibilityHint("Show provider usage")
    }
}

struct UsageOverviewHeader: View {
    let windowNames: [String]
    let columnWidth: CGFloat

    static func title(for name: String) -> String {
        name == "5h" ? "5-hour" : name == "7d" ? "7-day" : UsageWindowLabel.column(name)
    }

    /// Room for a 72 point bar beside its number, or for the longest name.
    static func columnWidth(for names: [String]) -> CGFloat {
        let font = NSFont.systemFont(ofSize: JRBarTokens.TypeStyle.caption.size)
        let titles = names.map { (title(for: $0) as NSString).size(withAttributes: [.font: font]).width }
        return max(UsageGaugeRow.compactColumnWidth(bar: 72), ceil(titles.max() ?? 0))
    }

    var body: some View {
        HStack(spacing: 10) {
            Spacer(minLength: 0)
            ForEach(windowNames, id: \.self) { name in
                Text(Self.title(for: name)).font(JRBarTokens.TypeStyle.caption.font)
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .multilineTextAlignment(.trailing)
                    .lineLimit(1)
                    .fixedSize(horizontal: true, vertical: false)
                    .frame(width: columnWidth, alignment: .trailing)
                    .help("\(name) used")
                    .accessibilityLabel("\(name) used")
            }
        }
        .padding(.horizontal, JRBarTokens.Space.md)
        .padding(.bottom, JRBarTokens.Space.xs)
    }
}

struct UsageOverviewChart: View {
    let graph: CoreUsageGraph
    @ViewState private var hidden: Set<String> = []
    @ViewState private var selected: Int?
    var states: [String: String] = [:]
    var cache = UsageChartCache()

    static func dayLabel(_ raw: String) -> String {
        let parser = DateFormatter()
        parser.locale = Locale(identifier: "en_US_POSIX")
        parser.calendar = HistoryDayParse.wireCalendar(timeZone: .current)
        parser.timeZone = .current
        parser.defaultDate = Date(timeIntervalSince1970: 946_684_800)
        var parsed: Date?
        for format in ["yyyy-MM-dd", "MM/dd"] {
            parser.dateFormat = format
            if let date = parser.date(from: raw) { parsed = date; break }
        }
        guard let date = parsed else { return raw }
        return date.formatted(Date.FormatStyle().month(.abbreviated).day())
    }

    private func stale(_ provider: String) -> Bool { !["ready", "building"].contains(states[provider] ?? "unknown") }
    private func color(_ provider: String, index: Int) -> Color {
        stale(provider) ? JRBarTokens.Ink.stale.opacity(max(0.4, 1 - Double(index) * 0.12)) : ProviderPalette.color(for: provider)
    }

    var body: some View {
        let data = cache.overview(graph, hidden: hidden)
        let points = data.points
        let axis = data.axis
        let providers = data.providers
        let runs = data.runs
        return VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
            HStack(spacing: JRBarTokens.Space.lg) {
                ForEach(providers, id: \.self) { provider in
                    let total = data.totals[provider] ?? 0
                    Button {
                        if hidden.contains(provider) { hidden.remove(provider) } else { hidden.insert(provider) }
                    } label: {
                        VStack(alignment: .leading, spacing: JRBarTokens.Space.xs) {
                            Text(ProviderPalette.displayName(for: provider)).font(JRBarTokens.TypeStyle.caption.font)
                            Text(UsageFormat.tokens(total)).font(JRBarTokens.TypeStyle.heading.font).monospacedDigit()
                        }.foregroundStyle(hidden.contains(provider) ? JRBarTokens.Ink.stale : color(provider, index: providers.firstIndex(of: provider) ?? 0))
                    }.buttonStyle(.plain)
                    .accessibilityLabel("\(ProviderPalette.displayName(for: provider)), \(Int(clampingFinite: total).map(String.init) ?? "unknown") tokens")
                    .accessibilityValue(hidden.contains(provider) ? "Hidden" : "Shown")
                }
            }
            ForEach(providers.filter { stale($0) }, id: \.self) { provider in
                Text(ProviderPalette.displayName(for: provider) + " · " + TokenHistoryWords.title(states[provider]) + ". Showing last totals.")
                    .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.stale).lineLimit(1)
            }
            Chart {
                ForEach(points, id: \.self) { point in
                    AreaMark(x: .value("Day", point.day), y: .value("Tokens", point.value), stacking: .unstacked)
                        .foregroundStyle(by: .value("Run", point.seriesId)).opacity(0.08).interpolationMethod(.linear)
                    let index = providers.firstIndex(of: point.providerId) ?? 0
                    LineMark(x: .value("Day", point.day), y: .value("Tokens", point.value), series: .value("Run", point.seriesId))
                        .interpolationMethod(.linear).foregroundStyle(color(point.providerId, index: index))
                        .lineStyle(StrokeStyle(lineWidth: 2, dash: stale(point.providerId) ? [CGFloat(index + 2), 3] : []))
                }
                if let selected { RuleMark(x: .value("Selected", selected)).foregroundStyle(JRBarTokens.Ink.tertiary) }
            }
            .chartForegroundStyleScale(domain: runs, range: data.colors.map { color($0, index: providers.firstIndex(of: $0) ?? 0) })
            .chartLegend(.hidden)
            .chartYScale(domain: 0...axis.maximum)
            .chartXSelection(value: $selected)
            .chartYAxis { AxisMarks(position: .leading, values: axis.ticks) { value in
                AxisGridLine().foregroundStyle(JRBarTokens.Ink.separator)
                AxisValueLabel { if let number = value.as(Double.self) { Text(UsageFormat.tokens(number)) } }
                    .font(JRBarTokens.TypeStyle.caption.font)
            } }
            .chartXAxis { AxisMarks(values: .automatic(desiredCount: 5)) { value in
                AxisValueLabel {
                    if let day = value.as(Int.self), graph.labels.indices.contains(day) { Text(Self.dayLabel(graph.labels[day])) }
                }.font(JRBarTokens.TypeStyle.caption.font)
            } }
            .chartOverlay { proxy in
                GeometryReader { geometry in
                    if let selected, let frame = proxy.plotFrame, let x = proxy.position(forX: selected) {
                        let plot = geometry[frame]
                        let width = min(200.0, plot.width)
                        let center = UsageChartAxis.tooltipCenter(x: plot.minX + x, width: width, bounds: plot.minX...plot.maxX)
                        VStack(alignment: .leading, spacing: JRBarTokens.Space.xs) {
                            if graph.labels.indices.contains(selected) { Text(graph.labels[selected]).fontWeight(.semibold) }
                            ForEach(providers.filter { !hidden.contains($0) }, id: \.self) { provider in
                                if let value = data.byDay[selected]?.first(where: { $0.providerId == provider })?.value {
                                    Text(ProviderPalette.displayName(for: provider) + " · " + UsageFormat.tokens(value))
                                }
                            }
                        }.font(JRBarTokens.TypeStyle.caption.font).padding(JRBarTokens.Space.sm).frame(width: width)
                            .background(JRBarTokens.Ink.content, in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.control))
                            .position(x: center, y: plot.minY + 64).allowsHitTesting(false)
                    }
                }
            }
            .frame(height: 220)
            .accessibilityLabel("Tokens including cache reads over 30 days")
            .chartPlotStyle { $0.clipped() }
        }
    }
}

private struct TokenCacheInfo: View {
    @ViewState private var showing = false

    var body: some View {
        Button { showing.toggle() } label: { Image(systemName: "info.circle") }
            .buttonStyle(.plain)
            .help("Includes tokens read from cache.")
            .accessibilityLabel("About token counts")
            .popover(isPresented: WindowPresenter.presentation($showing)) {
                Text("Includes tokens read from cache.").padding(JRBarTokens.Space.md)
            }
    }
}
