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

    /// The hider's plan, read by switch instead of by position: a switched
    /// off app is hidden wherever its item says it is, and while the
    /// switches stand nothing else is.
    nonisolated static func arranged(_ plan: MenuBarHidePlan, standing: Bool,
                                     isOff: (String?) -> Bool) -> MenuBarHidePlan {
        func off(_ item: MenuBarItem) -> Bool { !MenuBarItemLister.isProtected(item) && isOff(item.bundleID) }
        var out = plan
        if standing {
            let all = plan.shown + plan.hidden + plan.alwaysHidden
            out.hidden = all.filter(off)
            out.shown = all.filter { !off($0) }
            out.alwaysHidden = []
        } else {
            out.hidden += plan.shown.filter(off)
            out.shown.removeAll(where: off)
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
