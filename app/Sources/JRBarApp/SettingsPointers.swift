import JRBarUI
import SwiftUI

/// Where a control that used to be offered in several places lives now.
/// Each has one home, and every other place it was draws a single line
/// with a link to the home instead of a second copy of the control. The
/// copy of a second control can disagree with the first; a link cannot.
enum SettingsHome: String, CaseIterable, Sendable {
    /// The panel and shelf summon keys, and the Menu Bar utility's keys.
    case hotkeys
    /// Which providers get a meter in the menu bar icon.
    case meters
    /// The brightness cap over every light.
    case brightness
    case localTools
    case keepAwakeDisplay
    case followAlcove

    /// The chapter the control lives in.
    var chapter: SettingsStore.Chapter {
        switch self {
        case .hotkeys: return .general
        case .meters: return .agents
        case .brightness: return .devices
        case .localTools: return .remote
        case .keepAwakeDisplay: return .utilities
        case .followAlcove: return .devices
        }
    }

    /// The page the control lives on.
    var page: SettingsStore.Page { entry?.page ?? chapter.page.visiblePage }

    /// The row the link lands on, by the title the search index lists.
    var title: String {
        switch self {
        case .hotkeys: return SettingsFormRows.showThePanel.title
        case .meters: return SettingsFormRows.showInMenuBar.title
        case .brightness: return SettingsFormRows.brightness.title
        case .localTools: return SettingsFormRows.shareStatusWithLocalTools.title
        case .keepAwakeDisplay: return "Keep the display on"
        case .followAlcove: return SettingsFormRows.followAlcove.title
        }
    }

    /// The link's own words.
    var linkTitle: String {
        switch self {
        case .hotkeys: return "Open Shortcuts"
        case .meters: return "Open Agents"
        case .brightness: return "Open Lights"
        case .localTools: return "Local status sharing on Remote"
        case .keepAwakeDisplay: return "Display sleep in Keep Awake"
        case .followAlcove: return "Follow Alcove on Devices"
        }
    }

    /// The search entry the link reveals: the page, scrolled to the row.
    var entry: SettingsSearchEntry? {
        SettingsSearch.rows.first { $0.chapter == chapter && $0.title == title
            && (self != .brightness || $0.group == "All lights") }
    }
}

extension SettingsStore {
    /// Opens a control's home page scrolled to its row, as a search hit
    /// does. `titled` names another row on the same page (the shelf's
    /// key, beside the panel's).
    func revealHome(_ home: SettingsHome, titled: String? = nil) {
        let target = titled.flatMap { title in SettingsSearch.rows.first { $0.title == title } } ?? home.entry
        if let entry = target {
            reveal(entry)
        } else {
            open(chapter: home.chapter)
        }
    }
}
