import Foundation
import Testing
import JRBarCore
@testable import JRBarApp

/// `AquariumBehavior` is the tank's personality layer (docs/TOYS.md):
/// seeded schedules — who rolls, who dozes, who's golden, who wears
/// the gold trim — pure functions of a seed and a clock.
@Suite("Aquarium behavior")
struct AquariumBehaviorTests {
    @Test("the gold trim needs a streak and a grown fish")
    func goldTrim() {
        #expect(!AquariumBehavior.hasGoldTrim(streakDays: 0, stage: 2))
        #expect(!AquariumBehavior.hasGoldTrim(streakDays: 2, stage: 2))
        #expect(!AquariumBehavior.hasGoldTrim(streakDays: 3, stage: 0))
        #expect(!AquariumBehavior.hasGoldTrim(streakDays: 3, stage: 1))
        #expect(AquariumBehavior.hasGoldTrim(streakDays: 3, stage: 2))
        #expect(AquariumBehavior.hasGoldTrim(streakDays: 9, stage: 2))
    }

    @Test("idlers doze at night and never by day")
    func doze() {
        // The night factor bottoms at -1 at t = 180.
        let dayT = 180.0
        for seed: UInt64 in 0..<60 {
            #expect(AquariumBehavior.doze(seed: seed, at: dayT) == 0)
        }
    }

    @Test("the clock's night runs nine-to-six with blended edges")
    func realTimeNight() {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        func at(_ hour: Int, _ minute: Int = 0) -> Date {
            calendar.date(from: DateComponents(year: 2026, month: 9, day: 20,
                                               hour: hour, minute: minute))!
        }
        #expect(AquariumBehavior.realTimeNight(at: at(0), calendar: calendar) == 1)
        #expect(AquariumBehavior.realTimeNight(at: at(5, 59), calendar: calendar) == 1)
        #expect(AquariumBehavior.realTimeNight(at: at(21), calendar: calendar) == 1)
        #expect(AquariumBehavior.realTimeNight(at: at(23, 30), calendar: calendar) == 1)
        #expect(AquariumBehavior.realTimeNight(at: at(12), calendar: calendar) == 0)
        #expect(AquariumBehavior.realTimeNight(at: at(8), calendar: calendar) == 0)
        #expect(AquariumBehavior.realTimeNight(at: at(18, 59), calendar: calendar) == 0)
        // The edges blend, not snap: mid-dawn and mid-dusk are partial.
        let dawn = AquariumBehavior.realTimeNight(at: at(7), calendar: calendar)
        #expect(dawn > 0 && dawn < 1)
        let dusk = AquariumBehavior.realTimeNight(at: at(20), calendar: calendar)
        #expect(dusk > 0 && dusk < 1)
    }
}
