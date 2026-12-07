import Foundation
import Testing
@testable import JRBarCore

struct ScheduleClockTests {
    @Test func missingSpringHourKeepsItsScheduledLabel() throws {
        let zone = try #require(TimeZone(identifier: "America/Chicago"))
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let springDay = try #require(calendar.date(from: DateComponents(year: 2026, month: 3, day: 8, hour: 12)))
        let locale = Locale(identifier: "en_US")
        #expect(UsageTime.clock(minutes: 150, now: springDay, calendar: calendar, locale: locale).contains("2:30"))
    }

    @Test func aResetSevenCalendarDaysAwayUsesItsDate() throws {
        let zone = try #require(TimeZone(identifier: "America/Chicago"))
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let now = try #require(calendar.date(from: DateComponents(year: 2026, month: 3, day: 8)))
        let reset = try #require(calendar.date(byAdding: .day, value: 7, to: now))
        let date = UsageTime.resetDay(reset.timeIntervalSince1970, now: now.timeIntervalSince1970,
                                      locale: Locale(identifier: "en_US"), timeZone: zone)
        #expect(date == "Mar 15")
    }
}
