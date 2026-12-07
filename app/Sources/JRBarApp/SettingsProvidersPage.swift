import JRBarCore
import JRBarUI
import SwiftUI

struct SettingsProvidersPage: View {
    let store: SettingsStore

    private var list: ProviderListStore { store.providerList }

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
            if !list.providers.isEmpty {
                HStack {
                    Text("Providers").frame(maxWidth: .infinity, alignment: .leading)
                    column(SettingsFormRows.watch.title)
                    Text("Hook").frame(width: 90)
                    Color.clear.frame(width: 20)
                }
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption)
                .padding(.horizontal, JRBarTokens.Space.md)
            }
            SettingsGroup {
                ForEach(list.providers, id: \.identity) { row in
                    providerRow(row)
                        .draggable(row.id)
                        .dropDestination(for: String.self) { values, _ in
                            guard store.isLive, !list.writingPresentation,
                                  let source = values.first, source != row.id,
                                  list.providers.contains(where: { $0.id == source }),
                                  !list.busy.contains(source), !list.busy.contains(row.identity) else { return false }
                            let order = Self.moving(source, before: row.id, in: list.providers.map(\.id))
                            _ = Task { try? await list.setOrder(order) }
                            return true
                        }
                }
            }
            if list.loading && list.providers.isEmpty { ProgressView().controlSize(.small) }
            if store.isLive && !list.loading && list.providers.isEmpty && list.failure == nil {
                StatusBanner("No providers reported")
            }
            if store.isLive, list.failure != nil { SettingsProviderFailureBanner(list: list) }
            if !list.providers.isEmpty {
                SectionNote("Turning Watch off stops JR-Bar reading that agent. Its hook stays installed.")
            }
        }
        .id(SettingsStore.groupAnchor("Providers"))
        .task(id: store.isLive) { if store.isLive { await list.refresh() } }
    }

    private func column(_ title: String) -> some View { Text(title).frame(width: 62) }

    private func providerRow(_ row: ProviderRow) -> some View {
        HStack(spacing: JRBarTokens.Space.sm) {
            Image(systemName: "line.3.horizontal").foregroundStyle(JRBarTokens.Ink.decorative)
                .help("Drag to reorder")
            ProviderLogoTile(provider: row.id, accent: store.providerStyle(row.id).accent, dim: !row.enabled)
            Button { store.selectedProvider = row.id } label: {
                VStack(alignment: .leading, spacing: 1) {
                    Text(ProviderPalette.displayName(for: row.id)).jrbarType(.body)
                    if store.isLive {
                        HStack(spacing: JRBarTokens.Space.xs) {
                            StateDot(state(row))
                            Text(row.enabled ? status(row) : "Not watched")
                                .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption).lineLimit(1)
                        }
                    }
                    if let account = row.accountLabel, !account.isEmpty {
                        Text(account).foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption).lineLimit(1)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            providerSwitch(SettingsFormRows.watch.title, row: row, on: row.enabled) { try await list.setTracked(row, $0) }
            ProviderHookMenu(store: store, provider: row.id)
                .frame(width: 90)
            Button { store.selectedProvider = row.id } label: {
                Image(systemName: "chevron.right").foregroundStyle(JRBarTokens.Ink.decorative)
            }
            .buttonStyle(.plain).frame(width: 20)
            .accessibilityLabel("Open \(ProviderPalette.displayName(for: row.id)) settings")
        }
        .settingsRowInsets()
        .disabled(!store.isLive || list.busy.contains(row.identity) || list.writingPresentation)
        .contextMenu {
            Button("Move Up") { move(row, by: -1) }
            Button("Move Down") { move(row, by: 1) }
        }
    }

    private func state(_ row: ProviderRow) -> StateDot.State {
        guard row.enabled, store.isLive else { return .stale }
        switch row.state {
        case "ready", "live": return .live
        case "error", "failed": return .failed
        case "collecting", "scanning": return .working
        default: return .stale
        }
    }

    private func status(_ row: ProviderRow) -> String {
        if store.hookDetected(row.id) == false { return "Not found on this Mac" }
        if let reason = row.reason { return reason.replacingOccurrences(of: "_", with: " ") }
        return row.supportsQuota ? "Watching" : "Sessions only"
    }

    private func providerSwitch(_ title: String, row: ProviderRow, on: Bool,
                                write: @escaping @MainActor (Bool) async throws -> Void) -> some View {
        Toggle(title, isOn: Binding(get: { on }, set: { value in _ = Task { try? await write(value) } }))
            .labelsHidden().toggleStyle(.switch).controlSize(.small)
            .frame(width: 62)
            .accessibilityLabel("\(ProviderPalette.displayName(for: row.id)) \(title)")
    }

    private func move(_ row: ProviderRow, by offset: Int) {
        guard store.isLive, !list.writingPresentation, !list.busy.contains(row.identity) else { return }
        var ids = list.providers.map(\.id)
        guard let index = ids.firstIndex(of: row.id), ids.indices.contains(index + offset) else { return }
        ids.swapAt(index, index + offset)
        Task { try? await list.setOrder(ids) }
    }

    static func moving(_ source: String, before target: String, in ids: [String]) -> [String] {
        guard source != target, ids.contains(source), ids.contains(target) else { return ids }
        var result = ids.filter { $0 != source }
        result.insert(source, at: result.firstIndex(of: target)!)
        return result
    }
}

struct SettingsProviderDetail: View {
    nonisolated static let readUsageTitle = "Read usage"

    let store: SettingsStore
    let provider: String
    @ViewState private var asksForConsent = false
    @ViewState private var doctor = HooksDoctorModel()

    private var row: ProviderRow? { store.providerList.providers.first { $0.id == provider } }

    var body: some View {
        SettingsBackRow(store: store)
            .task {
                doctor.refresh(core: store.core)
                store.core.checkProviderUpdates()
                // The switches below show what the daemon says now, not
                // what it said when the list was last read.
                await store.providerList.refresh()
            }
            .onChange(of: store.hookBusy) { before, after in
                if after.count < before.count { doctor.refresh(core: store.core) }
            }
            .onChange(of: store.core.providerUpdates) { before, after in
                if before.values.contains(where: { $0.isRunning }), !after.values.contains(where: { $0.isRunning }) {
                    doctor.refresh(core: store.core)
                }
            }
            .onChange(of: store.isLive) { _, live in
                if live { doctor.refresh(core: store.core) }
            }
        UsageConsentHeldNotice(seal: store.seal)
        if let row {
            SettingGroup(ProviderPalette.displayName(for: provider)) {
                presentationToggle(SettingsFormRows.showInMenuBar.title, enabled: store.providerList.showsInMenuBar(row.id), row: row) {
                    try await store.providerList.setMenuBarVisible(row.id, $0)
                }
                presentationToggle(SettingsFormRows.showInPanel.title, enabled: store.providerList.showsInPanel(row), row: row) {
                    try await store.providerList.setPanelVisible(row, $0)
                }
                SettingsRow(Self.readUsageTitle, subtitle: Self.usageSubtitle(row.usageConsent)) {
                    Toggle(Self.readUsageTitle, isOn: Binding(
                        get: { row.usageConsent?.granted ?? false },
                        set: { on in
                            if on { asksForConsent = true }
                            else { _ = Task { try? await store.providerList.setUsageConsent(row, false) } }
                        }
                    ))
                    .labelsHidden().toggleStyle(.switch)
                    .disabled(!row.enabled || row.usageConsent == nil || store.providerList.busy.contains(row.identity))
                }
                Provided(store, "session_open_preferences") {
                    SettingsRow(SettingsFormRows.openSessionsIn.title) {
                        Picker(SettingsFormRows.openSessionsIn.title, selection: store.optionalString("session_open_preferences.\(provider)")) {
                            ForEach(AgentsPage.openChoices, id: \.value) { Text($0.label).tag($0.value) }
                        }.labelsHidden()
                    }
                }
                if ["factory", "kimi", "kilo"].contains(provider) {
                    ProviderCredentialControls(row: row, core: store.core,
                        onOptionsSaved: { _ in _ = Task { await store.providerList.refresh() } }) {
                        Task { await store.providerList.refresh() }
                    }
                    .padding(JRBarTokens.Space.md)
                }
                AgentRow(store: store, provider: provider, doctor: doctor.entry(for: provider, live: store.isLive), showsActions: false)
                    .padding(JRBarTokens.Space.md)
            }
            .id(SettingsStore.cardAnchor("provider:\(row.id)"))
            .disabled(!store.isLive)
            .confirmationDialog("Read \(ProviderPalette.displayName(for: provider)) usage?", isPresented: WindowPresenter.presentation($asksForConsent),
                                titleVisibility: .visible) {
                Button("Allow") { _ = Task { try? await store.providerList.setUsageConsent(row, true) } }
                Button("Cancel", role: .cancel) {}
            } message: { Text(row.usageConsent?.summary ?? "") }
        }
        SettingsProviderFailureBanner(list: store.providerList)
    }

    /// The line under Read usage: the daemon's words for what turning it on
    /// does, or, for a consent given to an older version, how to renew it.
    static func usageSubtitle(_ consent: ProviderUsageConsent?) -> String? {
        guard let consent else { return nil }
        return consent.needsRenewal ? "\(ProviderUsageConsent.renewalLine) \(consent.detail)" : consent.detail
    }

    private func presentationToggle(_ title: String, enabled: Bool, row: ProviderRow,
                                    write: @escaping @MainActor (Bool) async throws -> Void) -> some View {
        SettingsRow(title) {
            Toggle(title, isOn: Binding(get: { enabled }, set: { value in
                _ = Task { try? await write(value) }
            }))
            .labelsHidden().toggleStyle(.switch)
        }
        .disabled(!row.enabled || store.providerList.writingPresentation)
    }
}

struct SettingsProviderFailureBanner: View {
    let list: ProviderListStore

    func retry() async { await list.refresh() }

    var body: some View {
        if let failure = list.failure {
            StatusBanner(failure, kind: .failure) {
                Button("Retry") { _ = Task { await retry() } }
            }
        }
    }
}

private struct ProviderHookMenu: View {
    let store: SettingsStore
    let provider: String

    private var status: String? { store.hookStatus(provider) }

    var body: some View {
        Menu {
            Button(status == "missing" ? "Install Hook" : "Repair Hook") {
                store.installHooks(provider)
            }
            .disabled(store.hookDetected(provider) == false)
            Button(SettingsFormRows.removeHook.title, role: .destructive) { store.requestIntegrationRemoval(provider) }
                .disabled(status == "missing")
        } label: {
            Text(store.isLive ? HookStatus(status).word : "Saved")
                .jrbarType(.caption)
        }
        .menuStyle(.borderlessButton)
        .disabled(store.hookBusy.contains(provider) || !store.isLive)
        .accessibilityLabel("\(ProviderPalette.displayName(for: provider)) hook")
    }
}
