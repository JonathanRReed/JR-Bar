import JRBarUI
import JRBarCore
import JRBarLEDS
import SwiftUI

struct SettingsFeatureDetail: View {
    let toy: any Toy
    var expandDisclosures = false

    private var enabledControl: some View {
        Toggle(toy.switchLabel, isOn: Binding(get: { toy.isOn }, set: { toy.isOn = $0 }))
            .labelsHidden().toggleStyle(.switch)
    }

    private var featureSwitch: some View {
        enabledControl.help(toy.id == "keepAwake" ? KeepAwakeReading.manualSessionHelp : toy.blurb)
    }

    private var title: String {
        switch toy.id {
        case "notch": return "Notch"
        case "menuBar": return SettingsWords.hideMenuBarItems
        case "dock": return SettingsWords.dockPreviews
        default: return toy.name
        }
    }

    @ViewBuilder
    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
            SettingsFeatureHeading(
                title: title,
                symbol: toy.symbol, purpose: toy.blurb, status: statusText,
                tint: ToyCard.tint(for: toy.id, page: JRBarTokens.Ink.accent), compact: true
            ) {
                featureSwitch
            }
            FeatureCostLine(toy: toy)
            toy.controls.cardBodyStyle(flattenDisclosures: expandDisclosures)
        }
        .environment(\.adaptiveSettingsRows, true)
        .environment(\.featureRowAnchors, true)
        .id(SettingsStore.cardAnchor(toy.id))
    }

    private var statusText: String {
        if toy.id == "menuBar" { return toy.isOn ? "On" : "Off" }
        let status = toy.status
        guard let awake = toy as? KeepAwakeUtility else { return status.text }
        switch status {
        case .failed, .paused: return status.text
        default:
            guard awake.toggles.state.awakeReading.holding else { return status.text }
            return status == .on ? "Holding the Mac awake" : "Holding the Mac awake · " + status.text
        }
    }
}


private struct FeatureCostLine: View {
    let toy: any Toy

    var body: some View {
        if !toy.isOn && (toy as? KeepAwakeUtility)?.toggles.state.awakeReading.holding != true {
            FeatureCostText(line: UtilityCost.off)
        } else {
            switch toy.id {
            case "menuBar": FeatureCostText(line: "Accessibility lets JR-Bar list and open hidden items.")
            case "dock": FeatureCostText(line: "Previews use Accessibility. Window images also use Screen Recording.")
            case "notch": FeatureCostText(line: "Optional controls can ask for Calendar, Reminders, Camera or Bluetooth access.")
            default:
                TimelineView(.periodic(from: .now, by: 1)) { _ in
                    if let line = toy.cost(at: ToyMeter.uptime) { FeatureCostText(line: line) }
                }
            }
        }
    }
}

struct SettingsNotchToolsPage: View {
    let store: SettingsStore

    var body: some View {
        SettingGroup("Notch") {
            if let notch = store.toys?.notch {
                SettingsFeatureRow(store: store, toy: notch, title: "Notch")
            }
        }

        SettingGroup("Tools") {
            if let utilities = store.utilities {
                SettingsFeatureRow(store: store, toy: utilities.menuBar, title: SettingsWords.hideMenuBarItems)
                SettingsFeatureRow(store: store, toy: utilities.dock, title: SettingsWords.dockPreviews)
            }
            SettingsFeatureRow(store: store, toy: KeepAwakeUtility.shared)
        }
        if let menuBar = store.utilities?.menuBar,
           let binding = menuBar.resolvedHotkeyBindings().first(where: { $0.action == .commandBar }) {
            SettingsGroup {
                ShortcutRow(title: SettingsFormRows.commandPalette.title, id: MenuBarHotkeys.registryID(for: binding.action),
                            chord: HotkeyChord(binding),
                            isOn: Binding(get: { binding.enabled },
                                          set: { menuBar.setHotkeyEnabled($0, for: binding.action) }),
                            center: .shared,
                            onChange: { menuBar.setHotkeyChord($0, for: binding.action) },
                            onTakeOver: { store.setShortcut(nil, for: $0) })
            }
        }
    }
}

struct SummonShortcutRow: View {
    enum Target { case panel, studio, shelf }

    @Bindable var store: SettingsStore
    let target: Target
    var center: HotkeyCenter = .shared

    var body: some View {
        switch target {
        case .panel:
            row(SettingsFormRows.showThePanel.title, id: PanelHotkey.panelID,
                chord: store.panelHotkeyChord, enabled: $store.panelHotkeyEnabled,
                registrationFailed: store.panelHotkeyRegistrationFailed)
        case .studio:
            row(SettingsFormRows.studioShortcut.title, id: PanelHotkey.studioID,
                chord: store.studioHotkeyChord, enabled: $store.studioHotkeyEnabled,
                registrationFailed: store.studioHotkeyRegistrationFailed)
        case .shelf:
            row(SettingsFormRows.openTheShelf.title, id: PanelHotkey.shelfID,
                chord: store.shelfHotkeyChord, enabled: $store.shelfHotkeyEnabled,
                registrationFailed: store.shelfHotkeyRegistrationFailed)
        }
    }

    private func row(_ title: String, id: String, chord: HotkeyChord?, enabled: Binding<Bool>,
                     registrationFailed: Bool = false) -> some View {
        ShortcutRow(title: title, id: id, chord: chord, isOn: enabled,
                    registrationFailed: registrationFailed, center: center,
                    onChange: { store.setShortcut($0, for: id) },
                    onTakeOver: { store.setShortcut(nil, for: $0) })
    }
}
