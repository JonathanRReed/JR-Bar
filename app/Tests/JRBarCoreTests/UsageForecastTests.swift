import Foundation
import Testing
@testable import JRBarCore

@Suite("Usage forecast")
struct UsageForecastTests {
    static let now: Double = 1_788_982_892
    static let utc = TimeZone(identifier: "UTC")!

    @Test("zero pace: nothing burning, the reading says so")
    func zeroPace() {
        let window = CoreUsageWindow(name: "5h", usedPct: 39, resetsAt: Self.now + 2 * 3600)
        let forecast = UsageForecaster.forecast(window: window, daemon: CoreUsageForecast(pace: "under", ratePctPerHour: 0), now: Self.now)
        #expect(forecast.verdict == .comfortable)
        #expect(forecast.source == .daemon)
        #expect(forecast.ratePctPerHour == 0)
        #expect(forecast.rateText == nil)
        #expect(forecast.headline(now: Date(timeIntervalSince1970: Self.now), timeZone: Self.utc) == "Comfortable: 39% used, nothing burning right now")
        #expect(!forecast.isCritical)
    }

    @Test("exhausted: 100 % used regardless of pace")
    func exhausted() {
        let window = CoreUsageWindow(name: "5h", usedPct: 100, resetsAt: Self.now + 75 * 60)
        let forecast = UsageForecaster.forecast(window: window, daemon: CoreUsageForecast(exhaustsAt: Self.now - 60, pace: "ahead"), now: Self.now)
        #expect(forecast.verdict == .exhausted)
        #expect(forecast.isCritical)
        #expect(forecast.remainingPct == 0)
        #expect(forecast.pace == "ahead")
        #expect(forecast.headline(now: Date(timeIntervalSince1970: Self.now), timeZone: Self.utc) == "Used up: the 5h window \(UsageTime.resetLine(Self.now + 4500, now: Self.now, timeZone: Self.utc).replacingOccurrences(of: "Resets", with: "resets"))")
    }

    @Test("a pace the reset outruns is comfortable")
    func resetFirst() {
        let window = CoreUsageWindow(name: "5h", usedPct: 60, resetsAt: Self.now + 20 * 60)
        let forecast = UsageForecaster.forecast(window: window, daemon: CoreUsageForecast(pace: "under", ratePctPerHour: 60), now: Self.now)
        #expect(forecast.verdict == .comfortable)
        #expect(forecast.rateText == "60%/h")
        #expect(forecast.headline(now: Date(timeIntervalSince1970: Self.now), timeZone: Self.utc) == "Comfortable: 60% used, resets before you'd hit it")
    }

    @Test("the daemon's date is the date")
    func daemonWins() {
        let window = CoreUsageWindow(name: "5h", usedPct: 91, resetsAt: Self.now + 2 * 3600)
        let daemon = CoreUsageForecast(exhaustsAt: Self.now + 38 * 60, pace: "ahead")
        let forecast = UsageForecaster.forecast(window: window, daemon: daemon, now: Self.now)
        #expect(forecast.source == .daemon)
        #expect(forecast.pace == "ahead")
        guard case .runsOut(let at) = forecast.verdict else {
            Issue.record("expected runsOut, got \(forecast.verdict)"); return
        }
        #expect(at == Self.now + 38 * 60)
        #expect(abs((forecast.ratePctPerHour ?? 0) - 9 / (38.0 / 60)) < 0.01)
    }

    @Test("no forecast from the daemon: no pace yet, and none made up")
    func unknown() {
        let window = CoreUsageWindow(name: "7d", usedPct: 61, resetsAt: nil)
        let forecast = UsageForecaster.forecast(window: window, daemon: nil, now: Self.now)
        #expect(forecast.verdict == .unknown)
        #expect(forecast.source == UsageForecast.Source.none)
        #expect(forecast.headline(now: Date(timeIntervalSince1970: Self.now), timeZone: Self.utc) == "61% used · no pace yet")
    }

    @Test("a refused pace carries the daemon's reason, not a date")
    func daemonGuardWins() {
        let window = CoreUsageWindow(name: "5h", usedPct: 40, resetsAt: Self.now + 3 * 3600)
        let guarded = CoreUsageForecast(exhaustsAt: nil, pace: "guarded", reason: "reset_boundary", samples: 1)
        let forecast = UsageForecaster.forecast(window: window, daemon: guarded, now: Self.now)
        guard case .guarded(let reason) = forecast.verdict else {
            Issue.record("expected guarded, got \(forecast.verdict)"); return
        }
        #expect(reason == "reset_boundary")
        #expect(forecast.source == .daemon)
        #expect(forecast.guardReason == "reset_boundary")
        #expect(!forecast.isCritical)
        #expect(forecast.headline(now: Date(timeIntervalSince1970: Self.now), timeZone: Self.utc)
            == "40% used · window just reset; pace resumes as readings arrive")
        // An unrecognized guard reason still reads honestly.
        let other = UsageForecaster.forecast(window: window,
                                             daemon: CoreUsageForecast(pace: "guarded", reason: "no_such_reason"),
                                             now: Self.now)
        #expect(other.headline(now: Date(timeIntervalSince1970: Self.now), timeZone: Self.utc) == "40% used · no pace yet")
        let under = UsageForecaster.forecast(window: window,
                                             daemon: CoreUsageForecast(exhaustsAt: nil, pace: "under"), now: Self.now)
        #expect(under.verdict == .comfortable && under.source == .daemon)
    }

    @Test("a forecast that does not add up is unknown, never a date")
    func degenerate() {
        let window = CoreUsageWindow(name: "5h", usedPct: 50, resetsAt: Self.now + 3600)
        // A daemon forecast with no exhaustion time and no samples still carries its pace word.
        let paceOnly = UsageForecaster.forecast(window: window, daemon: CoreUsageForecast(exhaustsAt: nil, pace: "behind"), now: Self.now)
        #expect(paceOnly.verdict == .unknown)
        #expect(paceOnly.pace == "behind")
        // 99.96 % counts as exhausted; 99.9 % does not.
        let nearly = CoreUsageWindow(name: "5h", usedPct: 99.96, resetsAt: nil)
        #expect(UsageForecaster.forecast(window: nearly, daemon: nil, now: Self.now).verdict == .exhausted)
        #expect(UsageForecaster.forecast(window: nearly, daemon: nil, now: Self.now).headline(now: Date(timeIntervalSince1970: Self.now), timeZone: Self.utc) == "Used up: the 5h window is exhausted")
        let almost = CoreUsageWindow(name: "5h", usedPct: 99.9, resetsAt: nil)
        #expect(UsageForecaster.forecast(window: almost, daemon: nil, now: Self.now).verdict == .unknown)
        // A daemon exhaustion in the past is "used up" even below 100 %.
        let past = UsageForecaster.forecast(window: window, daemon: CoreUsageForecast(exhaustsAt: Self.now - 1, pace: nil), now: Self.now)
        #expect(past.verdict == .unknown)
        #expect(past.source == .daemon)
    }

    @Test("relative and clock formatting")
    func formatting() {
        let now = Date(timeIntervalSince1970: Self.now)
        #expect(UsageForecast.relative(to: Self.now + 10, now: now) == "now")
        #expect(UsageForecast.relative(to: Self.now + 4 * 60, now: now) == "in 4m")
        #expect(UsageForecast.relative(to: Self.now + 72 * 60, now: now) == "in 1h 12m")
        #expect(UsageForecast.relative(to: Self.now + 30 * 3600, now: now) == "in 1d 6h")
        #expect(UsageForecast.clock(Self.now, timeZone: Self.utc, locale: Locale(identifier: "en_GB")) == "19:41")
        let twelveHour = UsageForecast.clock(Self.now, timeZone: Self.utc, locale: Locale(identifier: "en_US"))
        #expect(twelveHour.hasPrefix("7:41") && twelveHour.hasSuffix("PM"), "a 12-hour locale reads its own clock: \(twelveHour)")
    }
}
