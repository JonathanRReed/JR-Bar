import JRBarUI
import SwiftUI

struct OutcomeSummary: View {
    let report: OutcomeReport
    @ViewState private var dimension = "provider"
    private var totals: OutcomeReport.Summary { report.summary }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                HStack {
                    Text("\(report.start) to \(report.end)").fontWeight(.medium)
                    Spacer()
                    Text("As of \(report.timestamp(report.as_of)) · \(report.timezone)")
                }
                .foregroundStyle(.secondary).jrbarType(.callout)
                if report.partial {
                    Label("Tracking covers only part of this period.", systemImage: "clock.badge.exclamationmark")
                        .foregroundStyle(Tone.ask.color)
                }
                Text("\(totals.accepted) accepted, \(totals.needs_work) \(totals.needs_work == 1 ? "needs" : "need") work, \(totals.discarded) discarded, \(totals.unreviewed) unreviewed")
                    .jrbarType(.heading).fixedSize(horizontal: false, vertical: true)
                Text("\(totals.eligible) eligible tasks · \(totals.attempts) attempts · \(totals.ignored) ignored")
                    .foregroundStyle(.secondary)
                Divider()
                Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 8) {
                    metric("Review coverage", totals.reviewed, totals.eligible, totals.coverage, "A decision on an eligible task")
                    metric("Current acceptance", totals.accepted, totals.reviewed, totals.acceptance, "Currently accepted after review")
                    metric("First-pass acceptance", totals.first_pass, totals.reviewed, totals.first_pass_rate, "Accepted on the first decision")
                    metric("Rework", totals.reworked, totals.reviewed, totals.rework_rate, "Needed work or reopened")
                    metric("Reopened in 7 days", totals.reopened_7d, totals.mature, totals.reopen_rate,
                           "First accepted in range, observed for 168 hours")
                }
                Divider()
                VStack(alignment: .leading, spacing: 5) {
                    Text(totals.minutes.map { "\($0) minutes logged" } ?? "Review time unknown")
                        .jrbarType(.headline)
                    Text("Time recorded for \(totals.timed_entries) of \(totals.entries) reviews and \(totals.timed_accepted) of \(totals.accepted) accepted tasks.")
                    Text("\(totals.reopened) \(totals.reopened == 1 ? "task" : "tasks") reopened at least once.")
                    if let tokens = report.resources.processed_tokens {
                        Text("\(tokens.formatted()) processed tokens across all local usage in this period.")
                    } else {
                        Text("Token history · \(report.resources.status.replacingOccurrences(of: "_", with: " "))")
                    }
                }
                if !report.groups.isEmpty {
                    Divider()
                    HStack {
                        Text("Compare tasks").jrbarType(.headline)
                        Spacer()
                        Picker("Group by", selection: $dimension) {
                            Text("Provider").tag("provider")
                            Text("Category").tag("category")
                            Text("Workflow").tag("workflow")
                            if report.groups.contains(where: { $0.dimension == "overlap" }) {
                                Text("Overlap").tag("overlap")
                            }
                        }
                        .labelsHidden().pickerStyle(.segmented).fixedSize()
                    }
                    if dimension == "overlap" {
                        Text("First attempt overlapped another task in a different session. Missing start times can hide overlap.")
                            .foregroundStyle(.secondary).jrbarType(.callout)
                    }
                    breakdown
                }
            }
            .padding(.horizontal, 18).padding(.vertical, 14)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .monospacedDigit()
        .onChange(of: report.as_of) {
            if !report.groups.contains(where: { $0.dimension == dimension }) { dimension = "provider" }
        }
    }

    private func metric(_ name: String, _ count: Int, _ base: Int, _ rate: Double?, _ definition: String) -> some View {
        GridRow {
            Text(name).fontWeight(.medium)
            Text(rate.map { $0.formatted(.percent.precision(.fractionLength(0))) } ?? "Insufficient data")
                .gridColumnAlignment(.trailing)
            Text("\(count) of \(base)").gridColumnAlignment(.trailing)
            Text(definition).foregroundStyle(.secondary).jrbarType(.callout)
                .fixedSize(horizontal: false, vertical: true)
        }
        .accessibilityElement(children: .combine)
    }

    private var breakdown: some View {
        Grid(alignment: .trailing, horizontalSpacing: 14, verticalSpacing: 8) {
            GridRow {
                Text(dimension.capitalized).gridColumnAlignment(.leading)
                Text("Eligible")
                Text("Reviewed")
                Text("Accepted")
                Text("First pass")
                Text("Rework")
            }
            .foregroundStyle(.secondary).jrbarType(.callout)
            ForEach(report.groups.filter { $0.dimension == dimension }, id: \.label) { group in
                GridRow {
                    HStack(spacing: 6) {
                        if dimension == "provider" {
                            ProviderTile(style: ProviderStyle.style(for: group.label), size: 16)
                        }
                        Text(group.label.replacingOccurrences(of: "_", with: " ").capitalized)
                        Spacer(minLength: 0)
                    }
                    Text("\(group.eligible)")
                    Text("\(group.reviewed)")
                    Text("\(group.accepted)")
                    Text("\(group.first_pass)")
                    Text("\(group.reworked)")
                }
                .accessibilityElement(children: .combine)
                .accessibilityLabel("\(group.label), \(group.eligible) eligible, \(group.reviewed) reviewed, \(group.accepted) accepted, \(group.first_pass) first pass, \(group.reworked) reworked")
            }
        }
    }
}
