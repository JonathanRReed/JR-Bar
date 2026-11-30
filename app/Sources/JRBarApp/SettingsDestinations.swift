import JRBarCore
import JRBarUI
import SwiftUI

enum SettingsSheet: Hashable, Identifiable {
    case advanced
    case device(String)
    case creatorMicro
    case feature(String)
    case holidayOptions

    var id: Self { self }
}

enum SettingsAdvancedGroup: String, CaseIterable, Identifiable {
    case alerts = "Alert timing and rules"
    case sound = "Sound output and files"
    case agents = "Agent history and hooks"
    case screenBar = "Screen Bar options"
    case dimming = "Dimming"
    case hardware = "Saved devices"
    case power = "Power"
    case remote = "Other Macs and local tools"
    case phone = "Phone alerts"
    case privacy = "Privacy"
    case integrations = "Integrations"
    case shortcuts = "Shortcuts and links"
    case diagnostics = "Protection and diagnostics"

    var id: String { rawValue }

    static func legacyPage(_ page: SettingsStore.Page) -> Self? {
        switch page {
        case .remote: return .remote
        case .privacy: return .privacy
        case .integrations: return .integrations
        case .shortcuts: return .shortcuts
        default: return nil
        }
    }

    static func holding(_ entry: SettingsSearchEntry) -> Self? {
        if entry.card?.hasPrefix("provider:") == true { return nil }
        switch entry.chapter {
        case .advanced: return .diagnostics
        case .privacy: return .privacy
        case .integrations: return .integrations
        case .remote: return .remote
        case .shortcuts:
            return [SettingsFormRows.showThePanel.title, SettingsFormRows.openTheShelf.title, SettingsFormRows.commandPalette.title].contains(entry.title) ? nil : .shortcuts
        case .notifications:
            if entry.group == "Phone alert" { return .phone }
            if entry.group == "Webhook" { return .remote }
            if [SettingsFormRows.namedFocusRules.title, SettingsFormRows.namedFocusAccess.title,
                SettingsFormRows.from.title, SettingsFormRows.notificationAccess.title].contains(entry.title) {
                return .alerts
            }
            if SettingsFold.isAdvanced(chapter: entry.chapter, group: entry.group)
                || ["While quiet", "Dim to", "In Do Not Disturb", "Focus rules"].contains(entry.title) { return .alerts }
            return nil
        case .sounds:
            return ["Play through the alert device", "Sounds folder"].contains(entry.title) ? .sound : nil
        case .agents, .usage:
            if [SettingsFormRows.showThePanel.title, SettingsFormRows.claudePlanLimits.title, SettingsFormRows.keepTokenHistory.title, SettingsFormRows.checkForAgentUpdates.title].contains(entry.title) { return nil }
            if SettingsFold.isAdvanced(chapter: entry.chapter, group: entry.group)
                || ["Lead with", "Run-out time", "Graph providers", "Graph range", SurfaceWords.usageCenter, "Provider usage", "Coming soon"].contains(entry.title) {
                return .agents
            }
            return nil
        case .devices:
            if entry.group == "Dimming" || entry.group == "Auto-dim details" { return .dimming }
            if entry.group == "Stream Deck" { return .remote }
            if entry.group == SettingsFormRows.screenBar.group, ![SettingsFormRows.screenBar.title, SettingsFormRows.inFullScreen.title, SettingsFormRows.hideOverTheseApps.title].contains(entry.title) {
                return .screenBar
            }
            return nil
        case .general, .utilities:
            return ["Closed-lid grace", "Keep awake on battery"].contains(entry.title) ? .power : nil
        default: return nil
        }
    }
}

struct SettingsSheetContent: View {
    /// The narrowest a Settings sheet gets; the window's own minimum is wider.
    static let minimumWidth: CGFloat = 530
    let store: SettingsStore
    let sheet: SettingsSheet

    private var title: String? {
        switch sheet {
        case .advanced: return "Advanced"
        case .device: return nil
        case .creatorMicro: return SurfaceWords.creatorMicro
        case .feature, .holidayOptions: return nil
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.md) {
            HStack {
                if let title { Text(title).jrbarType(.title3).fontWeight(.semibold) }
                Spacer()
                Button("Done") { store.closeSettingsSheet() }
                    .keyboardShortcut(.cancelAction)
            }
            .padding(JRBarTokens.Space.lg)

            if store.sheet != nil && (!store.isLive || !store.hasDocument) {
                SettingsConnectionBanner(store: store)
                    .padding(.horizontal, JRBarTokens.Space.lg)
            }
            ScrollViewReader { proxy in
                ScrollView {
                    VStack(alignment: .leading, spacing: JRBarTokens.Space.md) { content }
                        .padding(.horizontal, JRBarTokens.Space.lg)
                        .padding(.bottom, JRBarTokens.Space.lg)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
                .task(id: store.revealRequest) {
                    guard let entry = store.searchHit else { return }
                    await Task.yield()
                    let anchor = entry.card.map(SettingsStore.cardAnchor)
                        ?? entry.advancedGroup.map { SettingsStore.groupAnchor($0.rawValue) }
                    proxy.scrollTo(anchor ?? SettingsStore.groupAnchor(entry.group), anchor: .top)
                    proxy.scrollTo(SettingsStore.rowAnchor(entry.title), anchor: .top)
                }
            }
        }
        .frame(minWidth: Self.minimumWidth, idealWidth: 650, minHeight: 360, idealHeight: 550)
        .background(JRBarTokens.Ink.content)
        .environment(store)
        .disclosureGroupStyle(SettingsDisclosureStyle())
        .toggleStyle(CardToggleStyle())
        .controlSize(.small)
        .settingsChildSheets(store: store)
    }

    @ViewBuilder private var content: some View {
        switch sheet {
        case .advanced:
            SettingsAdvancedGroups(store: store)
        case .device(let id):
            if let device = store.deviceEntries.first(where: { $0.id == id }) {
                DeviceCard(store: store, device: device, firmware: store.firmware, isFirstFirmware: true)
            }
        case .creatorMicro:
            CreatorMicroCard(store: store)
        case .feature(let id):
            if let toy = store.cardToy(id) {
                SettingsFeatureDetail(toy: toy)
            }
        case .holidayOptions:
            if let toys = store.toys { SeasonalSettingsSection(toys: toys).cardBodyStyle() }
        }
    }
}

extension SettingsStore {
    func showAdvanced(_ group: SettingsAdvancedGroup? = nil) {
        advancedGroups = group.map { [$0] } ?? []
        sheet = .advanced
    }

    func closeSettingsSheet() {
        sheet = nil
        searchHit = nil
    }
}
