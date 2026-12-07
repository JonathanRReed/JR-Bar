import Foundation
import Testing
@testable import JRBarCore

struct LocalePeriodFormattingTests {
    @Test func arabicThursdayKeepsItsLetters() throws {
        let locale = Locale(identifier: "ar_SA")
        let utc = try #require(TimeZone(identifier: "UTC"))
        let calendar = Calendar(identifier: .gregorian)
        let target = try #require(calendar.date(from: DateComponents(
            timeZone: utc, year: 2026, month: 12, day: 3, hour: 21)))
        let timestamp = target.timeIntervalSince1970
        let forms = UsageTime.runOutForms(at: timestamp, now: timestamp - 2 * 86400,
                                          locale: locale, timeZone: utc, style: .clock)
        #expect(forms.count == 4)
        #expect(forms.allSatisfy { $0.contains("خميس") })
    }
}
