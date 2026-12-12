import Foundation
import JRBarTestSupport
import Testing
@testable import JRBarApp
@testable import JRBarCore

@MainActor
@Suite("Menu bar icon style startup", .hangGuard)
struct MenuBarIconStyleStartupTests {
    @Test func swapKeepsHiddenProvidersAndDoesNotChangeThePanel() throws {
        let store = SettingsStore(core: CoreModel(socketPath: "/tmp/jrbar-meter-order-unused.sock"))
        let panel = store.providerList.preferences
        var state = try JSONDecoder().decode(AppState.self, from: Data("{}".utf8))
        #expect(state.menuBarMeterOrder.isEmpty)
        store.saveMeterOrder = { state.menuBarMeterOrder = $0 }
        let saved = ["claude", "cursor", "codex"]
        let visible = ["claude", "codex", "grok"]
        store.setMeterOrder(MeterOrder.swapping("claude", with: "grok", shown: visible, saved: saved))
        let data = try JSONEncoder().encode(state)
        let restored = try JSONDecoder().decode(AppState.self, from: data)
        #expect(restored.menuBarMeterOrder == ["grok", "cursor", "codex", "claude"])
        #expect(store.providerList.preferences == panel)
        #expect(MeterOrder.swapping("other", with: "grok", shown: visible, saved: saved) == saved)
        store.setMeterOrder([])
        #expect(state.menuBarMeterOrder.isEmpty)
    }

    @Test func swapCanBringAnOverflowMeterIntoTheFirstSlot() {
        let ids = ["claude", "codex", "cursor", "grok", "factory", "hermes", "devin"]
        let rows = ids.map { CoreProviderUsage(id: $0, windows: [CoreUsageWindow(name: "5h", usedPct: 20)]) }
        let order = MeterOrder.swapping("claude", with: "devin", shown: ids, saved: [])
        let arranged = MeterOrder.arranged(rows, order: order)
        #expect(arranged.map(\.id) == ["devin", "codex", "cursor", "grok", "factory", "hermes", "claude"])
        #expect(MeterOrder.arranged(rows, order: []) == rows)
    }

    @Test func failedMeterSaveKeepsTheDisplayedOrder() {
        let store = SettingsStore(core: CoreModel(socketPath: "/tmp/jrbar-meter-save-unused.sock"))
        store.saveMeterOrder = { _ in throw CocoaError(.fileWriteNoPermission) }
        store.setMeterOrder(["codex", "claude"])
        #expect(store.meterOrder.isEmpty)
        #expect(store.lastError != nil)
    }

    enum Launch: String, CaseIterable {
        case delayedConnection, connected, editedBeforeConnection
    }

    @Test(arguments: Launch.allCases)
    func writesLatestStyleOnce(launch: Launch) async throws {
        let core = CoreModel(socketPath: "/tmp/jrbar-icon-style-test-unused.sock")
        let store = SettingsStore(core: core)
        var writes: [JSONValue] = []
        store.settingWriter = { path, value in
            #expect(path.description == "menu_bar_icon_style")
            #expect(core.connection.isConnected)
            writes.append(value)
            core.apply(.settings(CoreSettings(
                generation: writes.count,
                document: .object(["menu_bar_icon_style": value]))))
            return CoreReply(id: "icon-style", ok: true, result: .object(["value": value]))
        }
        if launch == .connected { core.handle(.connected) }
        store.seedMenuBarIconStyle(.meters)
        #expect(store.menuBarIconStyle == "meters")
        #expect(store.lastError == nil)

        let expected: String
        if launch == .editedBeforeConnection {
            store.menuBarIconStyle = "agents"
            expected = "agents"
        } else {
            expected = "meters"
        }
        if launch != .connected {
            store.syncMenuBarIconStyleIfConnected()
            #expect(store.flush("menu_bar_icon_style") == nil)
            #expect(writes.isEmpty)
            #expect(store.lastError == nil)
            core.handle(.connected)
            store.syncMenuBarIconStyleIfConnected()
        }

        let synced = await yieldUntil { !writes.isEmpty && store.pendingWrites == 0 }
        try #require(synced)
        #expect(writes == [.string(expected)])
        #expect(store.lastError == nil)

        core.handle(.disconnected(reason: "synthetic disconnect"))
        store.syncMenuBarIconStyleIfConnected()
        core.handle(.connected)
        store.syncMenuBarIconStyleIfConnected()
        #expect(store.flush("menu_bar_icon_style") == nil)
        #expect(writes == [.string(expected)])
        #expect(store.lastError == nil)
    }
}
