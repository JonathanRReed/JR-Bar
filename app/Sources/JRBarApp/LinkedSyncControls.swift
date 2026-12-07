import JRBarUI
import JRBarCore
import SwiftUI

/// Settings › Devices & Lighting › Pro & Dot: how the linked Dot keeps
/// the strip's beat (`jrbar.linked_sync`; `docs/CORE-PROTOCOL.md`,
/// "Keeping the Dot on the strip's beat").
///
/// The Dot's own clock runs about 2.7% slow, so the background service times every
/// Dot write from the strip's recorded start and the Dot's measured clock,
/// and re-syncs it before it drifts past the tolerance. The page offers the
/// physical placement, a constant trim for a pair that still reads
/// off by eye, the clock correction itself, and Check sync, a minute of
/// matched flashes to judge by eye.
struct LinkedSyncControls: View {
    @Bindable var store: SettingsStore
    /// Why the last Check sync did not start; nil once one does.
    @ViewState private var checkFailure: String?
    /// The request is in flight.
    @ViewState private var sending = false
    /// The end the background service's reply named, until a lights frame carries it.
    @ViewState private var requestedUntil: Date?

    static let styles: [(value: String, label: String)] = [("continue", "Continue"), ("mirror", "Mirror")]
    /// Where the Dot sits as you face the pair. Each device's Strip
    /// direction says which of its ends that is, so a strip turned round
    /// still hands its light to the Dot at the end the Dot is on.
    static let sides: [(value: String, label: String)] = [
        ("after_last", "To the right"), ("before_first", "To the left"),
    ]

    /// Every control here is about the Dot extending the strip.
    static func isExtending(_ store: SettingsStore) -> Bool {
        let linked = store.values.bool("devices_linked") ?? true
        return linked && DotRole.parse(store.values.string("dot_role")) == .extend
    }

    /// Said above the rows while they are dimmed.
    static let notExtendingNote = "These apply while the Dot follows the strip and its role is Extend."

    private var extending: Bool { Self.isExtending(store) }
    private var style: String { store.values.string("dot_extend_style") ?? "continue" }

    var body: some View {
        if !extending {
            CardNote(Self.notExtendingNote)
        }
        if style == "continue" || store.searchHit?.title == "The Dot sits" {
            SettingPicker(store, SettingsFormRows.theDotSits.title, subtitle: Self.sideSubtitle,
                          path: SettingsFormRows.theDotSits.path, options: Self.sides, default: "after_last")
                .disabled(!extending || style != "continue")
        }
        SettingSlider(store, SettingsFormRows.timingTrim.title,
                      subtitle: "Nudges the Dot if the two still read apart; plus runs it ahead.",
                      path: SettingsFormRows.timingTrim.path, in: -250...250, step: 5, default: 0) { Self.trimText($0) }
            .disabled(!extending)
        DisclosureRow("Clock", subtitle: "How the Dot stays in time with the strip.", fold: SettingsFold.dotClock) {
            LinkedClockRows(store: store)
        }
        if let until = checkUntil, until > Date() {
            // Ticks only while a check runs, so the row goes back to the
            // button the moment it ends.
            TimelineView(.periodic(from: .now, by: 1)) { context in
                checkRow(running: until > context.date)
            }
        } else {
            checkRow(running: false)
        }
    }

    /// When the running check ends: the lights frame's word, or the reply's
    /// until a frame carries it.
    private var checkUntil: Date? {
        if let until = store.core.lights?.dotLink?.checkUntil {
            return Date(timeIntervalSince1970: until)
        }
        return requestedUntil
    }

    private func checkRow(running: Bool) -> some View {
        SettingRow(SettingsFormRows.checkSync.title, subtitle: checkSubtitle(running: running)) {
            ActionButton(running ? "Checking…" : "Check sync") { startCheck() }
                .disabled(!extending || !store.core.isLive || sending || running)
        }
    }

    static let sideSubtitle = "Which side of the strip, as you face them. The light runs on from that end."

    private func checkSubtitle(running: Bool) -> String {
        if running { return "Watching for a minute: the two flashes should land together." }
        if let checkFailure { return checkFailure }
        return "Both flash white every 2 seconds for a minute. In step, they read as one flash."
    }

    static func trimText(_ value: Double) -> String {
        guard let whole = Int(clampingFinite: value.rounded()) else { return "—" }
        if whole == 0 { return "0 ms" }
        return whole > 0 ? "+\(whole) ms" : "\(whole) ms"
    }

    private func startCheck() {
        sending = true
        checkFailure = nil
        let core = store.core
        _ = Task { @MainActor in
            let reply = try? await core.send("linked_sync_check", args: ["seconds": .number(60)], timeout: 5)
            sending = false
            if reply?.ok == true {
                requestedUntil = reply?.result?["until"]?.doubleValue.map { Date(timeIntervalSince1970: $0) }
            } else {
                checkFailure = reply?.error?.message ?? "JR-Bar could not start the check."
            }
        }
    }
}

/// The Clock disclosure's rows: the clock correction itself, and how far
/// the Dot may drift before the background service re-syncs it.
struct LinkedClockRows: View {
    @Bindable var store: SettingsStore

    private var extending: Bool { LinkedSyncControls.isExtending(store) }
    private var correcting: Bool { store.values.bool("linked_dot_clock_correction") ?? true }

    var body: some View {
        SettingToggle(store, SettingsFormRows.keepInStep.title,
                      subtitle: "Times the Dot for its own clock and re-syncs it before it drifts. Off, it only starts on the beat.",
                      path: SettingsFormRows.keepInStep.path, default: true)
            .disabled(!extending)
        SettingSlider(store, SettingsFormRows.syncTolerance.title,
                      subtitle: "How far the Dot may drift before it is re-synced. Wider means fewer Dot rewrites.",
                      path: SettingsFormRows.syncTolerance.path, in: 20...200, step: 5, default: 40) { "\(Int(clampingFinite: $0.rounded()) ?? 40) ms" }
            .disabled(!extending || !correcting)
    }
}

/// "Match the strip's brightness": whether a linked Dot takes the strip's
/// brightness policy (times Dot brightness) instead of its own
/// auto-brightness, which used to cap it and restart it on every step.
struct LinkedBrightnessToggle: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingToggle(store, SettingsFormRows.matchStripBrightness.title,
                      subtitle: "The Dot follows the strip's brightness, dimmed by Dot brightness above, and ignores its own auto-brightness.",
                      path: SettingsFormRows.matchStripBrightness.path, default: true)
            .disabled(!(store.values.bool("devices_linked") ?? true))
    }
}

/// A SidePulse's card: the SD eject guard, as launchd really has it, and
/// the one explicit action for the SidePulse plugged in now: protect it, or
/// stop protecting it so Finder can eject it again.
struct EjectGuardRow: View {
    let store: SettingsStore
    /// Started on a reading it was handed instead of asking the background service
    /// (the render proof draws every state this way).
    private let seeded: Bool
    @ViewState private var reading: EjectGuardReading?
    @ViewState private var working = false
    @ViewState private var failure: String?

    init(store: SettingsStore, reading: EjectGuardReading? = nil) {
        self.store = store
        self.seeded = reading != nil
        _reading = ViewState(initialValue: reading)
    }

    var body: some View {
        SettingRow("Eject guard", subtitle: subtitle) {
            if reading?.canRelease == true {
                Button(working ? "Stopping…" : "Stop protecting") { send("release_sidepulse") }
                    .disabled(working || !store.core.isLive)
            } else {
                Button(working ? "Protecting…" : "Protect this SidePulse") { send("protect_sidepulse") }
                    .disabled(!(reading?.canProtect ?? false) || working || !store.core.isLive)
            }
        }
        // Asked again whenever the background service comes (back) up: asked once, a
        // page opened before the background service was live said "Asking…" forever.
        .task(id: store.core.isLive) {
            if !seeded { await load() }
        }
    }

    private var subtitle: String {
        if let failure { return failure }
        if let reading { return reading.words }
        return store.core.isLive ? "Asking the background service…" : "Shown once the background service is running."
    }

    private func load() async {
        guard store.core.isLive else { return }
        let reply = try? await store.core.send("eject_guard", timeout: 5)
        if let parsed = EjectGuardReading.parse(reply?.result) {
            reading = parsed
            failure = nil
        } else {
            failure = reply?.error?.message ?? "The background service did not say how the eject guard is set up."
        }
    }

    /// `protect_sidepulse` or `release_sidepulse`: both reinstall the guard
    /// and answer with its new reading.
    private func send(_ command: String) {
        working = true
        failure = nil
        let core = store.core
        _ = Task { @MainActor in
            let reply = try? await core.send(command, timeout: 30)
            working = false
            if reply?.ok == true, let parsed = EjectGuardReading.parse(reply?.result) {
                reading = parsed
            } else {
                failure = reply?.error?.message ?? "The eject guard could not be changed."
            }
        }
    }
}

/// A device card's receipt: another app wrote to the device.
struct DeviceReceiptRow: View {
    let store: SettingsStore
    let deviceID: String
    let deviceName: String

    var body: some View {
        if let line = DeviceReceiptWords.line(store.core.lights?.deviceReceipts[deviceID], deviceName: deviceName) {
            Label(line, systemImage: "exclamationmark.triangle.fill")
                .foregroundStyle(Tone.neutral.textColor)
                .jrbarType(.callout)
                .fixedSize(horizontal: false, vertical: true)
                .settingRowStyle()
        }
    }
}

/// The note on a linked Dot's card: its role decides what it shows, so the
/// per-device display controls are switched off rather than left to do
/// nothing.
struct LinkedDotNote: View {
    var body: some View {
        StatusBanner(detail: "The Dot follows the SidePulse. Display, Pin to, Asks only and Mix follow the strip while the Dot has a role. Pick On its own to set them here.")
    }
}
