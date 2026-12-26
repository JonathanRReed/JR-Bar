import AppKit
import ApplicationServices
import CoreGraphics
import JRBarCore
import Observation
import SwiftUI

// MARK: - MenuBarActionsDelegate

/// The actions facade's seam: every command-bar row, hotkey and
/// trigger lands on the same machinery the card rows use.
extension MenuBarUtility: MenuBarActionsDelegate {
    func menuBarItems(for _: MenuBarActions) -> [MenuBarItem] { listedItems }

    func menuBarSections(for _: MenuBarActions) -> [String: MenuBarItemSection] {
        // The palette's truth is the effective section: an item with a
        // cover reads hidden, so its row offers "Show" and "Open".
        var map: [String: MenuBarItemSection] = [:]
        for item in listedItems { map[item.id] = effectiveSection(for: item) }
        return map
    }

    func menuBarActions(_: MenuBarActions, setSection section: MenuBarItemSection,
                        for itemID: String) {
        setSection(section, for: itemID)
    }

    func menuBarActions(_: MenuBarActions, openItem itemID: String) {
        guard let item = listedItems.first(where: { $0.id == itemID }) else { return }
        trigger(item)
    }

    func menuBarActionsRevealHidden(_: MenuBarActions) {
        // Actions run from rules and scenes as well as keys: automatic.
        if switchesStand { bar.open() } else { hider.reveal([.hidden], by: .automatic) }
        reveal.rearm()
    }

    /// The `toggleReveal` hotkey is the chevron's click: whatever the
    /// transition is — reveal when the run is parked, re-hide when a
    /// reveal is out — it happens.
    func menuBarActionsToggleReveal(_: MenuBarActions) {
        // The hotkey's bar is the keyboard's: it takes key, and the
        // arrows, a typed filter and Return reach every hidden item
        // without the pointer.
        toggleHiddenSection(fromKeyboard: true)
    }

    func menuBarActionsFoldItemBar(_: MenuBarActions) {
        bar.close()
    }

    /// A rule's keep-awake hold lands on the app's own hold — the Keep
    /// Awake card's and `jrbar://awake`'s — so a rule and a click never
    /// hold two different things.
    func menuBarActions(_: MenuBarActions, holdAwake seconds: Int?) {
        MenuBarUtility.log.notice("rule: keep awake \(seconds.map { $0 == 0 ? "released" : "for \($0) s" } ?? "until released", privacy: .public)")
        holdAwake(seconds)
    }

    /// The dedicated always-hidden gesture: drop that run's covers on
    /// the rehide clock.
    func menuBarActionsRevealAlwaysHidden(_: MenuBarActions) {
        if switchesStand { bar.open() } else { hider.reveal([.alwaysHidden], by: .automatic) }
        reveal.rearm()
    }

    func menuBarActions(_: MenuBarActions, revealFor seconds: Double) {
        if switchesStand { bar.open() } else { hider.reveal([.hidden], by: .automatic) }
        guard !hider.revealLanded else { return reveal.rearm(for: seconds) }
        reveal.rearm(for: seconds + 10)
        let clock = reveal.rehideRevision
        Task { [weak self] in
            await self?.untilRevealLanded()
            // A click, a hide or another rule has set its own clock since.
            guard let self, self.reveal.rehideRevision == clock else { return }
            self.reveal.rearm(for: seconds)
        }
    }

    func menuBarActionsHideAll(_: MenuBarActions) {
        hideAllListed()
    }

    @discardableResult
    func menuBarActionsShowAll(_: MenuBarActions) -> MenuBarOverlay.Kind? {
        showAllListed()
        return activeOverlay
    }

    func menuBarActions(_: MenuBarActions, applyProfile name: String) {
        if name.caseInsensitiveCompare(MenuBarProfiles.noneName) == .orderedSame {
            applyProfile(id: MenuBarProfiles.noneID)
        } else if let profile = settings().profiles.first(where: {
            $0.name.caseInsensitiveCompare(name) == .orderedSame
        }) {
            applyProfile(id: profile.id)
        }
        // An unknown name is a no-op, not a clear — never fall through
        // to `apply(nil)` on a mistyped trigger.
    }

    /// The hotkeys' step through the profiles — from the active one,
    /// persisted, so the cycle picks up where the card or a rule left it.
    /// The built-in "None" sits first.
    func menuBarActions(_: MenuBarActions, cycleProfile direction: Int) {
        let profiles = settings().profiles
        guard !profiles.isEmpty else { return }
        applyProfile(id: MenuBarProfiles.cycled(from: settings().curation.activeProfileID,
                                                profiles: profiles, direction: direction))
    }
}
