import JRBarTestSupport
import JRBarCore
import JRBarUI
import Testing
@testable import JRBarApp

/// The menu-bar meters only show a figure as live when it is: a provider
/// the daemon marks stale is drawn faint, and a window whose reset has
/// passed is drawn unread.
@MainActor
@Suite("Menu bar meter staleness", .renderProofAppearance)
struct StatusMeterStalenessTests {
    static let now: Double = 1_800_000_000

    static func claude(state: String? = "ready", fidelity: String? = "official",
                       used: Double? = 40, resetsIn: Double? = 3600) -> CoreProviderUsage {
        let window = CoreUsageWindow(key: "five-hour", name: "5h", usedPct: used,
                                     resetsAt: resetsIn.map { now + $0 })
        return CoreProviderUsage(id: "claude", windows: [window], fidelity: fidelity, state: state)
    }

    static func reading(_ usage: CoreProviderUsage) -> AppDelegate.MeterReading {
        AppDelegate.meterReading(of: usage, window: usage.windows.first, now: now)
    }

    @Test func aStaleProviderKeepsItsFigureFlagged() {
        let byState = Self.reading(Self.claude(state: "stale", used: 19))
        #expect(byState == AppDelegate.MeterReading(fraction: 0.19, stale: true, current: false))
        let byFidelity = Self.reading(Self.claude(fidelity: "stale"))
        #expect(byFidelity.stale && byFidelity.fraction == 0.4)
        let shouted = Self.reading(Self.claude(state: "STALE"))
        #expect(shouted.stale)
    }

    @Test func aLapsedWindowHasNoReading() {
        // Ready, but the window the figure belongs to reset a minute ago.
        let lapsed = Self.reading(Self.claude(used: 88, resetsIn: -60))
        #expect(lapsed == AppDelegate.MeterReading(fraction: nil, stale: false, current: false))
        let atTheReset = Self.reading(Self.claude(resetsIn: 0))
        #expect(atTheReset.fraction == nil, "the reset moment itself starts the new window")
    }

    @Test func theLiveCheckCaseIsUnreadAndStale() {
        // What the menu bar showed on 2026-09-24: Claude stale at 19 %,
        // its 5 h window reset 37 minutes earlier, drawn as a live fill.
        let usage = Self.claude(state: "stale", used: 19, resetsIn: -37 * 60)
        let got = Self.reading(usage)
        #expect(got == AppDelegate.MeterReading(fraction: nil, stale: true, current: false))
        var meter = StatusItemController.meter(for: "claude", fraction: got.fraction, approximate: false)
        meter.stale = got.stale
        #expect(meter.isUnknown)
        #expect(meter.readout == "Claude no reading (stale)")
    }

    @Test func noResetTimeAndNoFigureAreLeftAlone() {
        let noReset = Self.reading(Self.claude(resetsIn: nil))
        #expect(noReset == AppDelegate.MeterReading(fraction: 0.4, stale: false, current: true))
        let unmeasured = Self.reading(Self.claude(used: nil))
        #expect(unmeasured == AppDelegate.MeterReading(fraction: nil, stale: false, current: true))
        let windowless = AppDelegate.meterReading(of: Self.claude(), window: nil, now: Self.now)
        #expect(windowless == AppDelegate.MeterReading(fraction: nil, stale: false, current: true))
    }

    // MARK: The previews

    @Test func thePreviewsDrawWhatTheBarDraws() {
        // Settings' style picker and Setup's icon step use this meter, so
        // they show the live-check case unread and a stale figure faint.
        let lapsed = StatusItemController.previewMeter(
            for: Self.claude(state: "stale", used: 19, resetsIn: -37 * 60), document: nil, now: Self.now)
        #expect(lapsed.isUnknown)
        #expect(lapsed.stale)
        let stillOpen = StatusItemController.previewMeter(
            for: Self.claude(state: "stale", used: 62, resetsIn: 2 * 3600), document: nil, now: Self.now)
        #expect(stillOpen.fraction == 0.62)
        #expect(stillOpen.stale)
        #expect(stillOpen.warning == .none)
        let fresh = StatusItemController.previewMeter(for: Self.claude(), document: nil, now: Self.now)
        #expect(fresh.fraction == 0.4)
        #expect(!fresh.stale)
    }

}
