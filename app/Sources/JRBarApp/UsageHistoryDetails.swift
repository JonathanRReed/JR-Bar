import JRBarCore
import JRBarUI
import SwiftUI

/// Exact totals remain available below the chart without repeating its curves.
struct UsageHistoryDetails: View {
    let history: UsageHistory
    let showCost: Bool

    private func cost(_ value: Double?, approximate: Bool) -> String {
        guard let value = UsageNumber.nonnegative(value) else { return "—" }
        return (approximate ? "≈ " : "") + UsageFormat.cost(value, currency: currency)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.md) {
            if !history.models.isEmpty {
                DisclosureGroup("By model") {
                    Grid(alignment: .trailing, horizontalSpacing: JRBarTokens.Space.lg, verticalSpacing: JRBarTokens.Space.sm) {
                        GridRow {
                            Text("Model").gridColumnAlignment(.leading)
                            Text("Tokens")
                            if showCost { Text("Estimated cost") }
                        }.font(JRBarTokens.TypeStyle.section.font)
                        ForEach(history.models.sorted { $0.tokens > $1.tokens }) { model in
                            GridRow {
                                VStack(alignment: .leading, spacing: JRBarTokens.Space.xs) {
                                    Text(model.displayName).help(model.model)
                                    if showCost, let note = model.estimateNote {
                                        Text(note).font(JRBarTokens.TypeStyle.caption.font)
                                            .foregroundStyle(JRBarTokens.Ink.secondary)
                                    }
                                }.gridColumnAlignment(.leading)
                                Text(UsageFormat.tokens(model.tokens))
                                if showCost {
                                    Text(model.priced
                                         ? cost(model.costUsd, approximate: model.estimated)
                                         : "No price")
                                }
                            }
                        }
                    }.padding(.top, JRBarTokens.Space.sm)
                }
            }
            if !history.activeDaysNewestFirst.isEmpty {
                DisclosureGroup("By day") {
                    Grid(alignment: .trailing, horizontalSpacing: JRBarTokens.Space.lg, verticalSpacing: JRBarTokens.Space.sm) {
                        GridRow {
                            Text("Day").gridColumnAlignment(.leading)
                            Text("Input")
                            Text("Output")
                            Text("Cache reads")
                            Text("Total")
                            if showCost { Text("Estimated cost") }
                        }.font(JRBarTokens.TypeStyle.section.font)
                        ForEach(history.activeDaysNewestFirst) { day in
                            GridRow {
                                Text(day.date).gridColumnAlignment(.leading)
                                Text(UsageFormat.tokens(day.tokensIn))
                                Text(UsageFormat.tokens(day.tokensOut))
                                Text(UsageFormat.tokens(day.cacheRead))
                                Text(UsageFormat.tokens(day.totalTokens))
                                if showCost {
                                    Text(cost(day.costUsd, approximate: history.costsApproximate))
                                }
                            }
                        }
                    }.padding(.top, JRBarTokens.Space.sm)
                }
            }
        }
        .font(JRBarTokens.TypeStyle.callout.font).monospacedDigit().textSelection(.enabled)
    }

    private var currency: String { history.pricing?.currency ?? "USD" }
}
