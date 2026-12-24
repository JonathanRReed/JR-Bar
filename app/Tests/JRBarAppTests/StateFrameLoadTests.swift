import AppKit
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore
import JRBarUI

@MainActor
@Suite("State frames under load", .serialized)
struct StateFrameLoadTests {
    @Test func theAttachedPanelKeepsItsHostAndReopensWithCurrentFacts() async throws {
        let one = PanelRowsMemoTests.session("one")
        let two = PanelRowsMemoTests.session("two")
        let three = PanelRowsMemoTests.session("three")
        let four = PanelRowsMemoTests.session("four")
        let (core, store) = PanelRowsMemoTests.liveStore([one, two, three])
        store.providerList.readRows = { [] }
        let panel = PanelController(store: store)
        var evaluations = 0
        #if DEBUG
        var renderedSessions: [String] = []
        var renderedUsage: [String] = []
        var renderedAsks: [String] = []
        store.onPanelBody = { [weak store] in
            guard let store else { return }
            evaluations += 1
            renderedSessions = store.core.allSessions.map(\.id)
            renderedUsage = store.panelUsage.map(\.id)
            renderedAsks = store.askRows.map(\.id)
        }
        #endif
        panel.open()
        let host = try #require(panel.hosting)
        _ = host.fittingSize
        #expect(store.readoutClockIsRunning)
        panel.trimClosedContent()
        #expect(panel.hosting === host)
        panel.close()
        await drainMainQueue()
        // Kept for the next open, but out of its window: SwiftUI goes on
        // evaluating a view in an ordered-out one.
        #expect(panel.hosting === host && host.window == nil)
        #expect(!store.readoutClockIsRunning)
        let parkedClock = store.readoutClock.now
        let parked = evaluations
        let ask = CoreAsk(session: "four", kind: "permission", summary: "Example")
        let window = CoreUsageWindow(name: "5h", usedPct: 21)
        let usage = CoreUsage(providers: [CoreProviderUsage(id: "codex", windows: [window])])
        for index in 1...48 {
            let changingRow = PanelRowsMemoTests.session("two", since: Double(index))
            var state = PanelRowsMemoTests.state(index + 1, index < 24 ? [changingRow, one, four] : [four, changingRow])
            if index == 48 {
                state.asks = [ask]
                state.usage = usage
            }
            core.apply(.state(state))
            await drainMainQueue()
        }
        #expect(store.readoutClock.now == parkedClock)
        #if DEBUG
        #expect(evaluations == parked)
        #endif
        print("P3_PANEL_ATTACHED frames=48 bodies=\(evaluations - parked) clock_running=\(store.readoutClockIsRunning)")
        panel.open()
        defer { panel.close() }
        #expect(panel.hosting === host)
        #expect(store.visibleRowIDs == ["four", "two"])
        #expect(store.panelUsage.map(\.id) == ["codex"])
        #expect(store.askRows.map(\.id) == ["four"])
        #if DEBUG
        #expect(renderedSessions == ["four", "two"])
        #expect(renderedUsage == ["codex"])
        #expect(renderedAsks == ["four"])
        #endif
    }

    @Test func closingDismissesPanelPopoversAndKeepsTheirDraftsAfterPressure() async throws {
        let (_, store) = PanelRowsMemoTests.liveStore([PanelRowsMemoTests.session("first")])
        let panel = PanelController(store: store)
        weak var originalHost: NSView?
        autoreleasepool {
            panel.open()
            originalHost = panel.hosting
            store.devicesShown = true
            store.accountToName = CoreProviderUsage(id: "claude")
            store.accountName = "Half typed"
            let devices = store.popoverBinding(get: { store.devicesShown }, set: { store.devicesShown = $0 })
            let account = store.popoverBinding(get: { store.accountToName != nil }, set: {
                if !$0 { store.accountToName = nil }
            })
            #expect(devices.wrappedValue && account.wrappedValue)
            panel.close()
            #expect(!devices.wrappedValue && !account.wrappedValue)
            devices.wrappedValue = false
            account.wrappedValue = false
            panel.trimClosedContent()
        }
        await drainMainQueue()
        #expect(panel.hosting == nil)
        #expect(originalHost == nil)
        panel.open()
        defer { panel.close() }
        #expect(panel.hosting != nil)
        #expect(store.accountName == "Half typed")
        #expect(store.accountToName?.id == "claude")
        #expect(store.devicesShown)
        let devices = store.popoverBinding(get: { store.devicesShown }, set: { store.devicesShown = $0 })
        #expect(devices.wrappedValue)
        devices.wrappedValue = false
        #expect(!store.devicesShown)
    }
}
