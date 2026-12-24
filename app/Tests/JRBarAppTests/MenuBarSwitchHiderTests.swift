import Foundation
import JRBarCore
import JRBarTestSupport
import Testing
@testable import JRBarApp

/// The switches as the utility drives them: settings in, icons out.
@MainActor
@Suite struct MenuBarSwitchHiderTests {
    @MainActor
    private final class Rig {
        let store = FakeSwitchStore(SwitchFixture.bar)
        let records = FakeSwitchRecords()
        var saved = MenuBarSwitchSettings()
        var overlay: MenuBarOverlay.Kind?
        var running: Set<String> = []
        var active = true
        lazy var hider = MenuBarSwitchHider(store: store, records: records) { true }

        init(_ saved: MenuBarSwitchSettings = .init()) {
            self.saved = saved
            hider.settings = { [unowned self] in self.saved }
            hider.update = { [unowned self] change in
                var next = self.saved
                change(&next)
                guard next != self.saved else { return }
                self.saved = next
                self.hider.apply(active: self.active)
            }
            hider.overlay = { [unowned self] in self.overlay }
            hider.runningApps = { [unowned self] in self.running }
            hider.olderChoices = { ["net.example.chat", "net.example.vpn", "net.example.gone", "com.apple.Passwords"] }
        }

        static func hiding(_ apps: String...) -> Rig {
            let rig = Rig(MenuBarSwitchSettings(enabled: true, confirmed: true, apps: apps))
            rig.hider.apply(active: true)
            return rig
        }
    }

    @Test func offReadsNothing() {
        let rig = Rig()
        rig.hider.apply(active: true)
        #expect(rig.store.reads == 0 && rig.hider.outcome == nil && !rig.hider.standing)
    }

    @Test func turningItOnShowsTheOlderChoicesAndWaits() {
        let rig = Rig()
        rig.hider.setEnabled(true)
        #expect(rig.saved.apps == ["net.example.chat"], "only apps with a switch of their own that is on")
        #expect(rig.store.writes == 0 && !rig.hider.standing)
        rig.hider.setHidden(true, app: "net.example.clip")
        #expect(rig.store.writes == 0, "still only a draft")
        rig.hider.confirm()
        #expect(rig.hider.standing)
        #expect(rig.store.allowed("net.example.chat") == false && rig.store.allowed("net.example.clip") == false)
    }

    @Test func turningItOffRestoresAndAsksAgainNextTime() {
        let rig = Rig.hiding("net.example.chat")
        #expect(rig.store.allowed("net.example.chat") == false)
        rig.hider.setEnabled(false)
        #expect(rig.store.allowed("net.example.chat") == true && !rig.hider.standing)
        rig.hider.setEnabled(true)
        #expect(rig.saved.apps == ["net.example.chat"], "the picks are kept")
        #expect(rig.store.allowed("net.example.chat") == true, "but nothing is hidden before a new yes")
    }

    @Test func turningTheUtilityOffRestores() {
        let rig = Rig.hiding("net.example.chat")
        rig.hider.apply(active: false)
        #expect(rig.store.allowed("net.example.chat") == true && !rig.hider.standing)
    }

    @Test func quitRestoresAndNothingSwitchesOffAgain() {
        let rig = Rig.hiding("net.example.chat")
        rig.hider.finish()
        rig.hider.apply(active: true)
        #expect(rig.store.allowed("net.example.chat") == true)
        #expect(rig.saved.apps == ["net.example.chat"], "the next launch hides it again")
        let next = MenuBarSwitches(store: rig.store, records: rig.records).sync(wanted: ["net.example.chat"])
        #expect(next.chosenOn.isEmpty && next.off == ["net.example.chat"])
    }

    @Test func aLaunchAfterACrashRepairsEvenWithTheOptionOff() {
        let rig = Rig()
        rig.store.set("net.example.chat", false)
        rig.records.record.apps = ["net.example.chat": .off]
        rig.hider.apply(active: false)
        #expect(rig.store.allowed("net.example.chat") == true && rig.records.record.apps.isEmpty)
    }

    @Test func showEverythingRestoresAndComingBackHidesAgain() {
        let rig = Rig.hiding("net.example.chat")
        rig.overlay = .showEverything
        rig.hider.apply(active: true)
        #expect(rig.store.allowed("net.example.chat") == true)
        #expect(rig.hider.standing, "the spacer stays away meanwhile")
        rig.overlay = nil
        rig.hider.apply(active: true)
        #expect(rig.store.allowed("net.example.chat") == false)
    }

    @Test func hideAllTakesRunningAppsAndGivesThemBack() {
        let rig = Rig.hiding("net.example.chat")
        rig.running = ["net.example.clip", "net.example.vpn", "com.jonathanreed.jrbar", "com.apple.Passwords"]
        rig.overlay = .hideEverything
        rig.hider.apply(active: true)
        #expect(rig.hider.outcome?.off == ["net.example.chat", "net.example.clip"])
        rig.overlay = nil
        rig.hider.apply(active: true)
        #expect(rig.hider.outcome?.off == ["net.example.chat"] && rig.store.allowed("net.example.vpn") == false)
    }

    @Test func aSwitchTurnedOnInSystemSettingsLeavesThePicks() {
        let rig = Rig.hiding("net.example.chat", "net.example.clip")
        rig.store.set("net.example.chat", true)
        rig.hider.appsChanged(launched: [], quit: [MenuBarSwitchHider.systemSettings])
        #expect(rig.saved.apps == ["net.example.clip"] && rig.hider.chosenOn == ["net.example.chat"])
        #expect(rig.store.allowed("net.example.chat") == true)
        rig.hider.setHidden(true, app: "net.example.chat")
        #expect(rig.store.allowed("net.example.chat") == false, "hiding it here again is the newer choice")
    }

    @Test func otherAppsComingAndGoingWriteNothing() {
        let rig = Rig.hiding("net.example.chat")
        let (reads, writes) = (rig.store.reads, rig.store.writes)
        for app in ["net.example.one", "net.example.two"] {
            rig.hider.appsChanged(launched: [app], quit: [])
            rig.hider.appsChanged(launched: [], quit: [app])
        }
        #expect(rig.store.reads == reads && rig.store.writes == writes)
    }

    @Test func aPickedAppThatLaunchesLateIsHidden() {
        let rig = Rig.hiding("net.example.late")
        rig.store.add(SwitchFixture.entry("net.example.late"))
        rig.hider.appsChanged(launched: ["net.example.late"], quit: [])
        #expect(rig.store.allowed("net.example.late") == false)
    }

    @Test func pickingAHelperPicksTheSwitchThatCoversIt() {
        let rig = Rig(MenuBarSwitchSettings(enabled: true, confirmed: true, apps: []))
        let f = SwitchFixture.self
        rig.store.add(f.entry("net.example.suite", places: [f.app("net.example.a"), f.app("net.example.b")]))
        rig.hider.apply(active: true)
        rig.hider.setHidden(true, app: "net.example.a")
        #expect(rig.saved.apps == ["net.example.suite"])
        #expect(rig.hider.hides("net.example.b") && rig.hider.hides("net.example.a") && !rig.hider.hides("net.example.chat"))
    }

    @Test func losingAccessHandsHidingBackToTheSpacer() {
        let rig = Rig.hiding("net.example.chat")
        rig.store.reading = .noAccess
        rig.hider.tryAgain()
        #expect(!rig.hider.standing && rig.hider.outcome?.off == ["net.example.chat"])
    }

    @Test func tryingAgainTellsTheBarToRedraw() {
        let rig = Rig.hiding("net.example.chat")
        var redraws = 0
        rig.hider.changed = { redraws += 1 }
        rig.hider.tryAgain()
        #expect(redraws == 1)
    }

    @Test(.hangGuard) func theWatchFollowsTheFileWhenItIsReplaced() async throws {
        let url = FileManager.default.temporaryDirectory.appending(path: UUID().uuidString)
        try Data("a".utf8).write(to: url)
        defer { try? FileManager.default.removeItem(at: url) }
        let (changes, seen) = AsyncStream.makeStream(of: Data.self)
        let watch = MenuBarSwitchWatch(path: url.path) { seen.yield((try? Data(contentsOf: url)) ?? Data()) }
        watch.start()
        defer { watch.stop() }
        var next = changes.makeAsyncIterator()
        for text in ["b", "c"] {
            try Data(text.utf8).write(to: url, options: .atomic)
            while await next.next() != Data(text.utf8) {}
        }
    }
}
