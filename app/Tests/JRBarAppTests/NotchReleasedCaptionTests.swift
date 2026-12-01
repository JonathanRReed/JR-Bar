import Foundation
import JRBarCore
import JRBarUI
import Testing
@testable import JRBarApp

@Suite("Released notch caption strings")
@MainActor
struct NotchReleasedCaptionTests {
    @Test func releaseResetAndRunOutStrings() throws {
        // dfdda736, 0.10.3. Locale changes clock formatting, not English copy.
        let now = 1_767_272_400.0 // Thu Jan 1 2026 13:00 UTC
        let locale = Locale(identifier: "en_US")
        let zone = TimeZone(secondsFromGMT: 0)!
        let cases: [(Double, String)] = [
            (2520, "in 42m"), (6000, "2:40\u{202F}PM"), (86400, "Fri 1:00\u{202F}PM")
        ]
        for (offset, expected) in cases {
            #expect(UsageTime.resetLine(now + offset, now: now, locale: locale, timeZone: zone, captionStyle: .compact) == expected)
        }
        #expect(UsageTime.runOutForms(at: now + 2520, now: now, captionStyle: .compact)
            == ["Runs out in 42m", "Out in 42m", "42m left", "42m left"])
        let (panel, _, _) = UsageForecastSurfaceTests.fixture("runs out")
        var meter = try #require(UsageCenterStore.notchMeters(core: panel.core, now: panel.now).first)
        let visibleResets: [(Double, [String])] = [
            (2520, ["resets in 42m", "42m"]),
            (6000, ["resets in 1h 40m", "1h 40m"]),
            (86400, ["resets in 1d", "1d"])
        ]
        var resetMeter = meter
        resetMeter.forecast = nil
        resetMeter.usage = nil
        for (offset, strings) in visibleResets {
            resetMeter.resetsAt = now + offset
            #expect(NotchMeterCaption(meter: resetMeter, now: Date(timeIntervalSince1970: now)).forms == strings)
        }
        let caption = NotchMeterCaption(meter: meter, now: panel.now)
        #expect(caption.forms == ["Runs out in 2h", "Out in 2h", "2h left", "2h left"])
        meter.forecast = nil
        meter.resetsAt = panel.now.timeIntervalSince1970 + 2520
        let reset = NotchMeterCaption(meter: meter, now: panel.now)
        #expect(reset.forms == ["resets in 42m", "42m"])
        if var provider = meter.usage {
            provider.fidelity = "stale"
            provider.windows[0].resetsAt = meter.resetsAt
            meter.usage = provider
        }
        let stale = NotchMeterCaption(meter: meter, now: panel.now)
        #expect(stale.forms == ["resets in 42m", "42m"])
        #expect(stale.reading?.resetFootnote == "in 42m")
    }

    @Test func theCardsMeterNumberIsTheBarePercentItsColumnFits() throws {
        // dfdda736, 0.10.3: "42%" in a 34-point column. "42% used" belongs
        // to the panel and the windows; in the card it wrapped onto two lines.
        let (panel, _, _) = UsageForecastSurfaceTests.fixture("runs out")
        var meter = try #require(UsageCenterStore.notchMeters(core: panel.core, now: panel.now).first)
        for (value, text) in [(0.0, "0%"), (4.4, "4%"), (42.0, "42%"), (81.0, "81%"), (100.0, "100%")] {
            meter.percent = value
            #expect(meter.cardPercentText == text)
            #expect(!meter.cardPercentText.contains("used"))
        }
        meter.percent = nil
        #expect(meter.cardPercentText == "—")
        #expect(meter.percentText == "No reading")
    }

    @Test func theCardsOwnWordsAreDecidedNotInherited() {
        // 0.10.3 (dfdda736) said "Flick an ear" and "Agent Overview". The
        // hint now names what Settings calls the slots, Marks, and the
        // button carries the window's one name.
        #expect(NotchCardWords.flickHint
            == "Flick a mark outward to hide it · swipe the bar sideways to bring it back")
        #expect(NotchCardWords.agentsButton == "Agents")
    }
}
