import JRBarTestSupport
import AppKit
import JRBarCore
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Usage polish", .serialized, .renderProofAppearance)
@MainActor
struct UsagePolishTests {
    static let now = 1_800_000_000.0

    static var provider: CoreProviderUsage {
        CoreProviderUsage(id: "claude", windows: [
            CoreUsageWindow(name: "5h", usedPct: 42, resetsAt: now + 3900),
            CoreUsageWindow(name: "7d", usedPct: 18, resetsAt: now + 86400),
        ], state: "ready", creditsRemaining: 0.4, readAt: now - 97)
    }

    @Test func overviewButtonSpeaksItsFigures() throws {
        let row = UsageOverviewProviderRow(provider: Self.provider, name: "Claude", now: Self.now,
            connected: true, windowNames: ["5h", "7d"], columnWidth: 76, snapshotReceivedAt: Self.now,
            today: UsageHistoryDay(date: "2027-01-15", tokensIn: 1000, tokensOut: 234, costUsd: 0.12),
            showCost: true, select: {})
        let host = NSHostingView(rootView: row.frame(width: 500))
        host.frame.size = host.fittingSize
        host.layoutSubtreeIfNeeded()
        #expect(PolishRound2Tests.buttonLabels(host).contains("Claude"))
        let values = PolishRound2Tests.elements(host).compactMap {
            PolishRound2Tests.accessibilityValue($0, "accessibilityValue") as? String
        }
        #expect(values.contains(row.spokenValue))
        #expect(row.spokenValue.contains("5-hour. 42 percent used. Resets in 65 minutes"))
        #expect(row.spokenValue.contains("7-day. 18 percent used"))
        #expect(row.spokenValue.contains("Today's tokens including cache reads: 1234"))
        #expect(row.spokenValue.contains("Estimated cost: $0.12"))
    }

    @Test func emptyOffStaleAndResetReadingsHaveSpokenStates() {
        let empty = CoreProviderUsage(id: "grok", state: "ready")
        let emptyRow = UsageGaugeRow(provider: empty, name: "Grok", now: Self.now,
            style: .compact, windowNames: ["5h", "7d"])
        #expect(emptyRow.accessibilityValue == "No reading")
        var off = Self.provider
        off.reason = CoreProviderUsage.usageOffReason
        #expect(UsageGaugeRow(provider: off, name: "Claude", now: Self.now).accessibilityValue == "Off")
        var stale = Self.provider
        stale.state = "stale"
        let staleRow = UsageGaugeRow(provider: stale, name: "Claude", now: Self.now, snapshotReceivedAt: Self.now)
        #expect(staleRow.accessibilityValue.contains("Stale"))
        #expect(staleRow.accessibilityValue.contains("Read 1 minute ago"))
        let expired = CoreUsageWindow(name: "5h", usedPct: 42, resetsAt: Self.now - 60)
        let reading = UsageGaugeReading(window: expired, provider: stale, now: Self.now)
        #expect(reading.percentUsed == nil)
        #expect(reading.accessibilityLabel.contains("Reset 1 minute ago"))
        #expect(!reading.accessibilityLabel.contains("42 percent"))
    }

    @Test(arguments: ["Grok", "Grok · Team account"])
    func emptyCompactRowFitsThePanelHeight(_ name: String) {
        var provider = CoreProviderUsage(id: "grok", state: "ready")
        provider.incident = "Sample service delay"
        let gauge = UsageGaugeRow(provider: provider, name: name, now: Self.now,
            style: .compact, windowNames: ["5h", "7d"], onOpen: {})
        #expect(gauge.accessibilityValue.contains("Sample service delay"))
        let host = NSHostingView(rootView: UsageGaugeRow(provider: provider, name: name, now: Self.now,
            style: .compact, windowNames: ["5h", "7d"], onOpen: {}).frame(width: 320))
        host.frame.size = host.fittingSize
        host.layoutSubtreeIfNeeded()
        #expect(host.fittingSize.height <= 44)
    }

    @Test func invalidResetsHaveNoSpokenDate() {
        for reset in [0.0, -1, .infinity, .nan, Date.distantFuture.timeIntervalSince1970 + 1] {
            let window = CoreUsageWindow(name: "5h", usedPct: 42, resetsAt: reset)
            let reading = UsageGaugeReading(window: window, provider: Self.provider, now: Self.now)
            #expect(!reading.accessibilityLabel.contains("Reset "))
            #expect(!reading.accessibilityLabel.contains("Resets in"))
        }
    }

    @Test func detailWindowButtonsSpeakResetUnits() {
        let host = NSHostingView(rootView: UsageGaugeRow(provider: Self.provider, name: "Claude",
            now: Self.now, style: .detail, onInspect: { _ in }).frame(width: 600))
        host.frame.size = host.fittingSize
        host.layoutSubtreeIfNeeded()
        let labels = PolishRound2Tests.buttonLabels(host)
        #expect(labels.contains { $0.contains("5-hour. 42 percent used. Resets in 65 minutes") })
        #expect(labels.contains { $0.contains("7-day. 18 percent used") })
    }

    @Test func unknownPaceHasOneSummaryAndNoBadge() {
        let core = WindowsRenderProofTests.liveCore(CoreState(usage: CoreUsage(providers: [Self.provider])))
        let store = UsageCenterStore(core: core)
        store.now = Date(timeIntervalSince1970: Self.now)
        let detail = UsageProviderDetail(provider: Self.provider, store: store, showCost: false)
        let inspection = detail.inspection(for: Self.provider.windows[0])
        #expect(!inspection.showsVerdict)
        #expect(inspection.summaryText.contains("42% used"))
        #expect(inspection.summaryText.contains("Resets "))
    }

    @Test func readingAgesAndRunLengthsHoldWholeMinutes() {
        #expect(UsageGaugeReading.age(provider: Self.provider, now: Self.now, snapshotReceivedAt: Self.now) == "Read 1m ago")
        #expect(UsageGaugeReading.age(provider: Self.provider, now: Self.now + 20, snapshotReceivedAt: Self.now) == "Read 1m ago")
    }

}
