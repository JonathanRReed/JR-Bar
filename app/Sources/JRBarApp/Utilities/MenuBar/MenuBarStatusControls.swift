import AppKit
import JRBarCore

/// The rows of the menu a click on the icon shows while nothing is hidden,
/// as plain values so a test pins them without an `NSMenu`.
enum MenuBarCombinedMenu {
    /// How many apps the menu lists: a menu is not the Item Bar.
    nonisolated static let maxListedItems = 20

    /// One row of the menu's "hide an app" list: the app's first shown
    /// item stands for it, and the pick lands on that item.
    struct HideRow: Equatable, Sendable {
        var itemID: String
        var title: String
    }

    /// The apps a click could hide right now: one row per app among
    /// `shown` (the caller passes only items it may hide — never ours,
    /// never a protected system item), named for its owner, in
    /// alphabetical order, capped at `maxListedItems`. An app with two
    /// items appears once; two items with no bundle stay apart, named
    /// by their titles.
    nonisolated static func hideRows(shown: [MenuBarItem]) -> [HideRow] {
        var seen = Set<String>()
        var rows: [HideRow] = []
        for item in shown {
            let key = item.bundleID ?? "item:" + item.id
            guard seen.insert(key).inserted else { continue }
            let title = item.bundleID == nil
                ? item.title.map { "\(item.displayName) · \($0)" } ?? item.displayName
                : item.displayName
            rows.append(HideRow(itemID: item.id, title: title))
        }
        return Array(rows.sorted {
            $0.title.localizedStandardCompare($1.title) == .orderedAscending
        }.prefix(maxListedItems))
    }

    struct ProfileRow: Equatable, Sendable {
        var id: String
        var title: String
        var active: Bool
    }

    /// The profile rows the menu carries under the apps — the
    /// built-in "None" first, a checkmark on the active one. Empty while
    /// there are no saved profiles: a lone "None" says nothing.
    nonisolated static func profileRows(profiles: [MenuBarSettings.Profile],
                                        activeID: String?) -> [ProfileRow] {
        guard !profiles.isEmpty else { return [] }
        let active = activeID.flatMap { id in profiles.contains { $0.id == id } ? id : nil }
            ?? MenuBarProfiles.noneID
        return [ProfileRow(id: MenuBarProfiles.noneID, title: MenuBarProfiles.noneName,
                           active: active == MenuBarProfiles.noneID)]
            + profiles.map { ProfileRow(id: $0.id, title: $0.name, active: $0.id == active) }
    }
}

enum MenuBarCardCopy {
    nonisolated static func status(_ input: MenuBarHidingStatus.Inputs) -> String {
        if !input.enabled { return "JR-Bar is hiding no items." }
        if let name = input.externalProvider {
            return input.externalProviderRunning
                ? "\(name) manages which items are hidden."
                : "\(name) is closed, so it is hiding no items."
        }
        if input.overlay == .showEverything { return "All items are showing for now." }
        if input.positionHidingUnavailable { return "JR-Bar can't hide items on this menu bar right now." }
        if input.overlay == .hideEverything {
            return input.liveActivityNote ?? "JR-Bar is hiding every item it can for now."
        }
        if let rival = input.rivals.first {
            return "\(rival) also manages the menu bar, so JR-Bar cannot verify which items are hidden."
        }
        if !input.accessibilityGranted {
            return "JR-Bar cannot verify hidden items without Accessibility access."
        }
        if input.inventoryComplete, let note = input.liveActivityNote { return note }
        if let off = input.switchedOff, !input.noRoom {
            let count = off + input.hiddenByPlace.count
            return count == 0 ? "JR-Bar is hiding no apps." : "JR-Bar is hiding \(count == 1 ? "one app" : "\(count) apps")."
        }
        if input.noRoom { return "JR-Bar cannot hide items by position because the menu bar has no room for its icon." }
        if input.revealed { return "Hidden items are showing for now." }
        if input.engine == .parked { return "JR-Bar is checking which items it can hide." }
        if !input.inventoryComplete { return "JR-Bar cannot verify which items are hidden yet." }
        switch input.recovery {
        case .clear, .recovered: break
        case .idle, .settling, .reseated, .unverified, .stuck:
            return "JR-Bar is checking which items are hidden."
        }
        if input.dividerHidden == 0 { return "JR-Bar is hiding no items." }
        if input.dividerHidden == 1 { return "JR-Bar is hiding one item." }
        return "JR-Bar is hiding \(input.dividerHidden) items."
    }
}
