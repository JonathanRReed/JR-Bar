import JRBarCore
import JRBarUI
import SwiftUI

/// Every colour the lights use: one for each agent, one for each state.
struct StudioColoursPage: View {
    @Bindable var store: EffectStudioStore
    private var settings: SettingsStore { store.lightsStudio.settings }

    /// Agents seen on this Mac first; the rest stay reachable below them.
    private var agents: [String] {
        let targets = store.providerTargets.filter { $0.id != "t3code" }
        return (targets.filter(\.live) + targets.filter { !$0.live }).map(\.id)
    }

    var body: some View {
        SnapshotScrollView {
            VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
                ColorVisionNote(store: settings, colors: StudioPalette.providers(settings))
                SettingGroup("Agents") {
                    swatches { ForEach(agents, id: \.self) { StudioAgentSwatch(store: store, provider: $0) } }
                }
                ColorVisionNote(store: settings, colors: StudioPalette.states(settings), others: StudioPalette.providers(settings))
                SettingGroup("What is happening") {
                    swatches { ForEach(SettingsKey.modes, id: \.self) { ModeSwatch(store: settings, mode: $0) } }
                }
                SettingGroup("How far the light dims and brightens") {
                    ForEach(SettingsKey.fadeModes, id: \.self) { FadeRow(store: settings, mode: $0) }
                }
            }
            .padding(JRBarTokens.Space.lg)
        }
        .disabled(!store.isLive)
    }

    private func swatches<Content: View>(@ViewBuilder _ content: () -> Content) -> some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: 230), spacing: JRBarTokens.Space.lg, alignment: .leading)],
                  alignment: .leading, spacing: JRBarTokens.Space.md, content: content)
            .padding(JRBarTokens.Space.md)
    }
}

/// One agent's colour, on the light it has.
private struct StudioAgentSwatch: View {
    @Bindable var store: EffectStudioStore
    let provider: String
    private var settings: SettingsStore { store.lightsStudio.settings }

    var body: some View {
        let name = store.name(ofAgent: provider)
        let path = "colors.agent_colors.\(provider)"
        HStack(spacing: JRBarTokens.Space.sm) {
            StudioAgentColourWell(settings: settings, provider: provider).settingControl(path)
            VStack(alignment: .leading, spacing: JRBarTokens.Space.xs) {
                Text(name)
                LEDStripPreview(program: store.lightsStudio.providerPrograms[provider] ?? "off", ledCount: 8, style: .band,
                                dotSize: 6, paused: !store.isLive, showsBackground: true, cornerRadius: JRBarTokens.Radius.tile)
                    .frame(maxWidth: 110)
                    .accessibilityLabel("\(name) preview")
            }
        }
    }
}

struct StudioAgentColourWell: View {
    @Bindable var settings: SettingsStore
    let provider: String

    var body: some View {
        ColorPicker("\(ProviderPalette.displayName(for: provider)) colour",
                    selection: settings.color("colors.agent_colors.\(provider)", default: settings.providerStyle(provider).accentHex),
                    supportsOpacity: false)
            .labelsHidden()
    }
}
