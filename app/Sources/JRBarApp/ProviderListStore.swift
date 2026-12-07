import JRBarCore
import Observation

/// Shared by PanelStore, SettingsStore and the menu bar. Only daemon replies
/// change saved choices. Track never grants usage consent or removes a hook.
@MainActor
@Observable
final class ProviderListStore {
    enum Surface { case menuBar, panel, all }

    let core: CoreModel
    private(set) var rows: [ProviderRow] = [] {
        didSet { if rows != oldValue { onSearchRowsChange?() } }
    }
    private(set) var preferences = MenuBarProviderPreferences()
    private(set) var loading = false
    private(set) var writingPresentation = false
    private(set) var busy: Set<String> = []
    private(set) var failure: String?
    @ObservationIgnored var onPresentationChange: (() -> Void)?
    @ObservationIgnored var onRowsChange: (() -> Void)?
    @ObservationIgnored var onSearchRowsChange: (() -> Void)?
    @ObservationIgnored private var legacy: MenuBarProviderPreferences
    @ObservationIgnored private var migrationScheduled = false
    @ObservationIgnored private var refreshAgain = false
    @ObservationIgnored private var rowsRevision = 0
    @ObservationIgnored private var acceptedGeneration = -1
    @ObservationIgnored private var connectionRevision: UInt64 = 0
    /// The usage switches the seal held back, as last seen: a change means
    /// the daemon's consent may differ from these rows.
    @ObservationIgnored private var heldUsageChange: Bool?
    /// The rows whose switch said on while the daemon reported usage off, as
    /// last re-read; the same disagreement is not read again and again.
    @ObservationIgnored private var lastDisagreement: Set<String> = []
    /// The re-read the daemon's news started, so a test can wait for it.
    @ObservationIgnored private(set) var pendingConsentRead: Task<Void, Never>?
    @ObservationIgnored private var consentReadIsDelayed = false
    @ObservationIgnored var waitForConsentQuiet: @MainActor () async -> Void = {
        try? await Task.sleep(for: .milliseconds(150))
    }

    // Small test seams exercise the same reply and race handling as the socket.
    @ObservationIgnored var readRows: () async throws -> [ProviderRow]
    @ObservationIgnored var writePresentation: (MenuBarProviderPreferences) async throws -> CoreReply
    @ObservationIgnored var writeTrack: (ProviderRow, Bool) async throws -> ProviderRow
    @ObservationIgnored var writeConsent: (ProviderRow, Bool) async throws -> ProviderRow
    @ObservationIgnored var writePanel: (ProviderRow, Bool) async throws -> ProviderRow

    init(core: CoreModel, legacy: MenuBarProviderPreferences = .init()) {
        self.core = core
        self.legacy = legacy
        readRows = { try await core.listProviders() }
        writePresentation = { choices in
            try await core.setSetting("provider_display", value: .object([
                "order": .array(choices.order.map(JSONValue.string)),
                "hidden": .array(choices.hidden.map(JSONValue.string)),
            ]))
        }
        writeTrack = { try await core.setProviderEnabled($0.id, enabled: $1, instance: $0.instance) }
        writeConsent = { try await core.setProviderUsageConsent($0.id, enabled: $1, source: "settings", instance: $0.instance) }
        writePanel = { try await core.setProviderOptions($0.id, options: ["panel_hidden": $1 ? "false" : "true"], instance: $0.instance) }
        synchronize()
        observe()
        // Its own loop, started once: `observe()` re-arms on every settings
        // frame and must not stack another usage observer each time.
        observeUsage()
    }

    var providers: [ProviderRow] {
        arranged(rows.filter { $0.instance == "default" && $0.id != "t3code" }, provider: { $0.id }, surface: .all)
    }

    func isTracked(_ provider: String) -> Bool { rows.first { $0.id == provider && $0.instance == "default" }?.enabled ?? true }
    func showsInMenuBar(_ provider: String) -> Bool { isTracked(provider) && !preferences.hidden.contains(provider) }
    func showsInPanel(_ row: ProviderRow) -> Bool { row.enabled && row.options["panel_hidden"] != "true" }

    func arranged<Element>(_ values: [Element], provider: (Element) -> String, surface: Surface) -> [Element] {
        let visible = values.filter { value in
            let id = provider(value)
            guard id != "t3code" else { return false }
            switch surface {
            case .all: return true
            case .menuBar: return showsInMenuBar(id)
            case .panel: return isTracked(id)
            }
        }
        let choices = MenuBarProviderPreferences(order: preferences.order,
                                                 hidden: surface == .menuBar ? preferences.hidden : [])
        return choices.arranged(visible, provider: provider)
    }

    /// Call on page open or after an external provider edit. Retain last good
    /// rows on failure; a late read cannot replace a completed write.
    func refresh() async {
        if loading {
            refreshAgain = true
            return
        }
        pendingConsentRead?.cancel()
        pendingConsentRead = nil
        consentReadIsDelayed = false
        loading = true
        defer { loading = false }
        for _ in 0..<2 {
            refreshAgain = false
            let revision = rowsRevision
            do {
                let result = try await readRows()
                if revision == rowsRevision {
                    rows = result
                    failure = nil
                    onRowsChange?()
                    checkConsentAgainstUsage()
                }
            } catch {
                if revision == rowsRevision { failure = Self.words(error) }
            }
            guard refreshAgain else { return }
        }
        queueConsentRead(afterQuiet: true)
    }

    func setTracked(_ row: ProviderRow, _ on: Bool) async throws {
        try await update(row) { try await self.writeTrack(row, on) }
    }

    /// Show `row.usageConsent.summary` before the person's explicit opt-in.
    func setUsageConsent(_ row: ProviderRow, _ on: Bool) async throws {
        try await update(row) { try await self.writeConsent(row, on) }
    }

    func setPanelVisible(_ row: ProviderRow, _ visible: Bool) async throws {
        try await update(row) { try await self.writePanel(row, visible) }
    }

    func setMenuBarVisible(_ provider: String, _ visible: Bool) async throws {
        var next = preferences
        next.hidden.removeAll { $0 == provider }
        if !visible { next.hidden.append(provider) }
        try await setPreferences(next)
    }

    /// Use the full provider order after a drag. This also orders the icon.
    func setOrder(_ order: [String]) async throws {
        var next = preferences
        next.order = order
        try await setPreferences(next)
    }

    func setPreferences(_ next: MenuBarProviderPreferences) async throws {
        guard !writingPresentation else { throw CoreReplyError(code: "busy", message: "Provider order is being saved") }
        writingPresentation = true
        defer { writingPresentation = false }
        do {
            let reply = try await writePresentation(next)
            guard reply.ok else { throw reply.error ?? CoreReplyError(code: "refused") }
            guard let saved = Self.preferences(reply.result?["value"]) else {
                throw CoreReplyError(code: "invalid_reply", message: "Provider order was not returned")
            }
            acceptedGeneration = reply.result?["generation"]?.intValue ?? acceptedGeneration
            preferences = saved
            legacy = .init()
            failure = nil
            onPresentationChange?()
        } catch {
            failure = Self.words(error)
            throw error
        }
    }

    /// Reset the controls owned by Providers without granting usage consent.
    func resetPresentationAndTracking(resetDisplay: Bool) async throws {
        await refresh()
        if let failure { throw CoreReplyError(code: "providers_unavailable", message: failure) }
        for original in rows where original.id != "t3code" {
            if !original.enabled { try await setTracked(original, true) }
            let current = rows.first { $0.identity == original.identity } ?? original
            if current.options["panel_hidden"] == "true" { try await setPanelVisible(current, true) }
        }
        if resetDisplay { try await setPreferences(.init()) }
    }

    private func update(_ row: ProviderRow, write: () async throws -> ProviderRow) async throws {
        guard busy.insert(row.identity).inserted else { throw CoreReplyError(code: "busy") }
        rowsRevision += 1
        defer { busy.remove(row.identity); rowsRevision += 1 }
        do {
            let saved = try await write()
            if let index = rows.firstIndex(where: { $0.identity == saved.identity }) { rows[index] = saved }
            else { rows.append(saved) }
            failure = nil
            onRowsChange?()
        } catch {
            failure = Self.words(error)
            throw error
        }
    }

    /// Used by the app's core refresh as well as the observation callback.
    func synchronize() {
        guard let frame = core.settingsFrame,
              frame.connectionRevision == core.settingsConnectionRevision else { return }
        let settings = frame.settings
        if connectionRevision != core.settingsConnectionRevision {
            connectionRevision = core.settingsConnectionRevision
            acceptedGeneration = -1
        }
        guard settings.generation >= acceptedGeneration else { return }
        // A usage switch held back by the seal, or a held one kept or
        // discarded: the daemon's consent changed under these rows.
        let held = SettingsSealStatus(document: settings.document)?.ignoredUsageConsentChange ?? false
        if let before = heldUsageChange, before != held { rereadConsent() }
        heldUsageChange = held
        if let saved = Self.preferences(settings.document["provider_display"]) {
            if saved != preferences {
                preferences = saved
                onPresentationChange?()
            }
        } else if core.connection.isConnected, settings.document["provider_display"] == .null, !writingPresentation, !migrationScheduled {
            // Older daemons omit the key and cannot accept this migration.
            migrationScheduled = true
            Task { [weak self] in
                guard let self else { return }
                defer { self.migrationScheduled = false }
                try? await self.setPreferences(self.legacy)
            }
        }
    }

    private func observe() {
        withObservationTracking {
            _ = core.settingsFrame
            _ = core.settingsConnectionRevision
        } onChange: { [weak self] in
            Task { @MainActor [weak self] in
                self?.synchronize()
                self?.observe()
            }
        }
    }

    private func observeUsage() {
        withObservationTracking {
            _ = core.usage
        } onChange: { [weak self] in
            Task { @MainActor [weak self] in
                self?.checkConsentAgainstUsage()
                self?.observeUsage()
            }
        }
    }

    /// The rows whose usage switch is on while the daemon's reading of the
    /// same provider says usage is off. The daemon's `list_providers` is
    /// the truth for the switch; a row that disagrees with its own reading
    /// is stale and is read again.
    nonisolated static func consentDisagreements(rows: [ProviderRow], usage: [CoreProviderUsage]) -> Set<String> {
        let off = Set(usage.filter(\.usageIsOff).map(\.identity))
        return Set(rows.filter { $0.usageConsent?.granted == true && off.contains($0.identity) }.map(\.identity))
    }

    func checkConsentAgainstUsage() {
        let disagreement = Self.consentDisagreements(rows: rows, usage: core.usage)
        defer { lastDisagreement = disagreement }
        guard disagreement != lastDisagreement, !disagreement.isEmpty || consentReadIsDelayed else { return }
        rereadConsent()
    }

    private func rereadConsent() {
        if loading {
            refreshAgain = true
            return
        }
        guard pendingConsentRead == nil || consentReadIsDelayed else { return }
        queueConsentRead(afterQuiet: consentReadIsDelayed)
    }

    private func queueConsentRead(afterQuiet: Bool) {
        pendingConsentRead?.cancel()
        consentReadIsDelayed = afterQuiet
        let wait = waitForConsentQuiet
        pendingConsentRead = Task { [weak self] in
            guard !Task.isCancelled else { return }
            if afterQuiet { await wait() }
            guard !Task.isCancelled, let self else { return }
            self.pendingConsentRead = nil
            await self.refresh()
        }
    }

    private static func preferences(_ value: JSONValue?) -> MenuBarProviderPreferences? {
        guard let order = value?["order"]?.arrayValue, let hidden = value?["hidden"]?.arrayValue,
              order.allSatisfy({ $0.stringValue != nil }), hidden.allSatisfy({ $0.stringValue != nil }) else { return nil }
        return .init(order: order.compactMap(\.stringValue), hidden: hidden.compactMap(\.stringValue))
    }

    private static func words(_ error: Error) -> String {
        MonitorWords.reason(error)
    }
}
