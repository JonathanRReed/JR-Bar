import JRBarCore
import JRBarUI
import SwiftUI

struct SettingsFeatureHeadingValue: Equatable, Sendable {
    let title: String
    let purpose: String
    let status: String
}

struct SettingsFeatureHeadings: PreferenceKey {
    static let defaultValue: [SettingsFeatureHeadingValue] = []
    static func reduce(value: inout [SettingsFeatureHeadingValue], nextValue: () -> [SettingsFeatureHeadingValue]) {
        value.append(contentsOf: nextValue())
    }
}

struct SettingsFeatureHeading<Control: View>: View {
    let title: String
    let symbol: String
    let purpose: String
    let status: String
    var tint: Color = JRBarTokens.Ink.accent
    var compact = false
    @ViewBuilder var control: () -> Control

    var body: some View {
        HStack(alignment: .top, spacing: JRBarTokens.Space.md) {
            VStack(alignment: .leading, spacing: JRBarTokens.Space.xs) {
                Text(title).jrbarType(.heading)
                    .accessibilityAddTraits(.isHeader)
                Text(purpose).foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout)
                if !compact || !["On", "Off"].contains(status) {
                    Text(status).foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout)
                        .accessibilityLabel("\(title): \(status)")
                }
            }
            .fixedSize(horizontal: false, vertical: true)
            .frame(maxWidth: .infinity, alignment: .leading)
            control()
        }
        .padding(.vertical, JRBarTokens.Space.xs)
        .preference(
            key: SettingsFeatureHeadings.self,
            value: [SettingsFeatureHeadingValue(title: title, purpose: purpose, status: status)])
    }
}

extension SettingsFeatureHeading where Control == EmptyView {
    init(title: String, symbol: String, purpose: String, status: String, tint: Color = JRBarTokens.Ink.accent) {
        self.init(title: title, symbol: symbol, purpose: purpose, status: status, tint: tint) { EmptyView() }
    }
}

/// Search opens the same disclosure the person can open by hand.
enum SettingsFeatureOptions {
    static func fold(_ id: String) -> String { "feature:\(id):more" }
    static func agentProvider(_ id: String) -> String { "feature:agents:provider:\(id)" }

    static func section(_ card: String, _ title: String) -> String { "feature:\(card):\(title)" }

    static let sectionTitles: [String: [String]] = [
        "menuBar": ["Showing items", "Appearance", "Shortcuts and rules", "Profiles", "Troubleshooting"],
        "dock": ["Preview behavior", "Placement", "Switchers", "Widgets", "Dock folders"],
        "notch": ["Gestures and display", "Notices and timers", "Media and calendar", "Shelf behavior", "Camera and microphone"],
    ]

    private static let sectionRows: [String: [String: Set<String>]] = [
        "menuBar": [
            "Appearance": [SettingsWords.hideItemsInPlace, SettingsWords.hiddenItemBackground, "Tint hidden areas",
                           "Rounded ends", "Edge separators", "Tint the whole bar", "Custom spacing", SettingsWords.reopenMenuBarApps, "Search name"],
            "Profiles": ["Profiles", "Profile at this desk", "Profile per display"],
            "Shortcuts and rules": [SurfaceWords.palette, "Keyboard shortcuts", "Rules", "While a condition holds"],
            "Troubleshooting": ["What JR-Bar sees"],
        ],
        "dock": [
            "Placement": ["Distance from the Dock", "Cover the Dock's name label"],
            "Switchers": ["Switcher", "⌘⇥ app switcher", "Switcher spacing", "⌥⇥ lists this display only",
                                          "Window order", "Apps with no windows", "Card faces", "Remembered picks"],
            "Widgets": ["Calendar preview", "Calendar view", "Music player", "Full Music controls",
                            "Reminders preview", "Shortcuts preview", "Other media previews"],
            "Dock folders": ["Folder pops"],
        ],
        "notch": [
            "Notices and timers": ["Event capsules", "Ask capsules", "Completion capsules", "Failure capsules",
                                 "Quota reset capsules", "Power capsules", "Hold news while quiet", "System alerts",
                                 SettingsFormRows.bluetoothDeviceNotices.title, "Capsule tick", "Timers flash the lights",
                                 "Volume & brightness capsules", "Hold for", "Replace the system volume & brightness overlay"],
            "Media and calendar": ["Now Playing", "Audio visualizer (reacts to what's playing)", "Synced lyrics",
                                 "Calendar", "Meeting heads-up", "Reminders"],
            "Shelf behavior": ["Dragging a file out", "Remove after dragging out", "Newest first",
                               "Shake to summon the shelf", "Shake sensitivity", "Never summon over", "Step aside for other shelf apps"],
            "Camera and microphone": ["Mic & camera indicators", "Mirror"],
        ],
    ]

    static func section(holding entry: SettingsSearchEntry) -> String? {
        guard let card = entry.card, let titles = sectionTitles[card], contains(entry) else { return nil }
        let title = titles.first { sectionRows[card]?[$0]?.contains(entry.title) == true } ?? titles[0]
        return section(card, title)
    }

    static func contains(_ entry: SettingsSearchEntry) -> Bool {
        guard let id = entry.card else { return false }
        if id == "seasonal" { return entry.title != "Holidays" && entry.title != "Preview holiday" }
        if id == "keepAwake" {
            return ["Durations", "Custom duration", "Heads-up before it ends", "Other apps holding this Mac awake"].contains(entry.title)
        }
        if entry == SettingsFormRows.bluetoothDeviceNotices { return true }
        return ToySearchCatalog.rows[id]?.contains { $0.title == entry.title && $0.moreOptions } == true
    }
}

struct SettingsFeatureMoreOptions<Content: View>: View {
    let id: String
    var initiallyExpanded = false
    @ViewBuilder var content: () -> Content

    var body: some View {
        SettingsGroup {
            DisclosureRow(
                SettingsWords.moreOptions, fold: SettingsFeatureOptions.fold(id),
                initiallyExpanded: initiallyExpanded
            ) {
                VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) { content() }
                    .padding(.top, JRBarTokens.Space.md)
            }
        }
    }
}

struct SettingsFeatureOptionSection<Content: View>: View {
    let card: String
    let title: String
    let summary: String
    var initiallyExpanded = false
    @ViewBuilder var content: () -> Content

    var body: some View {
        DisclosureRow(title, subtitle: summary, fold: SettingsFeatureOptions.section(card, title),
                      initiallyExpanded: initiallyExpanded) {
            VStack(alignment: .leading, spacing: JRBarTokens.Space.md) { content() }
                .padding(.top, JRBarTokens.Space.sm)
        }
    }
}

/// A line under a feature's heading: what it may ask for, or where its facts come from.
struct FeatureNote: View {
    let line: String

    var body: some View {
        Text(line)
            .foregroundStyle(JRBarTokens.Ink.secondary)
            .jrbarType(.caption)
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// Feature labels provide both the scroll anchor and the rendered catalogue entry.
struct SettingsFeatureRowTitles: PreferenceKey {
    static let defaultValue: Set<String> = []
    static func reduce(value: inout Set<String>, nextValue: () -> Set<String>) {
        value.formUnion(nextValue())
    }
}

private enum FeatureRowAnchorsKey: EnvironmentKey {
    static let defaultValue = false
}

extension EnvironmentValues {
    var featureRowAnchors: Bool {
        get { self[FeatureRowAnchorsKey.self] }
        set { self[FeatureRowAnchorsKey.self] = newValue }
    }
}

struct FeatureRowAnchor: ViewModifier {
    let title: String
    var enabled = true

    func body(content: Content) -> some View {
        if enabled {
            content.id(SettingsStore.rowAnchor(title))
                .preference(key: SettingsFeatureRowTitles.self, value: [title])
        } else {
            content
        }
    }
}
