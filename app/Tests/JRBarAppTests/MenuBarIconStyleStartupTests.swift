import JRBarTestSupport
import Testing
@testable import JRBarApp
@testable import JRBarCore

@MainActor
@Suite("Menu bar icon style startup", .hangGuard)
struct MenuBarIconStyleStartupTests {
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
