import AppKit
import JRBarUI
import JRBarCore
import JRBarLEDS
import SwiftUI

struct DevicesPage: View {
    @Bindable var store: SettingsStore

    static let displayModes: [(value: String, label: String)] = [
        ("agent", "Agent status"), ("battery", "Battery"), ("studio", "Studio program"), ("quota_runway", "Quota runway"),
    ]

    struct Layout {
        let devices: [SettingsStore.DeviceEntry]
        let screenBar: SettingsStore.DeviceEntry?

        init(entries: [SettingsStore.DeviceEntry]) {
            devices = entries.filter { $0.kind != "screen_bar" }
            screenBar = entries.first { $0.kind == "screen_bar" }
        }
    }

    var body: some View {
        ScreenBarSettingsCard(store: store, device: Layout(entries: store.deviceEntries).screenBar)
        SettingGroup("All lights") {
            SettingSlider(store, SettingsFormRows.brightness.title, path: SettingsFormRows.brightness.path, in: 0.05...1,
                          default: 1, format: SettingsStore.percent)
            AutoDimModeRow(store: store)
            SettingToggle(store, SettingsFormRows.dimWhenNothingIsRunning.title, path: SettingsFormRows.dimWhenNothingIsRunning.path, default: true)
        }
        let connected = Layout(entries: store.deviceEntries).devices.filter { store.deviceConnection($0.id).isConnected }
        let error = store.core.deviceInventoryError
        if store.core.devicesChecking || error != nil || !connected.isEmpty || store.creatorMicroConnection.isConnected {
            SettingGroup("Devices") {
                if store.core.devicesChecking {
                    Text(store.core.devicesStillChecking ? "Still checking" : "Checking for devices").foregroundStyle(.secondary)
                } else if let error {
                    Text("Devices unavailable").foregroundStyle(.secondary).help(error)
                }
                ForEach(connected) { device in
                    SettingsNavigationRow(device.name) { store.sheet = .device(device.id) }
                }
                if store.creatorMicroConnection.isConnected {
                    SettingsNavigationRow(SurfaceWords.creatorMicro) { store.sheet = .creatorMicro }
                }
            }
        }
        SettingsStudioLink(store: store)
    }
}

struct ScreenBarSettingsCard: View {
    @Bindable var store: SettingsStore
    let device: SettingsStore.DeviceEntry?

    var body: some View {
        SettingGroup(SurfaceWords.screenBar) {
            Provided(store, "virtual_status_device_enabled") {
                SettingsRow(SettingsFormRows.screenBar.title) {
                    Toggle(SettingsFormRows.screenBar.title, isOn: enabled).labelsHidden().toggleStyle(.switch)
                }
            }
            ScreenBarCard(store: store, device: device)
        }
    }

    private var enabled: Binding<Bool> {
        store.noteControlTitle("Show Screen Bar", for: "virtual_status_device_enabled")
        return store.bool("virtual_status_device_enabled", default: true)
    }
}

struct DeviceCard: View {
    @Bindable var store: SettingsStore
    let device: SettingsStore.DeviceEntry
    let firmware: FirmwareStore
    var isFirstFirmware = false

    var connection: DeviceConnectionState { store.deviceConnection(device.id) }
    var body: some View {
        SettingGroup {
            if connection.isConnected {
                DeviceRightNowRow(store: store, deviceID: device.id)
            }
            if connection.isConnected, device.kind == "pro" || device.kind == "dot" {
                FirmwareRows(firmware: firmware, device: device, isLive: store.isLive, service: store.core.serviceHeadline,
                             isFirst: isFirstFirmware, stateJob: store.core.firmware)
            }
            if connection.isConnected {
                settingsRows
            } else {
                DisclosureRow("Saved settings", subtitle: savedBrightness, fold: "device.saved.\(device.id)") {
                    settingsRows
                }
                .padding(JRBarTokens.Space.md)
            }
        } header: {
            SettingsGroupHeader(title: device.name,
                                symbol: device.kind == "dot" ? "circle.grid.2x1.fill" : "light.beacon.max.fill",
                                tint: SettingsStore.Page.devices.tint,
                                pill: connection.badgeWord(live: store.isLive),
                                pillTint: connection.tone.color,
                                trailing: device.kind == "dot" ? "2 LEDs" : device.kind == "pro" ? "8 LEDs" : nil)
        }
    }

    private var savedBrightness: String {
        let value = store.values.double(SettingsPath("\(device.prefix).brightness")) ?? 255
        return "Brightness \(UsageNumber.roundedPercent(value / 255 * 100))"
    }

    @ViewBuilder
    private var settingsRows: some View {
        DeviceReceiptRow(store: store, deviceID: device.id, deviceName: device.kind == "dot" ? "Dot" : "SidePulse")
        DeviceHardwareSettings(store: store, device: device)
        LEDDirectionRow(store: store, device: device)
        if device.kind == "dot" {
            DeviceLinkSettings(store: store)
            DotTravelStyleRow(store: store, device: device)
            SettingsNavigationRow("Dot role in \(SurfaceWords.studio)") { store.onOpenStudioDevices?() }
        }
        if device.kind == "pro" {
            EjectGuardRow(store: store)
        }
    }

}

/// A device card's "Right now" line on its own 5 s clock: the age of the
/// last write ticks between pushes, and a push that changes what the line
/// says re-renders this row alone, not the card.
struct DeviceRightNowRow: View {
    let store: SettingsStore
    let deviceID: String

    var body: some View {
        let facts = store.deviceFacts(deviceID)
        let surface = store.deviceSurface(deviceID)
        // A coarse clock is enough for "written 40 s ago"; the write time
        // itself is read on the tick, unobserved.
        TimelineView(.periodic(from: .now, by: 5)) { context in
            SettingRow(store.isLive ? "Right now" : "Last reported", subtitle: DeviceHealthLine.describe(
                device: Self.written(facts, at: store.deviceLastWrite(deviceID)),
                surface: surface, now: context.date)) { EmptyView() }
        }
    }

    static func written(_ device: CoreDevice?, at lastWrite: Double?) -> CoreDevice? {
        guard var device else { return nil }
        device.lastWrite = lastWrite
        return device
    }
}

/// A device card's "Colour calibration" row, which reads the gains, the
/// glow and the drive — so a brightness drag re-renders it, not the card.
struct DeviceCalibrationRow: View {
    @Bindable var store: SettingsStore
    let deviceID: String
    let prefix: String

    var body: some View {
        SettingRow(SettingsFormRows.colourCalibration.title, subtitle: SettingsStore.calibrationSummary(prefix: prefix) { store.values.double($0) }) {
            ActionButton("Calibrate…") { store.calibrating = deviceID }
                .disabled(!store.isLive)
        }
    }
}

extension SettingsStore {
    /// The one-line "Colour calibration" summary: gains and glow always,
    /// brightness when it is not the full drive -- the sheet edits all
    /// three, so a dimmed-by-calibration device is not "Uncalibrated".
    static func calibrationSummary(prefix: String, read: (SettingsPath) -> Double?) -> String {
        let r = read(SettingsPath("\(prefix).red_gain")) ?? 1
        let g = read(SettingsPath("\(prefix).green_gain")) ?? 1
        let b = read(SettingsPath("\(prefix).blue_gain")) ?? 1
        let glow = read(SettingsPath("\(prefix).resting_glow")) ?? 0
        let brightness = read(SettingsPath("\(prefix).brightness")) ?? 255
        if r == 1, g == 1, b == 1, glow == 0, brightness >= 255 { return "Uncalibrated" }
        var summary = String(format: "R %.2f · G %.2f · B %.2f · glow %d%%", r, g, b, Int(clampingFinite: (glow * 100).rounded(), to: 0...100) ?? 0)
        if brightness < 255 {
            summary += " · " + UsageNumber.roundedPercent(brightness / 255 * 100)
        }
        return summary
    }
}

/// A device card's "Right now" line — blink(1)'s device status, for a
/// light that says "Connected" and nothing else: why it is lit, whether
/// the last write failed, how long ago the background service last wrote it (the
/// firmware restarts on every write, and a keepalive rewrites it), the
/// program's size against the firmware's 512-byte / 20-line budget, the
/// firmware's own verdict when it would refuse the text, and the drive
/// the device is actually at. nil while the device is away — the header
/// already says so.
enum DeviceHealthLine {
    /// The `lights` surface a device plays: the Dot's own; a strip's own
    /// `hardware:<id>` when it is not the first; the first connected
    /// strip's `hardware`.
    static func surface(for device: CoreDevice, lights: CoreLights?, devices: [CoreDevice]) -> CoreLightSurface? {
        guard let lights else { return nil }
        if device.kind == "screen_bar" { return lights.screenBar }
        if device.kind == "dot" { return lights.dot }
        if let own = lights.surfaces["hardware:\(device.id)"] { return own }
        let first = devices.first { $0.kind == "pro" && $0.isPresent }
        return first?.id == device.id ? lights.hardware : nil
    }

    static func describe(device: CoreDevice?, surface: CoreLightSurface?, now: Date) -> String? {
        guard let device, device.isPresent else { return nil }
        var parts: [String] = []
        if let why = surface?.why, !why.isEmpty {
            let words = why.replacingOccurrences(of: "_", with: " ")
            parts.append(words.prefix(1).uppercased() + words.dropFirst())
        }
        if let cue = surface?.cue?.name, !cue.isEmpty { parts.append("playing \(cue)") }
        if let error = device.error, !error.isEmpty {
            parts.append("the last write failed (\(error.replacingOccurrences(of: "_", with: " ")))")
        }
        if let written = device.lastWrite {
            parts.append("written \(UsageTime.ago(now.timeIntervalSince1970 - written))")
        } else {
            parts.append("not written since the background service started")
        }
        if let program = surface?.program, !program.isEmpty {
            let analysis = LEDSStudioAnalysis(program)
            parts.append("\(analysis.lines) line\(analysis.lines == 1 ? "" : "s"), \(analysis.bytes) of \(LEDSLimits.maxProgramBytes) bytes")
            let verdict = device.kind == "dot" ? analysis.dot : analysis.strip
            if let error = verdict.error { parts.append(error.description) }
        }
        if let drive = surface?.brightness {
            parts.append("driven at \(UsageNumber.roundedPercent(min(1, max(0, drive)) * 100))")
        }
        return parts.joined(separator: " · ")
    }

    /// "4 s", "12 min", "3 h" — a clock step behind is harmless.
    static func age(_ seconds: TimeInterval) -> String {
        guard seconds.isFinite else { return "an unknown time" }
        if seconds >= 365 * 24 * 3600 { return "over a year" }
        return UsageTime.duration(seconds)
    }
}

/// The Creator Micro: the three switches of `deck-controls.json`, what
/// the core says about the pad, and the door to Creator Micro, where
/// everything else about it is done.
struct CreatorMicroCard: View {
    @Bindable var store: SettingsStore

    private var deck: DeckState? { store.deck }
    private var device: DeckDevice? { deck?.device }
    private var settings: DeckSettings { deck?.settings ?? DeckSettings() }
    private var live: Bool { store.isLive && deck != nil }

    private var statusColor: Color {
        guard connection.isConnected, let device else { return .secondary }
        if device.hasConflict { return Tone.failure.color }
        return device.approved ? Tone.done.color : Tone.neutral.color
    }

    var connection: DeviceConnectionState { store.creatorMicroConnection }

    var statusText: String {
        var parts = [IntegrationStatus.deck(deck, live: store.isLive)]
        if connection.isConnected {
            if let transport = device?.transport { parts.append(transport.label) }
            if let serial = device?.serial { parts.append(serial) }
        }
        return parts.joined(separator: " · ")
    }

    /// A layer's owner picker: reads the daemon-published settings, and a
    /// change rewrites the whole `layer_owners` list (the daemon replaces
    /// it, it does not merge). "jrbar" rows are dropped — unassigned means
    /// ours; the daemon keeps layer 1 ours no matter what is sent.
    private func layerOwnerBinding(_ layer: Int) -> Binding<String> {
        Binding(
            get: { settings.owner(forLayer: layer) },
            set: { owner in
                var owners = (settings.layerOwners ?? []).filter { $0.layer != layer }
                if owner != "jrbar" { owners.append(DeckLayerOwner(layer: layer, owner: owner)) }
                owners.sort { $0.layer < $1.layer }
                let core = store.core
                Task { @MainActor in
                    _ = try? await core.deckSetSettings(
                        layerOwners: owners.map { (layer: $0.layer, owner: $0.owner) })
                }
            })
    }

    private func set(enabled: Bool? = nil, sessionMode: Bool? = nil, analogEnabled: Bool? = nil) {
        let core = store.core
        if enabled == true {
            // The toggle used to write deck-controls.json and stop there —
            // the HID service only runs once the pad is approved, so
            // enabling probes and approves in one step. Zero pads gets the
            // plug-it-in line on the row; several leaves the pick to the
            // Control Center's approve path.
            Task { @MainActor in
                let reply = try? await core.deckApproveDevice()
                guard let reply, reply.ok else {
                    let code = reply?.error?.code ?? ""
                    let text: String
                    switch code {
                    case "no_device":
                        text = "No Creator Micro found. If Codex Micro is open, remove its device connection there first, then plug the pad in"
                    case "ambiguous_device_identity", "device_identity_unavailable":
                        text = "More than one pad found. Approve it in Creator Micro"
                    default:
                        text = reply?.error?.message ?? "Approval failed"
                    }
                    store.noteDeck(text, isError: true)
                    return
                }
                store.noteDeck("Approved and started", isError: false)
                _ = try? await core.deckSetSettings(enabled: true)
            }
            return
        }
        Task { @MainActor in
            _ = try? await core.deckSetSettings(enabled: enabled, sessionMode: sessionMode, analogEnabled: analogEnabled)
            if enabled == false {
                // Off means off: the output service is torn down, not just
                // gated out of writes. The approval survives the switch.
                _ = try? await core.deckDisable()
            }
        }
    }

    var body: some View {
        SettingGroup(anchor: SurfaceWords.creatorMicro) {
            if let note = store.deckNote {
                StatusBanner(note.text, kind: note.isError ? .failure : .information)
            }
            if connection.isConnected, let device {
                if device.hasConflict {
                    StatusBanner(DeckDevice.conflictText, kind: .failure, detail: device.conflict)
                } else if !device.approved {
                    StatusBanner("Creator Micro is not enabled", detail: "Approve it in Creator Micro.")
                }
                SettingsRow("Connection", subtitle: [device.transport?.label, device.serial].compactMap { $0 }.joined(separator: " · ")) {
                    EmptyView()
                }
            }
            SettingsNavigationRow("Open \(SurfaceWords.creatorMicro)") { store.onOpenControlCenter?() }
            SettingsFoldRow(store, id: SettingsFold.creatorMicro, title: SurfaceWords.settings,
                            subtitle: "The pad's switch, session keys, analog sectors, details and layers.") {
                switchRows
            }
        } header: {
            SettingsGroupHeader(title: SurfaceWords.creatorMicro, symbol: "keyboard.fill",
                                tint: Color(nsColor: .systemIndigo),
                                pill: connection.badgeWord(live: store.isLive),
                                pillTint: connection.tone.color)
        }
    }

    /// The pad's switches, its details and its layers: folded.
    @ViewBuilder
    private var switchRows: some View {
        Toggle(isOn: Binding(get: { settings.enabled }, set: { set(enabled: $0) })) {
            SettingLabel(title: "Enable \(SurfaceWords.creatorMicro)",
                         subtitle: "The background service drives the approved pad's per-key colours and listens to its inputs.")
        }
        .disabled(!live)
        .settingRowStyle()
        Toggle(isOn: Binding(get: { settings.sessionMode }, set: { set(sessionMode: $0) })) {
            SettingLabel(title: "Session keys",
                         subtitle: "The thirteen keys follow the session board; only the dial, joystick and analog sectors take explicit mappings.")
        }
        .disabled(!live || !settings.enabled)
        .settingRowStyle()
        Toggle(isOn: Binding(get: { settings.analogEnabled }, set: { set(analogEnabled: $0) })) {
            SettingLabel(title: "Analog joystick sectors",
                         subtitle: "Sectors 1–4 (AG20–AG23) count as inputs and can carry mappings in \(SurfaceWords.creatorMicro).")
        }
        .disabled(!live || !settings.enabled)
        .settingRowStyle()
        if let deck {
            DisclosureRow("Details") {
                SettingsRow("Keymap") {
                    Text(deck.keymap.label).foregroundStyle(deck.keymap.needsRecovery ? Tone.neutral.textColor : JRBarTokens.Ink.secondary)
                }
                SettingsRow("Compact rail") {
                    Text(deck.rail.edge.label).foregroundStyle(JRBarTokens.Ink.secondary)
                }
                SettingsRow("Sessions") {
                    Text("\(deck.keySlots.filter { !$0.isEmpty }.count) of 13 on this bank · \(deck.banks.title)")
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                }
                SettingsRow("Board scope") {
                    Text(deck.scope == "automatic" ? "Automatic: all providers"
                         : ProviderStyle.style(for: deck.scope).name)
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                }
                if let receipt = deck.device?.receipt {
                    SettingsRow("Last receipt") {
                        Text(receipt.text).foregroundStyle(receipt.isProblem ? Tone.neutral.textColor : JRBarTokens.Ink.secondary)
                            .multilineTextAlignment(.trailing)
                    }
                }
            }
            if !deck.keymap.layers.isEmpty {
                DisclosureRow("Layers", subtitle: "Who each hardware layer belongs to. Layer 1 is always JR-Bar's; a layer handed to Codex, Claude or other apps is left to that writer instead of fought over.") {
                    ForEach(deck.keymap.layers.sorted(by: { $0.layer < $1.layer })) { layer in
                        if layer.layer == 0 {
                            SettingsRow("Layer 1") {
                                Text("JR-Bar: the auto layer")
                                    .foregroundStyle(JRBarTokens.Ink.secondary)
                            }
                        } else {
                            Picker("Layer \(layer.layer + 1)", selection: layerOwnerBinding(layer.layer)) {
                                Text("JR-Bar").tag("jrbar")
                                ForEach(SettingsKey.providers, id: \.self) { provider in
                                    Text(ProviderStyle.style(for: provider).name).tag(provider)
                                }
                                Divider()
                                Text("Other apps").tag("everything")
                            }
                            .labelsHidden()
                            .pickerStyle(.menu)
                            .frame(maxWidth: .infinity, alignment: .trailing)
                        }
                    }
                }
            }
        }
    }
}

struct ScreenBarCard: View {
    @Bindable var store: SettingsStore
    let device: SettingsStore.DeviceEntry?
    /// The video guard is the app's too: it reads the now-playing app and
    /// the frontmost window, neither of which the daemon sees.
    @AppStorage(ScreenBarController.hideOverVideoDefaultsKey) private var hideOverVideo = true

    var body: some View {
            Provided(store, "screen_bar_show_in_full_screen") {
                SettingsRow(
                    SettingsFormRows.inFullScreen.title,
                    subtitle: ScreenBarFullScreen(
                        shows: store.values.bool("screen_bar_show_in_full_screen") ?? true,
                        hideOverVideo: hideOverVideo
                    ).detail
                ) {
                    Picker(
                        SettingsFormRows.inFullScreen.title,
                        selection: Binding(
                            get: {
                                ScreenBarFullScreen(
                                    shows: store.values.bool("screen_bar_show_in_full_screen") ?? true,
                                    hideOverVideo: hideOverVideo)
                            },
                            set: { mode in
                                store.set("screen_bar_show_in_full_screen", .bool(mode != .hidden))
                                if mode != .hidden { hideOverVideo = mode == .notOverVideo }
                            }
                        )
                    ) {
                        ForEach(ScreenBarFullScreen.allCases, id: \.self) { Text($0.title).tag($0) }
                    }
                    .labelsHidden()
                    .pickerStyle(.segmented)
                    .fixedSize()
                }
            }
            ScreenBarHiddenAppsRow(store: store)
    }
}

struct ScreenBarOptions: View {
    let store: SettingsStore

    var body: some View {
        let device = DevicesPage.Layout(entries: store.deviceEntries).screenBar
        ScreenBarSettingsPreview(store: store)
        if store.isLive {
            SettingGroup("Current output") { ScreenBarRightNowRow(store: store) }
        }
        if let device {
            SettingGroup("Light") {
                DeviceReceiptRow(store: store, deviceID: device.id, deviceName: SurfaceWords.screenBar)
                DeviceHardwareSettings(store: store, device: device)
            }
        }
        SettingGroup("Visibility") {
            SettingToggle(
                store, SettingsFormRows.followAlcove.title, subtitle: "Match Alcove's capsule width.",
                path: SettingsFormRows.followAlcove.path, default: true)
        }
        SettingGroup("Shape and size") {
                SettingToggle(
                    store, SettingsFormRows.notchWings.title, subtitle: "Status slots beside the notch: sessions on the left, the headline meter on the right.",
                    path: SettingsFormRows.notchWings.path, default: true)
                SettingPicker(
                    store, SettingsFormRows.notchShape.title, subtitle: notchShapeSubtitle,
                    path: SettingsFormRows.notchShape.path,
                    options: NotchProfile.allCases.map { ($0.rawValue, $0.title) },
                    default: NotchProfile.auto.rawValue)
                if NotchProfile(setting: store.values.string("screen_bar_notch_profile")) == .custom
                    || store.searchHit?.title == "Corner radius" {
                    SettingSlider(
                        store, SettingsFormRows.cornerRadius.title, subtitle: "The bar's bottom corners, in points. Every notched MacBook measures about 8.",
                        path: SettingsFormRows.cornerRadius.path, in: 4...16, step: 0.5,
                        default: Double(NotchProfile.standardCornerRadius)
                    ) { SettingsStore.points($0) }
                    .disabled(NotchProfile(setting: store.values.string("screen_bar_notch_profile")) != .custom)
                }
                NullableSlider(
                    store: store, title: SettingsFormRows.gapWidth.title, subtitle: "The opening reserved for the notch, in points.",
                    path: "screen_bar_gap_width", range: 120...400, fallback: 180)
                NullableSlider(
                    store: store, title: SettingsFormRows.wingLength.title, subtitle: "How far the light extends beside the notch, in points.",
                    path: "screen_bar_wing_length", range: 0...80, fallback: 14)
        }
    }

    /// The picker's note: what the machine reports and what the bar's
    /// corners follow. The radius itself is measured — ~8 pt on every
    /// notched MacBook — so the named models agree; the picker is for
    /// the odd panel, not for flavour.
    private var notchShapeSubtitle: String {
        "The bar's bottom corners follow the notch's shape."
    }
}

/// The Screen Bar card's "Right now" line: which clock the band is on,
/// whether it turned a program away, and why it might be still. Its own
/// view, so a push that changes the line re-renders this row alone.
struct ScreenBarRightNowRow: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingRow("Right now", subtitle: line) {
            EmptyView()
        }
    }

    private var line: String {
        if store.core.devicesStillChecking { return "Still checking for devices" }
        if store.core.deviceInventoryError != nil { return "Devices unavailable" }
        let status = ScreenBarLiveStatus.shared
        let surface = store.screenBarSurface
        return ScreenBarSourceLine.describe(
            live: store.isLive,
            mirrorSetting: store.values.bool("link_screen_bar_to_hardware") ?? true,
            stripPresent: store.stripPresent,
            phaseOffsetMs: store.values.double("screen_bar_phase_offset_ms"),
            why: surface?.why,
            rejection: status.rejection,
            motionNote: status.motionNote,
            followingAlcove: status.followingAlcove,
            steppedAsideForVideo: status.steppedAsideForVideo,
            cue: surface?.cue?.name,
            offlineFeed: status.offlineFeed,
            devicesChecking: store.core.devicesChecking,
            service: store.core.serviceHeadline)
    }
}

/// "Hold still on camera" and what it leans on. The band has no camera
/// reading of its own: it borrows the notch's sensor monitor, which now
/// runs for whichever surface needs it — the island's dots, the Screen
/// Bar's ears or the presence report — not only under the island. The
/// row greys out only while nothing is reading, or while the Mic &
/// camera indicators are switched off, so it never reads On for a hold
/// that could not engage.
enum ScreenBarCameraHold {
    /// Whether the camera hold can see a camera: the sensor monitor is
    /// reading, and the indicators it serves are switched on.
    static func readable(monitorReading: Bool, indicatorsOn: Bool) -> Bool {
        monitorReading && indicatorsOn
    }

    static func subtitle(cameraReadable: Bool) -> String {
        cameraReadable
            ? "While a camera is in use, the band stops moving. Asks stay a steady amber."
            : "Needs a camera reading. Turn on Mic & camera indicators in Settings."
    }
}

/// Where the band goes in full screen: the daemon's
/// `screen_bar_show_in_full_screen` plus the app's own video guard, as one
/// choice. A band over a full-screen movie reads as a glitch (the daemon's
/// own default says so); over a full-screen terminal it is the point.
enum ScreenBarFullScreen: CaseIterable, Hashable {
    case hidden, notOverVideo, always

    init(shows: Bool, hideOverVideo: Bool) {
        self = !shows ? .hidden : hideOverVideo ? .notOverVideo : .always
    }

    var title: String {
        switch self {
        case .hidden: return "Hidden"
        case .notOverVideo: return "Except video"
        case .always: return "Always"
        }
    }

    var detail: String {
        switch self {
        case .hidden: return "Full-screen apps have the top of the screen to themselves."
        case .notOverVideo: return "Over full-screen apps, but it steps aside while the app in front is playing a video."
        case .always: return "Over every full-screen app, videos included."
        }
    }
}

/// Automatic sizing, or an exact value in points.
struct NullableSlider: View {
    @Bindable var store: SettingsStore
    let title: String
    var subtitle: String? = nil
    let path: String
    let range: ClosedRange<Double>
    let fallback: Double

    var body: some View {
        Provided(store, path) {
            SettingsRow(title, subtitle: subtitle) {
                VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
                    Picker("\(title) sizing", selection: Binding(
                        get: { store.isNull(path) },
                        set: { auto in store.set(path, auto ? .null : .number(fallback)) }
                    )) {
                        Text("Automatic").tag(true)
                        Text("Custom").tag(false)
                    }.labelsHidden().pickerStyle(.segmented).frame(width: 180)
                    if !store.isNull(path) {
                        HStack(spacing: JRBarTokens.Space.sm) {
                            Slider(value: Binding(get: { store.values.double(SettingsPath(path)) ?? fallback },
                                set: { store.set(path, .number($0.rounded()), throttled: true) }), in: range)
                                .frame(width: 120).accessibilityLabel(title)
                            ValueText(text: SettingsStore.points(store.values.double(SettingsPath(path)) ?? fallback), width: 48)
                        }
                    }
                }
            }
        }
    }
}

/// The words under the Agents page's two ask-lifetime fields, shared with
/// the settings search. An unanswered ask is never hidden for its age: it
/// stays an ask until it is answered, settled by the agent, or its session
/// ends. These two clocks only mark it and, much later, archive it.

struct SettingsStudioLink: View {
    let store: SettingsStore
    var body: some View {
        SettingsGroup {
            SettingsNavigationRow(SettingsFormRows.openStudio.title) { store.onOpenEffects?() }
        }
    }
}

struct DeviceHardwareSettings: View {
    let store: SettingsStore
    let device: SettingsStore.DeviceEntry
    private var linkedBrightness: Bool {
        device.kind == "dot" && (store.values.bool("devices_linked") ?? true)
            && DotRole.parse(store.values.string("dot_role")) != .status
            && (store.values.bool("linked_follow_brightness") ?? true)
    }
    var body: some View {
        if device.kind != "screen_bar" {
            SettingToggle(store, SettingsFormRows.useThisDevice.title, subtitle: "Allow this device to show JR-Bar's lights.",
                          path: "\(device.prefix).enabled", default: true)
        }
        SettingSlider(store, SettingsFormRows.adjustBrightness.title, subtitle: linkedBrightness ? "Follows the strip's brightness." : "Set how bright this device glows.",
                      path: "\(device.prefix).brightness", in: 0...255,
                      step: 1, default: 255) { "\(UsageNumber.roundedPercent($0 / 255 * 100))" }
            .disabled(linkedBrightness || (store.values.bool(SettingsPath("\(device.prefix).auto_brightness_enabled")) ?? false))
        SettingToggle(store, SettingsFormRows.autoBrightness.title, subtitle: "Adjust brightness to match the room.", path: "\(device.prefix).auto_brightness_enabled")
            .disabled(linkedBrightness)
        DeviceCalibrationRow(store: store, deviceID: device.id, prefix: device.prefix)
    }
}

/// Hardware links stay in Devices. Colours and the Dot role stay in Studio.
struct DeviceLinkSettings: View {
    let store: SettingsStore

    var body: some View {
        SettingGroup("Pro & Dot") {
            SettingToggle(store, SettingsFormRows.dotFollowsStrip.title, path: SettingsFormRows.dotFollowsStrip.path, default: true)
            SettingSlider(store, SettingsFormRows.dotBrightness.title, path: SettingsFormRows.dotBrightness.path, in: 0.05...1,
                          step: 0.05, default: 0.3, format: SettingsStore.percent)
                .disabled(!(store.values.bool("devices_linked") ?? true))
            LinkedBrightnessToggle(store: store)
            LinkedSyncControls(store: store)
        }
    }
}

struct AutoDimSection: View {
    @Bindable var store: SettingsStore

    /// The `auto_dim` object, read as one path.
    private var autoDim: SettingsDocument { store.values.document([AutoDimSettings.root]) }
    private var settings: AutoDimSettings { AutoDimSettings(document: autoDim) }
    private var mode: AutoDimSettings.Mode { settings.mode }
    private var shownMode: AutoDimSettings.Mode {
        if let title = store.searchHit?.title {
            switch title {
            case SettingsFormRows.between.title, SettingsFormRows.scheduledBrightness.title: return .schedule
            case SettingsFormRows.displayBrightnessFloor.title: return .display
            case SettingsFormRows.roomBrightnessFloor.title, SettingsFormRows.darkBelow.title, SettingsFormRows.brightAbove.title, SettingsFormRows.marksFromRoom.title, SettingsFormRows.learnedFromYou.title: return .ambient
            default: break
            }
        }
        return mode
    }
    private var provided: Bool { store.hasDocument && AutoDimSettings.isProvided(in: autoDim) }

    var body: some View {
        SettingGroup("Auto-dim", note: "Multiplies every light's brightness on top of idle and sleep dimming; the why popover names it when it is in effect.") {
            if shownMode != mode { Text("\(shownMode.label) settings").jrbarType(.section) }
            switch shownMode {
            case .off:
                EmptyView()
            case .schedule:
                Provided(store, AutoDimSettings.scheduleStartPath.description, AutoDimSettings.scheduleEndPath.description) {
                    SettingRow(SettingsFormRows.between.title, subtitle: "A start after the end wraps midnight.") {
                        HStack(spacing: 8) {
                            DatePicker("", selection: store.minutesOfDay(AutoDimSettings.scheduleStartPath.description, default: AutoDimSettings.defaults.scheduleStartMinutes),
                                       displayedComponents: .hourAndMinute).labelsHidden()
                                .accessibilityLabel("Auto-dim from")
                            Text("to").foregroundStyle(JRBarTokens.Ink.secondary)
                            DatePicker("", selection: store.minutesOfDay(AutoDimSettings.scheduleEndPath.description, default: AutoDimSettings.defaults.scheduleEndMinutes),
                                       displayedComponents: .hourAndMinute).labelsHidden()
                                .accessibilityLabel("Auto-dim until")
                        }
                    }
                }
                SettingSlider(store, SettingsFormRows.scheduledBrightness.title, path: AutoDimSettings.scheduleFractionPath.description, in: AutoDimSettings.minFraction...1,
                              default: AutoDimSettings.defaults.scheduleFraction, format: SettingsStore.percent)
            case .display:
                SettingSlider(store, SettingsFormRows.displayBrightnessFloor.title, subtitle: "The floor under the display's brightness.", path: AutoDimSettings.displayMinFractionPath.description,
                              in: AutoDimSettings.minFraction...1, default: AutoDimSettings.defaults.displayMinFraction, format: SettingsStore.percent)
            case .ambient:
                SettingSlider(store, SettingsFormRows.roomBrightnessFloor.title, subtitle: "The brightness at the low lux mark.", path: AutoDimSettings.ambientMinFractionPath.description,
                              in: AutoDimSettings.minFraction...1, default: AutoDimSettings.defaults.ambientMinFraction, format: SettingsStore.percent)
                SettingNumberField(store, SettingsFormRows.darkBelow.title, subtitle: "Full floor at this reading.", path: AutoDimSettings.ambientLuxFloorPath.description,
                                   in: 0...AutoDimSettings.maxLux, default: AutoDimSettings.defaults.ambientLuxFloor, unit: "lux")
                SettingNumberField(store, SettingsFormRows.brightAbove.title, subtitle: "Full brightness at this reading; must be above the dark mark.", path: AutoDimSettings.ambientLuxCeilingPath.description,
                                   in: 0...AutoDimSettings.maxLux, default: AutoDimSettings.defaults.ambientLuxCeiling, unit: "lux")
                AutoDimLearningRow(store: store)
                Provided(store, AutoDimSettings.ambientLuxFloorPath.description, AutoDimSettings.ambientLuxCeilingPath.description, recordsControl: false) {
                    SettingRow(SettingsFormRows.marksFromRoom.title, subtitle: "Dark below a quarter of the live lux, bright above 1.6 times it.") {
                        Button("Use current light") { useRoomLight() }
                            .disabled(roomMarks == nil)
                            .help(roomMarks.map { "Writes “Dark below” \(Int(clampingFinite: $0.floor).map(String.init) ?? "unknown") lux and “Bright above” \(Int(clampingFinite: $0.ceiling).map(String.init) ?? "unknown") lux" }
                                  ?? "Needs a live ambient reading; the background service is not reporting one")
                    }
                }
                .settingControl("studio.roomMarks")
            }
            if provided, mode != .off {
                AutoDimReadoutRow(result: store.core.lights?.autoDim, settings: settings)
            }
        }
    }

    /// `lights.auto_dim`'s live lux — only while the daemon is really
    /// reading the ambient sensor; on the display fallback `reading` is a
    /// brightness fraction, not lux.
    private var roomLux: Double? {
        guard let result = store.core.lights?.autoDim,
              result.mode == "ambient", result.source == "ambient",
              let lux = result.reading, lux.isFinite, lux > 0 else { return nil }
        return lux
    }

    /// The marks "Use current light" would write: dark a quarter of the
    /// room's lux, bright 1.6 times it, whole lux and a gap the daemon's
    /// ceiling-above-floor check accepts.
    private var roomMarks: (floor: Double, ceiling: Double)? {
        guard let lux = roomLux else { return nil }
        let floor = max(1, (lux * 0.25).rounded())
        let ceiling = min(AutoDimSettings.maxLux, max(floor + 1, (lux * 1.6).rounded()))
        return (floor, ceiling)
    }

    private func useRoomLight() {
        guard let marks = roomMarks else { return }
        // Both marks in one write: a new floor above the old ceiling,
        // written alone, is a pair the loader drops back to defaults.
        store.set("auto_dim.ambient", .object([
            "min_fraction": .number(settings.ambientMinFraction),
            "lux_floor": .number(marks.floor),
            "lux_ceiling": .number(marks.ceiling),
        ]))
    }
}

/// `auto_dim_learning`: what the panel's brightness slider has taught the
/// ambient curve. Every slider move in Ambient mode is a vote — at this
/// light, this level — and once the votes span enough light the background service
/// offers a curve that fits them better than the one set now. It is only
/// ever offered: "Use it" writes the three marks and the level, "Forget"
/// clears the votes. A monitor without the command shows nothing.
struct AutoDimLearning: Decodable, Equatable {
    struct Suggestion: Decodable, Equatable {
        let brightness: Double
        let minFraction: Double
        let luxFloor: Double
        let luxCeiling: Double

        enum CodingKeys: String, CodingKey {
            case brightness
            case minFraction = "min_fraction"
            case luxFloor = "lux_floor"
            case luxCeiling = "lux_ceiling"
        }
    }

    let votes: Int
    let ready: Bool
    let reason: String?
    let suggested: Suggestion?

    /// The row's sentence for where the learning stands.
    var sentence: String {
        let moves = votes == 1 ? "1 slider move" : "\(votes) slider moves"
        if ready, let suggested {
            return "From \(moves), a curve that fits you better: never below \(UsageNumber.roundedPercent(suggested.minFraction * 100, unit: " %")), "
                + "dark below \(Self.lux(suggested.luxFloor)), bright above \(Self.lux(suggested.luxCeiling)), "
                + "at \(UsageNumber.roundedPercent(suggested.brightness * 100, unit: " %")) overall."
        }
        switch reason {
        case "needs_votes":
            return votes == 0
                ? "Move the panel's brightness slider in the light you have; after three moves the curve can learn from you."
                : "\(moves) so far; three are needed before the curve can learn from you."
        case "needs_range":
            return "\(moves), all in similar light. A move in a room at least three times brighter or darker lets it learn."
        case "already_fits":
            return "\(moves), and the curve set now already fits them."
        default:
            return "\(moves) that no single curve fits yet."
        }
    }

    static func lux(_ value: Double) -> String {
        guard let whole = Int(clampingFinite: value.rounded()), value >= 0 else { return "unknown" }
        return value < 10 ? String(format: "%.1f lux", value) : "\(whole) lux"
    }
}

struct AutoDimLearningRow: View {
    @Bindable var store: SettingsStore
    @ViewState private var learning: AutoDimLearning?

    var body: some View {
        Group {
            if let learning {
                SettingRow(SettingsFormRows.learnedFromYou.title, subtitle: learning.sentence) {
                    HStack(spacing: 6) {
                        if learning.ready, learning.suggested != nil {
                            Button("Use it") { apply() }
                        }
                        if learning.votes > 0 {
                            Button("Forget") { Task { await load(clear: true) } }
                        }
                    }
                    .controlSize(.small)
                }
            }
        }
        // A vote lands with every slider move, which moves the lights.
        .task(id: "\(store.isLive)-\(store.settingsRevision)-\(store.core.lights?.autoDim?.factor ?? -1)") {
            await load(clear: false)
        }
    }

    private func load(clear: Bool) async {
        guard store.isLive else { learning = nil; return }
        learning = try? await store.core.request("auto_dim_learning", args: clear ? ["clear": .bool(true)] : [:],
                                                 as: AutoDimLearning.self)
    }

    private func apply() {
        guard let suggested = learning?.suggested else { return }
        // One write for the three marks: the loader drops a ceiling that
        // is not above the floor, which two separate writes could pass
        // through on the way.
        store.set("auto_dim.ambient", .object([
            "min_fraction": .number(suggested.minFraction),
            "lux_floor": .number(suggested.luxFloor),
            "lux_ceiling": .number(suggested.luxCeiling),
        ]))
        store.core.setBrightness(value: suggested.brightness)
    }
}

/// "Ambient: 12 lux → 45 %", "Sensor unavailable, following display: 62 % → 62 %".
struct AutoDimReadoutRow: View {
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    let result: CoreAutoDim?
    let settings: AutoDimSettings

    private var line: String { AutoDimReadout.line(result, settings: settings) ?? "Waiting for the background service's reading" }
    private var unavailable: Bool { result.map { !$0.available } ?? false }

    var body: some View {
        SettingsRow("Right now", subtitle: AutoDimReadoutRow.smoothingNote(result)) {
            HStack(spacing: 6) {
                Image(systemName: unavailable ? "exclamationmark.triangle.fill" : symbol)
                    .foregroundStyle(unavailable ? AnyShapeStyle(Tone.neutral.textColor) : AnyShapeStyle(JRBarTokens.Ink.secondary))
                    .jrbarType(.callout)
                Text(line)
                    .monospacedDigit()
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .lineLimit(1)
                    .truncationMode(.tail)
            }
            .contentTransition(.numericText())
            .animation(JRBarTokens.Motion.rowChange.animation(reduceMotion: reduceMotion), value: line)
        }
        .accessibilityLabel("Auto-dim right now: \(line)")
    }

    /// The raw sensor beside the smoothed reading, when a passing shadow
    /// or a lamp just switched on has them apart: the lights follow the
    /// smoothed one, brightening quickly and dimming slowly.
    static func smoothingNote(_ result: CoreAutoDim?) -> String? {
        guard let result, result.source == "ambient", let raw = result.raw, let reading = result.reading,
              raw.isFinite, reading.isFinite else { return nil }
        let apart = abs(raw - reading) >= max(1, 0.1 * max(raw, reading))
        guard apart else { return nil }
        let direction = raw < reading ? "dimming slowly, in case it is a passing shadow" : "brightening quickly"
        return "The sensor reads \(AutoDimLearning.lux(raw)) this second; the lights follow the smoothed \(AutoDimLearning.lux(reading)), \(direction)."
    }

    private var symbol: String {
        switch result?.source {
        case "ambient": return "sun.max"
        case "display": return "display"
        case "schedule": return "clock"
        default: return "moon"
        }
    }
}

/// A provider's colour well beside a tiny live preview of its working
/// animation under the current blend mode and cycle speed.


struct AutoDimModeRow: View {
    let store: SettingsStore

    var body: some View {
        Provided(store, AutoDimSettings.modePath.description) {
            SettingsRow(SettingsFormRows.autoDim.title) {
                Picker(SettingsFormRows.autoDim.title, selection: store.string(AutoDimSettings.modePath.description, default: "off")) {
                    ForEach(AutoDimSettings.Mode.allCases, id: \.rawValue) { Text($0.label).tag($0.rawValue) }
                }
                .labelsHidden()
                .fixedSize()
            }
        }
    }
}

struct LightingOptions: View {
    let store: SettingsStore

    var body: some View {
        SettingGroup("Dimming") {
            SettingSlider(store, SettingsFormRows.after.title, path: SettingsFormRows.after.path, in: 1...180, step: 1,
                          default: 10, format: SettingsStore.minutes)
            SettingSlider(store, SettingsFormRows.idleBrightness.title, path: SettingsFormRows.idleBrightness.path, in: 0.05...1,
                          default: 0.3, format: SettingsStore.percent)
            SettingToggle(store, SettingsFormRows.dimOnDisplaySleep.title, path: SettingsFormRows.dimOnDisplaySleep.path, default: true)
            SettingSlider(store, SettingsFormRows.sleepBrightness.title, path: SettingsFormRows.sleepBrightness.path, in: 0.05...1,
                          default: 0.2, format: SettingsStore.percent)
            SettingToggle(store, SettingsFormRows.turnOffWhenIdle.title, path: SettingsFormRows.turnOffWhenIdle.path)
            SettingSlider(store, SettingsFormRows.offAfter.title, path: SettingsFormRows.offAfter.path, in: 5...1440, step: 5,
                          default: 60, format: SettingsStore.minutes)
        }
        AutoDimSection(store: store)
    }
}

struct SavedLightDevices: View {
    let store: SettingsStore

    var body: some View {
        let saved = DevicesPage.Layout(entries: store.deviceEntries).devices.filter {
            !store.deviceConnection($0.id).isConnected
        }
        ForEach(saved) { device in
            DeviceCard(store: store, device: device, firmware: store.firmware)
        }
        if !saved.contains(where: { $0.kind == "dot" }),
           !store.deviceEntries.contains(where: { $0.kind == "dot" && store.deviceConnection($0.id).isConnected }) {
            DeviceLinkSettings(store: store)
        }
        if !store.creatorMicroConnection.isConnected { CreatorMicroCard(store: store) }
    }
}
