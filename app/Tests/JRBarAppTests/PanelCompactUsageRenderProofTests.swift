import JRBarTestSupport
import AppKit
import JRBarCore
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Compact panel usage", .serialized, .renderProofAppearance)
@MainActor
struct PanelCompactUsageRenderProofTests {
    private typealias Fixture = PanelCompositionTests

    private func ownerReadings() -> [CoreProviderUsage] {
        var codex = Fixture.usage("codex")
        codex.windows = [CoreUsageWindow(name: "7d", usedPct: 23, resetsAt: Fixture.time + 172_800)]
        var claude = Fixture.usage()
        claude.windows[0].usedPct = 4
        claude.windows[1].usedPct = 81
        var devin = Fixture.usage("devin")
        devin.windows = [CoreUsageWindow(name: "7d", usedPct: 52, resetsAt: Fixture.time + 86_400)]
        var grok = Fixture.usage("grok")
        grok.windows = []
        return [codex, claude, devin, grok]
    }

    @Test func normalRowsFitTheirReservationsAtBothWidths() {
        for provider in ownerReadings() {
            for width: CGFloat in [372, 320] {
                let row = UsageGaugeRow(provider: provider, name: ProviderPalette.displayName(for: provider.id),
                    now: Fixture.time, style: .panel, windowNames: ["5h", "7d"])
                let host = NSHostingView(rootView: row.frame(width: width).fixedSize(horizontal: false, vertical: true))
                let expected: CGFloat = provider.windows.isEmpty ? 36 : 52
                #expect(host.fittingSize.height == expected)
                #expect(host.fittingSize.width == width)
                #expect(PanelComposition.usageHeight(provider) == expected)
            }
        }
    }
}
