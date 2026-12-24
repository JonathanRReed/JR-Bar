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
        #expect(utility.switchesStand)
        #expect(utility.hider.forcedReveal() == [.hidden, .alwaysHidden], "the icon keeps its natural width")
        let left = item("net.example.clip", x: 100), chat = item("net.example.chat", x: 1200)
        let raw = MenuBarHidePlan(shown: [chat], hidden: [left])
        let plan = MenuBarUtility.arranged(raw, standing: true) { utility.switches?.hides($0) == true }
        #expect(plan.hidden == [chat] && plan.shown == [left], "a place left of the icon hides nothing now")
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
        #expect(!utility.switchesStand && utility.hider.forcedReveal().isEmpty)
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
        inputs.noRoom = true
        #expect(MenuBarHidingStatus.assess(inputs).headline == "Hiding 2 apps")
        #expect(MenuBarCardCopy.status(inputs) == "JR-Bar is hiding 2 apps.")
    }

    @Test func anImportNeverTurnsTheSwitchesOn() {
        var file = UtilitiesState()
        file.menuBar.curation.switches = MenuBarSwitchSettings(enabled: true, confirmed: true, apps: ["net.example.chat"])
        let result = SettingsBundle.utilitiesForImport(file, over: UtilitiesState())
        #expect(result.state.menuBar.curation.switches == MenuBarSwitchSettings())
        #expect(result.needsYourOK.contains("Menu Bar app switches"))
    }
}
