import AppKit
import JRBarCore
import JRBarUI
import SwiftUI

/// What the card's switch section shows, worked out from the last look at
/// macOS's list. Pure, so a test reads every line.
enum MenuBarSwitchContent: Equatable {
    enum Action: Equatable {
        case allow, confirm, tryAgain, startAgain, openSettings
        var title: String {
            switch self {
            case .allow: "Allow…"
            case .confirm: "Hide These Apps"
            case .tryAgain: "Try Again"
            case .startAgain: "Start Again"
            case .openSettings: "Open Menu Bar Settings"
            }
        }
    }

    struct Row: Equatable, Identifiable {
        var id: String
        var name: String
        var hidden: Bool
        var note: String?
        /// False when there is no switch for the person to use here.
        var enabled = true
    }

    /// Off, and nothing is waiting to be put right.
    case off
    case notice(String, warning: Bool, actions: [Action], rows: [Row] = [])
    case working(String?, rows: [Row])

    static let subtitle = "Turns off the apps you pick in System Settings > Menu Bar, so other icons coming and going "
        + "never moves the bar. If JR-Bar crashes, those apps stay hidden until JR-Bar opens again or you turn "
        + "them on in System Settings."

    static func make(settings: MenuBarSwitchSettings, outcome: MenuBarSwitches.Outcome?, chosenOn: Set<String>,
                     items: [MenuBarItem], name: (String) -> String) -> MenuBarSwitchContent {
        let off = outcome?.off ?? []
        if let problem = outcome?.problem { return notice(problem, off: off, name: name) }
        guard settings.enabled else {
            // Restored, unless macOS keeps a switch from us.
            guard !off.isEmpty else { return .off }
            return .notice(stillOff(off, name), warning: true, actions: [.openSettings, .tryAgain])
        }
        guard let list = outcome?.list else { return .notice("Checking macOS’s list.", warning: false, actions: []) }
        let rows = rows(list: list, picked: settings.apps ?? [], obstacles: outcome?.obstacles ?? [:],
                        items: items, name: name)
        guard settings.confirmed else {
            let any = rows.contains { $0.hidden && $0.enabled }
            return .notice("Nothing is hidden yet. Pick the apps to hide, then confirm. You can change this at any time.",
                           warning: false, actions: any ? [.confirm] : [], rows: rows)
        }
        let back = chosenOn.isEmpty ? nil
            : "You turned \(names(chosenOn, name)) back on in System Settings, so JR-Bar stopped hiding "
                + (chosenOn.count == 1 ? "it." : "them.")
        return .working(back, rows: rows)
    }

    private static func notice(_ problem: MenuBarSwitches.Problem, off: Set<String>,
                               name: (String) -> String) -> MenuBarSwitchContent {
        let left = off.isEmpty ? "" : " " + stillOff(off, name)
        switch problem {
        case .noAccess:
            guard off.isEmpty else {
                return .notice("macOS no longer lets JR-Bar use its list of switches." + left
                    + " Allow that one file again so JR-Bar can put this right, or use System Settings.",
                               warning: true, actions: [.allow, .openSettings])
            }
            return .notice("macOS keeps its list of switches private. Allow JR-Bar to use that one file. "
                + "Until then nothing is switched, and the JR-Bar icon hides items as before.",
                           warning: false, actions: [.allow])
        case .noList:
            return .notice("macOS has not made its list of menu bar apps yet. Open Menu Bar settings once, then try again."
                + left, warning: false, actions: [.openSettings, .tryAgain])
        case .unsupported:
            return .notice("This version of macOS does not let JR-Bar use its switches. The JR-Bar icon hides items as before."
                + left, warning: true, actions: off.isEmpty ? [] : [.openSettings])
        case .unknownFormat:
            return .notice("macOS now keeps these switches in a form JR-Bar does not know, so JR-Bar changed nothing. "
                + "You can still use them in System Settings." + left, warning: true, actions: [.openSettings, .tryAgain])
        case .recordUnreadable:
            return .notice("JR-Bar cannot read its note of which apps it switched off, so it changes nothing. "
                + "Turn on any app you miss in System Settings, then start again.",
                           warning: true, actions: [.openSettings, .startAgain])
        case .recordNotSaved:
            return .notice("JR-Bar could not save its note of which apps to turn back on, so it hid nothing new. "
                + "Check that the disk has free space, then try again." + left, warning: true, actions: [.tryAgain])
        case .listKeepsChanging:
            return .notice("The list kept changing while JR-Bar was writing to it, so not every app is as you picked."
                + left, warning: true, actions: [.tryAgain, .openSettings])
        }
    }

    private static func stillOff(_ off: Set<String>, _ name: (String) -> String) -> String {
        "\(names(off, name)) \(off.count == 1 ? "is" : "are") still switched off."
    }

    private static func names(_ apps: Set<String>, _ name: (String) -> String) -> String {
        apps.map(name).sorted().formatted(.list(type: .and))
    }

    // MARK: Rows

    /// The apps with an icon now, and the picked ones, once per switch.
    static func rows(list: MenuBarSwitchList, picked: [String], obstacles: [String: MenuBarSwitchPlan.Obstacle],
                     items: [MenuBarItem], name: (String) -> String) -> [Row] {
        var icons: [String: Int] = [:]
        for item in items {
            guard let app = item.bundleID, !item.isNativeOverflowControl, !item.isLiveActivity,
                  !MenuBarSwitchList.isApple(.app(app)), !MenuBarSwitchList.isJRBar(.app(app)) else { continue }
            icons[list.entry(for: app)?.owner ?? app, default: 0] += 1
        }
        let rows = Set(icons.keys).union(picked).map { app -> Row in
            var row = Row(id: app, name: name(app), hidden: picked.contains(app))
            guard let entry = list.entries[app] else {
                row.note = "macOS has no switch for this app yet. JR-Bar hides it only while it sits left of the JR-Bar icon."
                row.enabled = row.hidden
                return row
            }
            if !entry.changeable {
                row.note = "Its switch also covers a JR-Bar or macOS icon, so JR-Bar leaves the switch alone and hides the app only while it sits left of the JR-Bar icon."
                row.enabled = row.hidden
            } else if obstacles[app] == .alreadyOff || (!entry.allowed && !row.hidden) {
                row.note = "You turned this app off in System Settings. JR-Bar leaves it alone."
                row.enabled = row.hidden
            } else {
                row.note = covering(entry, icons: icons[app] ?? 0, name: name)
            }
            return row
        }
        return rows.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
    }

    /// Says when one switch does more than hide one icon.
    private static func covering(_ entry: MenuBarSwitchList.Entry, icons: Int, name: (String) -> String) -> String? {
        let others = Set(entry.members.compactMap { member -> String? in
            switch member {
            case .app(let id): return id == entry.owner ? nil : name(id)
            case .program(let path):
                return path.split(separator: "/").last { $0.hasSuffix(".app") }.map { String($0.dropLast(4)) }
            }
        }).subtracting([name(entry.owner)])
        var parts: [String] = []
        if icons > 1 { parts.append("Hides \(icons == 2 ? "both" : "all \(icons)") of its icons together.") }
        if !others.isEmpty { parts.append("Its switch also covers \(others.sorted().formatted(.list(type: .and))).") }
        return parts.isEmpty ? nil : parts.joined(separator: " ")
    }
}

/// The option and everything it has to say, in the Menu Bar card.
struct MenuBarSwitchSection: View {
    let content: MenuBarSwitchContent
    @Binding var isOn: Bool
    var icon: (String) -> NSImage? = { _ in nil }
    let onPick: (String, Bool) -> Void
    let onAction: (MenuBarSwitchContent.Action) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
            Toggle(isOn: $isOn) {
                SettingLabel(title: SettingsWords.hideWithSwitches, subtitle: MenuBarSwitchContent.subtitle)
            }
            switch content {
            case .off:
                EmptyView()
            case .notice(let text, let warning, let actions, let rows):
                StatusBanner("", kind: warning ? .attention : .information, detail: text)
                list(rows)
                if !actions.isEmpty { buttons(actions) }
            case .working(let note, let rows):
                if let note { CardNote(note) }
                list(rows)
            }
        }
    }

    private func buttons(_ actions: [MenuBarSwitchContent.Action]) -> some View {
        HStack(spacing: SettingsMetrics.s) {
            ForEach(actions, id: \.title) { action in
                if action == actions.first {
                    Button(action.title) { onAction(action) }.buttonStyle(.borderedProminent)
                } else {
                    Button(action.title) { onAction(action) }
                }
            }
        }
        .controlSize(.small)
    }

    @ViewBuilder private func list(_ rows: [MenuBarSwitchContent.Row]) -> some View {
        ForEach(rows) { row in
            Toggle(isOn: Binding(get: { row.hidden }, set: { onPick(row.id, $0) })) {
                HStack(spacing: SettingsMetrics.s) {
                    if let image = icon(row.id) {
                        Image(nsImage: image).resizable().frame(width: 20, height: 20).accessibilityHidden(true)
                    }
                    SettingLabel(title: row.name, subtitle: row.note)
                }
            }
            .toggleStyle(.checkbox)
            .disabled(!row.enabled)
            .accessibilityHint("Hides this app’s icons from the menu bar")
        }
    }
}
