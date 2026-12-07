import Foundation
import Testing
@testable import JRBarCore

struct NonGregorianISODateTests {

    @Test func invalidGregorianDaysAreRejected() {
        #expect(HistoryDayParse.date("2026-02-31") == nil)
        #expect(HistoryDayParse.date("2026--02-01") == nil)
        #expect(HistoryDayParse.date("2028-02-29") != nil)
    }
    @Test("HistoryDayParse.date interprets YYYY-MM-DD in Gregorian even under Buddhist and Japanese calendars")
    func historyDayParseNonGregorian() throws {
        var gregorian = Calendar(identifier: .gregorian)
        gregorian.timeZone = TimeZone(identifier: "UTC")!

        for identifier in [Calendar.Identifier.buddhist, .japanese, .islamicCivil, .hebrew] {
            var userCalendar = Calendar(identifier: identifier)
            userCalendar.timeZone = TimeZone(identifier: "UTC")!

            let parsed = try #require(HistoryDayParse.date("2026-12-06", calendar: userCalendar))
            let year = gregorian.component(.year, from: parsed)
            let month = gregorian.component(.month, from: parsed)
            let day = gregorian.component(.day, from: parsed)
            #expect(year == 2026)
            #expect(month == 12)
            #expect(day == 6)
        }
    }

    @Test(arguments: [Calendar.Identifier.buddhist, .japanese])
    func usageDaysHoursAndSparklineStayGregorian(identifier: Calendar.Identifier) throws {
        let utc = try #require(TimeZone(identifier: "UTC"))
        var gregorian = Calendar(identifier: .gregorian)
        gregorian.timeZone = utc
        var reader = Calendar(identifier: identifier)
        reader.timeZone = utc
        let day = try #require(HistoryDayParse.date("2026-12-06", calendar: reader))
        let parts = gregorian.dateComponents([.year, .month, .day], from: day)
        #expect([parts.year, parts.month, parts.day] == [2026, 12, 6])
        let hour = try #require(HistoryDayParse.hour("2026-12-06T09:00", timeZone: utc))
        #expect(gregorian.component(.year, from: hour) == 2026)
        #expect(gregorian.component(.hour, from: hour) == 9)
        let history = UsageHistory(provider: "claude", range: "week",
                                   days: [UsageHistoryDay(date: "2026-12-06", tokensIn: 40)], hours: [])
        let end = try #require(gregorian.date(from: DateComponents(year: 2026, month: 12, day: 6, hour: 12)))
        #expect(UsageSparkline.tokensPerDay(history, endingOn: end, count: 2, calendar: reader) == [0, 40])
    }

    @Test func wireShapesParseAsBefore() {
        #expect(HistoryDayParse.date("2026-9-16") != nil)
        #expect(HistoryDayParse.date("2026-09") == nil)
        #expect(HistoryDayParse.hour("2026-09-16T14") != nil)
        #expect(HistoryDayParse.hour("2026-09-16") == nil)
    }
}
