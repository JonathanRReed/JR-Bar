import JRBarCore
import JRBarUI
import SwiftUI

struct StudioCueControls: View {
    @Bindable var settings: SettingsStore
    var body: some View {
        SettingGroup("More") {
            SettingToggle(settings, "Celebrate completions", path: "colors.done_celebration_enabled", default: true)
            SettingToggle(settings, "Tint by tool", path: "colors.tint_by_tool")
            SettingToggle(settings, "All quiet, at night too", path: "rainstick_night_enabled")
            SettingSlider(settings, "Automatic speed", path: "colors.cycle_speed_seconds", in: 0.5...8,
                          step: 0.1, default: 2.2, format: SettingsStore.seconds)
            MilestoneStepsField(store: settings)
        }
    }
}

struct StudioScenesPage: View {
    @Bindable var store: EffectStudioStore

    /// Lights that play once on an event: the only kind a scene changes.
    /// `none` turns a scene's light off, so it is no choice of light.
    private var choices: [EffectDefinition] {
        (store.catalog?.effects ?? []).filter { !$0.isAgentLight && $0.id != "none" }.sorted(by: EffectStudioStore.libraryOrder)
    }

    var body: some View {
        SnapshotScrollView {
            VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
                sceneControls
                SettingGroup("The light each scene uses") {
                    ForEach(EffectScene.allCases) { scene in
                        StudioSceneRow(store: store, scene: scene, choices: choices)
                    }
                }
                missingPack
                SettingGroup("Scene packs") {
                    if store.scenePacks.isEmpty {
                        Text("None yet. A pack is a file with ready-made scenes.")
                            .foregroundStyle(JRBarTokens.Ink.secondary).settingsRowInsets()
                    }
                    scenePacks
                    importButton.settingControl("studio.scenePacks").settingsRowInsets()
                }
            }.padding(JRBarTokens.Space.lg)
        }
        .disabled(!store.isLive)
    }
    private var importButton: some View {
        let action: () -> Void = store.importScenePack
        return Button("Import scene pack…", action: action)
    }

    private var scenePacks: some View {
        let packs: [ScenePackSummary] = store.scenePacks
        return ForEach(packs) { pack in ScenePackRow(pack: pack, store: store).settingsRowInsets() }
            .settingControl(packs.isEmpty ? [] : ["active_scene_pack"])
    }

    private var sceneControls: some View {
        SettingsGroup {
            SettingsRow("Scene") { scenePicker }
            if store.activeSceneIsAutomatic {
                let name = EffectScene(rawValue: store.activeScene)?.label ?? store.activeScene
                SettingsRow("\(name) is on for now", subtitle: "It started by itself. Keep it to stay in it.") {
                    Button("Keep") { _ = store.setActiveScene(store.activeScene) }
                        .disabled(store.sceneChanging)
                }
            }
        }
    }

    @ViewBuilder private var missingPack: some View {
        if let activeID = store.activeScenePackID,
           !store.scenePacks.contains(where: { $0.id == activeID }) {
            SettingsGroup {
                SettingsRow("Pack unavailable: \(activeID)") {
                    Button("Use built-in scenes") { _ = store.setActiveScenePack(nil) }
                        .disabled(store.scenePackChanging)
                }
            }
        }
    }

    private var scenePicker: some View {
        Picker("Scene", selection: Binding(get: { store.selectedScene }, set: { _ = store.setActiveScene($0) })) {
            ForEach(EffectScene.allCases) { Text($0.label).tag($0.rawValue) }
        }.labelsHidden().disabled(store.sceneChanging).settingControl("active_scene")
    }
}

/// One scene: the light its events play, and the menu that changes it.
private struct StudioSceneRow: View {
    @Bindable var store: EffectStudioStore
    let scene: EffectScene
    let choices: [EffectDefinition]
    @ViewState private var program: String?

    var body: some View {
        let rule = store.assignments?.assignment(scope: .scene, targetID: scene.rawValue)
        let effect = rule.flatMap { store.catalog?.effect($0.effectID) }
        let light = rule.map { $0.effectID == "none" ? "Nothing plays" : effect?.label ?? "Effect unavailable: \($0.effectID)" }
        let title = store.activeScene == scene.rawValue ? "\(scene.label) (on now)" : scene.label
        SettingsRow(title) {
            HStack(spacing: JRBarTokens.Space.sm) {
                if let effect {
                    LEDStripPreview(program: program ?? effect.preview?.program ?? "off", ledCount: 8, style: .band,
                                    dotSize: 6, paused: !store.isLive, showsBackground: true, cornerRadius: JRBarTokens.Radius.tile)
                        .frame(width: 96)
                        .accessibilityHidden(true)
                        .task(id: store.rowKey(for: effect)) {
                            if let drawn = await store.rowProgram(for: effect) { program = drawn }
                        }
                }
                Menu(light ?? "Each event's own") {
                    if let rule {
                        Button("Each event's own") { _ = store.remove(rule) }.disabled(store.assignmentChanging(rule))
                        Divider()
                    }
                    ForEach(choices) { choice in
                        Button(choice.label) { store.beginAssigning(choice, scope: .scene, target: scene.rawValue) }
                    }
                }
                .fixedSize()
                .accessibilityLabel("Light for \(scene.label): \(light ?? "each event's own")")
            }
        }
    }
}

struct StudioDevicesPage: View {
    @Bindable var store: EffectStudioStore
    private var settings: SettingsStore { store.lightsStudio.settings }
    var body: some View {
        SnapshotScrollView {
            VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
                EffectLiveOutput(lights: store.core.lights, connected: store.isLive)
                ForEach(settings.deviceEntries) { device in
                    StudioDeviceRows(settings: settings, device: device, mixes: store.lightsStudio.plan?.mixes ?? [])
                }
                ScreenBarMotionSettings(store: settings)
                // Device assignments appear here once, without repeating provider assignments.
                ForEach(store.devicePlayback) { assignment in
                    HStack {
                        Text("\(store.targetTitle(for: assignment)): \(store.catalog?.effect(assignment.effectID)?.label ?? assignment.effectID)")
                        Spacer()
                        Button("Remove") { _ = store.remove(assignment) }.disabled(store.isRemoving(assignment))
                    }
                    .padding(JRBarTokens.Space.md)
                }
                if settings.deviceEntries.isEmpty { Text("No devices configured").foregroundStyle(JRBarTokens.Ink.secondary) }
                CalibrationProfilesSection(store: settings)
            }.padding(JRBarTokens.Space.lg)
        }
    }
}

private struct StudioDeviceRows: View {
    @Bindable var settings: SettingsStore
    let device: SettingsStore.DeviceEntry
    let mixes: [StudioMix]
    private var mirrorsHardware: Bool {
        device.kind == "screen_bar" && (settings.values.bool("link_screen_bar_to_hardware") ?? true)
    }
    private var linked: Bool {
        device.kind == "dot" && (settings.values.bool("devices_linked") ?? true)
            && DotRole.parse(settings.values.string("dot_role")) != .status
    }
    var body: some View {
        SettingGroup {
            // A linked Dot has no choices of its own but its role.
            if !linked {
                SettingsRow("Display") {
                    Picker("\(device.name) display", selection: settings.string("\(device.prefix).led_display", default: "agent")) {
                        ForEach(DevicesPage.displayModes, id: \.value) { Text($0.label).tag($0.value) }
                    }.labelsHidden().settingControl("\(device.prefix).led_display")
                }
                SettingsRow("Several agents", subtitle: mirrorsHardware ? "Mirrors the strip." : nil) {
                    Picker("\(device.name) mix", selection: settings.optionalString("\(device.prefix).blend_mode")) {
                        Text("Same as everywhere").tag("")
                        ForEach(mixes) { Text($0.name).tag($0.id) }
                    }.labelsHidden().disabled(mirrorsHardware).settingControl("\(device.prefix).blend_mode")
                }
                SettingsRow("Asks only") {
                    Toggle("\(device.name) asks only", isOn: Binding(
                        get: { settings.values.string(SettingsPath("\(device.prefix).signal_policy")) == "asks_only" },
                        set: { settings.set("\(device.prefix).signal_policy", $0 ? .string("asks_only") : .null) }
                    )).labelsHidden().toggleStyle(.switch).settingControl("\(device.prefix).signal_policy")
                }
                SettingsRow("Agent") {
                    Picker("\(device.name) agent", selection: settings.optionalString("\(device.prefix).provider_pin")) {
                        Text("All agents").tag("")
                        ForEach(SettingsKey.providers.filter { $0 != "t3code" }, id: \.self) {
                            Text(ProviderPalette.displayName(for: $0)).tag($0)
                        }
                    }.labelsHidden().settingControl("\(device.prefix).provider_pin")
                }
            }
            if device.kind == "dot", device.id == settings.deviceEntries.first(where: { $0.kind == "dot" })?.id {
                SettingsRow("Role", subtitle: linked ? "It follows the strip, so it shows what the strip shows." : nil) {
                    Picker("Dot role", selection: settings.string("dot_role", default: DotRole.extend.rawValue)) {
                        ForEach(DotRole.allCases) { Text($0.label).tag($0.rawValue) }
                    }.labelsHidden().disabled(!(settings.values.bool("devices_linked") ?? true)).settingControl("dot_role")
                }
                SettingPicker(settings, "Look", path: "dot_extend_style",
                              options: LinkedSyncControls.styles, default: "continue", segmented: true)
                    .disabled(!LinkedSyncControls.isExtending(settings))
                SettingsRow("Finished runs") {
                    Toggle("Also show finished runs", isOn: settings.bool("dot_role_include_completions"))
                        .labelsHidden().toggleStyle(.switch)
                        .disabled(!DotRole.parse(settings.values.string("dot_role")).usesCompletions)
                        .settingControl("dot_role_include_completions")
                }
            }
        } header: {
            SettingsGroupHeader(title: device.name,
                symbol: device.kind == "dot" ? "circle.grid.2x1.fill" : "light.beacon.max.fill",
                tint: SettingsStore.Page.devices.tint)
        }
    }
}

/// The existing palette check uses the same configured colours as the controls.
@MainActor
enum StudioPalette {
    static func providers(_ settings: SettingsStore) -> [ColorVisionNote.Entry] {
        SettingsKey.providers.filter { provider in
            provider != "t3code" && (settings.runningProviders.contains(provider)
                || (settings.hookStatus(provider).map { $0 != "missing" } ?? false))
        }.map { provider in
            let style = settings.providerStyle(provider)
            let path = "colors.agent_colors.\(provider)"
            return ColorVisionNote.Entry(id: provider, name: style.name, path: path,
                                         hex: settings.values.string(SettingsPath(path)) ?? style.accentHex)
        }
    }

    static func states(_ settings: SettingsStore) -> [ColorVisionNote.Entry] {
        SettingsKey.modes.filter { $0 != "idle" }.map { mode in
            let path = "colors.mode_colors.\(mode)"
            return ColorVisionNote.Entry(id: mode, name: ModeSwatch.labels[mode]?.name ?? mode.capitalized,
                                         path: path, hex: settings.values.string(SettingsPath(path)) ?? ModeSwatch.defaults[mode] ?? "#8E8E93")
        }
    }
}
