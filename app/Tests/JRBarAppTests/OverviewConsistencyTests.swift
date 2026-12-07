import AppKit
import JRBarCore
import Testing
@testable import JRBarApp

@MainActor
struct OverviewConsistencyTests {
    @Test func expiredStaleWindowsDoNotCreateColumns() {
        let providers = OverviewConsistencyRenderProofTests.providers
        let names = UsageOverviewTable.windowNames(providers: providers,
            now: OverviewConsistencyRenderProofTests.now, connected: true)
        #expect(names == ["5h", "7d Fable", "Daily"])
        let stale = providers.first { $0.id == "antigravity" }!
        #expect(stale.windows.count == 2, "The provider detail retains the saved windows")
        let namesWhileOffline = UsageOverviewTable.windowNames(providers: providers,
            now: OverviewConsistencyRenderProofTests.now, connected: false)
        #expect(namesWhileOffline == names)
    }

    @Test func providerWordsAndTones() {
        let states: [(String, UsageStatus)] = [
            ("needs_consent", .needsConsent), ("needs_sign_in", .needsSignIn),
            ("disabled", .off), ("stale", .stale),
        ]
        for (raw, status) in states {
            let provider = CoreProviderUsage(id: "codex", state: raw)
            let link = OverviewLinkage.links(.init(providers: [provider])).last!
            #expect(link.usageStatus == status)
        }
    }

    @Test func canonicalDeviceStateAndNames() {
        let devices = [
            CoreDevice(id: "pro", kind: "pro", name: "Legacy Pro", connected: true, enabled: false),
            CoreDevice(id: "dot", kind: "dot", name: "SidePulse Dot", connected: false),
            CoreDevice(id: "bar", kind: "screen_bar", enabled: true),
        ]
        let links = OverviewLinkage.links(.init(connected: true, devices: devices,
            deck: DeckDevice(name: "Legacy deck", connected: true), deckEnabled: false))
            .filter { $0.group == .devices }
        #expect(links.map(\.title) == ["SidePulse", "PulseDot", "Screen Bar", "Creator Micro 2"])
        #expect(links.map(\.subtitle) == ["Off", "Not connected", "Connected", "Off"])
    }

    @Test func titlebarReservesItsSpace() {
        let controller = OverviewWindowController(store: OverviewStore(core: CoreModel()))
        let window = controller.makeWindow()
        defer { window.close() }
        #expect(!window.isVisible)
        #expect(!window.styleMask.contains(.fullSizeContentView))
        #expect(window.contentLayoutRect.height < window.frame.height)
    }
}
