import AppKit
import JRBarCore

/// The Menu Bar utility with macOS's switches doing the hiding: the spacer
/// stays folded, hidden apps are the ones switched off, and every way to
/// open them opens the Hidden Items List.
extension MenuBarUtility {
    /// The switches do the hiding right now.
    var switchesStand: Bool { switches?.standing == true }

    func wireSwitches() {
        guard let switches else { return }
        switches.settings = { [weak self] in self?.settings().curation.switches ?? .init() }
        switches.update = { [weak self] change in self?.update { change(&$0.curation.switches) } }
        switches.overlay = { [weak self] in self?.activeOverlay }
        switches.olderChoices = { [weak self] in self?.savedHiddenList() ?? [] }
        switches.changed = { [weak self] in
            guard let self else { return }
            self.engineVersion += 1
            MenuBarItemLister.noteBarActivity()
            if self.running { self.hider.reconcile() }
        }
        RunningApps.shared.addListener { [weak switches] change in
            switches?.appsChanged(launched: Set(change.launched.compactMap(\.bundleID)),
                                  quit: Set(change.quit.compactMap(\.bundleID)))
        }
    }

    /// The switches reach every hidden app: no spacer, no covers.
    var switchesAlone: Bool { switchesStand && placesLeft.hidden.isEmpty }

    /// Whether macOS's switch, not the item's place, decides about it.
    func hasSwitch(_ item: MenuBarItem) -> Bool {
        switchesStand && switches?.canSwitch(item.bundleID) == true
    }

    func isSwitchedOff(_ item: MenuBarItem) -> Bool {
        !MenuBarItemLister.isProtected(item) && switches?.hides(item.bundleID) == true
    }

    /// Looks at the bar for items the switches cannot reach.
    func readPlacesLeft() {
        guard switchesStand else {
            placesLeft = MenuBarPlacesLeft()
            return
        }
        let controls = hider.controlFrames()
        let row = hider.rowRect()
        placesLeft.read(
            items: hider.listItems(), sections: liveSettings().sections, row: row,
            otherRows: MenuBarItemLister.menuBarRows().filter { $0 != row },
            icon: controls.hidden.flatMap { $0.intersects(row) ? $0.maxX - controls.hiddenGlyph : nil },
            hasSwitch: { self.hasSwitch($0) }, wasOnBar: { self.switches?.isAllowed($0.bundleID) == true })
    }

    /// What the hider works from. A cover pick on an app with a switch gives
    /// way to the switch.
    func hiderSettings() -> MenuBarSettings {
        var live = liveSettings()
        guard switchesStand else { return live }
        live.sections = live.sections.filter { !placesLeft.switched.contains($0.key) }
        return live
    }

    /// The apps the icon still hides beside the switches, for the card.
    var namesHiddenByPlace: [String] {
        let items = (lastPlan.hidden + lastPlan.alwaysHidden).filter { placesLeft.hidden.contains($0.id) }
        return Set(items.map { $0.bundleID.map(appName(for:)) ?? $0.displayName }).sorted()
    }

    /// The hider's plan with the switched-off items put back in as hidden.
    /// While the switches work alone nothing else is hidden, wherever it sits.
    nonisolated static func arranged(_ plan: MenuBarHidePlan, alone: Bool, off: [MenuBarItem]) -> MenuBarHidePlan {
        var out = plan
        if alone {
            out.shown = plan.shown + plan.hidden + plan.alwaysHidden
            out.hidden = off
            out.alwaysHidden = []
        } else {
            out.hidden += off
        }
        return out
    }

    var switchContent: MenuBarSwitchContent {
        guard let switches else { return .off }
        return .make(settings: settings().curation.switches, outcome: switches.outcome, chosenOn: switches.chosenOn,
                     items: listedItems) { self.appName(for: $0) }
    }

    func perform(_ action: MenuBarSwitchContent.Action) {
        switch action {
        case .allow: switches?.allowAccess()
        case .confirm: switches?.confirm()
        case .tryAgain: switches?.tryAgain()
        case .startAgain: switches?.startAgain()
        case .openSettings:
            guard let url = URL(string: "x-apple.systempreferences:com.apple.ControlCenter-Settings.extension") else { return }
            DesktopServices.automatic.open(url)
        }
        engineVersion += 1
    }
}
