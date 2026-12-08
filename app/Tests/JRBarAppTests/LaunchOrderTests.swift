import Foundation
import Testing
@testable import JRBarApp

/// The daemon is spawned before the app builds its surfaces: it takes
/// seconds to be ready, and a second of construction used to sit in
/// front of it. Launching the app in a test would put a status item in
/// the real menu bar, so this reads the launch's source order instead.
@Suite("Launch order")
struct LaunchOrderTests {
    static func launchSource() throws -> String {
        let url = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appending(path: "Sources/JRBarApp/AppDelegate.swift")
        let text = try String(contentsOf: url, encoding: .utf8)
        let start = try #require(text.range(of: "func applicationDidFinishLaunching"))
        return String(text[start.lowerBound...])
    }

    @Test("the supervisor starts before the Screen Bar and the stores")
    func supervisorFirst() throws {
        let launch = try Self.launchSource()
        let supervise = try #require(launch.range(of: "startCoreSupervision(core: core, store: store)"))
        for surface in ["ScreenBarController(", "SettingsStore(core: core,",
                        "ToysStore(core: core", "UtilitiesStore(core: core"] {
            let built = try #require(launch.range(of: surface), "\(surface) is no longer built at launch")
            #expect(supervise.lowerBound < built.lowerBound, "\(surface) is built before the daemon is spawned")
        }
    }

    @Test("the Settings restart button is wired once its store exists")
    func settingsRestartWiring() throws {
        let launch = try Self.launchSource()
        let built = try #require(launch.range(of: "SettingsStore(core: core,"))
        let wired = try #require(launch.range(of: "settingsStore.onRestartService = store.onRestartCore"),
                                 "Settings is never given the restart")
        #expect(built.lowerBound < wired.lowerBound)
        #expect(!launch.contains("settingsStore?.onRestartService"), "assigned before the store exists, it is a no-op")
    }

    @Test("four boot operations follow the first status item marker")
    func iconBeforeBootWork() throws {
        let launch = try Self.launchSource()
        let item = try #require(launch.range(of: "let statusItem = StatusItemController()"))
        let mark = try #require(launch.range(of: "firstIconLatency?.ready()"))
        let operations = ["let core = CoreModel()", "let providerList = ProviderListStore(",
                          "let store = PanelStore(", "let bundledCore = startCoreSupervision("]
        var after = 0
        for operation in operations {
            let placement = try #require(launch.range(of: operation))
            if placement.lowerBound > mark.lowerBound { after += 1 }
        }
        #expect(item.lowerBound < mark.lowerBound)
        #expect(after == 4)
    }

    @MainActor
    @Test("a test host reports the first icon interval once")
    func firstIconInterval() {
        var reads = 0
        let marker = AppLatency.FirstIcon(clock: {
            reads += 1
            return reads == 1 ? 12 : 12.125
        })
        #expect(marker.ready() == 0.125)
        #expect(marker.ready() == nil)
        #expect(reads == 2)
    }

    @Test("preview configuration is checked before any remembered state is loaded")
    func previewBeforeStateIO() throws {
        let launch = try Self.launchSource()
        let check = try #require(launch.range(of: "IsolatedPreviewRuntime.readCurrent()"))
        let load = try #require(launch.range(of: "loadAppState()"))
        #expect(check.lowerBound < load.lowerBound)
    }
}
