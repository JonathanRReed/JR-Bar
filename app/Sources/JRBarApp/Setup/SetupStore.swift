import JRBarCore
import Foundation
import JRBarUI
import Observation

/// The first-run walkthrough's state: which step is on, how each step
/// was left, the permission rows' live facts, and the `setup.json`
/// bookkeeping behind `shouldPresentOnLaunch`.
///
/// Everything the steps touch goes through `model` — injectable, so the
/// store's rules are testable without TCC, EventKit, UserNotifications
/// or a daemon.
@MainActor
@Observable
final class SetupStore {
    /// The three first-run steps.
    enum Step: String, CaseIterable, Identifiable, Sendable {
        case agents, permissions, done

        var id: String { rawValue }
        var index: Int { Self.allCases.firstIndex(of: self)! }

        var title: String {
            switch self {
            case .agents: return "Which agents should JR-Bar watch?"
            case .permissions: return "Permissions"
            case .done: return "You're set"
            }
        }

        var subtitle: String {
            switch self {
            case .agents: return "JR-Bar adds a small hook to each one. It can then show you when an agent is working, finished or needs you."
            case .permissions: return ""
            case .done: return "JR-Bar will show you when an agent needs you."
            }
        }

        var navigationTitle: String {
            switch self {
            case .agents: SettingsPageNames.agents
            case .permissions: "Permissions"
            case .done: "Ready"
            }
        }

        var skippable: Bool {
            self == .permissions
        }
    }

    /// One line on the Done step: what a step left in place.
    struct SummaryRow: Equatable, Sendable, Identifiable {
        var id: String { symbol + text }
        var symbol: String
        var text: String
        var detail: String
        /// Green check when the row describes something set; secondary
        /// info mark for what is off.
        var ok: Bool
        /// The one thing still to do before this row works, if there is one.
        /// A row that is off by choice has nothing left.
        var left: String? = nil
    }

    /// The world the steps read and act on; `.live(core:)` once the
    /// delegate wires it, the safe defaults before.
    var model: SetupModel { didSet { observeInstalledProviders() } }
    /// Holds the "Keep JR-Bar running?" choice, shared with Settings › General.
    var settings: SettingsStore?
    private(set) var keepRunningDeclined = false
    /// "Open Toys" on the Done step — the delegate sends it to the Toys page.
    var onOpenToys: (@MainActor () -> Void)?
    /// Finish/Open Toys have run — the window closes itself on this.
    var onFinished: (@MainActor () -> Void)?
    /// The Done step's "Try it": a made-up ask comes up where real ones
    /// do (`DemoAsk`). Never reaches an agent; tests hand in their own.
    var onTryDemoAsk: @MainActor () -> Void = { DemoAskStore.shared.tryIt() }

    private(set) var step: Step = .agents
    /// Steps left by the primary button this run.
    private(set) var completedSteps: Set<Step> = []
    private(set) var skippedSteps: Set<Step> = []

    /// The persisted bookkeeping (`setup.json`); `finishedAt` and
    /// `presentedCount` are the launch gate's facts.
    private(set) var state: SetupState
    private(set) var persistenceFailure: String?
    @ObservationIgnored private let persist: (SetupState) throws -> Void

    /// The permission rows' last probe, keyed by row.
    private(set) var statuses: [SetupPermission: SetupPermissionStatus] = [:]
    private(set) var permissionBusy: Set<SetupPermission> = []
    @ObservationIgnored private var permissionReadRevision = 0
    @ObservationIgnored private var permissionReadTask: Task<[SetupPermission: SetupPermissionStatus], Never>?
    @ObservationIgnored private var permissionHealthRevision = 0
    @ObservationIgnored private var usageReadRevision = 0
    /// A hook install in flight per provider — the row's button becomes a spinner.
    private(set) var hookBusy: Set<String> = []
    /// The reply's own words under the row, cleared on a 6 s clock like
    /// the Settings page's notes.
    private(set) var hookNotes: [String: SetupNote] = [:]

    /// The usage questions on the Agents step, one per provider found on
    /// this Mac; `refreshUsageOffers()` fills them from the daemon.
    private(set) var usageOffers: [SetupUsageOffer] = []
    private var usageReadingRevision: Int?
    private(set) var usageOffersFailure: String?
    var loadingUsageOffers: Bool { usageReadingRevision != nil }

    var usageOfferRefreshKey: [String]? {
        guard monitorLive else { return nil }
        return agentRows.filter { $0.detected == true }.map(\.id).sorted()
    }
    /// What the person answered this run. "Not now" is a choice too: it
    /// leaves the provider off and stops the row asking again.
    private(set) var usageChoices: [String: UsageChoice] = [:]
    /// A usage write in flight per provider.
    private(set) var usageBusy: Set<String> = []
    private(set) var usageNotes: [String: SetupNote] = [:]

    enum UsageChoice: Equatable, Sendable {
        case on, notNow
    }

    @ObservationIgnored private var hookNoteClear: [String: DispatchWorkItem] = [:]
    @ObservationIgnored private var hookNoteRevision: [String: Int] = [:]
    @ObservationIgnored private let scheduleHookNoteClear:
        (@escaping @MainActor () -> Void) -> DispatchWorkItem
    @ObservationIgnored private var permissionTimer: Timer?
    @ObservationIgnored private let schedulePermissionPoll: (@escaping @MainActor () -> Void) -> Timer
    /// Stopping retires poll ownership without canceling an admitted read.
    @ObservationIgnored private var permissionPollID: UUID?

    init(model: SetupModel = SetupModel(),
         load: () -> SetupState = { SetupStateFile().load() },
         persist: @escaping (SetupState) throws -> Void = { state in
             try SetupStateFile().save(state)
         },
         schedulePermissionPoll: @escaping (@escaping @MainActor () -> Void) -> Timer = { tick in
             let timer = Timer(timeInterval: 1.5, repeats: true) { _ in
                 MainActor.assumeIsolated { tick() }
             }
             timer.tolerance = 0.3
             RunLoop.main.add(timer, forMode: .common)
             return timer
         },
         scheduleHookNoteClear: @escaping
             (@escaping @MainActor () -> Void) -> DispatchWorkItem = { clear in
                 let work = DispatchWorkItem {
                     MainActor.assumeIsolated { clear() }
                 }
                 DispatchQueue.main.asyncAfter(deadline: .now() + 6, execute: work)
                 return work
             }) {
        self.model = model
        self.persist = persist
        self.schedulePermissionPoll = schedulePermissionPoll
        self.scheduleHookNoteClear = scheduleHookNoteClear
        self.state = load()
    }

    var onNewProvider: (SetupAgent) -> Void = { _ in }

    @ObservationIgnored private let providerObservation = LifecycleObservation()

    private func observeInstalledProviders() {
        providerObservation.stop()
        providerObservation.start(read: { [weak self] in
            _ = self?.model.monitorLive()
            _ = self?.model.agents()
        }, changed: { [weak self] in
            guard let self, self.model.monitorLive() else { return }
            self.reconcileInstalledProviders(self.model.agents())
        })
    }

    /// First live inventory is a baseline. Later additions get a card, never Setup.
    func reconcileInstalledProviders(_ agents: [SetupAgent]) {
        guard hasFinished, !agents.isEmpty, agents.allSatisfy({ $0.detected != nil }) else { return }
        let installed = agents.filter { $0.detected == true && $0.id != "t3code" }
        let ids = Set(installed.map(\.id))
        let previous = state.knownProviders.map(Set.init)
        let combined = ids.union(previous ?? [])
        guard state.knownProviders == nil || Set(state.knownProviders ?? []) != combined else { return }
        var candidate = state
        candidate.knownProviders = combined.sorted()
        guard commit(candidate) else { return }
        if let previous {
            for agent in installed where !previous.contains(agent.id) { onNewProvider(agent) }
        }
    }

    // MARK: Launch gate

    /// The launch-time gate: present until the walkthrough has run to
    /// Done once, plus at most one more launch if it was dismissed
    /// mid-way. `show()` itself is ungated — "Run setup again" always
    /// opens.
    var shouldPresentOnLaunch: Bool {
        state.finishedAt == nil && state.presentedCount < Self.autoPresentationLimit
    }

    /// How many unfinished launches may auto-present the window before
    /// it stops asking.
    static let autoPresentationLimit = 2

    /// Called by the window on every presentation: re-seeds
    /// the mirrored facts from the live model, and re-reads the
    /// permission rows. A re-run of a finished setup starts over — the
    /// finished stamp stays, so the launch gate never re-arms.
    ///
    /// `launch` is true for the launch gate's own showing: only that counts
    /// toward `autoPresentationLimit` — a hand-opened Setup would
    /// otherwise use up the launches that were meant to offer it.
    /// `restart` is false when the window is already up, so a link or a
    /// notice that opens Setup again never wipes a walkthrough in progress.
    func present(launch: Bool = true, restart: Bool = true) {
        if restart, state.finishedAt != nil {
            step = .agents
            completedSteps = []
            skippedSteps = []
            keepRunningDeclined = false
        }
        var candidate = state
        if launch { candidate.presentedCount += 1 }
        candidate.completedSteps = completedSteps.sorted { $0.index < $1.index }.map(\.rawValue)
        candidate.skippedSteps = skippedSteps.sorted { $0.index < $1.index }.map(\.rawValue)
        commit(candidate)
        Task { await refreshUsageOffers() }
    }

    // MARK: Navigation

    var canGoBack: Bool { step != .agents }
    var canSkip: Bool { step.skippable }

    var nextTitle: String {
        switch step {
        case .done: return "Finish"
        default: return "Continue"
        }
    }

    var stepCount: Int { Step.allCases.count }

    func goNext() {
        guard step != .done else { finish(); return }
        completedSteps.insert(step)
        skippedSteps.remove(step)
        step = Step.allCases[step.index + 1]
        save()
    }

    func goBack() {
        guard canGoBack else { return }
        step = Step.allCases[step.index - 1]
        if step == .agents { Task { await refreshUsageOffers() } }
    }

    /// Skip marks the step skipped — last word wins over an earlier
    /// completed mark — and advances like Next.
    func skip() {
        guard step.skippable, step != .done else { return }
        skippedSteps.insert(step)
        completedSteps.remove(step)
        step = Step.allCases[step.index + 1]
        save()
    }

    /// Finish/Open Toys: stamps `finishedAt` (the gate's "never again"),
    /// records the run's outcomes, and lets the window close. The first
    /// finish on a Mac also counts this release's What's New as seen:
    /// everything in it is simply how JR-Bar works for someone new.
    @discardableResult
    func finish() -> Bool {
        var completed = completedSteps
        completed.insert(.done)
        var candidate = state
        candidate.completedSteps = completed.sorted { $0.index < $1.index }.map(\.rawValue)
        candidate.skippedSteps = skippedSteps.sorted { $0.index < $1.index }.map(\.rawValue)
        if candidate.finishedAt == nil, candidate.whatsNewSeen == nil {
            candidate.whatsNewSeen = WhatsNewCatalog.releaseID
        }
        candidate.finishedAt = Date().timeIntervalSince1970
        guard commit(candidate) else { return false }
        completedSteps = completed
        if model.monitorLive() { reconcileInstalledProviders(model.agents()) }
        onFinished?()
        return true
    }

    // MARK: What's New

    /// Whether the walkthrough has ever run to its end — What's New waits
    /// for that.
    var hasFinished: Bool { state.finishedAt != nil }

    /// The release whose What's New was last closed.
    var whatsNewSeen: String? { state.whatsNewSeen }

    /// Closing What's New stamps its release, in the same `setup.json`
    /// this store writes, so neither write loses the other's. Straight
    /// through `persist`: `save()` would rewrite the last run's step
    /// outcomes from this launch's empty ones.
    func markWhatsNewSeen(_ release: String) {
        guard state.whatsNewSeen != release else { return }
        var candidate = state
        candidate.whatsNewSeen = release
        commit(candidate)
    }

    func finishToToys() {
        guard finish() else { return }
        onOpenToys?()
    }

    /// The Done step's "Try it": see an ask on the real surfaces, with
    /// Approve and Deny that answer nothing.
    func tryDemoAsk() { onTryDemoAsk() }

    // MARK: Agents step

    var monitorLive: Bool { model.monitorLive() }

    /// Pressing "Restart background service": the delegate's restart.
    @ObservationIgnored var onRestartService: (@MainActor () -> Void)?

    /// Where the background service is, for what the Agents step may say.
    var servicePhase: MonitorWords.Phase {
        monitorLive ? .live : MonitorWords.phase(model.connection(), hasState: false, supervisor: model.supervisor(), startup: model.startup())
    }

    /// The shared headline for a service that is not live.
    var serviceHeadline: String {
        MonitorWords.headline(model.connection(), supervisor: model.supervisor(), startup: model.startup())
    }

    /// The one offline notice, when the service is stopped. Nothing the step
    /// would say about what it found is true until the service answers.
    var offlineNotice: MonitorWords.OfflineNotice? {
        servicePhase == .offline
            ? MonitorWords.offlineNotice(model.connection(), supervisor: model.supervisor(), startup: model.startup()) : nil
    }

    var agentRows: [SetupAgent] { model.agents() }
    var installedAgentRows: [SetupAgent] { agentRows.filter { $0.detected == true && $0.id != "t3code" } }

    /// The Install button's enablement — the Agents page's own rule:
    /// the background service must be live and the CLI found.
    func canInstall(_ agent: SetupAgent) -> Bool {
        monitorLive && agent.detected != false && !hookBusy.contains(agent.id)
    }

    /// Returns the task so tests can await the row note landing.
    @discardableResult
    func installHooks(for provider: String) -> Task<Void, Never>? {
        guard !hookBusy.contains(provider) else { return nil }
        hookBusy.insert(provider)
        return Task { [weak self] in
            guard let self else { return }
            defer { self.hookBusy.remove(provider) }
            let note = await self.model.installHooks(provider)
            self.noteHook(provider, note)
        }
    }

    /// The same 6 s transient the Settings page's row notes keep.
    private func noteHook(_ provider: String, _ note: SetupNote) {
        hookNotes[provider] = note
        hookNoteClear[provider]?.cancel()
        let revision = (hookNoteRevision[provider] ?? 0) + 1
        hookNoteRevision[provider] = revision
        let work = scheduleHookNoteClear { [weak self] in
            guard let self, self.hookNoteRevision[provider] == revision else { return }
            self.hookNotes[provider] = nil
            self.hookNoteClear[provider] = nil
        }
        hookNoteClear[provider] = work
    }

    // MARK: Usage questions (on the Agents step)

    /// Asks the daemon which providers were found and what each switch says.
    func refreshUsageOffers() async {
        guard !Task.isCancelled else { return }
        usageReadRevision += 1
        let revision = usageReadRevision
        usageReadingRevision = revision
        usageOffersFailure = nil
        defer {
            if usageReadingRevision == revision { usageReadingRevision = nil }
        }
        do {
            let offers = try await model.usageOffers()
            guard revision == usageReadRevision, !Task.isCancelled else { return }
            usageOffers = offers
            for offer in offers where offer.isOn { usageChoices[offer.id] = .on }
        } catch {
            guard revision == usageReadRevision, !Task.isCancelled else { return }
            usageOffersFailure = usageOffers.isEmpty ? "Usage choices could not be loaded."
                : "Usage choices could not be refreshed. Showing the last choices."
        }
    }

    func usageOffer(for provider: String) -> SetupUsageOffer? {
        usageOffers.first { $0.id == provider }
    }

    /// "Turn on": the person read the row's sentence and said yes. Only this
    /// provider changes. Returns the task so tests can await the answer.
    @discardableResult
    func turnOnUsage(for provider: String) -> Task<Void, Never>? {
        setUsage(provider, on: true)
    }

    @discardableResult
    func turnOffUsage(for provider: String) -> Task<Void, Never>? {
        setUsage(provider, on: false)
    }

    /// "Not now": nothing is asked of the provider and nothing is sent to
    /// the daemon; the row stops asking this run.
    func declineUsage(for provider: String) {
        guard !usageBusy.contains(provider), usageOffer(for: provider)?.isOn != true else { return }
        usageChoices[provider] = .notNow
        usageNotes[provider] = nil
    }

    private func setUsage(_ provider: String, on: Bool) -> Task<Void, Never>? {
        guard monitorLive, !usageBusy.contains(provider) else { return nil }
        usageReadRevision += 1
        usageReadingRevision = nil
        usageBusy.insert(provider)
        return Task { [weak self] in
            guard let self else { return }
            defer {
                self.usageBusy.remove(provider)
                self.usageReadRevision += 1
                self.usageReadingRevision = nil
            }
            let note = await self.model.setUsage(provider, on)
            if note.isError {
                self.usageNotes[provider] = note
                return
            }
            self.usageNotes[provider] = nil
            self.usageChoices[provider] = on ? .on : .notNow
            if let index = self.usageOffers.firstIndex(where: { $0.id == provider }) {
                self.usageOffers[index].isOn = on
            }
        }
    }

    // MARK: Permissions step

    /// The answer to "Keep JR-Bar running?". Only "Yes" and "Turn off" reach
    /// macOS; "Not now" changes nothing.
    @discardableResult
    func answerKeepRunning(_ yes: Bool) -> Task<Void, Never>? {
        guard let settings, !settings.launchAtLoginBusy else { return nil }
        keepRunningDeclined = !yes
        guard yes != settings.loginItemState.isRequested else { return nil }
        return settings.setLaunchAtLogin(yes)
    }

    func status(of permission: SetupPermission) -> SetupPermissionStatus {
        statuses[permission] ?? .unknown
    }

    func refreshPermissions(_ permissions: Set<SetupPermission> = [.notifications]) async {
        guard !permissions.isEmpty else { return }
        permissionReadRevision += 1
        let revision = permissionReadRevision
        let read = model.refreshPermissions
        let task = Task { await read(permissions) }
        permissionReadTask = task
        let probed = await task.value
        acceptPermissions(probed, revision: revision)
    }

    private func acceptPermissions(_ probed: [SetupPermission: SetupPermissionStatus], revision: Int) {
        guard revision == permissionReadRevision else { return }
        statuses.merge(probed) { _, latest in latest }
        permissionReadTask = nil
    }

    private func awaitLatestPermissions(forHealthReview review: Int) async {
        while review == permissionHealthRevision, let task = permissionReadTask {
            let revision = permissionReadRevision
            let probed = await task.value
            guard review == permissionHealthRevision else { return }
            acceptPermissions(probed, revision: revision)
        }
    }

    /// The row's button: `act` runs the request or opens the pane, then
    /// the rows re-read their facts — a grant answers inside the prompt,
    /// a pane takes a moment to reflect a toggle.
    @discardableResult
    func act(on permission: SetupPermission) -> Task<Void, Never> {
        guard !permissionBusy.contains(permission), permission.action(for: status(of: permission)) != nil else {
            return Task {}
        }
        permissionBusy.insert(permission)
        return Task { [weak self] in
            guard let self else { return }
            defer { self.permissionBusy.remove(permission) }
            await self.model.act(permission)
            await self.refreshPermissions([permission])
            self.rememberGranted(permission)
        }
    }

    private func rememberGranted(_ permission: SetupPermission) {
        guard status(of: permission) == .granted else { return }
        var candidate = state
        var grants = Set(candidate.grantedPermissions ?? [])
        guard grants.insert(permission.rawValue).inserted else { return }
        candidate.grantedPermissions = grants.sorted()
        commit(candidate)
    }

    /// A live dot while System Settings is open elsewhere: a slow
    /// re-probe, on only while the Permissions step is on screen.
    @discardableResult
    func startPermissionUpdates() -> Task<Void, Never>? {
        guard permissionTimer == nil else { return nil }
        permissionTimer = schedulePermissionPoll { [weak self] in
            _ = self?.pollPermissions()
        }
        return pollPermissions()
    }

    func stopPermissionUpdates() {
        permissionTimer?.invalidate()
        permissionTimer = nil
        permissionPollID = nil
    }

    /// One tick of the live dot: a refresh, unless the last one is still
    /// running (nil then).
    func pollPermissions() -> Task<Void, Never>? {
        guard permissionPollID == nil else { return nil }
        let pollID = UUID()
        permissionPollID = pollID
        return Task { [weak self] in
            guard let self, self.permissionPollID == pollID else { return }
            defer {
                if self.permissionPollID == pollID {
                    self.permissionPollID = nil
                }
            }
            await self.refreshPermissions()
        }
    }

    /// Straight to one step — the lost-permission notice opens on
    /// Permissions. Nothing is marked completed or skipped on the way.
    func jump(to target: Step) {
        step = target
    }

    // MARK: Permission health

    /// Recheck access only for features that are on. An unopened Setup
    /// and a notification grant we've never seen need no health probe.
    func reviewPermissionHealth() async -> [SetupPermission] {
        let active = Set(model.permissionPlan().active)
        var permissions = active.intersection(PermissionHealth.watched)
        if state.grantedPermissions?.contains(SetupPermission.notifications.rawValue) != true {
            permissions.remove(.notifications)
        }
        guard !permissions.isEmpty else { return [] }
        permissionHealthRevision += 1
        let revision = permissionHealthRevision
        await refreshPermissions(permissions)
        guard revision == permissionHealthRevision else { return [] }
        await awaitLatestPermissions(forHealthReview: revision)
        guard revision == permissionHealthRevision else { return [] }
        let review = PermissionHealth.review(remembered: state.grantedPermissions,
                                             statuses: statuses.filter { permissions.contains($0.key) })
        if review.remember != state.grantedPermissions {
            var candidate = state
            candidate.grantedPermissions = review.remember
            commit(candidate)
        }
        return review.lost
    }

    // MARK: Done step

    var title: String { step == .done && !leftToDo.isEmpty ? "Almost there" : step.title }

    var subtitle: String {
        step == .done && !leftToDo.isEmpty ? leftToDo.joined(separator: " ") : step.subtitle
    }

    private var leftToDo: [String] { summaryRows.compactMap(\.left) }

    /// What's set and what still needs the user, in the order the steps ran.
    var summaryRows: [SummaryRow] {
        var rows: [SummaryRow] = []
        let agents = agentRows
        let connected = agents.filter(\.isConnected)
        if !monitorLive {
            rows.append(SummaryRow(symbol: "person.2.fill", text: SurfaceWords.agents,
                                   detail: MonitorWords.waitingFor("Your agents"), ok: false,
                                   left: "The background service has to start first."))
        } else if !connected.isEmpty {
            rows.append(SummaryRow(symbol: "person.2.fill", text: SurfaceWords.agents,
                                   detail: UsageFormat.count(connected.count, "agent") + " connected.", ok: true))
        } else if agents.contains(where: { $0.detected == true }) {
            rows.append(SummaryRow(symbol: "person.2.fill", text: SurfaceWords.agents,
                                   detail: "Found, but not connected. Settings › \(SettingsStore.Page.agents.title) connects them any time.", ok: false,
                                   left: "Go back and connect an agent."))
        } else {
            rows.append(SummaryRow(symbol: "person.2.fill", text: SurfaceWords.agents,
                                   detail: "No agents found yet. Install one and it appears in Settings › \(SettingsStore.Page.agents.title).", ok: false,
                                   left: "Install an agent, and JR-Bar will find it."))
        }

        if !usageOffers.isEmpty {
            let on = usageOffers.filter(\.isOn).map(\.name)
            if on.isEmpty {
                rows.append(SummaryRow(symbol: "gauge.with.dots.needle.bottom.0percent", text: "Usage",
                                       detail: "Off for every provider. Settings › \(SettingsStore.Page.agents.title) turns each one on.", ok: false))
            } else {
                rows.append(SummaryRow(symbol: "gauge.with.dots.needle.bottom.50percent", text: "Usage",
                                       detail: "On for " + on.joined(separator: ", ") + ". Everything else stays off until you turn it on.",
                                       ok: true))
            }
        }

        if let login = settings?.loginItemState {
            let off = "Off. \(SettingsPageNames.path(SettingsPageNames.general)) turns it on any time."
            rows.append(SummaryRow(symbol: "power", text: SettingsFormRows.keepRunning.title,
                                   detail: login.isRequested ? login.subtitle : off, ok: login.isEnabled,
                                   left: login == .requiresApproval ? "Allow JR-Bar in Login Items." : nil))
        }

        if status(of: .notifications) == .granted {
            rows.append(SummaryRow(symbol: "checkmark.shield.fill", text: "Permissions",
                                   detail: "Notifications are on.", ok: true))
        } else {
            let unanswered = status(of: .notifications) == .needed && !skippedSteps.contains(.permissions)
            rows.append(SummaryRow(symbol: "exclamationmark.shield.fill", text: "Permissions",
                                   detail: "The panel still shows asks and finished runs when banners are off.", ok: false,
                                   left: unanswered ? "Allow notifications, or skip them." : nil))
        }

        return rows
    }

    // MARK: Persistence

    private func save() {
        var candidate = state
        candidate.completedSteps = completedSteps.sorted { $0.index < $1.index }.map(\.rawValue)
        candidate.skippedSteps = skippedSteps.sorted { $0.index < $1.index }.map(\.rawValue)
        commit(candidate)
    }

    @discardableResult
    private func commit(_ candidate: SetupState) -> Bool {
        do {
            try persist(candidate)
            state = candidate
            persistenceFailure = nil
            return true
        } catch {
            persistenceFailure = "Setup could not be saved. Try again."
            NSLog("JR-Bar setup: could not save: %@", error.localizedDescription)
            return false
        }
    }
}
