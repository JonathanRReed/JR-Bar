import Foundation
import Testing
@testable import JRBarCore

struct SignedIntegerOverflowTests {
    @Test("CoreUsageTokens.total does not trap when fields sum past Int.max")
    func coreUsageTokensTotalOverflow() {
        let tokens = CoreUsageTokens(input: Int.max, cachedInput: 10, output: 10)
        #expect(tokens.total == Int.max)
    }

    @Test("SessionUsageTokens.total and cacheShare do not trap on extreme counters")
    func sessionUsageTokensOverflow() {
        let tokens = SessionUsageTokens(input: Int.max, cachedInput: Int.max, output: Int.max)
        #expect(tokens.total == Int.max)
        #expect(tokens.cacheShare == 0.5)
    }

    @Test("UsageHistoryDay and UsageHistory totalTokens saturate instead of trapping")
    func usageHistoryTotalsOverflow() {
        let day = UsageHistoryDay(
            date: "2026-12-06",
            tokensIn: Int.max,
            tokensOut: 100,
            cacheRead: 100,
            costUsd: 1.0
        )
        #expect(day.totalTokens == Int.max)

        let history = UsageHistory(
            provider: "claude",
            range: "week",
            days: [day, day],
            hours: []
        )
        #expect(history.totalTokens == Int.max)
    }

    @Test func lifecycleCountsPastIntMaxDoNotTrap() {
        let data = Data(#"{"agents":{"lifecycle_counts":{"idle":9223372036854775807,"ended":5}}}"#.utf8)
        #expect(AgentMonitorFeed.reduce(data).detail == "9223372036854775807 sessions, nothing live")
    }

    @Test func punchCardCellsSaturate() {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        let hour = UsageHistoryHour(hour: "2026-12-06T09:00", at: 1_796_547_600, tokensIn: Int.max)
        let card = UsagePunchCard.build(hours: [hour, hour], calendar: calendar)
        #expect(card.cells.flatMap { $0 }.max() == Int.max)
    }
}
