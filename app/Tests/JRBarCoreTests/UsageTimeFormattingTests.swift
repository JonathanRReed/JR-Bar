import Foundation
import Testing
@testable import JRBarCore

@Suite("Usage clock formatting")
struct UsageTimeFormattingTests {
    private static let stamp = 1_800_000_000.0
    private static let locales = ["en_US", "en_GB", "fr_FR", "ar_EG", "th_TH"]
    private static let representativePairs = [("en_US", "GMT"), ("ar_EG", "America/Chicago"), ("th_TH", "Asia/Kolkata")]

    @Test(arguments: representativePairs)
    func clockMatchesFoundation(localeID: String, zoneID: String) throws {
        let locale = Locale(identifier: localeID)
        let zone = try #require(TimeZone(identifier: zoneID))
        let reference = DateFormatter()
        reference.locale = locale
        reference.timeZone = zone
        reference.setLocalizedDateFormatFromTemplate("jm")
        for offset in [0.0, 60, 3600, 86400] {
            let epoch = Self.stamp + offset
            let expected = reference.string(from: Date(timeIntervalSince1970: epoch))
            #expect(UsageTime.clock(epoch, locale: locale, timeZone: zone) == expected)
        }
    }

    @Test(arguments: representativePairs)
    func resetMatchesFoundation(localeID: String, zoneID: String) throws {
        let locale = Locale(identifier: localeID)
        let zone = try #require(TimeZone(identifier: zoneID))
        for days in [1.0, 8] {
            let epoch = Self.stamp + days * 86400
            let reference = DateFormatter()
            reference.locale = locale
            reference.timeZone = zone
            reference.setLocalizedDateFormatFromTemplate(days < 7 ? "EEEjm" : "MMM d jm")
            let expected = reference.string(from: Date(timeIntervalSince1970: epoch))
            #expect(UsageTime.resetLine(epoch, now: Self.stamp, locale: locale, timeZone: zone) == "Resets " + expected)
        }
    }

    @Test func concurrentClocksKeepTheirConfiguration() async {
        await withTaskGroup(of: Bool.self) { group in
            for index in 0..<40 {
                group.addTask {
                    let locale = Locale(identifier: Self.locales[index % Self.locales.count])
                    let zone = TimeZone(secondsFromGMT: index % 3 * 3600)!
                    let epoch = Self.stamp + Double(index) * 3600
                    let reference = DateFormatter()
                    reference.locale = locale
                    reference.timeZone = zone
                    reference.setLocalizedDateFormatFromTemplate("jm")
                    let expected = reference.string(from: Date(timeIntervalSince1970: epoch))
                    return UsageTime.clock(epoch, locale: locale, timeZone: zone) == expected
                }
            }
            for await matches in group { #expect(matches) }
        }
    }

    @Test(arguments: representativePairs)
    func keepAwakeClockMatchesFoundation(localeID: String, zoneID: String) throws {
        var reading = KeepAwakeReading(state: .off)
        reading.locale = Locale(identifier: localeID)
        reading.timeZone = try #require(TimeZone(identifier: zoneID))
        let reference = DateFormatter()
        reference.locale = reading.locale
        reference.timeZone = reading.timeZone
        reference.setLocalizedDateFormatFromTemplate("jmm")
        let date = Date(timeIntervalSince1970: Self.stamp)
        #expect(reading.clock(date) == reference.string(from: date))
    }

    @Test func oldConfigurationsAreEvicted() {
        let cache = UsageDateFormatters()
        let locale = Locale(identifier: "en_US")
        let zone = TimeZone(secondsFromGMT: 0)!
        let first = cache.withFormatter(locale: locale, timeZone: zone, format: .template("jm")) { $0 }
        for hour in 1...UsageDateFormatters.capacity {
            let otherZone = TimeZone(secondsFromGMT: hour * 3600)!
            _ = cache.withFormatter(locale: locale, timeZone: otherZone, format: .template("jm")) { $0 }
        }
        let rebuilt = cache.withFormatter(locale: locale, timeZone: zone, format: .template("jm")) { $0 }
        #expect(rebuilt !== first)
    }
}
