import Foundation
import JRBarCore
import Testing

@Suite("Shared wording")
struct WordingTests {

    @Test func batteryThresholdTruncatesToWholePercent() {
        #expect(UsageNumber.thresholdPercent(5.9) == "5 %")
        #expect(UsageNumber.thresholdPercent(5) == "5 %")
    }

    @Test func tokenFormattingKeepsFiniteValuesAboveIntMax() {
        #expect(UsageFormat.tokens(1e20) == "1e+20")
        #expect(UsageFormat.tokens(5.9) == "5")
    }
    @Test func surfaceNamesHaveOneSpelling() {
        let names = [SurfaceWords.statusItem, SurfaceWords.panel, SurfaceWords.screenBar,
            SurfaceWords.notchIsland, SurfaceWords.agents, SurfaceWords.usageCenter, SurfaceWords.summary,
            SurfaceWords.history, SurfaceWords.studio, SurfaceWords.creatorMicro, SurfaceWords.palette,
            SurfaceWords.settings, SurfaceWords.toys, SurfaceWords.macControls, SurfaceWords.shelfSwitches,
            SurfaceWords.whatsNew, SurfaceWords.backgroundService]
        let expected = ["Status item", "Panel", "Screen Bar", "Notch island", "Agents", "Usage Center",
            "Summary", "History", "Studio", "Creator Micro", "Command Palette", "Settings", "Toys",
            "Mac controls", "Shelf switches", "What's New", "background service"]
        #expect(names == expected)
    }

    @Test func eventStampsUseThePersonsClockAndNameOtherDays() {
        let us = Locale(identifier: "en_US")
        let utc = TimeZone(identifier: "UTC")!
        let now = 1793232000.0 + 13 * 3600  // 13:00 UTC, 29 October 2026
        let earlierToday = now - 3_208          // 12:06:32 UTC
        #expect(UsageTime.eventStamp(earlierToday, now: now, locale: us, timeZone: utc) == "12:06:32\u{202F}PM")
        let twoDaysAgo = earlierToday - 2 * 86_400
        let other = UsageTime.eventStamp(twoDaysAgo, now: now, locale: us, timeZone: utc)
        #expect(other.hasPrefix("Oct 2") && other.hasSuffix("12:06:32\u{202F}PM"), "\(other)")
        let uk = UsageTime.eventStamp(earlierToday, now: now, locale: Locale(identifier: "en_GB"), timeZone: utc)
        #expect(uk == "12:06:32", "a 24-hour locale keeps its own clock: \(uk)")
        #expect(UsageTime.eventStamp(.nan, now: now) == "")
    }

    @Test func quotaNumbersNameTheirDirectionAndThreshold() {
        #expect(UsageNumber.used(42) == "42% used")
        #expect(UsageNumber.used(nil) == "No reading")
        #expect(UsageNumber.missingReading(age: 7200) == "No reading for 2h")
        #expect(UsageNumber.missingReading(age: nil) == "No reading")
        #expect(UsageNumber.quotaTone(18) == .normal)
        #expect(UsageNumber.quotaTone(90) == .attention)
        #expect(UsageNumber.quotaTone(99) == .attention)
        #expect(UsageNumber.quotaTone(100) == .failure)
        #expect(UsageNumber.quotaTone(80, threshold: 80) == .attention)
    }

    @Test func numbers() {
        #expect(UsageNumber.percent(nil) == "—")
        #expect(UsageNumber.percent(99.6) == "99%")
        #expect(UsageNumber.rate(2.43, approximate: true) == "≈ 2.4%/h")
        #expect(UsageNumber.rate(12.4) == "12%/h")
        #expect(UsageNumber.rateLimit(0.00123) == "≤ 0.001%/h")
    }

    @Test func paddedDurations() {
        #expect(UsageTime.duration(30) == "30s")
        #expect(UsageTime.duration(41 * 60) == "41m")
        #expect(UsageTime.duration(65 * 60) == "1h 05m")
        #expect(UsageTime.duration(3 * 86400 + 20 * 3600) == "3d 20h")
        #expect(UsageTime.ago(29) == "now")
        #expect(UsageTime.ago(30) == "30s ago")
    }

    /// "If it doesn't have minutes, just give me 1h." A whole hour or a
    /// whole day drops its zeros; a partial hour keeps its padded minutes.
    /// The daemon's `duration_words` reads the same table
    /// (tests/test_duration_words.py).
    @Test func wholeHoursDropTheMinutes() {
        let table: [(Double, String)] = [
            (3600, "1h"), (3600 + 59, "1h"), (2 * 3600, "2h"), (23 * 3600, "23h"),
            (3600 + 5 * 60, "1h 05m"), (2 * 3600 + 30 * 60, "2h 30m"),
            (86400, "1d"), (3 * 86400, "3d"), (3 * 86400 + 4 * 3600, "3d 4h"),
            (3 * 86400 + 30 * 60, "3d"), (59 * 60, "59m"), (90, "1m 30s"),
        ]
        for (seconds, words) in table {
            #expect(UsageTime.duration(seconds) == words, "\(seconds) s")
        }
    }

    @Test func localizedClockAndReset() {
        let zone = TimeZone(secondsFromGMT: 0)!
        let now = 1_700_006_400.0
        let reset = now + 86400
        #expect(UsageTime.clock(now, locale: Locale(identifier: "en_US"), timeZone: zone).contains(":00"))
        #expect(UsageTime.clock(now, locale: Locale(identifier: "en_GB"), timeZone: zone) == "00:00")
        let later = UsageTime.resetLine(reset, now: now, locale: Locale(identifier: "en_US"), timeZone: zone)
        #expect(later.contains(":00"))
        #expect(UsageTime.resetLine(now - 60, now: now) == "Reset 1m ago")
        #expect(UsageTime.runsOut(at: now + 42 * 60, now: now) == "Runs out in about 42m")
        let plain = { (epoch: Double) in
            UsageTime.resetWhen(epoch, now: now, locale: Locale(identifier: "en_US"), timeZone: zone)
                .replacingOccurrences(of: "\u{202F}", with: " ")
        }
        #expect(plain(now - 37 * 60) == "reset 37m ago")
        #expect(plain(now + 60).hasPrefix("resets ") && plain(now + 60).hasSuffix("M"), "a time inside the next day")
        #expect(plain(now + 3 * 86_400).count == "resets Tue".count, "a day after it")
    }

    @Test func countdownsUseWholeMinutesAndShortColumns() {
        #expect(UsageTime.resetLine(3418, now: 0) == "Resets in 57m")
        #expect(UsageTime.resetLine(61, now: 0) == "Resets in 2m")
        #expect(UsageTime.resetLine(1, now: 0) == "Resets now")
        #expect(UsageTime.resetLine(30, now: 0) == "Resets in 1m")
        #expect(UsageWindowLabel.column("7d Fable") == "Fable 7d")
        #expect(UsageWindowLabel.column("Gemini Weekly") == "Gemini 7d")
        #expect(UsageWindowLabel.column("Claude + GPT 5-Hour") == "Claude+GPT 5h")
    }

    @Test func tokensFormatsLargeFiniteValuesWithoutClipping() {
        #expect(UsageFormat.tokens(1e16) == "10000000.0B")
        #expect(UsageFormat.tokens(1e18) == "1000000000.0B")
        #expect(UsageFormat.tokens(Double(Int.max)) == String(format: "%.3g", Double(Int.max)))
        #expect(UsageFormat.tokens(1_500_000.0) == "1.5M")
        #expect(UsageFormat.tokens(-1.0) == "—")
    }

    @Test func columnBoundsUnboundedUnknownWindowNames() {
        let huge = Array(repeating: "word", count: 20_000).joined(separator: " ")
        let label = UsageWindowLabel.column(huge)
        #expect(!label.isEmpty)
        #expect(label.count <= UsageWindowLabel.maxColumnLength)
        #expect(UsageWindowLabel.column("Claude + Fable (Thinking)") == "Claude + Fable (Thinking)")
    }

    @Test func everyForecastBranchReportsUsed() {
        let now = Date(timeIntervalSince1970: 1_700_000_000)
        for verdict in [UsageForecast.Verdict.comfortable, .unknown, .guarded(reason: "insufficient_samples")] {
            for held in [false, true] {
                let resets: [Double?] = [nil, now.timeIntervalSince1970 + 3600]
                for reset in resets {
                    var forecast = UsageForecast(window: "5h", usedPct: 42, resetsAt: reset,
                                                 verdict: verdict, ratePctPerHour: 0, source: .none)
                    forecast.heldIdle = held
                    let line = forecast.headline(now: now)
                    #expect(line.contains("42% used"))
                    #expect(!line.contains("% left"))
                }
            }
        }
    }
}
