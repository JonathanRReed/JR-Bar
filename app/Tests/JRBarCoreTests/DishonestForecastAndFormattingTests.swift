import Foundation
import Testing
@testable import JRBarCore

struct DishonestForecastAndFormattingTests {
    @Test(arguments: [1_699_999_940.0, .nan, .infinity])
    func invalidDaemonForecastIsUnknown(exhaustsAt: Double) {
        let now = 1_700_000_000.0
        let daemon = CoreUsageForecast(exhaustsAt: exhaustsAt, pace: "ahead")
        let window = CoreUsageWindow(name: "5h", usedPct: 20, resetsAt: now + 7200, forecast: daemon)
        let verdict = UsageForecaster.forecast(window: window, daemon: daemon, samples: [], now: now)
        #expect(verdict.verdict == .unknown)
    }

    @Test(arguments: [Double.nan, .infinity, -12.34])
    func invalidCostIsUnknown(value: Double) {
        #expect(UsageFormat.cost(value) == "—")
    }

    @Test(arguments: [Double.nan, .infinity, -.infinity])
    func invalidAgeIsUnknown(value: Double) {
        let now = Date(timeIntervalSince1970: 1_700_000_000)
        #expect(UsageTime.ago(value) == "unknown")
        #expect(UsageTime.relative(to: value, now: now) == "unknown")
    }

    @Test func zeroCadenceHasNoFrequency() throws {
        let data = Data(#"{"on_ms":0,"off_ms":0}"#.utf8)
        let cadence = try JSONDecoder().decode(BlinkCadence.self, from: data)
        #expect(cadence.summary == "Unknown cadence")
    }

    @Test func unreadableDayCostIsNotAFigure() throws {
        let data = Data(#"{"days":[{"date":"2026-12-06","tokens_in":50,"cost_usd":"bad"},{"date":"2026-12-07","cost_usd":-3}],"pricing":{"estimated":false}}"#.utf8)
        let history = try JSONDecoder().decode(UsageHistory.self, from: data)
        #expect(history.days.map(\.costUsd) == [nil, nil])
        #expect(history.totalCost == nil)
        #expect(history.costHeadline == "—")
        // Absent is the daemon's zero, as before.
        let quiet = try JSONDecoder().decode(UsageHistory.self, from: Data(#"{"days":[{"date":"2026-12-06"}]}"#.utf8))
        #expect(quiet.days.first?.costUsd == 0)
    }

    @Test(arguments: [Double.nan, .infinity, -.infinity])
    func nonFinitePercentAndDurationStayUnknown(value: Double) {
        #expect(UsageNumber.percent(value) == "—")
        #expect(UsageNumber.used(value) == "No reading")
        #expect(UsageTime.duration(value) == "unknown")
    }
}
