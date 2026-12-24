import EventKit
import AppKit
import JRBarUI
import JRBarCore
import JRBarLEDS
import SwiftUI

struct NotificationsPage: View {
    @Bindable var store: SettingsStore
    @Environment(\.renderSnapshot) private var renderSnapshot

    static let focusModes: [(value: String, label: String)] = [
        ("dark", "Lights off"), ("mute", "Keep lights on"),
    ]

    /// The Focus modes every Mac has, by their system identifiers.
    static let knownFocuses: [(id: String, name: String)] = [
        ("com.apple.donotdisturb.mode.default", "Do Not Disturb"),
        ("com.apple.focus.work", "Work"),
        ("com.apple.focus.personal-time", "Personal"),
        ("com.apple.sleep.sleep-mode", "Sleep"),
    ]

    var body: some View {
        SettingsGroup {
            AlertsProfileRow(store: store)
        }

        SettingsGroup {
            SettingToggle(store, SettingsFormRows.bannerWhenARunFinishes.title,
                          path: SettingsFormRows.bannerWhenARunFinishes.path, default: true)
            RunFinishEffectsRow(store: store)
            Provided(store, SettingsFormRows.alertAtThresholds.path, "quota_alert_thresholds") {
                ThresholdRow(store: store)
            }
            SettingToggle(store, SettingsFormRows.quietHours.title, path: SettingsFormRows.quietHours.path)
            FollowFocusRow(store: store)
        }
        SettingsGroup {
            SettingsFoldRow(store, id: SettingsFold.eventSounds, title: "Sounds") {
                SoundsPage(store: store)
                SilenceDuringCallsRow(store: store)
            }
            if let agents = store.utilities?.agents {
                SettingsFoldRow(store, id: SettingsFold.agentAlerts, title: "Per provider") {
                    SettingsFeatureDetail(toy: agents)
                }
            }
        }
    }
}

private struct RunFinishEffectsRow: View {
    let store: SettingsStore

    var body: some View {
        let row = SettingsFormRows.lightSweepWhenARunFinishes
        let lightSweep = store.bool(row.path, default: true)
        let confetti = store.toys?.confetti
        let confettiOn = confetti?.settings.triggers.sessionCompleted == true
        let choices = [lightSweep.wrappedValue ? "Light sweep" : nil, confettiOn ? "Confetti" : nil].compactMap { $0 }
        SettingsRow(row.title) {
            Menu(choices.isEmpty ? "Nothing" : choices.joined(separator: " and ")) {
                Toggle("Light sweep", isOn: lightSweep)
                    .disabled(!store.isLive || store.values.bool(SettingsPath(row.path)) == nil)
                if let confetti {
                    Toggle("Confetti", isOn: confetti.bind(\.triggers.sessionCompleted))
                }
            }
            .accessibilityLabel(row.title)
        }
        .settingControl([row.path])
    }
}

private struct FollowFocusRow: View {
    let store: SettingsStore
    @ViewState private var requesting = false
    @ViewState private var denied = false

    var body: some View {
        let row = SettingsFormRows.followFocus
        Provided(store, row.path) {
            SettingsRow(row.title, subtitle: denied ? "Allow Focus Status in System Settings to follow Focus." : nil) {
                Toggle(row.title, isOn: Binding(
                    get: { store.values.bool(SettingsPath(row.path)) ?? false },
                    // A closure, not the method itself: Swift 6.3.3 (CI's
                    // compiler) crashes generating code for a Bool binding
                    // whose setter is a method reference.
                    set: { value in setEnabled(value) }
                ))
                .labelsHidden()
                .toggleStyle(.switch)
                .disabled(requesting || !store.isLive)
            }
        }
    }

    private func setEnabled(_ enabled: Bool) {
        if !enabled {
            store.set(SettingsFormRows.followFocus.path, .bool(false))
            return
        }
        denied = false
        requesting = true
        Task {
            defer { requesting = false }
            let access = await SetupModel.requestFocusStatus()
            denied = access != .granted
            if !denied { store.set(SettingsFormRows.followFocus.path, .bool(true)) }
        }
    }
}

private struct NamedFocusAccessRow: View {
    let store: SettingsStore

    var body: some View {
        SettingToggle(store, SettingsFormRows.namedFocusRules.title,
                      subtitle: SettingsFormRows.namedFocusRules.search.subtitle,
                      path: SettingsFormRows.namedFocusRules.path)
        if store.values.bool(SettingsPath(SettingsFormRows.namedFocusRules.path)) == true {
            SettingsRow(SettingsFormRows.namedFocusAccess.title) {
                Button("Open Settings…") { SetupModel.openSettingsPane(SetupModel.fullDiskAccessSettingsURL) }
                    .accessibilityLabel("Open Full Disk Access settings")
            }
        }
    }
}

struct AlertRulesOptions: View {
    let store: SettingsStore
    @Environment(\.renderSnapshot) private var renderSnapshot

    var body: some View {
        SettingGroup("Notifications") {
            if let action = SetupPermission.notifications.action(for: store.notificationPermission),
               store.notificationPermission != .unknown {
                SettingsRow(SettingsFormRows.notificationAccess.title, subtitle: "Allow banners for asks and finished runs.") {
                    Button(action.title) {
                        Task {
                            await SetupModel.requestNotifications()
                            await store.refreshNotificationPermission()
                        }
                    }
                    .accessibilityLabel("\(action.title) notifications")
                }
            } else if store.notificationPermission == .granted {
                SettingsInformationRow(title: "Notifications allowed", subtitle: "JR-Bar can show banners for asks and finished runs.")
            }
        }
        .task {
            if !renderSnapshot { await store.refreshNotificationPermission() }
        }

        SettingGroup("Quiet hours") {
            Provided(store, "dnd_schedule_start_minutes", "dnd_schedule_end_minutes") {
                SettingsRow(SettingsFormRows.from.title) {
                    HStack(spacing: JRBarTokens.Space.sm) {
                        DatePicker("", selection: store.minutesOfDay("dnd_schedule_start_minutes", default: 1320),
                                   displayedComponents: .hourAndMinute).labelsHidden().accessibilityLabel("Quiet hours from")
                        Text("to").foregroundStyle(JRBarTokens.Ink.secondary)
                        DatePicker("", selection: store.minutesOfDay("dnd_schedule_end_minutes", default: 420),
                                   displayedComponents: .hourAndMinute).labelsHidden().accessibilityLabel("Quiet hours until")
                    }
                }
            }
            .disabled(!(store.values.bool("dnd_schedule_enabled") ?? false))
            SettingPicker(store, SettingsFormRows.whileQuiet.title, path: SettingsFormRows.whileQuiet.path, options: NotificationsPage.focusModes, default: "dark")
                .disabled(!(store.values.bool("dnd_schedule_enabled") ?? false))
            SettingSlider(store, SettingsFormRows.dimTo.title, path: SettingsFormRows.dimTo.path, in: 0...1, default: 0.15, format: SettingsStore.percent)
                .disabled(!(store.values.bool("dnd_schedule_enabled") ?? false) || store.values.string("dnd_schedule_mode") != "dim")
        }

        SettingGroup("Focus") {
            NamedFocusAccessRow(store: store)
            SettingPicker(store, SettingsFormRows.inDoNotDisturb.title, path: SettingsFormRows.inDoNotDisturb.path, options: NotificationsPage.focusModes, default: "pause")
                .disabled(!(store.values.bool("focus_sync_enabled") ?? false))
            if store.values.bool(SettingsPath(SettingsFormRows.namedFocusRules.path)) == true {
                FocusRoster(store: store) { focuses in
                    ForEach(focuses, id: \.id) { focus in
                        FocusRuleRow(store: store, focusID: focus.id, name: focus.name)
                            .disabled(!(store.values.bool("focus_sync_enabled") ?? false))
                    }
                }
            }
        }
    }
}

/// What Alerts keeps behind its Advanced disclosure: quiet sessions,
/// the calendar glow, the escalation timings, the battery lights and the
/// outbound webhook.
struct NotificationsAdvanced: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Silent sessions", note: "A session is quiet after ten minutes with nothing sent and no tool running. A long build never counts.") {
            SettingToggle(store, SettingsFormRows.bannerWhenASessionGoesQuiet.title, subtitle: "One banner for each quiet stretch, a local notification only. Off unless you turn it on; the Loud profile does.",
                          path: SettingsFormRows.bannerWhenASessionGoesQuiet.path)
        }

        CalendarGlowSection(store: store)

        SettingGroup("Escalation") {
            SettingPicker(store, SettingsFormRows.loudestStage.title, subtitle: "How far an ignored ask may escalate.", path: SettingsFormRows.loudestStage.path, options: [
                ("light", "Light only"), ("menu_bar", "Menu bar"), ("chime", "Chime"), ("takeover", "Take over"),
            ], default: "menu_bar")
            SettingNumberField(store, SettingsFormRows.rampAfter.title, path: SettingsFormRows.rampAfter.path, in: 5...3600, default: 30, unit: "s")
            SettingNumberField(store, SettingsFormRows.menuBarAfter.title, path: SettingsFormRows.menuBarAfter.path, in: 5...7200, default: 120, unit: "s")
            SettingNumberField(store, SettingsFormRows.finalStageAfter.title, path: SettingsFormRows.finalStageAfter.path, in: 5...14400, default: 300, unit: "s")
            SettingStepper(store, SettingsFormRows.alertBurst.title, subtitle: "Repetitions a courtesy signal gets before it settles; critical signals ignore this.",
                           path: SettingsFormRows.alertBurst.path, in: 1...10, default: 3, unit: "×")
            Provided(store, "escalation_tier_by_provider") {
                SettingLabel(title: "Per provider", subtitle: "Hold one agent's asks lower than the stage above, so Claude's may chime while another's never pass the light.")
                    .settingRowStyle()
                ForEach(escalationProviders, id: \.self) { provider in
                    EscalationCeilingRow(store: store, provider: provider)
                }
            }
        }

        SettingGroup("Battery") {
            SettingToggle(store, SettingsFormRows.lowBatteryAlert.title, subtitle: "Every surface switches to the slow red breathe until power returns.",
                          path: SettingsFormRows.lowBatteryAlert.path, default: true)
            SettingSlider(store, SettingsFormRows.below.title, path: SettingsFormRows.below.path, in: 1...50, step: 1, default: 5, format: UsageNumber.thresholdPercent)
                .disabled(!(store.values.bool("battery_monitoring.low_battery_alert_enabled") ?? true))
            SettingSlider(store, SettingsFormRows.orWithLessLeftThan.title,
                          subtitle: "Time left, not charge: a fast drain at 20 % can be nearer empty than a slow one at 8 %. Twice as early while agents run under a keep-awake hold; never on macOS's first guess, never plugged in.",
                          path: SettingsFormRows.orWithLessLeftThan.path, in: 0...120, step: 5, default: 0) { minutes in
                minutes < 1 ? "Off" : UsageTime.settingMinutes(minutes)
            }
            .disabled(!(store.values.bool("battery_monitoring.low_battery_alert_enabled") ?? true))
            SettingToggle(store, SettingsFormRows.chargingFillWhenIdle.title, subtitle: "While plugged in and nothing is running, the strip fills to the charge level instead of the idle whisper. Agents always break through.",
                          path: SettingsFormRows.chargingFillWhenIdle.path, default: true)
            SettingToggle(store, SettingsFormRows.showPowerChanges.title, subtitle: "Plugging in or unplugging shows the charge on the lights for a few seconds.",
                          path: SettingsFormRows.showPowerChanges.path, default: true)
        }
    }

    /// The providers worth a ceiling row: the ones this Mac runs (a live
    /// session or an installed hook) and any that already has one.
    private var escalationProviders: [String] {
        let running = store.runningProviders
        let ceilings = store.values.object("escalation_tier_by_provider") ?? [:]
        return SettingsKey.providers.filter {
            running.contains($0) || ceilings[$0] != nil || (store.hookStatus($0).map { $0 != "missing" } ?? false)
        }
    }
}

/// Settings › Alerts & Sounds › Alerts: Quiet, Balanced or Loud in one pick.
/// The picker reads "Custom" while the switches below it differ from every
/// profile; choosing a profile writes only `AlertsProfile.keys`.
struct AlertsProfileRow: View {
    @Bindable var store: SettingsStore

    private static let custom = "custom"

    private var current: AlertsProfile? { AlertsProfile.current(reading: { store.value(at: SettingsPath($0)) }) }

    private var selection: Binding<String> {
        Binding(
            get: { current?.rawValue ?? Self.custom },
            set: { word in
                guard let profile = AlertsProfile(rawValue: word) else { return }
                store.apply(profile)
            }
        )
    }

    var body: some View {
        Provided(store, AlertsProfile.keys[0], AlertsProfile.keys[1], AlertsProfile.keys[2], AlertsProfile.keys[3], recordsControl: false) {
            SettingRow(SettingsFormRows.alertStyle.title, subtitle: current?.summary ?? "Your own mix of the switches below.") {
                Picker(SettingsFormRows.alertStyle.title, selection: selection) {
                    ForEach(AlertsProfile.allCases, id: \.rawValue) { profile in
                        Text(profile.title).tag(profile.rawValue)
                    }
                    if current == nil {
                        Text("Custom").tag(Self.custom)
                    }
                }
                .labelsHidden().pickerStyle(.menu).fixedSize()
                .accessibilityIdentifier("alerts_profile")
            }
        }
    }
}

/// `list_focuses`.
struct FocusRosterReply: Decodable {
    struct Focus: Decodable { let id: String; let name: String? }
    let available: Bool?
    let focuses: [Focus]?
}

/// The Focuses a rule can name: the four every Mac has, then the ones
/// this Mac has configured (`list_focuses`), so a custom "Deep Work"
/// Focus can take a dim rule or a calibration profile too. A monitor
/// without the command, or without the grant it needs to read the roster,
/// leaves the four.
struct FocusRoster<Content: View>: View {
    @Bindable var store: SettingsStore
    @ViewBuilder let content: ([(id: String, name: String)]) -> Content
    @ViewState private var reported: [(id: String, name: String)] = []

    private var canReadNames: Bool {
        store.isLive && store.values.bool("focus_named_rules_enabled") == true
    }

    var body: some View {
        content(Self.merge(known: NotificationsPage.knownFocuses, reported: reported))
            .task(id: canReadNames) {
                guard canReadNames,
                      let reply = try? await store.core.request("list_focuses", as: FocusRosterReply.self),
                      reply.available != false, !Task.isCancelled else { reported = []; return }
                reported = (reply.focuses ?? []).map { ($0.id, $0.name ?? $0.id) }
            }
    }

    /// The built-in four first, in their order, then the rest by name; a
    /// reported Focus the four already cover is not listed twice, and one
    /// with an empty id is dropped.
    static func merge(known: [(id: String, name: String)], reported: [(id: String, name: String)]) -> [(id: String, name: String)] {
        let knownIDs = Set(known.map(\.id))
        var seen = knownIDs
        var extra: [(id: String, name: String)] = []
        for focus in reported where !focus.id.isEmpty && !seen.contains(focus.id) {
            seen.insert(focus.id)
            extra.append(focus)
        }
        return known + extra.sorted { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
    }
}

/// One provider's escalation ceiling (`escalation_tier_by_provider`):
/// "Same as above" or a lower stage. The object is written whole, like
/// the Focus rules, so clearing a row removes its entry.
struct EscalationCeilingRow: View {
    @Bindable var store: SettingsStore
    let provider: String

    static let stages: [(value: String, label: String)] = [
        ("light", "Light only"), ("menu_bar", "Menu bar"), ("chime", "Chime"), ("takeover", "Take over"),
    ]

    var body: some View {
        let ceilings = store.values.object("escalation_tier_by_provider")
        let current = ceilings?[provider]?.stringValue ?? ""
        Picker(selection: Binding(
            get: { current },
            set: { value in
                store.set("escalation_tier_by_provider",
                          LightProfiles.rules(ceilings, setting: provider, to: value.isEmpty ? nil : .string(value)))
            }
        )) {
            Text("Same as above").tag("")
            Divider()
            ForEach(Self.stages, id: \.value) { Text($0.label).tag($0.value) }
        } label: {
            SettingLabel(title: ProviderStyle.style(for: provider).name, subtitle: note(current))
        }
        .pickerStyle(.menu)
        .settingRowStyle()
    }

    /// A ceiling at or above the global stage changes nothing; say so.
    private func note(_ current: String) -> String? {
        guard !current.isEmpty else { return nil }
        let global = store.values.string("escalation_tier") ?? "menu_bar"
        return EventPolicy.escalationCeiling(current) >= EventPolicy.escalationCeiling(global)
            ? "No lower than the stage above, so it changes nothing." : nil
    }
}

/// Settings › Alerts & Sounds › Advanced › Calendar & reminders: the daemon's two
/// EventKit glows — a calm purple breathe before a timed event, and an
/// amber glow when a Reminder comes due. Both read in the background service; macOS
/// asks for access the first time one is on, and a refused grant says
/// so here instead of glowing never.
struct CalendarGlowSection: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Calendar & reminders", note: "Read on this Mac only; the glow carries no title, just the moment. Why this light names the event while it plays.") {
            SettingToggle(store, SettingsFormRows.glowBeforeEvents.title, subtitle: "A calm purple breathe before a timed event starts.",
                          path: SettingsFormRows.glowBeforeEvents.path)
            SettingSlider(store, SettingsFormRows.leadTime.title, subtitle: "How long before the start the glow begins.",
                          path: SettingsFormRows.leadTime.path, in: 1...60, step: 1, default: 5, format: SettingsStore.minutes)
                .disabled(!(store.values.bool("calendar_alerts_enabled") ?? false))
            if store.values.bool("calendar_alerts_enabled") ?? false {
                EventKitAccessNote(entity: .event)
            }
            SettingToggle(store, SettingsFormRows.glowForDueReminders.title, subtitle: "An amber glow when a Reminder with a time comes due.",
                          path: SettingsFormRows.glowForDueReminders.path)
            if store.values.bool("reminder_alerts_enabled") ?? false {
                EventKitAccessNote(entity: .reminder)
            }
        }
    }
}

/// A warning under an EventKit glow when macOS has refused the grant —
/// the glow would otherwise just never come. Nothing here asks: the
/// first prompt belongs to the background service turning the glow on, and a
/// refusal only deep-links to the pane that can undo it.
struct EventKitAccessNote: View {
    let entity: EKEntityType

    @ViewState private var status: EKAuthorizationStatus = .notDetermined

    var body: some View {
        Group {
            if Self.isRefused(status) {
                StatusBanner(entity == .event ? "Calendar access is off" : "Reminders access is off",
                             detail: status == .writeOnly ? "Full access is needed to read these events."
                                : "Allow access in System Settings to show these events.") {
                    Button("Open \(SurfaceWords.settings)") {
                        _ = Task { @MainActor in
                            await SetupModel.act(on: entity == .event ? .calendar : .reminders)
                        }
                    }
                }
            }
        }
        .task { status = EKEventStore.authorizationStatus(for: entity) }
        .onReceive(NotificationCenter.default.publisher(for: PermissionRequest.didChange)) { _ in
            status = EKEventStore.authorizationStatus(for: entity)
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            status = EKEventStore.authorizationStatus(for: entity)
        }
    }

    /// Denied and restricted are refusals; write-only calendar access is
    /// one too, since a glow needs to read the event's start.
    static func isRefused(_ status: EKAuthorizationStatus) -> Bool {
        switch status {
        case .denied, .restricted, .writeOnly: return true
        default: return false
        }
    }
}

struct FocusRuleRow: View {
    @Bindable var store: SettingsStore
    let focusID: String
    let name: String

    /// The rule for this Focus, read out of the rules object: the id is
    /// dotted, so it is a key, never a path.
    private var rule: Double? { store.values.object("focus_dim_rules")?[focusID]?.doubleValue }

    /// Writes the rules object whole with this Focus's entry set or
    /// removed. `focus_dim_rules.<id>` would split the dotted id into
    /// nested objects, which the daemon's loader drops — the rule never
    /// stuck.
    private func write(_ value: Double?, throttled: Bool = false) {
        let rules = LightProfiles.rules(store.values.object("focus_dim_rules"), setting: focusID,
                                        to: value.map(JSONValue.number))
        store.set("focus_dim_rules", rules, throttled: throttled)
    }

    var body: some View {
        Provided(store, "focus_dim_rules", recordsControl: false) {
            row
                .settingControl("focus_dim_rules[\(focusID)]")
        }
    }

    private var row: some View {
        SettingsRow(name, subtitle: "Dim to this level while the Focus is on.") {
            HStack(spacing: 10) {
                Toggle("Rule", isOn: Binding(
                    get: { rule != nil },
                    set: { on in write(on ? 0.3 : nil) }
                ))
                .toggleStyle(.checkbox)
                .fixedSize()
                Slider(value: Binding(get: { rule ?? 0.3 }, set: { write($0, throttled: true) }), in: 0...1)
                    .frame(width: 130)
                    .disabled(rule == nil)
                ValueText(text: rule.map(SettingsStore.percent) ?? "idle dim")
            }
        }
    }
}

// MARK: - Remote

/// `quota_alert_thresholds`: a nudge and a warning, as two steppers.
struct ThresholdRow: View {
    @Bindable var store: SettingsStore

    private var thresholds: [Double] {
        let values = store.values.array("quota_alert_thresholds")?.compactMap(\.doubleValue) ?? []
        return values.count >= 2 ? Array(values.prefix(2)) : [90, 95]
    }

    private func binding(_ index: Int) -> Binding<Int> {
        Binding(
            get: { Int(clampingFinite: thresholds[index].rounded(), to: 0...100) ?? [90, 95][index] },
            set: { value in
                var values = thresholds
                values[index] = Double(value)
                store.set("quota_alert_thresholds", .array(values.sorted().map(JSONValue.number)))
            }
        )
    }

    var body: some View {
        let enabled = store.bool(SettingsFormRows.alertAtThresholds.path, default: true)
        SettingsRow(SettingsFormRows.thresholds.title) {
            HStack(spacing: JRBarTokens.Space.sm) {
                HStack(spacing: JRBarTokens.Space.xs) {
                    Text("\(binding(0).wrappedValue)%").monospacedDigit()
                    Stepper("", value: binding(0), in: 50...99).labelsHidden()
                        .accessibilityLabel("Nudge threshold")
                    Text("and warn at")
                    Text("\(binding(1).wrappedValue)%").monospacedDigit()
                    Stepper("", value: binding(1), in: 50...100).labelsHidden()
                        .accessibilityLabel("Warning threshold")
                }
                .disabled(!enabled.wrappedValue)
                Toggle(SettingsFormRows.alertAtThresholds.title, isOn: enabled)
                    .labelsHidden().toggleStyle(.switch)
                    .id(SettingsStore.rowAnchor(SettingsFormRows.alertAtThresholds.title))
            }
        }
    }
}

struct SoundsPage: View {
    @Bindable var store: SettingsStore
    /// The sound folders, read when the page shows rather than on every
    /// render (a volume drag renders the page per mouse event).
    @ViewState private var available: (system: [String], custom: [String]) = ([], [])

    private func choice(_ role: SoundRole) -> Binding<String> {
        Binding(get: { store.soundPreferences.choices[role] ?? "" },
                set: { store.soundPreferences.choices[role] = $0.isEmpty ? nil : $0 })
    }

    var body: some View {
        SettingGroup("Event sounds", note: "Sounds stay silent in Pause, Dim and Dark quiet, and when the asking session is already in front.") {
            ForEach(SoundRole.allCases, id: \.self) { role in
                SettingRow(role.title, subtitle: role.subtitle) {
                    HStack(spacing: 6) {
                        Picker(role.title, selection: choice(role)) {
                            Text("\(role.defaultSound) (default)").tag("")
                            Text("None").tag(SoundPreferences.silent)
                            Divider()
                            ForEach(available.system, id: \.self) { Text($0).tag($0) }
                            if !available.custom.isEmpty {
                                Divider()
                                ForEach(available.custom, id: \.self) { Text($0).tag($0) }
                            }
                        }
                        .labelsHidden()
                        .pickerStyle(.menu)
                        .fixedSize()
                        Button {
                            store.previewSound(store.soundPreferences.choices[role] ?? role.defaultSound)
                        } label: {
                            Image(systemName: "play.circle")
                        }
                        .buttonStyle(.borderless)
                        .disabled(store.soundPreferences.choices[role] == SoundPreferences.silent)
                        .help("Play it")
                        .accessibilityLabel("Preview \(role.title)")
                    }
                }
            }
        }
        .task { available = await SoundPlayer.soundChoices() }

        SettingGroup("Volume") {
            SettingRow(SettingsFormRows.jrBarSounds.title, subtitle: "Every sound above, apart from the Mac's own volume.") {
                HStack(spacing: 10) {
                    Slider(value: $store.soundPreferences.volume, in: 0...1) { editing in
                        if !editing { store.previewSound(SoundRole.completion.defaultSound) }
                    }
                    .labelsHidden()
                    .frame(width: 180)
                    .accessibilityLabel("JR-Bar sound volume")
                    ValueText(text: SettingsStore.percent(store.soundPreferences.volume))
                }
            }
        }

    }
}

/// What Alerts keeps behind its Advanced disclosure for sound: where the
/// sounds play and your own sound files.
struct SoundsAdvanced: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Output", note: "The alert device is System Settings › Sound › Play sound effects through.") {
            Toggle(isOn: $store.soundPreferences.useAlertDevice) {
                SettingLabel(title: SettingsFormRows.playThroughTheAlertDevice.title,
                             subtitle: "Sounds go where macOS plays its own alerts, not to the current output. A chime stays off your AirPods on a call.")
            }
            .settingRowStyle()
        }

        SettingGroup("Your own sounds", note: "Drop .aiff, .caf, .wav or .m4a files here and they join the menus above.") {
            SettingRow(SettingsFormRows.soundsFolder.title, subtitle: "~/Library/Sounds, where macOS keeps custom alerts.") {
                Button("Show in Finder") {
                    let folder = URL(fileURLWithPath: SoundPlayer.userSoundsFolder)
                    try? FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true)
                    DesktopServices.automatic.reveal([folder])
                }
            }
        }
    }
}


struct SilenceDuringCallsRow: View {
    @Bindable var store: SettingsStore
    var body: some View {
        SettingsGroup {
            Toggle(SettingsFormRows.silenceSoundsDuringCalls.title, isOn: $store.soundPreferences.quietOnCalls)
                .settingRowStyle()
        }
    }
}
