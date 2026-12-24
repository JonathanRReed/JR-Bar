import JRBarUI
import JRBarCore
import SwiftUI

/// The Agent Overview card's own job: how loud each provider's agents may
/// be. One row per provider with hooks or sessions — asks, finishes,
/// failures, sounds, and how far its escalation may climb — each
/// defaulting to "follow the global setting", so an untouched row changes
/// nothing. The rules apply where every event turns into sound and
/// banners (`EventCoordinator.deliveryRules`), after the global policy
/// decided.
struct AgentAlertRulesTable: View {
    let utility: AgentUtility

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.md) {
            SettingsInformationRow(title: "Alert rules",
                         subtitle: "Choose which events each provider can announce. Unchanged rules follow \(SettingsPageNames.path(SettingsPageNames.alerts)).")
            let providers = utility.alertProviders
            if providers.isEmpty {
                CardNote("Install a provider's hooks or start a session to set its alert rules.",
                         symbol: "person.crop.circle.badge.questionmark")
            }
            ForEach(providers, id: \.self) { provider in
                providerRows(provider)
            }
        }
    }

    private func providerRows(_ provider: String) -> some View {
        let name = ProviderStyle.style(for: provider).name
        let summary = utility.alertRule(for: provider).summary ?? "Follows \(SettingsPageNames.path(SettingsPageNames.alerts))."
        return DisclosureRow(name, subtitle: summary, fold: SettingsFeatureOptions.agentProvider(provider)) {
            Toggle(isOn: utility.bindRule(provider, \.asks)) {
                SettingLabel(title: "Asks", subtitle: "Allow ask banners, sounds and escalation. Asks always remain in the panel and lights.")
            }
            LabeledContent {
                Picker("Finishes", selection: utility.bindRule(provider, \.completions)) {
                    Text("Follow").tag(Bool?.none)
                    Text("Always").tag(Bool?.some(true))
                    Text("Never").tag(Bool?.some(false))
                }.labelsHidden().pickerStyle(.segmented)
            } label: {
                SettingLabel(title: "Finishes", subtitle: "Show completion banners, or follow the global choice.")
            }
            Toggle(isOn: utility.bindRule(provider, \.failures)) {
                SettingLabel(title: "Failures", subtitle: "Show failure banners and play the failure sound.")
            }
            Toggle(isOn: utility.bindRule(provider, \.sounds)) {
                SettingLabel(title: "Provider sounds", subtitle: "Play this provider's event sounds and escalation chimes.")
            }
            LabeledContent {
                Picker("Escalates to", selection: utility.bindRule(provider, \.escalationCeiling)) {
                    Text("Follow").tag(Int?.none)
                    Text("The light").tag(Int?.some(1))
                    Text("The pulse").tag(Int?.some(2))
                    Text("The chime").tag(Int?.some(3))
                }.labelsHidden().pickerStyle(.menu).fixedSize()
            } label: {
                SettingLabel(title: "Escalates to", subtitle: "Limit unanswered-ask alerts to this level. The global limit still applies.")
            }
            if !utility.alertRule(for: provider).isDefault {
                LabeledContent {
                    Button("Reset rule") { utility.setAlertRule(.followGlobal, for: provider) }
                        .accessibilityLabel("Reset \(name)'s rule")
                } label: {
                    SettingLabel(title: "Follow global alerts", subtitle: "Use the choices in \(SettingsPageNames.path(SettingsPageNames.alerts)) again.")
                }
            }
        }
        .toggleStyle(CardToggleStyle())
    }
}
