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
            if !compact { SettingsIconTile(symbol: symbol, tint: tint, size: SettingsMetrics.headerTile) }
            VStack(alignment: .leading, spacing: JRBarTokens.Space.xs) {
                Text(title).jrbarType(.title3).fontWeight(.semibold)
                    .accessibilityAddTraits(.isHeader)
                Text(purpose).jrbarType(.callout).foregroundStyle(.secondary)
                if !compact || !["On", "Off"].contains(status) {
                    Text(status).jrbarType(.callout).foregroundStyle(.secondary)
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

struct FeatureCostText: View {
    let line: String

    var body: some View {
        Text(line)
            .jrbarType(.caption)
            .foregroundStyle(.secondary)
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
