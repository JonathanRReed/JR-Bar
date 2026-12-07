import AppKit
import JRBarUI
import JRBarCore
import JRBarLEDS
import SwiftUI

struct GeneralAdvanced: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Setup") {
            SettingRow(SettingsFormRows.setup.title, subtitle: "The first-run walkthrough: agents, permissions, menu bar.") {
                Button("Run setup again…") { SetupWindowController.show() }
            }
        }
        AdvancedPage(store: store)
        DiagnosticsCopyGroup(store: store)
        SettingsTransferGroup(store: store)
        ResetGroup(store: store)
    }
}

struct RemotePage: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Peers") {
            SettingToggle(store, SettingsFormRows.remotePeers.title, subtitle: "Discover other Macs running JR-Bar and show their agents here.", path: SettingsFormRows.remotePeers.path)
            let requirePostQuantumSSH = SettingsFormRows.requirePostQuantumSSH
            SettingToggle(store, requirePostQuantumSSH.title, subtitle: requirePostQuantumSSH.search.subtitle,
                          path: requirePostQuantumSSH.path)
            SettingToggle(store, SettingsFormRows.publishThisMac.title, subtitle: "Lets peers read this desk's sessions.", path: SettingsFormRows.publishThisMac.path)
                .disabled(!(store.values.bool("remote_peers.enabled") ?? false))
            SettingToggle(store, SettingsFormRows.muteRemoteAsks.title, subtitle: "A peer's asks take no light here until you unmute that machine.",
                          path: SettingsFormRows.muteRemoteAsks.path, default: true)
                .disabled(!(store.values.bool("remote_peers.enabled") ?? false))
            MachineList(store: store, path: "remote_peers.muted_machines", title: SettingsFormRows.mutedMachines.title)
                .disabled(!(store.values.bool("remote_peers.enabled") ?? false))
            MachineList(store: store, path: "remote_peers.unmuted_machines", title: SettingsFormRows.unmutedMachines.title)
                .disabled(!(store.values.bool("remote_peers.enabled") ?? false))
            if store.values.bool("remote_peers.enabled") ?? false, let peers = store.peers {
                SettingsRow("Fleet") {
                    if peers.isEmpty {
                        Text("No peers found").foregroundStyle(JRBarTokens.Ink.secondary)
                    } else {
                        Text(peers.map { peer in
                            peer.reachable ? peer.machine : "\(peer.machine) · \(peer.failureMessage ?? "Unreachable")"
                        }.joined(separator: "\n"))
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                    }
                }
            }
        }

        SettingGroup("Local tools", note: "The endpoint listens on loopback only; the token is fetched on demand and never stored by the app.") {
            SettingToggle(store, SettingsFormRows.shareStatusWithLocalTools.title, subtitle: "Lets local tools read this Mac's status.", path: SettingsFormRows.shareStatusWithLocalTools.path)
            SettingPicker(store, SettingsFormRows.dashboardPrivacy.title, path: SettingsFormRows.dashboardPrivacy.path, options: [
                ("full", "Show project names"), ("no_titles", "Hide project names"), ("counts_only", "Counts only"),
            ], default: "no_titles")
            Provided(store, "serve_enabled", recordsControl: false) {
                SettingRow(SettingsFormRows.accessKey.title, subtitle: "Bearer token for local tools.") {
                    ActionButton("Copy key") { store.copyServeToken() }
                        .disabled(!(store.values.bool("serve_enabled") ?? false) || !store.isLive)
                        .help("Fetches the endpoint's bearer token from the background service and copies it")
                }
            }
        }

        SettingGroup("Other machines") {
            SettingToggle(store, SettingsFormRows.acceptEventsFromOtherMachines.title, subtitle: "Receives agent events from other machines.", path: SettingsFormRows.acceptEventsFromOtherMachines.path)
            Provided(store, "cloud_ingest_token_path") {
                SettingRow(SettingsFormRows.accessKeyFile.title) {
                    HStack(spacing: 8) {
                        Text(store.values.string("cloud_ingest_token_path") ?? "")
                            .foregroundStyle(JRBarTokens.Ink.secondary)
                            .jrbarType(.callout).fontDesign(.monospaced)
                            .lineLimit(1)
                            .truncationMode(.middle)
                            .frame(maxWidth: 300, alignment: .trailing)
                        Button("Reveal") {
                            let path = (store.values.string("cloud_ingest_token_path") ?? "") as NSString
                            let url = URL(fileURLWithPath: path.expandingTildeInPath)
                            DesktopServices.automatic.reveal([url])
                        }
                    }
                }
            }
        }
    }
}

/// Alerts › Phone alert: one short line through ntfy.
struct PhoneAlertGroup: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Phone alert", note: "Sends one short line through ntfy: which agent needs you, or finished. Never prompt text, paths or tokens, and nothing on your phone can answer an agent. Nothing is sent until you enter a topic and turn it on.") {
            SettingTextField(store, SettingsFormRows.ntfyTopic.title, subtitle: "A topic name for ntfy.sh, or the https address of your own ntfy server.", path: SettingsFormRows.ntfyTopic.path, prompt: "my-agents", monospaced: true)
            SettingToggle(store, SettingsFormRows.sendPhoneAlerts.title, subtitle: "Off until you turn it on.", path: SettingsFormRows.sendPhoneAlerts.path)
                .disabled((store.values.string("ntfy_topic") ?? "").trimmingCharacters(in: .whitespaces).isEmpty)
            SettingToggle(store, SettingsFormRows.phoneAlertsWhenAway.title, subtitle: "Idle for five minutes, or the screen is locked. If JR-Bar cannot tell, nothing is sent.",
                          path: SettingsFormRows.phoneAlertsWhenAway.path, default: true)
                .disabled(!(store.values.bool("ntfy_enabled") ?? false))
            SettingRow(SettingsFormRows.test.title, subtitle: "Sends one message now, whatever the switches say.") {
                Button("Send test message") { store.testPhoneAlert() }
                    .disabled((store.values.string("ntfy_topic") ?? "").trimmingCharacters(in: .whitespaces).isEmpty
                              || !store.isLive || store.phoneAlertTesting)
            }
        }
    }
}

/// Alerts › Webhook: POSTs escalations to an address of your own.
struct WebhookGroup: View {
    @Bindable var store: SettingsStore

    static let events: [(value: String, label: String)] = [
        ("completion", "Completion"), ("ask_opened", "Ask opened"), ("failed", "Failure"), ("quota_crossed", "Quota crossed"),
    ]

    var body: some View {
        SettingGroup("Webhook") {
            SettingTextField(store, SettingsFormRows.webhookURL.title, subtitle: "POSTs stage-3 escalations whenever set.", path: SettingsFormRows.webhookURL.path, prompt: "https://", monospaced: true)
            Provided(store, "webhook_events") {
                MultiSelectMenu(store, SettingsFormRows.alsoSend.title,
                                subtitle: "Extra events to post alongside escalations.",
                                path: "webhook_events",
                                options: Self.events)
            }
            .disabled((store.values.string("escalation_webhook_url") ?? "").isEmpty)
        }

    }
}

/// A string list with add and remove, for machine names.
struct MachineList: View {
    @Bindable var store: SettingsStore
    let path: String
    let title: String
    @ViewState private var draft = ""

    var body: some View {
        Provided(store, path) {
            SettingsRow(title) {
                VStack(alignment: .leading, spacing: 6) {
                    let machines = store.values.strings(SettingsPath(path)) ?? []
                    if machines.isEmpty {
                        Text("None").foregroundStyle(JRBarTokens.Ink.tertiary)
                    }
                    ForEach(machines, id: \.self) { machine in
                        HStack(spacing: 6) {
                            Image(systemName: "desktopcomputer").foregroundStyle(JRBarTokens.Ink.secondary)
                            Text(machine)
                            Button {
                                store.stringList(path).wrappedValue.removeAll { $0 == machine }
                            } label: {
                                Image(systemName: "minus.circle.fill").foregroundStyle(JRBarTokens.Ink.secondary)
                            }
                            .buttonStyle(.plain)
                            .accessibilityLabel("Remove \(machine)")
                            .help("Remove \(machine)")
                        }
                    }
                    HStack(spacing: 6) {
                        TextField("", text: $draft, prompt: Text("Machine name"))
                            .labelsHidden()
                            .accessibilityLabel("Machine name")
                            .textFieldStyle(.roundedBorder)
                            .frame(width: 180)
                            .onSubmit(add)
                        Button("Add", action: add).controlSize(.small).disabled(draft.trimmingCharacters(in: .whitespaces).isEmpty)
                    }
                }
            }
        }
    }

    private func add() {
        let name = draft.trimmingCharacters(in: .whitespaces)
        guard !name.isEmpty else { return }
        var list = store.stringList(path).wrappedValue
        if !list.contains(name) { list.append(name) }
        store.stringList(path).wrappedValue = list
        draft = ""
    }
}

/// Settings › Devices & Lighting's Stream Deck card: the desk-side half
/// of the loopback status endpoint, next to the other pads. Remote owns
/// `serve_enabled`; the deck polls
/// `GET /status.json` with the bearer the Copy button fetches.
struct StreamDeckCard: View {
    @Bindable var store: SettingsStore
    @ViewState private var confirmingAnswers = false

    /// `serve_token`'s `running` flag, refetched when the switch or the
    /// connection flips; nil until the core answers (older and mock cores
    /// return no flag at all).
    @ViewState private var running: Bool?

    private var enabled: Bool { store.values.bool("serve_enabled") ?? false }

    var connection: DeviceConnectionState { store.streamDeckConnection(running: running) }
    var statusText: String { connection.rawValue }

    private var statusColor: Color {
        guard enabled, store.isLive else { return .secondary }
        return running == true ? Tone.done.color : Tone.neutral.color
    }

    var body: some View {
        SettingGroup(note: "Copy the status link and key, then paste them into a Stream Deck web-request action.", anchor: "Stream Deck") {
            SettingsFoldRow(store, id: SettingsFold.streamDeck, title: SurfaceWords.settings,
                            subtitle: "Share status with local tools and copy its access key.") {
                SettingsNavigationRow(SettingsHome.localTools.linkTitle) { store.revealHome(.localTools) }
                // A switch row like every other on/off here; turning it on still asks first.
                SettingsRow("Answer from a key", subtitle: "A key you press can approve, deny or pick an answer.") {
                    Toggle("Answer from a key", isOn: Binding(
                        get: { store.values.bool("serve_answer_enabled") ?? false },
                        set: { enabled in
                            if enabled { confirmingAnswers = true }
                            else { store.set("serve_answer_enabled", .bool(false)) }
                        }))
                        .labelsHidden()
                        .toggleStyle(.switch)
                }
                    .disabled(!store.isLive)
                    .confirmationDialog("Allow Stream Deck keys to answer asks?", isPresented: WindowPresenter.presentation($confirmingAnswers),
                                        titleVisibility: .visible) {
                        Button("Allow answers from a key") { store.set("serve_answer_enabled", .bool(true)) }
                        Button("Cancel", role: .cancel) {}
                    } message: {
                        Text("A press can approve, deny or choose an answer through the local endpoint. Bind answers only to keys you press, never to rules or timers.")
                    }
                SettingRow("Status link", subtitle: "Stream Deck reads redacted agent counts here, using the key.") {
                    HStack(spacing: 8) {
                        Text("http://127.0.0.1:8737/status.json")
                            .fixedSize()
                            .foregroundStyle(JRBarTokens.Ink.secondary)
                            .jrbarType(.callout).fontDesign(.monospaced)
                            .textSelection(.enabled)
                        ActionButton("Copy key") { store.copyServeToken() }
                            .disabled(!enabled || !store.isLive)
                            .help("Fetches the endpoint's bearer token from the background service and copies it")
                    }
                    .fixedSize(horizontal: true, vertical: false)
                }
            }
        } header: {
            SettingsGroupHeader(title: "Stream Deck", symbol: "square.grid.3x2.fill",
                                tint: Color(nsColor: .systemBlue), pill: connection.badgeWord(live: store.isLive),
                                pillTint: connection.tone.color)
        }
        .task(id: enabled && store.isLive) { await refreshServeState() }
    }

    private func refreshServeState() async {
        guard enabled, store.isLive else { running = nil; return }
        let reply = try? await store.core.send("serve_token")
        running = reply?.result?["running"]?.boolValue
        // The core binds the socket on the settings echo; give it a beat
        // before the card calls a just-enabled endpoint "not serving".
        if enabled, running != true {
            try? await Task.sleep(for: .seconds(1))
            guard !Task.isCancelled else { return }
            let again = try? await store.core.send("serve_token")
            running = again?.result?["running"]?.boolValue
        }
    }
}

// MARK: - Advanced

struct AdvancedPage: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Diagnostics") {
            ConnectionWordRow(store: store)
            SettingsRow("Background service version") { Text(store.core.hello?.coreVersion ?? "—").foregroundStyle(JRBarTokens.Ink.secondary) }
            SettingsRow("Connection") {
                Text(store.core.socketPath).foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout).fontDesign(.monospaced).lineLimit(1).truncationMode(.middle)
            }
            SettingsRow("Capabilities") {
                Text(store.core.hello?.capabilities.joined(separator: ", ") ?? "—")
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .multilineTextAlignment(.trailing)
                    .frame(maxWidth: 380, alignment: .trailing)
            }
            GenerationsRow(store: store)
            SettingRow(SettingsFormRows.stateFolder.title, subtitle: "The background service's data on this Mac.") {
                Button("Reveal in Finder") { store.revealStateFolder() }
            }
            SettingRow(SettingsFormRows.doctor.title, subtitle: "Checks the background service's health.") {
                Button(store.doctorRunning ? "Running…" : "Run Doctor") { store.runDoctor() }
                    .disabled(!store.isLive || store.doctorRunning)
            }
        }

        if let seal = store.seal {
            SettingsSealGroup(seal: seal, isLive: store.isLive)
        }

        SettingGroup {
            LogTail(entries: store.core.logTail)
        } header: {
            HStack {
                Text("Background service log")
                Spacer()
                Text("\(store.core.logTail.count) lines").foregroundStyle(JRBarTokens.Ink.tertiary).jrbarType(.callout)
            }
        }

    }
}

/// Puts one page's settings back to the background service's defaults.
struct ResetGroup: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Reset to defaults", note: "Each button puts that page's settings back. Devices keep their identities.") {
            ForEach(SettingsStore.Page.allCases.filter { !$0.resettable.isEmpty }) { page in
                SettingsRow(page.title) {
                    Button("Reset…") { store.resetTarget = page }
                        .disabled(!store.isLive)
                }
            }
        }
    }
}

/// Advanced › Connection, its own view: it reads the connection and
/// whether a `state` has come, and re-renders alone when they move.
struct ConnectionWordRow: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingsRow("Connection") { Text(connectionWord).foregroundStyle(JRBarTokens.Ink.secondary) }
    }

    private var connectionWord: String { SettingsConnectionWords.line(store.core) }
}

/// Advanced › Generations: the `state` count moves with every push, so
/// the row is its own view and nothing else on the page re-renders.
struct GenerationsRow: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingsRow("Generations") { Text("state \(store.core.state?.generation ?? 0) · settings \(store.generation)").foregroundStyle(JRBarTokens.Ink.secondary) }
    }
}

struct LogTail: View {
    let entries: [CoreLog]
    @Environment(\.locale) private var locale
    @Environment(\.timeZone) private var timeZone

    static func timeLabel(_ date: Date, locale: Locale, timeZone: TimeZone) -> String {
        date.formatted(Date.FormatStyle(date: .omitted, time: .standard, locale: locale, timeZone: timeZone))
    }

    var body: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 2) {
                    if entries.isEmpty {
                        Text("No log lines yet.").foregroundStyle(JRBarTokens.Ink.tertiary).padding(6)
                    }
                    ForEach(Array(entries.enumerated()), id: \.offset) { index, entry in
                        let clock = entry.at.map {
                            Self.timeLabel(Date(timeIntervalSince1970: $0), locale: locale, timeZone: timeZone)
                        }
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            Text(clock ?? "--:--:--")
                                .foregroundStyle(JRBarTokens.Ink.tertiary)
                            // The daemon's level words run to "UPDATER";
                            // a fixed column that wraps broke it across two
                            // lines as "UPDATE / R".
                            Text((entry.level ?? "info").uppercased())
                                .foregroundStyle(entry.level == "error" ? Tone.failure.textColor : (entry.level == "warn" || entry.level == "warning" ? Tone.neutral.textColor : JRBarTokens.Ink.secondary))
                                .lineLimit(1)
                                .fixedSize()
                                .frame(minWidth: 44, alignment: .leading)
                            Text(entry.message ?? "")
                                .textSelection(.enabled)
                        }
                        .id(index)
                    }
                }
                .jrbarType(.caption).fontDesign(.monospaced)
                .padding(6)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(height: 150)
            .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.tile, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: JRBarTokens.Radius.tile, style: .continuous).strokeBorder(.quaternary))
            .onChange(of: entries.count) { _, count in
                if count > 0 { proxy.scrollTo(count - 1, anchor: .bottom) }
            }
        }
    }
}

/// The `doctor` reply, as a checklist plus the remaining key/value pairs.
struct DoctorSheet: View {
    let report: JSONValue
    let dismiss: () -> Void

    var body: some View {
        let checks = report["checks"]?.arrayValue ?? []
        let failing = checks.filter { $0["ok"]?.boolValue != true }.count
        VStack(alignment: .leading, spacing: SettingsMetrics.m + 2) {
            HStack(spacing: SettingsMetrics.m) {
                SettingsIconTile(symbol: "stethoscope", tint: SettingsStore.Chapter.advanced.tint, size: 40)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Doctor").jrbarType(.title3).fontWeight(.semibold)
                    Text("What the background service checked just now.")
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.callout)
                }
                Spacer()
                if report["ok"]?.boolValue == true {
                    StatusBadge("All good", tint: Tone.done.color)
                } else if failing > 0 {
                    StatusBadge(failing == 1 ? "1 check failed" : "\(failing) checks failed", tint: Tone.failure.color)
                }
            }
            if !checks.isEmpty {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(checks.enumerated()), id: \.offset) { index, check in
                        if index > 0 { Divider() }
                        HStack(alignment: .firstTextBaseline, spacing: SettingsMetrics.s) {
                            Image(systemName: check["ok"]?.boolValue == true ? "checkmark.circle.fill" : "xmark.octagon.fill")
                                .foregroundStyle(check["ok"]?.boolValue == true ? Tone.done.textColor : Tone.failure.textColor)
                                .frame(width: 16)
                            Text(check["name"]?.stringValue ?? "check")
                            Spacer()
                            Text(check["detail"]?.stringValue ?? "")
                                .foregroundStyle(JRBarTokens.Ink.secondary)
                                .lineLimit(1)
                                .truncationMode(.middle)
                        }
                        .padding(.vertical, 7)
                    }
                }
                .padding(.horizontal, SettingsMetrics.m)
                .padding(.vertical, 2)
                .background(InsetPanel())
            }
            Text("Report")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.callout).fontWeight(.semibold)
            ScrollView {
                Text(Self.render(report))
                    .jrbarType(.caption).fontDesign(.monospaced)
                    .textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(SettingsMetrics.s + 2)
            }
            .frame(height: 160)
            .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.control, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: JRBarTokens.Radius.control, style: .continuous).strokeBorder(.quaternary))
            HStack {
                Spacer()
                Button("Done", action: dismiss).keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 480)
        .background(NonblockingSheetWindow().frame(width: 0, height: 0).allowsHitTesting(false))
    }

    static func render(_ value: JSONValue) -> String {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        guard let data = try? encoder.encode(value), let text = String(data: data, encoding: .utf8) else { return "\(value)" }
        return text
    }
}

struct DiagnosticsCopyGroup: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Report") {
            SettingRow(SettingsFormRows.copyDiagnostics.title,
                       subtitle: "Version, build and commit beside the background service's, the Doctor's checks, every permission and the last \(DiagnosticsReport.logLines) log lines — home folder, tokens, addresses and webhook paths taken out.") {
                Button(store.diagnosticsCopying ? "Copying…" : "Copy") { store.copyDiagnostics() }
                    .disabled(store.diagnosticsCopying)
            }
        }
    }
}

// MARK: - Advanced › Transfer

/// Export every JR-Bar preference to one file, or import one with a
/// checklist of what to take — a second Mac or a reset in one step.
struct SettingsTransferGroup: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingGroup("Transfer", note: "Import writes only what you tick; the background service checks every setting as it lands. A file never turns on a request that leaves this Mac, a hook program, a phone link or a permission prompt; those stay off until you turn them on here.") {
            SettingRow(SettingsFormRows.exportSettings.title, subtitle: "The background service's settings, devices, Utilities, Toys, shortcuts and sounds, as one JSON file.") {
                Button("Export…") { store.exportSettings() }
            }
            SettingRow(SettingsFormRows.importSettings.title, subtitle: "Open an export and choose which parts to take.") {
                Button(store.importing ? "Importing…" : "Import…") { store.chooseImport() }
                    .disabled(store.importing)
            }
        }
        .sheet(isPresented: WindowPresenter.presentation(Binding(get: { store.pendingImport != nil },
                                    set: { if !$0 { store.pendingImport = nil } }))) {
            if let bundle = store.pendingImport {
                SettingsImportSheet(bundle: bundle, monitorLive: store.isLive,
                                    knownSchema: CoreProtocol.knownSettingsSchema,
                                    apply: { store.applyImport(bundle, categories: $0) },
                                    cancel: { store.pendingImport = nil })
            }
        }
    }
}

/// The import checklist: what the file holds, a tick per part, and
/// where it came from.
struct SettingsImportSheet: View {
    let bundle: SettingsBundle
    let monitorLive: Bool
    let knownSchema: Int
    let apply: (Set<SettingsBundle.Category>) -> Void
    let cancel: () -> Void
    @ViewState private var chosen: Set<SettingsBundle.Category>

    init(bundle: SettingsBundle, monitorLive: Bool, knownSchema: Int,
         apply: @escaping (Set<SettingsBundle.Category>) -> Void, cancel: @escaping () -> Void) {
        self.bundle = bundle
        self.monitorLive = monitorLive
        self.knownSchema = knownSchema
        self.apply = apply
        self.cancel = cancel
        _chosen = ViewState(initialValue: Set(bundle.categories.filter(\.onByDefault)))
    }

    private var origin: String {
        var parts: [String] = []
        if let version = bundle.appVersion { parts.append("JR-Bar \(version)") }
        if let date = bundle.exportedAt { parts.append(date.formatted(date: .abbreviated, time: .shortened)) }
        return parts.isEmpty ? "An export of unknown age." : "Exported from " + parts.joined(separator: ", ") + "."
    }

    private func needsMonitor(_ category: SettingsBundle.Category) -> Bool {
        (category == .monitor || category == .devices) && !monitorLive
    }

    var body: some View {
        VStack(alignment: .leading, spacing: SettingsMetrics.m + 2) {
            HStack(alignment: .center, spacing: SettingsMetrics.m) {
                SettingsIconTile(symbol: "tray.and.arrow.down.fill",
                                 tint: SettingsStore.Chapter.advanced.tint, size: 40)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Import settings").jrbarType(.title3).fontWeight(.semibold)
                    Text(origin).foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout)
                }
            }
            if let schema = bundle.schema, schema > knownSchema {
                CardNote("Its background service settings are a newer shape; keys this JR-Bar does not know are skipped.",
                         symbol: "exclamationmark.triangle.fill", tint: Tone.neutral.color)
            }
            if !bundle.categories.isEmpty {
                CardNote("Webhooks, lyrics lookups, remote machines, update checks and anything that asks for a permission stay off until you turn them on here. The import lists what it left off.",
                         symbol: "hand.raised.fill", tint: .secondary)
            }
            if bundle.categories.isEmpty {
                Text("The file holds nothing to import.").foregroundStyle(JRBarTokens.Ink.secondary)
            } else {
                VStack(alignment: .leading, spacing: 0) {
                    ForEach(Array(bundle.categories.enumerated()), id: \.element) { index, category in
                        if index > 0 { Divider() }
                        Toggle(isOn: Binding(get: { chosen.contains(category) && !needsMonitor(category) },
                                             set: { if $0 { chosen.insert(category) } else { chosen.remove(category) } })) {
                            VStack(alignment: .leading, spacing: 2) {
                                HStack(spacing: 6) {
                                    Text(category.title)
                                    Text(bundle.summary(of: category)).foregroundStyle(JRBarTokens.Ink.tertiary)
                                }
                                Text(needsMonitor(category) ? "Needs the background service running." : category.detail)
                                    .foregroundStyle(JRBarTokens.Ink.secondary)
                                    .jrbarType(.callout)
                                    .fixedSize(horizontal: false, vertical: true)
                            }
                        }
                        .toggleStyle(.checkbox)
                        .disabled(needsMonitor(category))
                        .padding(.vertical, SettingsMetrics.s)
                    }
                }
                .padding(.horizontal, SettingsMetrics.m)
                .background(InsetPanel())
            }
            HStack {
                Spacer()
                Button("Cancel", role: .cancel) { cancel() }
                    .keyboardShortcut(.cancelAction)
                Button("Import") { apply(chosen.filter { !needsMonitor($0) }) }
                    .keyboardShortcut(.defaultAction)
                    .disabled(chosen.filter { !needsMonitor($0) }.isEmpty)
            }
        }
        .padding(20)
        .frame(width: 460)
    }
}

// MARK: - Shortcuts

/// Every global shortcut JR-Bar holds, on one page, each with a real
/// recorder: the panel and shelf summons, the Menu Bar utility's keys,
/// and the app actions any key can be bound to. The rows read the one
/// `HotkeyCenter`, so a key another app owns or another row already
/// holds is named where it happened — Raycast's Shortcuts tab, for the
/// things JR-Bar does.
struct ShortcutsPage: View {
    @Bindable var store: SettingsStore
    var center: HotkeyCenter = .shared

    var body: some View {
        SettingGroup("JR-Bar", note: "These work in every app. Click a shortcut, then press the new keys. Esc cancels, Delete clears it.") {
            SummonShortcutRow(store: store, target: .studio, center: center)
        }

        SettingGroup("Actions", note: "No key until you record one. The same actions answer to jrbar:// links, under Advanced.") {
            // A recorder per action: folded until asked for.
            SettingsFoldRow(store, id: SettingsFold.shortcutActions, title: "App actions",
                            subtitle: actionsSummary) {
                ForEach(AppShortcutCatalog.actions) { action in
                    ShortcutRow(title: action.title, id: action.id,
                                chord: store.actionShortcut(action.id), center: center,
                                onChange: { store.setShortcut($0, for: action.id) },
                                onTakeOver: { store.setShortcut(nil, for: $0) })
                }
            }
        }

        QuickTogglesGroup(store: store, center: center)

        if let menuBar = store.utilities?.menuBar {
            SettingGroup("Menu bar", note: menuBar.isOn
                         ? "Held while the Menu Bar utility runs."
                         : "The Menu Bar utility is off, so these keys are not held. Turn it on in \(SettingsPageNames.path(SettingsPageNames.notchAndTools)).") {
                ForEach(menuBar.resolvedHotkeyBindings().filter { $0.action != .commandBar }, id: \.action) { binding in
                    ShortcutRow(title: MenuBarHotkeys.title(for: binding.action),
                                id: MenuBarHotkeys.registryID(for: binding.action),
                                chord: HotkeyChord(binding),
                                isOn: Binding(get: { binding.enabled },
                                              set: { menuBar.setHotkeyEnabled($0, for: binding.action) }),
                                center: center,
                                onChange: { menuBar.setHotkeyChord($0, for: binding.action) },
                                onTakeOver: { store.setShortcut(nil, for: $0) })
                }
                MenuBarItemShortcutRows(menuBar: menuBar, center: center,
                                        onTakeOver: { store.setShortcut(nil, for: $0) })
            }
        }

    }

    /// "12 actions, 2 with a key".
    private var actionsSummary: String {
        let actions = AppShortcutCatalog.actions
        let bound = actions.filter { store.actionShortcut($0.id) != nil }.count
        let keys = bound == 0 ? "none with a key yet" : bound == 1 ? "1 with a key" : "\(bound) with a key"
        return "\(actions.count) actions, \(keys)."
    }
}

/// What Shortcuts keeps behind its Advanced disclosure: the `jrbar://`
/// links and the command-line tool, for scripts and launchers.
struct ShortcutsAdvanced: View {
    var body: some View {
        LinksGroup()
        CommandLineGroup()
    }
}

/// `jrbar` in any terminal: a link at ~/.local/bin/jrbar to this app's
/// own CLI, installed or removed here, never over someone else's file.
private struct CommandLineGroup: View {
    @ViewState private var state: CommandLineTool.State = .unavailable
    @ViewState private var failure: String?

    private var bundled: String? { CoreSupervisor.bundledCore(in: .main)?.executable }
    private var link: URL { CommandLineTool.linkURL() }

    private var subtitle: String {
        switch state {
        case .unavailable: return "This build carries no bundled jrbar; a source checkout's own venv has one."
        case .notInstalled: return "Links ~/.local/bin/jrbar to this app's jrbar. ~/.local/bin must be on your PATH."
        case .installed: return "~/.local/bin/jrbar runs this app's jrbar. Try jrbar status."
        case .stale: return "~/.local/bin/jrbar points at an older JR-Bar; Install moves it to this one."
        case .occupied: return "~/.local/bin/jrbar is another program, so JR-Bar leaves it alone."
        }
    }

    var body: some View {
        let title = SettingsFormRows.jrbarInTerminal.title
        SettingGroup("Command line", note: failure) {
            if state == .unavailable || state == .occupied {
                SettingsInformationRow(title: title, subtitle: subtitle)
                    .id(SettingsStore.rowAnchor(title))
            } else {
                SettingRow(title, subtitle: subtitle) {
                    if state == .installed {
                        Button("Remove") {
                            let target = link
                            let source = bundled
                            run { _ in try CommandLineTool.uninstall(link: target, bundled: source) }
                        }
                    } else {
                        Button("Install") {
                            let target = link
                            run { try CommandLineTool.install(link: target, bundled: $0) }
                        }
                    }
                }
            }
        }
        .onAppear { refresh() }
    }

    private func refresh() {
        let target = link
        let source = bundled
        Task {
            let cache = BackgroundLookupCache<Int, CommandLineTool.State>(load: { _ in
                CommandLineTool.state(link: target, bundled: source)
            })
            if let result = await cache.resolve(0) { state = result }
        }
    }

    private func run(_ change: @escaping @Sendable (String) throws -> Void) {
        guard let bundled else { return }
        Task {
            do {
                try await Task.detached(priority: .utility) { try change(bundled) }.value
                failure = nil
            } catch {
                failure = error.localizedDescription
            }
            refresh()
        }
    }
}

/// Every chip the notch strip can show: whether it is on the strip, and
/// a key for it — OnlySwitch's hotkey for every switch, on the one
/// store the card, links and Shortcuts share.
private struct QuickTogglesGroup: View {
    @Bindable var store: SettingsStore
    let center: HotkeyCenter
    private var toggles: SystemTogglesStore { .shared }

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
            SettingsFeatureHeading(
                title: SettingsFormRows.shelfSwitches.title, symbol: "switch.2",
                purpose: "Choose the shelf's controls and their keyboard shortcuts.",
                status: "\(toggles.strip.count) of \(SystemToggle.allCases.count) controls shown")
            SettingGroup("Quick toggles") {
                // A recorder and a strip switch per chip: folded until asked for.
                SettingsFoldRow(
                    store, id: SettingsFold.quickToggles, title: "More options",
                    subtitle: "Show controls on the shelf and record their keys."
                ) {
                    chipRows
                }
                SettingsNavigationRow(SettingsHome.keepAwakeDisplay.linkTitle) { store.revealHome(.keepAwakeDisplay) }
            }
        }
        .id(SettingsStore.groupAnchor("Quick toggles"))
    }

    /// A row per chip: its key and whether it sits on the strip.
    @ViewBuilder
    private var chipRows: some View {
        ForEach(SystemToggle.allCases, id: \.rawValue) { toggle in
            let id = AppShortcutCatalog.toggleID(toggle)
            LabeledContent {
                HStack(alignment: .firstTextBaseline, spacing: 10) {
                    ShortcutRecorderField(
                        id: id, chord: store.actionShortcut(id), center: center,
                        onChange: { store.setShortcut($0, for: id) },
                        onTakeOver: { store.setShortcut(nil, for: $0) })
                    Toggle(
                        "Show on shelf",
                        isOn: Binding(
                            get: { toggles.strip.contains(toggle) },
                            set: { toggles.setInStrip(toggle, $0) })
                    )
                    .toggleStyle(.switch)
                    .help("Show this chip on the notch card")
                }
            } label: {
                HStack(spacing: SettingsMetrics.s) {
                    Image(systemName: toggle.symbol)
                        .symbolRenderingMode(.hierarchical)
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .frame(width: 20)
                    SettingLabel(title: toggle.longTitle, subtitle: chipDescription(toggle))
                }
            }
            .settingRowStyle()
        }
    }

    private func chipDescription(_ toggle: SystemToggle) -> String {
        switch toggle {
        case .keepAwake: return "Start or end a manual awake session."
        case .darkMode: return "Switch between the Mac's light and dark appearance."
        case .desktopIcons: return "Show or hide desktop icons. Restarts Finder."
        case .hiddenFiles: return "Show or hide hidden files. Restarts Finder."
        case .mute: return "Mute the current sound output."
        case .screenSaver: return "Start the Mac's screen saver."
        case .lock: return "Sleep the display. Locking follows the Mac's password settings."
        case .dockAutoHide: return "Show the Dock only when you move to its edge."
        case .micMute: return "Mute the default microphone."
        case .eject: return "Eject removable disks. SidePulse devices stay mounted."
        case .sleep: return "Put the Mac to sleep."
        }
    }
}

/// The `jrbar://` vocabulary, copyable — for Raycast Quicklinks, Alfred,
/// Shortcuts' Open URL, a deck key, or `open` in a script.
private struct LinksGroup: View {
    static let examples: [(link: String, what: String)] = [
        ("jrbar://panel/toggle", "Show or hide the panel"),
        ("jrbar://toggle/dark", "Flip a quick toggle (add ?on=1 or ?on=0 to set it)"),
        ("jrbar://awake?for=2h", "Keep awake for a while (for=off lets go)"),
        ("jrbar://awake?until=8am", "Keep awake until a time of day"),
        ("jrbar://quiet?mode=dim&for=1h", "Quiet JR-Bar (until=08:00 works too; jrbar://quiet/end ends it)"),
        ("jrbar://deepwork?for=50m", "Deep work: asks-only quiet, then what the agents did meanwhile"),
        ("jrbar://ask", "Open the panel on the waiting ask"),
        ("jrbar://overview/graph", "Open the Agents window on its Graph"),
        ("jrbar://aquarium", "Open the Aquarium, or bring it forward"),
        ("jrbar://menubar/reveal", "Reveal the hidden menu bar items"),
        ("jrbar://settings/shortcuts", "Open Settings on a page"),
    ]

    @ViewState private var forgotten = 0

    var body: some View {
        SettingGroup("Links", note: "Links never answer an ask. Approve and Deny stay where the ask is on screen. A link from outside that ejects disks, sleeps or locks the Mac, restarts the Finder or Dock, unmutes the microphone, holds the Mac awake with no end or ends your quiet asks first.") {
            if forgotten >= 0, AppCommandRouter.shared.hasTrustedLinks {
                SettingRow("Links you stopped asking about",
                           subtitle: "You chose \"Don't ask again\" for some links. Ask again makes them check with you every time.") {
                    Button("Ask again") {
                        AppCommandRouter.shared.forgetTrustedLinks()
                        forgotten += 1
                    }
                }
            }
            ForEach(Self.examples, id: \.link) { example in
                LabeledContent {
                    Button {
                        NSPasteboard.general.clearContents()
                        NSPasteboard.general.setString(example.link, forType: .string)
                    } label: {
                        Image(systemName: "doc.on.doc")
                    }
                    .buttonStyle(.borderless)
                    .help("Copy \(example.link)")
                    .accessibilityLabel("Copy \(example.link)")
                } label: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(example.link)
                            .jrbarType(.callout).fontDesign(.monospaced)
                            .textSelection(.enabled)
                        Text(example.what)
                            .foregroundStyle(JRBarTokens.Ink.secondary)
                            .jrbarType(.callout)
                    }
                }
                .settingRowStyle()
            }
        }
    }
}

struct SettingsPrivacyPage: View {
    let store: SettingsStore
    var body: some View {
        SettingGroup("Transcripts") {
            Provided(store, "transcript_monitoring.claude", "transcript_monitoring.codex",
                     "transcript_monitoring.gemini", "transcript_monitoring.pi") {
                MultiSelectMenu(store, SettingsFormRows.watchTranscripts.title, keyPrefix: "transcript_monitoring",
                                options: SettingsKey.transcriptProviders.map { ($0, ProviderStyle.style(for: $0).name) },
                                providerTiles: true)
            }
        }
        SettingGroup("Presence") {
            SettingToggle(store, SettingsFormRows.micAndCameraPresence.title, path: SettingsFormRows.micAndCameraPresence.path, default: true)
        }
        SettingGroup(SurfaceWords.history) {
            SettingToggle(store, SettingsFormRows.keepHistory.title, path: SettingsFormRows.keepHistory.path)
            SettingIntPicker(store, SettingsFormRows.keepFor.title, path: SettingsFormRows.keepFor.path, options: [
                (1, "1 day"), (7, "7 days"), (30, "30 days"), (90, "90 days"),
            ], default: 7).disabled(!(store.values.bool("capacity_history_enabled") ?? false))
        }
        SettingGroup("Network requests") {
            SettingToggle(store, SettingsFormRows.providerStatusPages.title, subtitle: ProviderStatusPagesCopy.subtitle,
                          path: SettingsFormRows.providerStatusPages.path)
        }
        SettingsGroup {
            SettingsNavigationRow("Provider usage") { store.open(named: "agents") }
            SettingsNavigationRow("Remote") { store.showAdvanced(.remote) }
        }
    }
}


struct SettingsAdvancedGroups: View {
    @Bindable var store: SettingsStore

    var body: some View {
        SettingsGroup {
            ForEach(SettingsAdvancedGroup.allCases) { group in
                DisclosureGroup(group.rawValue, isExpanded: expansion(group)) {
                    VStack(alignment: .leading, spacing: JRBarTokens.Space.md) { content(group) }
                }
                .padding(.horizontal, JRBarTokens.Space.md)
                .id(SettingsStore.groupAnchor(group.rawValue))
            }
        }
    }

    private func expansion(_ group: SettingsAdvancedGroup) -> Binding<Bool> {
        Binding(
            get: { store.advancedGroups.contains(group) },
            set: { if $0 { store.advancedGroups.insert(group) } else { store.advancedGroups.remove(group) } }
        )
    }

    @ViewBuilder private func content(_ group: SettingsAdvancedGroup) -> some View {
        switch group {
        case .alerts:
            AlertRulesOptions(store: store)
            NotificationsAdvanced(store: store)
        case .sound:
            SoundsAdvanced(store: store)
        case .agents:
            AgentsAdvanced(store: store)
            SettingsUsageOptions(store: store)
            UsageAdvanced(store: store)
            ProviderComingSoonView(availableProviderIDs: Set(store.providerList.providers.map(\.id)),
                reveal: store.searchHit?.title == "Coming soon", revealRequest: store.revealRequest)
        case .screenBar:
            ScreenBarOptions(store: store)
        case .dimming:
            LightingOptions(store: store)
        case .hardware:
            SavedLightDevices(store: store)
        case .power:
            VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
                SettingStepper(store, SettingsFormRows.closedLidGrace.title,
                               subtitle: "Keep the Mac awake with the lid closed after agents finish.",
                               path: SettingsFormRows.closedLidGrace.path, in: 0...60, default: 5, unit: "min")
                SettingToggle(store, SettingsFormRows.keepAwakeOnBattery.title,
                              subtitle: "Allow the Mac to stay awake when unplugged.",
                              path: SettingsFormRows.keepAwakeOnBattery.path, default: true)
            }
        case .remote:
            RemotePage(store: store)
            WebhookGroup(store: store)
            StreamDeckCard(store: store)
        case .phone:
            PhoneAlertGroup(store: store)
        case .privacy:
            SectionNote("Nothing leaves this Mac unless you turn it on below.")
            SettingsPrivacyPage(store: store)
        case .integrations:
            IntegrationsPage(store: store)
        case .shortcuts:
            ShortcutsPage(store: store)
            ShortcutsAdvanced()
        case .diagnostics:
            GeneralAdvanced(store: store)
        }
    }
}

/// Advanced's Connection row: the shared monitor words, and for an outage the
/// plain reason after them. The raw reason stays in the log and diagnostics.
enum SettingsConnectionWords {
    @MainActor
    static func line(_ core: CoreModel) -> String {
        let connection = core.connection
        guard core.serviceIsOffline else { return core.serviceHeadline }
        return core.serviceHeadline + ". " + MonitorWords.offlineCause(connection, supervisor: core.supervisorState)
    }
}
