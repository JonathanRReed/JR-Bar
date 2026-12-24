import JRBarCore
import JRBarUI
import SwiftUI

/// Usage Center › Projects: what each project used in the chosen range.
/// The request lives as long as the page is on screen.
struct UsageProjectsPage: View {
    @Bindable var store: UsageCenterStore
    let showCost: Bool
    @ViewState private var report: UsageReport?
    @ViewState private var reportRange: UsageHistoryRange?
    @ViewState private var failure: String?
    @ViewState private var attempt = 0

    /// What starts a new request: a click on Refresh or Retry, another range, another day.
    private struct Request: Hashable {
        var range: UsageHistoryRange
        var today: String
        var ready: Bool
        var attempt: Int
    }

    private var request: Request {
        Request(range: store.range, today: UsageReport.days(.week, endingOn: store.now).to,
                ready: store.isLive && !store.tokenHistoryOff && !store.refreshing, attempt: attempt)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.xl) {
            Text("Projects").font(JRBarTokens.TypeStyle.title1.font)
            if store.tokenHistoryOff {
                StatusBanner("Token history is off") { Button("Turn on") { store.enableTokenHistory() } }
            } else {
                if let failure {
                    StatusBanner("Projects unavailable", detail: failure) { Button("Retry") { attempt += 1 } }
                }
                if let report, reportRange == store.range {
                    UsageProjectsTable(report: report, showCost: showCost)
                } else if failure == nil {
                    Text("Reading local token history…").foregroundStyle(JRBarTokens.Ink.secondary)
                }
            }
        }
        .task(id: request) { await load(request) }
    }

    private func load(_ request: Request) async {
        guard request.ready else { return }
        let days = UsageReport.days(request.range, endingOn: store.now)
        repeat {
            do {
                let found = try await store.core.usageReport(from: days.from, to: days.to)
                guard !Task.isCancelled else { return }
                (report, reportRange, failure) = (found, request.range, nil)
                guard found.readingFiles > 0 else { return }
                try await Task.sleep(for: .seconds(3))
            } catch {
                if !Task.isCancelled { failure = UsageSourceReading.graphFailureLine(error) }
                return
            }
        } while !Task.isCancelled
    }
}

struct UsageProjectsTable: View {
    let report: UsageReport
    let showCost: Bool

    private static let numberWidth: CGFloat = 104

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.md) {
            if report.rows.isEmpty {
                Text(report.readingFiles > 0 ? "No records read yet" : "No token history in this range")
                    .foregroundStyle(JRBarTokens.Ink.secondary)
            } else {
                line("Project", tokens: "Tokens", cost: "Estimated cost", share: "Share of cost", agents: "Agents")
                    .font(JRBarTokens.TypeStyle.section.font).foregroundStyle(JRBarTokens.Ink.secondary)
                    .help("Agents counts sessions. A sub-agent with its own transcript counts as one.")
                Divider()
                LazyVStack(alignment: .leading, spacing: JRBarTokens.Space.md) {
                    ForEach(Array(report.rows.enumerated()), id: \.offset) { _, row in
                        readout(row, name: row.name ?? "Unknown project")
                    }
                }
                Divider()
                readout(report.total, name: "Total").fontWeight(.semibold)
            }
            VStack(alignment: .leading, spacing: JRBarTokens.Space.xs) {
                ForEach(Self.notes(report, showCost: showCost), id: \.self) { Text($0) }
            }
            .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary)
            .fixedSize(horizontal: false, vertical: true)
        }
    }

    private func readout(_ row: UsageReport.Row, name: String) -> some View {
        let cost = Self.costLabel(row)
        let share = Self.shareLabel(row)
        let tokens = UsageFormat.tokens(row.tokens)
        var spoken = "\(tokens) tokens"
        if showCost { spoken += ", estimated cost \(cost)" }
        if showCost, !share.isEmpty { spoken += ", \(share) of cost" }
        spoken += ", " + UsageFormat.count(row.agents, "agent")
        return line(name, tokens: tokens, cost: cost, share: share, agents: "\(row.agents)")
            .monospacedDigit()
            .help(name)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(name)
            .accessibilityValue(spoken)
    }

    private func line(_ name: String, tokens: String, cost: String, share: String, agents: String) -> some View {
        HStack(spacing: JRBarTokens.Space.md) {
            Text(name).lineLimit(1).truncationMode(.middle).frame(maxWidth: .infinity, alignment: .leading)
            Text(tokens).frame(width: Self.numberWidth, alignment: .trailing)
            if showCost {
                Text(cost).frame(width: Self.numberWidth, alignment: .trailing)
                Text(share).frame(width: Self.numberWidth, alignment: .trailing)
            }
            Text(agents).frame(width: 64, alignment: .trailing)
        }
    }

    static func costLabel(_ row: UsageReport.Row) -> String {
        row.isUnpriced ? "No price" : UsageFormat.cost(row.costUsd)
    }

    static func shareLabel(_ row: UsageReport.Row) -> String {
        guard let share = row.costSharePct, !row.isUnpriced else { return "" }
        return share > 0 && share < 1 ? "<1%" : UsageNumber.roundedPercent(share)
    }

    static func notes(_ report: UsageReport, showCost: Bool) -> [String] {
        var lines: [String] = []
        if report.readingFiles > 0 { lines.append("Still reading local history. These are the records read so far.") }
        if report.unreadFiles > 0 { lines.append(UsageFormat.count(report.unreadFiles, "transcript") + " could not be read.") }
        if !report.unreadProviders.isEmpty {
            let names = report.unreadProviders.map { ProviderPalette.displayName(for: $0) }
            lines.append("No history could be read for " + names.joined(separator: ", ") + ".")
        }
        guard showCost, !report.rows.isEmpty else { return lines }
        lines.append("Costs are list-price estimates, not a bill. Prices are from \(report.pricesAsOf).")
        let total = report.total
        if total.estimatedTokens > 0 {
            lines.append(UsageFormat.tokens(total.estimatedTokens) + " tokens use a stand-in price. Each provider's page says which.")
        }
        if total.unpricedTokens > 0 {
            lines.append(UsageFormat.tokens(total.unpricedTokens) + " tokens have no price and add no cost.")
        }
        return lines
    }
}
