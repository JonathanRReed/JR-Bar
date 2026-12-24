import Foundation
import Testing
import JRBarCore
@testable import JRBarApp

@Suite struct UsageChartPreparationTests {
    @Test func tokenPointsKeepRowAndStackOrder() {
        let history = UsageHistory(provider: "claude", range: "30d", days: [
            .init(date: "2026-10-03", tokensIn: 10, tokensOut: 5, cacheRead: 2),
            .init(date: "invalid", tokensIn: 900),
            .init(date: "2026-10-01", tokensIn: 4, tokensOut: 3, cacheRead: 1),
            .init(date: "2026-10-03", tokensIn: 20, tokensOut: 7, cacheRead: 6),
        ])
        let points = UsageChartPreparation.points(history, range: .month, metric: .tokens)
        #expect(points.map(\.kind) == ["Cache reads", "Input", "Output", "Cache reads", "Input", "Output", "Cache reads", "Input", "Output"])
        #expect(points.map(\.value) == [2, 10, 5, 1, 4, 3, 6, 20, 7])
        #expect(points[0].date == points[6].date)
    }

    @Test func costPointsKeepExactAmountsWithoutChangingTheirOrder() {
        let history = UsageHistory(provider: "claude", range: "30d", days: [
            .init(date: "2026-10-03", costUsd: 0.125),
            .init(date: "2026-10-01", costUsd: 0),
            .init(date: "2026-10-03", costUsd: 0.25),
        ])
        let points = UsageChartPreparation.points(history, range: .month, metric: .cost)
        #expect(points.map(\.kind) == ["Cost", "Cost", "Cost"])
        #expect(points.map(\.value) == [0.125, 0, 0.25])
    }

    @Test func weekUsesHoursButAnEmptyHourListFallsBackToDays() {
        let history = UsageHistory(provider: "claude", range: "7d", days: [
            .init(date: "2026-10-01", tokensIn: 400),
        ], hours: [
            .init(hour: "invalid", tokensIn: 900),
            .init(hour: "2026-10-01T12:00", tokensIn: 10, tokensOut: 5, cacheRead: 2),
        ])
        #expect(UsageChartPreparation.usesHours(history, range: .week))
        #expect(UsageChartPreparation.points(history, range: .week, metric: .tokens).map(\.value) == [2, 10, 5])
        #expect(UsageChartPreparation.points(history, range: .month, metric: .tokens).map(\.value) == [0, 400, 0])
        var withoutHours = history
        withoutHours.hours = []
        #expect(!UsageChartPreparation.usesHours(withoutHours, range: .week))
        #expect(UsageChartPreparation.points(withoutHours, range: .week, metric: .tokens).map(\.value) == [0, 400, 0])
    }

    @Test func nonemptyInvalidHoursDoNotBorrowDailyData() {
        let history = UsageHistory(provider: "claude", range: "7d", days: [
            .init(date: "2026-10-01", tokensIn: 400),
        ], hours: [.init(hour: "invalid", tokensIn: 900)])
        #expect(UsageChartPreparation.points(history, range: .week, metric: .tokens).isEmpty)
    }

    @Test func epochHoursTakePrecedence() {
        let history = UsageHistory(provider: "claude", range: "7d", hours: [
            .init(hour: "invalid", at: 1_800_000_000, tokensIn: 11, costUsd: 0.1),
            .init(hour: "invalid", at: 1_800_000_000, tokensIn: 22, costUsd: 0.2),
        ])
        let selected = Date(timeIntervalSince1970: 1_800_000_000)
        #expect(UsageChartPreparation.points(history, range: .week, metric: .cost).map(\.date) == [selected, selected])
    }

    @Test func emptyDataStaysAbsent() {
        let empty = UsageHistory(provider: "claude", range: "365d")
        #expect(UsageChartPreparation.points(empty, range: .year, metric: .tokens).isEmpty)
    }

}
