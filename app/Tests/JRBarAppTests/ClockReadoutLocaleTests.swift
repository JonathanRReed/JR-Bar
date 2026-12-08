import Foundation
import Testing
@testable import JRBarApp

@Suite("Clock and date readout locales")
@MainActor
struct ClockReadoutLocaleTests {
    @Test(arguments: ["en-US-u-hc-h12", "en-GB-u-hc-h23"])
    func clocksUseTheSelectedHourCycle(_ identifier: String) throws {
        let date = Date(timeIntervalSince1970: 1_796_561_109)
        let locale = Locale(identifier: identifier)
        let timeZone = try #require(TimeZone(secondsFromGMT: 0))
        let expected = date.formatted(Date.FormatStyle(
            date: .omitted, time: .standard, locale: locale, timeZone: timeZone
        ))
        #expect(LogTail.timeLabel(date, locale: locale, timeZone: timeZone) == expected)
        #expect(ReconstructedTimelineView.timeLabel(date, locale: locale, timeZone: timeZone) == expected)
    }

    @Test(arguments: ["en-GB", "fr-FR", "ja-JP"])
    func usageDaysUseLocalCalendarWordsAndOrder(_ identifier: String) throws {
        let locale = Locale(identifier: identifier)
        let utc = try #require(TimeZone(secondsFromGMT: 0))
        let date = Date(timeIntervalSince1970: 1_796_561_109)
        let expected = date.formatted(Date.FormatStyle(locale: locale, timeZone: utc)
            .weekday(.abbreviated).month(.abbreviated).day())
        #expect(UsageGraphView.readoutLabel("2026-12-06", locale: locale) == expected)
    }
}
