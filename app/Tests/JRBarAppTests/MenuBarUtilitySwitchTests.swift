import CoreGraphics
import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

/// The Menu Bar utility while macOS's switches do the hiding.
@MainActor
@Suite struct MenuBarUtilitySwitchTests {
    private let store = FakeSwitchStore(SwitchFixture.bar)
    private let records = FakeSwitchRecords()

    @MainActor private final class Box { var settings = MenuBarSettings(enabled: false) }

    /// A utility that never starts its engines: the switches are driven by
    /// hand and the plan is given.
    private func utility(_ box: Box) -> MenuBarUtility {
        box.settings.curation.switches = MenuBarSwitchSettings(enabled: true, confirmed: true, apps: ["net.example.chat"])
        let utility = MenuBarUtility()
        utility.settings = { box.settings }
        utility.onSettingsChange = { box.settings = $0; utility.switches?.apply(active: true) }
        let switches = MenuBarSwitchHider(store: store, records: records) { true }
        utility.switches = switches
        switches.runningApps = { [] }
        switches.apply(active: true)
        return utility
    }

    private func item(_ app: String, x: CGFloat) -> MenuBarItem {
        MenuBarItem(id: app, ownerPID: 7, ownerName: app, bounds: CGRect(x: x, y: 4, width: 24, height: 24),
                    title: nil, windowID: 0, bundleID: app)
    }

    @Test func theSpacerFoldsAndNothingElseIsHidden() {
        let utility = utility(Box())
        #expect(utility.switchesAlone)
        #expect(utility.hider.forcedReveal() == [.hidden, .alwaysHidden], "the icon keeps its natural width")
        let left = item("net.example.clip", x: 100), chat = item("net.example.chat", x: 1200)
        let plan = MenuBarUtility.arranged(MenuBarHidePlan(hidden: [left]), alone: true, off: [chat])
        #expect(plan.hidden == [chat] && plan.shown == [left], "a place left of the icon hides nothing now")
    }

    /// Reconciles the real hider against a made-up bar with the icon at
    /// 1200 to 1224, long enough for the bar to count as still.
    private func lengths(_ utility: MenuBarUtility, _ items: @escaping @MainActor () -> [MenuBarItem]) -> CGFloat? {
        let row = CGRect(x: 0, y: 0, width: 1728, height: 33)
        let hider = utility.hider
        var time: TimeInterval = 0, length: CGFloat = 24
        hider.shuttersSuppressed = true
        hider.elapsedSource = { time }
        hider.listItems = items
        hider.pointerHolds = { false }
        hider.listingIsComplete = { true }
        hider.listingIsScanned = { false }
        hider.rowRect = { row }
        hider.allowsPositionCovers = { false }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.guessedFitEdge = { 900 }
        hider.spacerCeiling = { 860 }
        hider.controlFrames = {
            MenuBarControlFrames(hidden: CGRect(x: 1224 - length, y: 0, width: length, height: 33),
                                 hiddenGlyph: 24, minimumGlyph: 24, hasHost: true)
        }
        hider.setControlLength = { length = $1 }
        for _ in 0..<12 {
            hider.reconcile()
            time += MenuBarSeat.settle
        }
        return hider.assignedLengths[.hidden]
    }

    @Test func withEveryHiddenAppSwitchedTheIconAsksForNoSpacerAndNothingIsCovered() {
        let box = Box()
        let utility = utility(box)
        box.settings.hideShownWhileRevealing = true
        box.settings.sections = ["net.example.clip": .alwaysHidden]
        // The switched-off app still reports its old place, on the icon.
        let items = [item("net.example.chat", x: 1204), item("net.example.clip", x: 1000)]
        #expect(lengths(utility) { items } == 24)
        let plan = utility.hider.lastPlan
        #expect(plan.hiddenCovers.isEmpty && plan.shownCovers.isEmpty && plan.dividerDrawn)
        #expect(utility.lastPlan.hidden.map(\.id) == ["net.example.chat"])
        #expect(utility.lastPlan.shown.map(\.id) == ["net.example.clip"])
    }

    @Test func anAppWithoutASwitchKeepsTheSpacer() {
        let utility = utility(Box())
        let items = [item("net.example.chat", x: 1240), item("net.example.new", x: 1000)]
        let length = lengths(utility) { items }
        #expect((length ?? 0) > 200, "the spacer reaches for the item macOS cannot switch")
        #expect(!utility.switchesAlone && utility.namesHiddenByPlace.count == 1)
        #expect(Set(utility.lastPlan.hidden.map(\.id)) == ["net.example.chat", "net.example.new"])
    }

    @Test func onlyPlacesTheSwitchesCannotReachCount() {
        let row = CGRect(x: 0, y: 0, width: 1728, height: 33)
        var places = MenuBarPlacesLeft()
        // The second display's bar starts under our own, so both touch an item.
        let other = CGRect(x: -800, y: 20, width: 1000, height: 33)
        func read(_ items: [MenuBarItem], _ sections: [String: MenuBarItemSection] = [:], icon: CGFloat? = 1200,
                  listed: Bool = false, others: [CGRect] = []) -> Set<String> {
            places.read(items: items, sections: sections, row: row, otherRows: others, icon: icon,
                        hasSwitch: { $0.id == "chat" }, wasOnBar: { _ in listed })
            return places.hidden
        }
        let pushed = item("new", x: -400)
        #expect(read([item("chat", x: 100), item("new", x: 1300)]).isEmpty, "a switch, or right of the icon")
        #expect(read([item("chat", x: 1300)], ["chat": .alwaysHidden]).isEmpty, "the switch outranks a cover")
        #expect(read([item("new", x: 1300)], ["new": .alwaysHidden]) == ["new"], "a cover of the person's own")
        #expect(read([pushed]) == ["new"], "still asked for while the spacer keeps it off")
        #expect(read([item("new", x: 1300)]).isEmpty, "dragged right of the icon")
        #expect(read([pushed]).isEmpty, "an item macOS never drew asks for nothing")
        #expect(read([pushed], listed: true) == ["new"])
        #expect(read([pushed], listed: true, others: [other]).isEmpty, "it stands on the other display")
        #expect(read([item("new", x: 100)], others: [other]) == ["new"], "our own bar comes first")
        #expect(read([item("new", x: 100)], icon: nil) == ["new"], "the icon is off the bar: no new answer")
    }

    @Test func theUninstallerPutsBackWhatACrashLeft() {
        records.record.apps = ["net.example.chat": .off, "net.example.clip": .off]
        store.set("net.example.chat", false)
        // The person turned clip back on after the crash.
        #expect(MenuBarSwitchHider.putBack(store: store, records: records))
        #expect(store.allowed("net.example.chat") == true && store.allowed("net.example.clip") == true)
        #expect(store.allowed("net.example.vpn") == false, "theirs stays off")
        #expect(records.record.apps.isEmpty)
        let reads = store.reads
        #expect(MenuBarSwitchHider.putBack(store: store, records: records) && store.reads == reads, "no note, no look")
        records.record.apps = ["net.example.chat": .off]
        store.reading = .noAccess
        #expect(!MenuBarSwitchHider.putBack(store: store, records: records))
    }

    @Test func picksGoToTheSwitches() {
        let box = Box()
        let utility = utility(box)
        utility.lastPlan = MenuBarHidePlan(shown: [item("net.example.clip", x: 900)], hidden: [item("net.example.chat", x: 0)])
        #expect(utility.effectiveSection(for: utility.lastPlan.hidden[0]) == .hidden)
        utility.setSection(.hidden, for: "net.example.clip")
        utility.setSection(.shown, for: "net.example.chat")
        #expect(store.allowed("net.example.clip") == false && store.allowed("net.example.chat") == true)
        #expect(box.settings.sections.isEmpty, "no cover is written")
    }

    @Test func withoutTheSwitchesTheDividerHidesAsBefore() {
        let utility = utility(Box())
        store.reading = .noAccess
        utility.switches?.apply(active: true)
        #expect(!utility.switchesStand && !utility.switchesAlone && utility.hider.forcedReveal().isEmpty)
    }

    @Test func turningTheUtilityOffAndQuittingRestore() {
        let box = Box()
        let first = utility(box)
        #expect(store.allowed("net.example.chat") == false)
        first.applySettings()
        #expect(store.allowed("net.example.chat") == true, "the utility is off in these settings")
        let second = utility(box)
        #expect(store.allowed("net.example.chat") == false)
        second.stop(forQuit: true)
        #expect(store.allowed("net.example.chat") == true && records.record.apps.isEmpty)
    }

    @Test func theCardSaysHowManyAppsAreHidden() {
        var inputs = MenuBarHidingStatus.Inputs()
        inputs.switchedOff = 2
        #expect(MenuBarHidingStatus.assess(inputs).headline == "Hiding 2 apps")
        inputs.noRoom = true
        #expect(MenuBarCardCopy.status(inputs) != "JR-Bar is hiding 2 apps.", "no room for the icon comes first")
        inputs.noRoom = false
        #expect(MenuBarCardCopy.status(inputs) == "JR-Bar is hiding 2 apps.")
        inputs.hiddenByPlace = ["Clip"]
        #expect(MenuBarHidingStatus.assess(inputs).headline == "Hiding 3 apps")
        #expect(MenuBarHidingStatus.assess(inputs).detail.contains("cannot hide Clip"))
    }

    @Test func anImportNeverTurnsTheSwitchesOn() {
        var file = UtilitiesState()
        file.menuBar.curation.switches = MenuBarSwitchSettings(enabled: true, confirmed: true, apps: ["net.example.chat"])
        let result = SettingsBundle.utilitiesForImport(file, over: UtilitiesState())
        #expect(result.state.menuBar.curation.switches == MenuBarSwitchSettings())
        #expect(result.needsYourOK.contains("Menu Bar app switches"))
    }
}
