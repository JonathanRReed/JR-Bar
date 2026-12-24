import JRBarUI
import AppKit
import Foundation
import JRBarCore
import Observation
import SwiftUI

/// One line in the Sessions section.
struct SessionRow: Identifiable, Equatable {
    let id: String
    let style: ProviderStyle
    let label: String
    /// The session's full working directory, for the tooltip and the
    /// context menu's Copy / Reveal; `cwdTail` is what the row shows.
    let cwd: String?
    let cwdTail: String?
    /// The terminal the daemon says owns the session (`terminal.app`),
    /// for "Open in Ghostty"; nil when it does not know.
    let terminalApp: String?
    /// The app the person answers an ask in when JR-Bar cannot answer it
    /// (`AskAnswerHost`): the terminal, else the app or IDE the hook named.
    let answerHost: String?
    /// The family mailbox's snooze expiry (`snoozed_until`), while one is
    /// in effect; the row offers Unsnooze and says when it ends.
    let snoozedUntil: Double?
    let activity: SessionActivity
    let failureSignal: Range<Double>?
    let since: Date?
    /// The session's last word began a tool call that has not finished
    /// (`SilentSession.hasOpenToolCall`): a long build, not silence.
    let openToolCall: Bool
    let workers: Int
    /// "10 workers", "1 worker"; nil with none.
    var workersText: String? {
        workers <= 0 ? nil : (workers == 1 ? "1 worker" : "\(workers) workers")
    }
    /// How many of those workers wait on a request that stays quiet
    /// (`workers_waiting`; sub-agent asks off). 0 when the daemon says none
    /// or says nothing.
    let workersWaiting: Int
    /// "1 worker waiting", "3 workers waiting"; nil with none. Plain words
    /// on the parent row: information only, with no tint, no card and no
    /// verb, because nothing here is an ask.
    var workersWaitingText: String? {
        workersWaiting <= 0 ? nil : (workersWaiting == 1 ? "1 worker waiting" : "\(workersWaiting) workers waiting")
    }
    /// "1 waiting", "3 waiting": the same fact for the panel row's second
    /// line, which has room for the model name, the workers badge and one
    /// short phrase. The full words are in the tooltip and the spoken label.
    var workersWaitingShortText: String? {
        workersWaiting <= 0 ? nil : "\(workersWaiting) waiting"
    }
    let ask: CoreAsk?
    let stale: Bool
    /// A peer's session mirrored onto this Mac (`remote:<machine>:…`):
    /// informational only — nothing here can raise its window or type an
    /// answer into it.
    let isRemote: Bool
    /// The machine a remote row runs on, for the "on studio-mac" line.
    let remoteMachine: String?
    /// The hook's last word about a working row, humanised ("running
    /// Bash", "compacting"); nil when there is nothing honest to say.
    let activityFact: String?
    /// What a live working row's agent is doing, for its orb; nil on
    /// every other row (`AgentActivity.forRow`).
    let agentActivity: AgentActivity?
    /// Where the session was launched from (`origin.label`: "VS Code",
    /// "cloud ingest"), shown as the subtitle's quiet "via …" tail.
    let originLabel: String?
    /// The run's model, tokens, cost and context from its own transcript
    /// (`session_usage`), once read; nil until then and for providers
    /// whose transcripts are not read.
    var usage: SessionUsage?
    let claudeActivity: CoreClaudeActivity?
    var observedFacts: String? { SessionFactWords.detail(claudeActivity) }

    init(session: CoreSession, pinnedAsk: CoreAsk?, document: SettingsDocument? = nil,
         style: ProviderStyle? = nil) {
        claudeActivity = session.claudeActivity
        id = session.id
        self.style = style ?? ProviderStyle.style(for: session.provider, document: document)
        label = session.displayLabel
        isRemote = session.isRemote
        remoteMachine = session.remoteMachine
        // A remote path is not this Mac's filesystem: copying or revealing
        // it would lie, so remote rows carry no cwd at all.
        cwd = session.isRemote ? nil : session.cwd
        cwdTail = session.isRemote ? nil : session.projectName
        terminalApp = session.terminal?.app
        answerHost = AskAnswerHost.app(of: session)
        snoozedUntil = session.snoozedUntil
        activity = SessionActivity.reduce(session)
        failureSignal = session.failureSignalWindow
        activityFact = Self.activityFact(session: session, activity: activity)
        agentActivity = AgentActivity.forRow(session: session, activity: activity)
        // A peer's origin is the peer's fact: "via VS Code" on a remote row
        // would name this Mac's apps for another machine's session.
        originLabel = session.isRemote ? nil : Self.shortFact(session.origin?.label, limit: 32)
        since = session.since.map { Date(timeIntervalSince1970: $0) }
        openToolCall = SilentSession.hasOpenToolCall(session)
        workers = session.workers
        workersWaiting = session.workersWaiting ?? 0
        ask = pinnedAsk ?? session.ask.map { ask in
            var ask = ask
            ask.session = session.id
            return ask
        }
        stale = session.stale
    }

    /// An ask the daemon reports for a session that is not in
    /// `state.sessions` — cleared, or acknowledged out from under a still
    /// open request. The header counts it and the light pulses amber for
    /// it, so it must never be the one thing the panel does not show; the
    /// id is all there is, and Approve / Deny still answer it.
    /// The provider an orphan ask belongs to, read out of its session id.
    /// A remote ask's id is `remote:<machine>:<provider>:…`; taking the
    /// first segment would call its provider "remote".
    static func orphanProvider(of ask: CoreAsk) -> String {
        let session = ask.session ?? ""
        return CoreSession.isRemoteID(session)
            ? String(session.split(separator: ":").dropFirst(2).first ?? "")
            : String(session.split(separator: ":").first ?? "")
    }

    init(orphanAsk ask: CoreAsk, document: SettingsDocument? = nil, style: ProviderStyle? = nil,
         stale: Bool = false) {
        let session = ask.session ?? ""
        let remote = CoreSession.isRemoteID(session)
        let provider = Self.orphanProvider(of: ask)
        claudeActivity = nil
        id = session.isEmpty ? ask.id : session
        self.style = style ?? ProviderStyle.style(for: provider, document: document)
        label = SessionLabel.display(label: nil, shortId: nil, id: session, provider: provider)
        cwd = nil
        cwdTail = nil
        terminalApp = nil
        answerHost = nil
        snoozedUntil = nil
        activity = stale ? .idle : .waiting
        failureSignal = nil
        since = ask.openedAt.map { Date(timeIntervalSince1970: $0) }
        openToolCall = false
        workers = 0
        workersWaiting = 0
        self.ask = stale ? nil : ask
        self.stale = stale
        isRemote = remote
        remoteMachine = CoreSession.remoteMachine(inID: session)
        activityFact = nil
        agentActivity = nil
        originLabel = nil
    }

    /// The row's whole tooltip: where the session runs, the full working
    /// directory, the snooze while one is in effect, why an ended row is
    /// not a finished one, why a stale row is still listed, and how long a
    /// live-but-quiet working row has been silent.
    func help(now: Date) -> String? {
        var parts: [String] = [label]
        if let observedFacts { parts.append(observedFacts) }
        if isRemote {
            parts.append(remoteMachine.map { "Runs on \($0). A remote session; answer it there" }
                         ?? "A remote session. Answer it on the machine it runs on")
        }
        if let cwd, !cwd.isEmpty { parts.append(cwd) }
        if let line = ask?.staleLine(now: now) {
            parts.append("Ask \(line). It stays until it is answered, the session ends, or you dismiss it")
        }
        if isSnoozed(now: now), let until = snoozedUntil {
            parts.append("Snoozed until \(PanelStore.clockTime(Date(timeIntervalSince1970: until)))")
        }
        if let waiting = workersWaitingText {
            // Said once, in the row's tooltip: the agent shows its own
            // prompt, and JR-Bar stays quiet about it by default.
            parts.append("\(waiting). The agent shows its own prompt, and JR-Bar stays quiet about it while the Sub-agent asks setting is off")
        }
        if let activityFact {
            parts.append("Last hook event: \(activityFact)")
        }
        if let originLabel {
            parts.append("via \(originLabel)")
        }
        if let usage, usage.tokens.total > 0 {
            // The cost on hover: the row itself only has room for the
            // model name and the context hairline.
            parts.append(usage.summary)
        }
        if activity == .ended {
            parts.append("Went away without confirming it finished. The agent may have been closed or killed")
        }
        if stale { parts.append("No signal in a while. The session may have ended without a goodbye") }
        if let quiet = quietText(now: now) {
            parts.append("Listed as working and its process still vouches for it, with no tool running. But the last signal was \(quiet) ago")
        }
        return parts.isEmpty ? nil : parts.joined(separator: "\n")
    }

    /// A working-shaped row whose last signal is older than
    /// `SilentSession.threshold` with no tool call open: the daemon only
    /// marks `stale` when no process vouches, so a live-but-silent run
    /// needs its own cue or a stuck agent reads identically to a healthy
    /// one. A tool that was started and has not finished is a long build,
    /// not silence, and never counts.
    func isQuiet(now: Date) -> Bool { quietText(now: now) != nil }

    /// "quiet 12m" / "quiet 3h" when this is a quiet working row, else nil.
    func quietText(now: Date) -> String? {
        guard SilentSession.silence(activity: activity, stale: stale, openToolCall: openToolCall,
                                    lastSignal: since, now: now) != nil else { return nil }
        return PanelStore.elapsed(since: since, now: now).map { "Quiet \($0)" }
    }

    /// The elapsed column's text: the plain age, prefixed "quiet" once a
    /// working row has been silent past the threshold.
    func elapsedText(now: Date) -> String? {
        quietText(now: now) ?? PanelStore.elapsed(since: since, now: now)
    }

    /// A local run that is working now can be asked about ("tell me when this
    /// finishes"): a finished, failed, waiting or remote row has nothing to
    /// wait for or no banner this Mac could post.
    var canWatchForDone: Bool { !isRemote && activity == .working }

    /// `dismiss_session` hides a row until it next speaks: offered for the
    /// live-but-going-nowhere rows — idle, working, ended, stale. A row
    /// pinned by an unanswered ask stays non-dismissible (the ask is the
    /// point), and a mirrored remote row is the peer's to manage.
    var isDismissible: Bool {
        guard ask == nil, !isRemote else { return false }
        return stale || activity == .idle || activity == .working || activity == .ended
    }

    /// Type-to-find: every word of `query` appears somewhere the row
    /// shows or knows — label, provider, model, folder, the hook's last
    /// word, the ask, the launcher, the peer. Case and diacritics ignored.
    func matches(_ query: String) -> Bool {
        let haystack = [label, style.name, style.id, usage?.modelName, usage?.model, cwd, activityFact,
                        ask?.summary, ask?.kind, originLabel, remoteMachine, activity.word]
            .compactMap { $0 }
            .joined(separator: " ")
            .folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
        let words = query.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil)
            .split(whereSeparator: \.isWhitespace)
        return !words.isEmpty && words.allSatisfy { haystack.contains($0) }
    }

    /// How full a still-running session's context window is. A finished,
    /// ended, failed or stale run's context is history, not a warning.
    var liveContextFraction: Double? {
        guard !activity.isClearable, activity != .failed, !stale else { return nil }
        return usage?.contextFraction
    }

    /// The family mailbox's snooze still covers this session.
    func isSnoozed(now: Date) -> Bool {
        guard let snoozedUntil else { return false }
        return snoozedUntil > now.timeIntervalSince1970
    }

    /// `/Users/j/Downloads/JR-Bar/src` → `JR-Bar/src`; `~` collapses the home directory.
    static func tail(of path: String) -> String {
        let home = NSHomeDirectory()
        var text = path
        if text == home { return "~" }
        if text.hasPrefix(home + "/") { text = "~" + text.dropFirst(home.count) }
        let parts = text.split(separator: "/", omittingEmptySubsequences: true)
        if parts.count <= 2 { return text }
        return parts.suffix(2).joined(separator: "/")
    }

    /// The hook's last word about a working row, in the panel's words:
    /// "running Bash", "ran Edit", "compacting", "background job running". Only `.working` gets
    /// one — a finished row's last event is history, a waiting row's ask
    /// is already the fact that matters, and a stale row's event stopped
    /// being current when the feed did.
    static func activityFact(session: CoreSession, activity: SessionActivity) -> String? {
        guard activity == .working, !session.stale else { return nil }
        // A working row whose last word was Stop: the turn ended with a
        // shell job, a monitor or a background agent still running, and the
        // session is paused until that work wakes it.
        if session.event == "Stop" { return "background job running" }
        if let tool = shortFact(session.tool) {
            switch session.event {
            case "PostToolUse", "PostToolUseFailure": return "ran \(tool)"
            default: return "running \(tool)"
            }
        }
        switch session.event {
        case "PreCompact", "PostCompact": return "compacting"
        case "SessionStart": return "starting"
        case "Notification", "PermissionRequest":
            // `message` can carry agent prose; a bounded snippet is the
            // most the subtitle should ever show of it.
            return shortFact(session.message, limit: 48)
        default: return nil
        }
    }

    /// One line of fact text, short enough for the subtitle: whitespace
    /// collapsed, capped at `limit` characters; nil when nothing is left.
    static func shortFact(_ text: String?, limit: Int = 24) -> String? {
        guard let text else { return nil }
        let collapsed = text.components(separatedBy: .whitespacesAndNewlines).filter { !$0.isEmpty }.joined(separator: " ")
        guard !collapsed.isEmpty else { return nil }
        if collapsed.count <= limit { return collapsed }
        return String(collapsed.prefix(limit - 1)).trimmingCharacters(in: .whitespaces) + "…"
    }
}

/// The panel's state: everything the SwiftUI tree reads, and every action
/// it can take. Bridges the daemon model and the file-feed fallback so the
/// views never need to know which one is speaking.
@MainActor
@Observable
final class PanelStore {
    enum ConnectionDot: Equatable {
        case live
        case connecting
        case fileFeeds
        case crashed
    }

    let core: CoreModel
    let providerList: ProviderListStore
    /// Per-session model, tokens, cost and context — shared with the
    /// Overview, which the app delegate hands it to.
    let sessionUsage: SessionUsageStore
    /// Always allow and a held question's picks — the desk the notch,
    /// the Dock preview and the Rail share with the panel (the app
    /// delegate publishes it as `AskAnswerDesk.shared`).
    let askDesk: AskAnswerDesk

    var fallbackState: AgentAggregateState = .idle
    var fallbackDetail: String = AgentMonitorFeed.noStateDetail
    var screenBarShown = true {
        didSet { syncMediaReader() }
    }
    /// The media ear's source — the shared feed's last reduce. Read by
    /// `screenBarWings`, so a track starting or pausing re-lays the
    /// wings on its own. The reader lives only while the bar shows:
    /// hiding the bar lets the feed's monitor stand down.
    private(set) var media: AlcoveMedia?
    @ObservationIgnored private var mediaReader: UUID?
    @ObservationIgnored private let mediaFeed: MediaFeed

    var isOpen = false
    @ObservationIgnored private var panelGeneration = 0
    @ObservationIgnored private var openRequestGeneration = 0
    @ObservationIgnored var opener: @MainActor (String) async -> String? = { await SessionOpener.open($0) }
    @ObservationIgnored var requestUsageRefresh: @MainActor ([String]) async throws -> CoreReply
    @ObservationIgnored var panelAgentsMemo: PanelAgentsMemo?
    var devicesShown = false
    var accountToName: CoreProviderUsage?
    var accountName = ""
    var accountNameError: String?
    var savingAccountName = false
    var editingProviders = false
    var earlierExpanded = false
    var expandedAgentGroups: Set<String> = []
    private(set) var cachedPanelUsage: [CoreProviderUsage] = []
    private(set) var usageSnapshotReceivedAt: Double = Date().timeIntervalSince1970
    var selectedID: String?
    /// The selection came from ↑/↓/Tab, not the pointer: the selected row
    /// gets an extra accent stroke so a keyboard pick reads as a pick.
    var selectionByKeyboard = false
    /// Tab moved keyboard focus into individual controls rather than the list
    /// selection; selection-based approval chords stay off while active.
    var navigatingControls = false
    @ObservationIgnored let readoutClock = WindowReadoutClock()
    @ObservationIgnored var now = Date() {
        didSet { readoutClock.now = now }
    }
    var localBrightness: Double?
    /// The pending hand-back of the slider to the daemon's value after a
    /// release; a new drag cancels it.
    @ObservationIgnored private(set) var brightnessHandBack: DispatchWorkItem?
    var toast: String?
    var reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    /// False from the moment the panel opens until it has finished
    /// arriving: nothing inside animates before then (the first frame is
    /// the final frame). The controller arms it.
    var animationsArmed = false
    /// The rows' marks, their orbs and the connecting dot move only in an
    /// open panel that has finished arriving: the open's first frame is
    /// its final frame, and starting them is not work the open pays for.
    var marksMove: Bool { isOpen && animationsArmed }
    /// The visible height of the screen the panel opens on; the layout caps
    /// the panel at a fraction of it.
    var screenHeight: Double = 900

    var onToggleScreenBar: (@MainActor (Bool) -> Void)?
    var onQuit: (@MainActor () -> Void)?
    var onClose: (@MainActor () -> Void)?
    var onOpenKeepAwake: (@MainActor () -> Void)?
    var onOpenSettings: (@MainActor (SettingsStore.Page?) -> Void)?
    var onOpenHistory: (@MainActor () -> Void)?
    var onOpenOverview: (@MainActor () -> Void)?
    /// The provider a usage row was clicked for, when it was.
    var onOpenUsageCenter: (@MainActor (String?) -> Void)?
    var onOpenEffects: (@MainActor () -> Void)?
    var onOpenControlCenter: (@MainActor () -> Void)?
    /// History's Events tab (the journal).
    var onOpenEvents: (@MainActor () -> Void)?
    /// The ⇧⌘K palette.
    var onOpenPalette: (@MainActor () -> Void)?
    /// What's New, through the same route `jrbar://window/whats-new` takes.
    var onOpenWhatsNew: (@MainActor () -> Void)? = { _ = Task { await AppCommandRouter.shared.perform(.window(.whatsNew)) } }
    /// The overflow menu's "Check for Updates…" (Sparkle, through the delegate).
    var onCheckForUpdates: (@MainActor () -> Void)?
    var onRestartCore: (@MainActor () -> Void)?
    /// The content changed shape while open (rows came or went); the
    /// controller resizes the window to `layout`.
    var onLayoutChange: (@MainActor (PanelLayout) -> Void)?
    /// The "Why this light" row is hovered (with its frame in the hosting
    /// view's coordinates) or not; the controller shows the detail popover.
    var onWhyHover: (@MainActor (Bool, CGRect) -> Void)?

    /// The child daemon's state when the app supervises it; nil when it
    /// only connects to whatever is listening.
    var supervisorState: CoreSupervisor.State? {
        didSet {
            if case .running(let pid) = supervisorState { core.setSupervisedChild(pid) }
            else { core.setSupervisedChild(nil) }
        }
    }
    /// The "Why this light" row's frame in the hosting view (for the popover).
    var whyRowFrame: CGRect = .zero

    @ObservationIgnored private var clock: Timer?
    @ObservationIgnored private var accessibilityObserver: NSObjectProtocol?
    var readoutClockIsRunning: Bool { clock?.isValid == true }
    @ObservationIgnored private var brightnessFlush: DispatchWorkItem?
    @ObservationIgnored private var brightnessSentAt = Date.distantPast
    @ObservationIgnored private var toastClear: DispatchWorkItem?

    init(core: CoreModel, providerList: ProviderListStore? = nil, draftsDefaults: UserDefaults = .standard,
         mediaFeed: MediaFeed = .shared, screenBarShown: Bool = true) {
        self.core = core
        self.providerList = providerList ?? ProviderListStore(core: core)
        self.sessionUsage = SessionUsageStore(core: core)
        self.askDesk = AskAnswerDesk(core: core)
        self.requestUsageRefresh = { [weak core] providers in
            guard let core else { throw CoreClientError.notConnected }
            return try await core.refreshUsage(providers: providers)
        }
        self.sendUndoClear = { [weak core] batch in
            guard let core else { throw CoreClientError.notConnected }
            return try await core.send("undo_clear", args: ["batch": .string(batch)])
        }
        self.sendClearCompleted = { [weak core] sessions in
            guard let core else { throw CoreClientError.notConnected }
            return try await core.clearCompletedNow(sessions: sessions)
        }
        self.draftsDefaults = draftsDefaults
        self.mediaFeed = mediaFeed
        self.screenBarShown = screenBarShown
        self.replyDrafts = loadReplyDrafts()
        accessibilityObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
            }
        }
        syncMediaReader()
        observeEvents()
        cachedPanelUsage = core.usage
        usageSnapshotReceivedAt = core.lastStateAt?.timeIntervalSince1970 ?? Date().timeIntervalSince1970
        observePanelUsage()
    }

    private func observePanelUsage() {
        withObservationTracking { _ = core.usage } onChange: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self else { return }
                if !self.core.usage.isEmpty {
                    self.cachedPanelUsage = self.core.usage
                    self.usageSnapshotReceivedAt = Date().timeIntervalSince1970
                }
                self.observePanelUsage()
            }
        }
    }

    // MARK: The light log

    /// The last events the daemon published, oldest first, kept for the
    /// "Why this light" popover's log. History's Events tab has the whole
    /// journal; this is the handful that explains the light on screen.
    @ObservationIgnored private(set) var recentEvents: [CoreEvent] = []
    static let recentEventLimit = 48

    /// "How it got here" under the popover's "what it is doing now".
    var lightLog: [LightLogEntry] { LightLog.entries(from: recentEvents, limit: 4, privacyMode: core.state?.usage?.privacyMode) }

    /// One observation per frame, like the Replay store's: two events in
    /// the same turn can coalesce to the last one, which a four-line log
    /// can afford — the journal in History is the complete record.
    @ObservationIgnored private var lastLightEventSequence = 0

    private func observeEvents() {
        withObservationTracking {
            _ = core.eventSequence
        } onChange: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self else { return }
                let read = self.core.readEvents(after: self.lastLightEventSequence)
                self.lastLightEventSequence = self.core.eventSequence
                if read.hasGap { self.recentEvents.removeAll() }
                for event in read.events { self.noteEvent(event) }
                self.observeEvents()
            }
        }
    }

    func noteEvent(_ event: CoreEvent?) {
        guard let event, !recentEvents.contains(where: { $0.id == event.id }) else { return }
        recentEvents.append(event)
        if recentEvents.count > Self.recentEventLimit {
            recentEvents.removeFirst(recentEvents.count - Self.recentEventLimit)
        }
    }

    isolated deinit {
        if let mediaReader { mediaFeed.unsubscribe(mediaReader) }
        if let accessibilityObserver {
            NSWorkspace.shared.notificationCenter.removeObserver(accessibilityObserver)
        }
        clock?.invalidate()
        brightnessFlush?.cancel()
        toastClear?.cancel()
    }

    /// The media ear rides the shared feed — one monitor for every
    /// reader (the island, the card, the dock's media rows), so this
    /// adds a reader, never a second helper. Subscribed while the bar
    /// shows, released when it hides.
    private func syncMediaReader() {
        if screenBarShown, mediaReader == nil {
            mediaReader = mediaFeed.subscribe { [weak self] media in
                self?.media = media
            }
            media = mediaFeed.media
        } else if !screenBarShown, let mediaReader {
            mediaFeed.unsubscribe(mediaReader)
            self.mediaReader = nil
            media = nil
        }
    }

    // MARK: Open / close bookkeeping

    var hasPanelPopover: Bool { devicesShown || accountToName != nil }

    /// A close dismisses the popover while preserving the draft and
    /// the user's choice to show it on the next open.
    func popoverBinding(get: @escaping () -> Bool, set: @escaping (Bool) -> Void) -> Binding<Bool> {
        let generation = panelGeneration
        return Binding(get: { self.isOpen && get() }, set: { shown in
            guard self.isOpen, self.panelGeneration == generation else { return }
            set(shown)
        })
    }

    func panelDidOpen() {
        panelGeneration &+= 1
        isOpen = true
        animationsArmed = false
        // Nothing is selected until an arrow key says so.
        selectedID = nil
        selectionByKeyboard = false
        navigatingControls = false
        now = Date()
        clock?.invalidate()
        let generation = panelGeneration
        let timer = Timer(timeInterval: 1.0, repeats: true) { [weak self] _ in
            Task { @MainActor [weak self] in
                guard let self, self.isOpen, self.panelGeneration == generation else { return }
                self.now = Date()
                // Throttled per id inside the store: each row is asked
                // about at most every `SessionUsageStore.freshFor`.
                self.refreshSessionUsage()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        clock = timer
        refreshSessionUsage()
        Task { [weak self] in await self?.providerList.refresh() }
        Task { [weak self] in await self?.refreshFocusChoices() }
    }

    /// Reads model/tokens/cost/context for the local rows on screen.
    func refreshSessionUsage(force: Bool = false) {
        guard core.isLive else { return }
        sessionUsage.refresh(ids: core.sessions.filter { !$0.isRemote }.map(\.id), force: force)
    }

    func panelDidClose() {
        panelGeneration &+= 1
        isOpen = false
        animationsArmed = false
        selectedID = nil
        selectionByKeyboard = false
        navigatingControls = false
        findQuery = ""
        clock?.invalidate()
        clock = nil
    }

    // MARK: Derived: layout

    /// Count the panel's groups and expanded members, rather than worker sessions twice.
    var layoutContent: PanelLayout.Content {
        let agents = currentPanelAgents + (earlierExpanded ? earlierPanelAgents : [])
        let members = agents.filter { expandedAgentGroups.contains($0.id) }.reduce(0) { $0 + $1.displayMembers.count }
        let providers = editingProviders ? panelEditProviders.count : panelUsage.count
        return PanelLayout.Content(asks: askCardCount, sessions: agents.count + members, hasWhyRow: false,
                                   usageProviders: providers, hasHiddenFooter: hiddenCount > 0 || !earlierPanelAgents.isEmpty,
                                   expandedAsks: expandedAskCount)
    }

    /// `state.hidden_count`: sessions the daemon keeps out of `sessions`
    /// because they were acknowledged, which `list_history` still has.
    var hiddenCount: Int { isLive ? core.hiddenSessionCount : 0 }

    var hiddenFooterText: String {
        hiddenCount == 1 ? "1 earlier in History" : "\(hiddenCount) earlier in History"
    }

    /// The panel's geometry for the current content and screen, computed
    /// (never measured) so the window can be sized before it is shown.
    var layout: PanelLayout {
        let composition = PanelComposition(store: self)
        var value = PanelLayout.compute(content: layoutContent, screenHeight: screenHeight)
        value.sessionsHeight = Double(composition.agentsHeight)
        value.totalHeight = Double(composition.totalHeight)
        return value
    }

    func layoutDidChange(_ layout: PanelLayout) {
        guard isOpen else { return }
        onLayoutChange?(layout)
    }

    // MARK: Derived: header

    var isLive: Bool { core.isLive }

    /// The supervised core gave up restarting; the header offers Restart.
    var coreCrashed: Bool {
        switch supervisorState {
        case .crashed, .externalDaemon: return true
        default: return false
        }
    }

    /// The one offline notice, when the background service is stopped and not
    /// merely coming up. Every offline state offers the restart.
    var offlineNotice: MonitorWords.OfflineNotice? {
        let hasState = core.state != nil
        let startup = core.supervisedStartup
        guard !core.isLive, MonitorWords.isOffline(core.connection, supervisor: supervisorState,
                                                   hasState: hasState, startup: startup) else { return nil }
        return MonitorWords.offlineNotice(core.connection, supervisor: supervisorState,
                                          hasState: hasState, startup: startup)
    }

    var coreCrashDetail: String {
        if case .externalDaemon = supervisorState { return MonitorWords.externalDaemon }
        if case .crashed(let failures) = supervisorState { return MonitorWords.crashed(failures: failures) }
        return MonitorWords.crashed(failures: 1)
    }

    var connectionDot: ConnectionDot {
        if core.isLive { return .live }
        if core.stateRejected != nil { return .fileFeeds }
        if case .connecting = core.connection { return .connecting }
        if case .connected = core.connection { return .connecting }
        return .fileFeeds
    }

    /// True for the first couple of connection attempts, when the daemon
    /// may still be launching; after that the honest word is "not connected".
    var coreMayBeStarting: Bool {
        if case .connecting(let attempt) = core.connection { return attempt <= 2 }
        return false
    }

    /// The panel banner's title while the background service is not live, in the
    /// shared monitor words.
    var connectionTitle: String {
        if case .backingOff = supervisorState { return MonitorWords.reconnecting }
        // Connected, with an update that cannot be read, is not "Connected".
        if core.connection == .connected, core.stateRejected != nil { return core.serviceHeadline }
        return MonitorWords.connection(core.connection, hasState: core.state != nil,
                                       supervisor: supervisorState, startup: core.supervisedStartup)
    }

    /// The connection in a plain sentence, for the banner's detail, the
    /// dot's tooltip and the Agents card. The client's raw reason stays in
    /// the log and Diagnostics.
    var connectionDescription: String {
        if case .backingOff(let failures, let delay) = supervisorState {
            return MonitorWords.restarting(failures: failures, delay: delay)
        }
        if coreCrashed { return coreCrashDetail }
        if core.supervisedStartup == .waitingLonger { return "Startup is taking longer than usual." }
        if core.stateRejected != nil {
            return "Connected, but the background service's last update could not be read. Showing the file feeds until a good one arrives."
        }
        if case .running = supervisorState, connectionTitle == MonitorWords.starting {
            return "Waiting for the first update."
        }
        switch core.connection {
        case .connected where core.state != nil:
            if let stale = staleUpdateText { return "\(MonitorWords.connected), quiet: \(stale)" }
            return MonitorWords.connected
        case .connected: return MonitorWords.waiting
        case .connecting:
            return connectionTitle == MonitorWords.starting
                ? "The app is starting the background service." : "The connection dropped. JR-Bar is reconnecting."
        case .disconnected(let reason): return MonitorWords.reason(reason)
        case .idle: return MonitorWords.sentence
        }
    }

    /// The reference clock for frame-age questions: `now` while the panel
    /// is open so its one-second clock keeps the disclosure current on its
    /// own (a wedged daemon sends nothing that would flip it); the real
    /// wall clock when closed, where a `now` frozen at close time would
    /// understate the age in the status menu.
    private var stalenessReference: Date { isOpen ? now : Date() }

    /// Age of the `state` frame the panel is drawing, nil before the first one.
    var stateAge: TimeInterval? { core.stateAge(at: stalenessReference) }

    /// Connected but the frame on screen is older than
    /// `CoreModel.stateStaleAfter`. The daemon dedupes unchanged frames,
    /// so quiet happens on a healthy monitor too — this is disclosed, never
    /// treated as a disconnect: `isLive` stays true and the dot stays green.
    var stateIsStale: Bool { core.isLive && core.stateIsStale(at: stalenessReference) }

    /// "last update 3m ago" while the live frame is stale, else nil.
    var staleUpdateText: String? {
        guard stateIsStale, let age = stateAge else { return nil }
        let reference = stalenessReference
        let text = Self.elapsed(since: reference.addingTimeInterval(-age), now: reference) ?? "\(Int(age))s"
        return "last update \(text) ago"
    }

    /// "Monitor is quiet — last update 3m ago": the one-line disclosure
    /// that takes the header's count slot and the empty state's detail
    /// while the frame on screen is old.
    var staleDetail: String? { staleUpdateText.map { "Background service is quiet: \($0)" } }

    var aggregate: AgentAggregateState {
        if core.isLive, let state = core.state { return AgentAggregateState.from(state: state, now: providerClock()) }
        return fallbackState
    }

    var headerWord: String { aggregate.label }

    /// Counts beside the Agents title, from the daemon's aggregate.
    var headerCounts: String {
        if core.stateRejected != nil { return Self.stateRejectedDetail }
        guard core.isLive, let state = core.state else { return fallbackDetail }
        if state.rosterIsStale { return Self.stateRejectedDetail }
        // Past `stateStaleAfter` these counts are the last frame's, not
        // now's — the disclosure takes the line rather than present a
        // stale frame as current.
        if let stale = staleDetail { return stale }
        let aggregate = state.aggregate
        var parts: [String] = []
        if aggregate.active > 0 { parts.append("\(aggregate.active) working") }
        if aggregate.needsYou > 0 { parts.append("\(aggregate.needsYou) asking") }
        if aggregate.ready > 0 { parts.append("\(aggregate.ready) done") }
        if aggregate.failed > 0 { parts.append("\(aggregate.failed) failed") }
        if parts.isEmpty {
            let total = state.mainSessions.count
            return total == 0 ? "No agents running" : (total == 1 ? "1 agent, quiet" : "\(total) agents, quiet")
        }
        return Self.countLine(parts: parts, headerWord: SurfaceWords.agents, total: state.mainSessions.count)
    }

    /// What the header and the status item's tooltip say while the background service's
    /// newest update could not be read.
    nonisolated static let stateRejectedDetail = "Can't read the background service's last update"

    /// The count parts beside the header word, the word said once: a lone
    /// "2 working" under "Working" reads "2 sessions" when those are all
    /// the sessions listed, and "2 of 3 sessions" beside an idle or ended
    /// one, since the word already says what they are doing. The number
    /// never reads as the whole list when it is not.
    nonisolated static func countLine(parts: [String], headerWord: String, total: Int) -> String {
        guard parts.count == 1, let part = parts.first, let space = part.firstIndex(of: " "),
              let count = Int(part[..<space]) else { return parts.joined(separator: " · ") }
        // "2 need you" is the plural of the header's "Needs you".
        func word(_ text: some StringProtocol) -> String {
            text.lowercased().replacingOccurrences(of: "needs you", with: "need you")
        }
        guard word(part[part.index(after: space)...]) == word(headerWord) else { return part }
        // More than the list holds (two asks on one session) is not a
        // count of sessions: the daemon's own words stand.
        if count > total { return part }
        if count < total { return "\(count) of \(total) sessions" }
        return count == 1 ? "1 session" : "\(count) sessions"
    }

    // MARK: Derived: sessions

    /// The daemon's settings document, for provider colour overrides.
    var settingsDocument: SettingsDocument? {
        core.settings.map { SettingsDocument($0.document) }
    }

    /// Read each input even on a cache hit, so observers stay subscribed.
    /// Clock, health and quota updates do not change session rows.
    private struct RowsInputs: Equatable {
        let live: Bool
        let sessionRevision: UInt64
        let asks: [CoreAsk]
        let staleAsks: [CoreAsk]
        let settings: CoreSettings?
        let usage: [String: SessionUsage]

    }

    private struct RowMemo {
        let session: CoreSession
        let pinnedAsk: CoreAsk?
        let row: SessionRow
    }

    /// One computation of `rows` and the cuts the panel takes of it, kept
    /// until an input changes. A class, so filling a cut lazily is not a
    /// change the store's observers hear.
    private final class RowsMemo {
        let inputs: RowsInputs
        let rows: [SessionRow]
        let byID: [String: RowMemo]
        lazy var askRows: [SessionRow] = rows.filter { $0.ask != nil }
        /// The find query's cut: the rows it keeps, split for the list.
        var cut: RowCut?

        init(inputs: RowsInputs, rows: [SessionRow], byID: [String: RowMemo]) {
            self.inputs = inputs
            self.rows = rows
            self.byID = byID
        }
    }

    /// The rows the panel draws for one find query.
    private struct RowCut {
        let query: String
        let visible: [SessionRow]
        let asks: [SessionRow]
        let plain: [SessionRow]
        let ids: [String]
    }

    @ObservationIgnored private var rowsMemo: RowsMemo?
    @ObservationIgnored private var workingProviderCarousel = NotchProviderCarousel()
    @ObservationIgnored var compactAwakeCarousel = NotchProviderCarousel(interval: 6)
    var compactAwakeEligible = false
    @ObservationIgnored private var lastWorkingDiagnostic: String?
    private var workingProvider: String?
    @ObservationIgnored private var workingFocusSession: String?
    @ObservationIgnored var providerClock: @MainActor () -> Double = { Date().timeIntervalSince1970 }
    /// How many times `rows` was built — a test hook proving the memo
    /// holds across reads and lets go on an input change.
    @ObservationIgnored private(set) var rowsComputations = 0
    @ObservationIgnored private(set) var rowProjections = 0
    var retainedRowProjections: Int { rowsMemo?.byID.count ?? 0 }
    func discardRowProjections() {
        rowsMemo = nil
        panelAgentsMemo = nil
    }
    #if DEBUG
    @ObservationIgnored var onPanelBody: (() -> Void)?
    #endif

    private var currentRows: RowsMemo {
        let sessions = core.allSessions
        let inputs = RowsInputs(live: core.isLive, sessionRevision: core.sessionRevision,
                                asks: core.asks, staleAsks: core.staleAsks,
                                settings: core.settings, usage: sessionUsage.usage)
        if let memo = rowsMemo, memo.inputs == inputs { return memo }
        let memo = buildRows(inputs, sessions: sessions)
        rowsComputations += 1
        rowsMemo = memo
        return memo
    }

    /// Asks first, then waiting, failed, working, done, ended, idle. Among
    /// asks the longest-unanswered leads — `openedAt` ascending — so the
    /// ask that has been waiting longest is never buried under newer ones;
    /// an undated ask sorts last among them. Other ties: most recent first.
    /// Built once per change of the sessions, asks, settings, the
    /// sessions' usage or liveness, however often it is read.
    var rows: [SessionRow] { currentRows.rows }

    /// The listed sessions supply the status item's snoozes and elapsed
    /// deadlines. Orphan asks have their own timestamps and no snooze.
    var statusSessions: [CoreSession] {
        guard core.isLive, core.aggregate != nil else { return [] }
        return core.sessions + CoreState.askingWorkers(in: core.allSessions, asks: core.asks)
    }

    func statusElapsedSince(in sessions: [CoreSession], iconStyle: StatusIconStyle?) -> [Double] {
        let starts = sessions.compactMap(\.since)
        guard iconStyle == .agents, core.isLive, !core.asks.isEmpty else { return starts }
        let orphanStarts = core.state?.orphanAsks.compactMap(\.openedAt) ?? []
        return starts + orphanStarts
    }

    private func buildRows(_ inputs: RowsInputs, sessions: [CoreSession]) -> RowsMemo {
        guard inputs.live else { return RowsMemo(inputs: inputs, rows: [], byID: [:]) }
        let state = CoreState(sessions: sessions, asks: inputs.asks + inputs.staleAsks)
        let document = inputs.settings.map { SettingsDocument($0.document) }
        let pinned = Dictionary(inputs.asks.compactMap { ask in ask.session.map { ($0, ask) } }, uniquingKeysWith: { first, _ in first })
        // A provider's style is one lookup per provider per build — the
        // document's `agent_colors` path walk used to run once per row.
        var styles: [String: ProviderStyle] = [:]
        func style(for provider: String) -> ProviderStyle {
            let key = provider.lowercased()
            if let known = styles[key] { return known }
            let made = ProviderStyle.style(for: provider, document: document)
            styles[key] = made
            return made
        }
        // An ask whose session the daemon no longer lists still needs an
        // answer: it is counted in the header and it is what the light is
        // about, so it gets a row of its own rather than disappearing.
        // One row per session, the oldest ask first: a row's id is its
        // session, and two rows with one id are one row to the list.
        let orphanAsks = state.orphanAsks.sorted { TimestampOrder.oldest($0.openedAt, $1.openedAt) }
        let orphans = orphanAsks.map {
            SessionRow(orphanAsk: $0, document: document,
                       style: style(for: SessionRow.orphanProvider(of: $0)), stale: !inputs.staleAsks.isEmpty)
        }.firstRows(by: \.id)
        // A sub-agent's ask, published only while sub-agent asks are on and
        // counted in the header like any other, gets a row of its own: its
        // own session, carrying the same Approve and Deny as a main
        // session's. Its card is keyed on that session id, as every card is,
        // so it cannot share its parent's row (which may hold an ask of its
        // own). With the setting off no worker ask is published and none of
        // these rows exist.
        let listed = (state.mainSessions + state.askingWorkers).firstRows(by: \.id)
        let previous = rowsMemo?.inputs.settings == inputs.settings ? rowsMemo?.byID : nil
        var byID: [String: RowMemo] = [:]
        let built: [SessionRow] = listed.map { session in
            let ask = pinned[session.id]
            let usage = inputs.usage[session.id]
            if let cached = previous?[session.id], cached.session == session,
               cached.pinnedAsk == ask, cached.row.usage == usage {
                byID[session.id] = cached
                return cached.row
            }
            var row = SessionRow(session: session, pinnedAsk: ask,
                                 document: document, style: style(for: session.provider))
            row.usage = usage
            byID[session.id] = RowMemo(session: session, pinnedAsk: ask, row: row)
            rowProjections += 1
            return row
        }
        let rows = (built + orphans).firstRows(by: \.id)
        func rank(_ row: SessionRow) -> Int {
            if let ask = row.ask { return ask.isQuieted ? 1 : 0 }
            return row.activity.sortRank + 1
        }
        /// An ask's age: `openedAt` when the daemon sent one, the row's
        /// `since` otherwise, and the far future when neither exists so an
        /// undated ask does not pretend to be the oldest.
        func askAge(_ row: SessionRow) -> Double? {
            if let openedAt = row.ask?.openedAt, openedAt.isFinite { return openedAt }
            return row.since?.timeIntervalSince1970
        }
        let sorted = rows.sorted { a, b in
            let ra = rank(a), rb = rank(b)
            if ra != rb { return ra < rb }
            if ra <= 1 { return TimestampOrder.oldest(askAge(a), askAge(b)) }
            return TimestampOrder.newest(a.since?.timeIntervalSince1970, b.since?.timeIntervalSince1970)
        }
        return RowsMemo(inputs: inputs, rows: sorted, byID: byID)
    }

    /// The row the Screen Bar names — a live ask first, then a failure,
    /// then whoever is working, then an unseen completion. The tooltip's
    /// words and the wing slot's tint read the same pick so they never
    /// disagree about who is on top.
    private var focusPick: SessionRow? {
        focusPick(at: providerClock())
    }

    private func focusPick(at now: Double) -> SessionRow? {
        rows.first { $0.ask?.isQuieted == false }
            ?? rows.first { $0.activity == .failed && core.state?.session(withID: $0.id)?.signalsFailure(at: now) == true }
            ?? workingFocus(at: now)
            ?? rows.first { $0.activity == .done }
    }

    private var manualWorkingFocus: SessionRow? {
        guard isOpen, let selectedID else { return nil }
        return rows.first { $0.id == selectedID && $0.activity == .working }
    }

    private func workingFocus(at now: Double) -> SessionRow? {
        let working = rows.filter { $0.activity == .working }
        let provider = workingProviderCarousel.update(working.map { $0.style.id }, now: now)
        if workingProvider != provider { workingProvider = provider }
        if ScreenBarInteraction.diagnosticsEnabled {
            let candidates = Set(working.map { ScreenBarInteraction.diagnosticProvider($0.style.id) }).sorted()
            let selected = ScreenBarInteraction.diagnosticProvider(provider)
            let next = workingProviderCarousel.nextChange.map { String($0) } ?? "none"
            let message = "wings pick providers=\(candidates.joined(separator: ",")) selected=\(selected) manual=\(manualWorkingFocus != nil) next=\(next)"
            if message != lastWorkingDiagnostic {
                lastWorkingDiagnostic = message
                ScreenBarInteraction.diag(message)
            }
        }
        if let manual = manualWorkingFocus { return manual }
        guard let provider = workingProvider else {
            workingFocusSession = nil
            return nil
        }
        let candidates = working.filter { $0.style.id == provider }
        let pick = candidates.first { $0.id == workingFocusSession }
            ?? candidates.sorted { a, b in
                if a.isRemote != b.isRemote { return !a.isRemote }
                return a.id < b.id
            }.first
        workingFocusSession = pick?.id
        return pick
    }

    /// What the Screen Bar's tooltip names: a live ask first, then a failure,
    /// then whoever is working, then an unseen completion; with nothing live
    /// the aggregate word. The click target is stricter: an ask's session or
    /// the working one, else nothing.
    var screenBarFocus: ScreenBarFocus {
        let rows = rows
        let pick = focusPick
        // The click opens a local terminal; a mirrored remote row has none,
        // so it can be the focus's subject but never its target.
        let clickable: SessionRow?
        if let ask = rows.first(where: { $0.ask != nil && !$0.isRemote }) {
            clickable = ask
        } else if let pick, pick.activity == .working {
            clickable = pick.isRemote ? nil : pick
        } else {
            clickable = rows.first { $0.activity == .working && !$0.isRemote }
        }
        if let pick {
            let word = pick.ask?.isQuieted == false ? "Needs you" : pick.activity.word
            return ScreenBarFocus(style: pick.style, label: pick.label, word: word,
                                  clickSession: clickable?.id, focusSession: pick.id,
                                  explanation: lightExplanation?.reason)
        }
        let word = core.isLive ? aggregate.label : (fallbackState == .idle ? "Idle" : fallbackState.label)
        return ScreenBarFocus(style: nil, label: "JR-Bar", word: word, clickSession: nil,
                              explanation: lightExplanation?.reason)
    }

    /// The wing slots' content (`screen_bar_notch_wings`). Left is the
    /// activity slot: the top-priority session's provider tile and state
    /// word, with the open-ask count when there is more than one. Right is
    /// the ambient slot: the headline usage meter — the first provider
    /// window the daemon sent, the same pick the notch card makes. A
    /// side with nothing to say is nil and collapses rather than holding
    /// space open beside the notch.
    var screenBarWings: ScreenBarWings {
        var left: ScreenBarWingSlot? = focusPick.map {
            Self.activitySlot(for: $0, askCount: askRows.filter { $0.ask?.isQuieted == false }.count, now: Date().timeIntervalSince1970,
                              finalSeconds: escalationFinalSeconds)
        }
        // The media wing — Alcove's grammar: album art on the left
        // ear, the live equalizer on the right. The activity slot owns
        // the left while a session runs, so media takes the left only
        // in the quiet and otherwise spills to an unmetered right.
        let mediaArt: ScreenBarWingSlot? = media?.playing == true && media?.artworkData != nil
            ? ScreenBarWingSlot(text: media?.displayLine ?? "Playing",
                                artwork: media?.artworkData.map(ScreenBarWingSlot.Artwork.init))
            : nil
        let mediaViz: ScreenBarWingSlot? = media?.playing == true
            ? ScreenBarWingSlot(text: media?.displayLine ?? "Playing", visualizer: true)
            : nil
        var mediaTookLeft = false
        if left == nil, let mediaLeft = mediaArt ?? mediaViz {
            left = mediaLeft
            mediaTookLeft = true
        }
        let right = NotchIsland.meters(core.state?.usage).first
            .map { meter in
                ScreenBarWingSlot(text: Self.meterWingText(meter, now: Date()), provider: meter.provider,
                                  meter: meter.percent.map { min(1, max(0, $0 / 100)) },
                                  tone: meter.incident ? .attention : .neutral)
            } ?? (mediaTookLeft && mediaArt == nil ? nil : mediaViz)
        return ScreenBarWings(left: left, right: right)
    }

    /// The meter ear's words: the percent, then the reset countdown (a
    /// broken source's fix once the reset is past) and a live vendor
    /// incident — the peek and VoiceOver get the detail the 16 pt ring
    /// cannot spell out.
    nonisolated static func meterWingText(_ meter: NotchIslandMeter, now: Date) -> String {
        var text = meter.percentText
        if let countdown = Self.countdown(to: meter.resetsAt, now: now, fix: meter.fix) { text += " · \(countdown)" }
        // The last good reading stays on the ear, marked. Past its reset the
        // countdown's own words ("Reconnect Claude", "waiting for a new
        // reading") already say the figure is old.
        let resetPassed = meter.resetsAt.map { Self.resetHasPassed($0, now: now) } ?? false
        if meter.stale, !resetPassed { text += " · stale" }
        if meter.incident { text += " · incident" }
        return text
    }

    /// The left ear's activity slot for the focus pick: its provider's
    /// mark and state word, the open-ask count when there is more than
    /// one. An ask's mark rings with its age — the ring fills toward the
    /// escalation's final stage, so how long an agent has waited reads
    /// without a word; the peek's text says minutes only, so a ticking
    /// clock never re-lays the ears.
    static func activitySlot(for pick: SessionRow, askCount: Int, now: Double,
                             finalSeconds: Double) -> ScreenBarWingSlot {
        let ask = pick.ask?.isQuieted == true ? nil : pick.ask
        let activity: SessionActivity = pick.ask?.isQuieted == true && pick.activity == .waiting ? .idle : pick.activity
        var text = ask != nil ? "Needs you" : activity.word
        if ask != nil, askCount > 1 { text += " ·\(askCount)" }
        let opened = ask.flatMap { $0.openedAt ?? pick.since?.timeIntervalSince1970 }
        if let opened, let waited = askWaitWords(opened: opened, now: now) { text += " · \(waited)" }
        var slot = ScreenBarWingSlot(
            text: text, provider: pick.style.id,
            meter: opened.map { askAgeFraction(opened: $0, now: now, finalSeconds: finalSeconds) },
            tone: activity == .failed ? .alert
                : ask != nil || activity == .waiting ? .attention
                : .neutral)
        slot.workingActivity = activity == .working && ask == nil
        return slot
    }

    /// When an unanswered ask reaches the escalation's last stage
    /// (Settings › Alerts & Sounds, 300 s by default) — where the ask-age
    /// ring closes.
    var escalationFinalSeconds: Double {
        let configured = settingsDocument?.double("escalation_final_seconds") ?? 300
        return configured > 0 ? configured : 300
    }

    /// When the focus pick's ask opened — the moment the left ear's ring
    /// counts from; nil while the focus has no open ask.
    var focusAskOpened: Double? {
        focusPick.flatMap { pick in pick.ask.flatMap { $0.openedAt ?? pick.since?.timeIntervalSince1970 } }
    }

    /// The epoch at which the left ear next changes on its own, for the
    /// delegate's one-shot re-push: the daemon sends no frame while only
    /// the clock moves, so without it the ring would wait for unrelated
    /// activity. Working providers use the same wake for their next turn;
    /// one provider needs no wake.
    func nextAskAgeTick(now suppliedNow: Double? = nil, includeEarMarks: Bool = true) -> Double? {
        let now = suppliedNow ?? providerClock()
        // Use the captured clock for both selection and scheduling. A later
        // focus read followed by this earlier time would reset the carousel.
        let pick = focusPick(at: now)
        let opened = pick.flatMap { row in row.ask.flatMap { $0.openedAt ?? row.since?.timeIntervalSince1970 } }
        let holdUntil = pick?.ask.flatMap { $0.isHeldForDecision ? $0.decision?.holdUntil : nil }
        let askTick = Self.nextAskAgeTick(opened: opened, now: now, finalSeconds: escalationFinalSeconds,
                                        holdUntil: holdUntil)
        if includeEarMarks { _ = screenBarEarMarks(at: now) }
        let awakeTick = includeEarMarks ? compactAwakeCarousel.nextChange : nil
        let failureTick = nextFailureTick(now: now)
        guard rows.allSatisfy({ $0.ask?.isQuieted != false }), failureTick == nil, manualWorkingFocus == nil else {
            return [askTick, awakeTick, failureTick].compactMap { $0 }.min()
        }
        return [askTick, awakeTick, workingProviderCarousel.nextChange].compactMap { $0 }.min()
    }

    func nextFailureTick(now suppliedNow: Double? = nil) -> Double? {
        guard core.isLive else { return nil }
        let now = suppliedNow ?? providerClock()
        return core.sessions.lazy.filter { $0.signalsFailure(at: now) }
            .compactMap { $0.failureSignalUntil ?? ($0.updatedAt ?? $0.since).map { $0 + 5 } }.min()
    }

    /// When the hook's hold on the focus pick's ask lapses — a moment the
    /// ask's verbs change with no daemon frame to mark it.
    var focusAskHoldUntil: Double? {
        focusPick?.ask.flatMap { $0.isHeldForDecision ? $0.decision?.holdUntil : nil }
    }

    /// The next boundary the ear shows: the ring's next twelfth of
    /// `finalSeconds` while it is filling, the wait's next whole minute
    /// (the peek's "· N min"), or the hold's lapse, whichever comes
    /// first. The words keep counting past an hour, so a full ring still
    /// ticks once a minute; nil only when there is no ask to count.
    nonisolated static func nextAskAgeTick(opened: Double?, now: Double, finalSeconds: Double,
                                           holdUntil: Double? = nil) -> Double? {
        guard let opened else { return nil }
        let waited = max(0, now - opened)
        let minute = opened + ((waited / 60).rounded(.down) + 1) * 60
        var next = minute
        if finalSeconds > 0, waited < finalSeconds {
            // The same arithmetic `askAgeFraction` steps on, so the tick
            // lands on the twelfth that changes the fill.
            next = min(next, opened + ((waited / finalSeconds * 12).rounded(.down) + 1) * finalSeconds / 12)
        }
        if let holdUntil, holdUntil > now { next = min(next, holdUntil) }
        return next
    }

    /// The ask-age ring's fill: the share of the way to the final stage,
    /// in twelfths — a step every 25 s at the default, so the ear moves
    /// visibly without re-laying on every lighting frame. Full from the
    /// final stage on. The delegate re-pushes the wings at each step
    /// (`nextAskAgeTick`), since no daemon frame marks one.
    nonisolated static func askAgeFraction(opened: Double, now: Double, finalSeconds: Double) -> Double {
        guard finalSeconds > 0 else { return 1 }
        let share = max(0, now - opened) / finalSeconds
        return min(1, (share * 12).rounded(.down) / 12)
    }

    nonisolated static func askWaitWords(opened: Double, now: Double) -> String? {
        let minutes = Int(saturating: max(0, now - opened) / 60)
        guard minutes >= 1 else { return nil }
        return UsageTime.duration(Double(minutes) * 60)
    }

    // MARK: The awake hold

    /// The daemon's hold on sleep, as the footer's mark says it — why
    /// the Mac is awake and when it lets go; nil while nothing holds it.
    var awakeHold: (symbol: String, text: String)? {
        Self.awakeHold(power: isLive ? core.state?.power : nil,
                       working: rows.filter { $0.activity == .working && !$0.isRemote }.count)
    }

    /// The cup's steam: full while the hold has no end or more than half
    /// left, thinning as a countdown runs out (`KeepAwakeSteam`).
    var awakeSteam: KeepAwakeSteam {
        KeepAwakeReading(power: isLive ? core.state?.power : nil).steam(now: now)
    }

    /// Amphetamine's lesson: the hold is state worth a glance. A closed
    /// lid held open outranks the plain keep-awake, since it is the one
    /// that keeps a shut laptop running. It counts only while the lid
    /// really is shut, as on the Screen Bar: with the lid open the hold
    /// is only armed, and the cup tells the truth.
    nonisolated static func awakeHold(power: CorePower?, working: Int) -> (symbol: String, text: String)? {
        guard let power else { return nil }
        let agents = working == 1 ? "1 agent works" : "\(working) agents work"
        // The runway, the charger and the last release ride in the
        // mark's tooltip, a line each.
        let facts = KeepAwakeReading(power: power).facts()
        func told(_ text: String) -> String { ([text] + facts).joined(separator: "\n") }
        if let lid = power.closedLid, lid.holding == true, lid.lidClosed == true {
            return ("laptopcomputer", told(working > 0
                ? "Running with the lid closed while \(agents); it sleeps once they stop"
                : "Running with the lid closed; it sleeps once the agents stop"))
        }
        guard power.keepAwake == true else { return nil }
        // A run the battery will not outlast wears the battery, not the cup.
        let symbol = power.battery?.runway?.short == true ? "battery.25percent" : "cup.and.saucer.fill"
        return (symbol, told(working > 0
            ? "Keeping this Mac awake while \(agents); it lets go a few minutes after they stop"
            : "Keeping this Mac awake; it lets go a few minutes after the agents stop"))
    }

    var askRows: [SessionRow] { currentRows.askRows }

    // MARK: Notify when done

    /// Sessions the user asked to hear about when they end — one banner
    /// each, the long refactor pinging without turning completion banners
    /// on for every run and sub-agent. In memory: a watch is for this run
    /// of this session, and it is spent when it fires.
    private(set) var doneWatches: Set<String> = []

    func isWatchedForDone(_ row: SessionRow) -> Bool { doneWatches.contains(row.id) }

    // MARK: Reaching a peer

    /// The host a remote row's machine answers on (`state.peers`), for
    /// "Open Screen Sharing to …"; nil when the peer never named one.
    func screenSharingHost(for row: SessionRow) -> String? {
        guard row.isRemote, let machine = row.remoteMachine else { return nil }
        let peer = core.state?.peers?.first { $0.machine == machine }
        return Self.screenSharingHost(peerHost: peer?.host, machine: machine)
    }

    /// The peer's published host (its Tailscale name), else the machine
    /// name itself when it is a plausible host name; never a string with
    /// characters a `vnc://` URL would have to smuggle.
    nonisolated static func screenSharingHost(peerHost: String?, machine: String) -> String? {
        let allowed = CharacterSet.alphanumerics.union(CharacterSet(charactersIn: ".-_"))
        for candidate in [peerHost, machine] {
            guard let text = candidate?.trimmingCharacters(in: .whitespaces), !text.isEmpty,
                  text.unicodeScalars.allSatisfy(allowed.contains) else { continue }
            return text
        }
        return nil
    }

    /// Screen Sharing to the peer: macOS's own client asks for the
    /// credentials; JR-Bar sends nothing and runs nothing there.
    func openScreenSharing(host: String) {
        guard let url = URL(string: "vnc://\(host)") else { return }
        DesktopServices.automatic.open(url)
        onClose?()
    }

    func toggleDoneWatch(_ row: SessionRow) {
        guard !row.isRemote else { return }
        if doneWatches.remove(row.id) == nil {
            doneWatches.insert(row.id)
            show(toast: "Will tell you when \(row.label) is done", kind: .confirmation)
        } else {
            show(toast: "Won't ping for \(row.label)", kind: .confirmation)
        }
    }

    /// A run-ending event for a watched session spends the watch; true
    /// means the caller should make sure a banner lands.
    func consumeDoneWatch(for event: CoreEvent) -> Bool {
        guard AgentAlertRules.doneKinds.contains(event.kind), let session = event.session else { return false }
        return doneWatches.remove(session) != nil
    }

    // MARK: Type to find

    /// What the user typed while the panel was open — Raycast's defining
    /// gesture: start typing and the list narrows. Only the panel's own
    /// list narrows; the Screen Bar, the icon and the header counts keep
    /// reading every row.
    private(set) var findQuery = ""

    /// The rows the panel draws: every row, or the ones the query finds.
    var visibleRows: [SessionRow] { currentCut.visible }
    var visibleAskRows: [SessionRow] { currentCut.asks }
    var visiblePlainRows: [SessionRow] { currentCut.plain }
    /// The drawn rows' ids, in order — what the list animates on.
    var visibleRowIDs: [String] { currentCut.ids }

    /// The query's cut of the current rows, taken once per rows change or
    /// query change and shared by every read in between.
    private var currentCut: RowCut {
        let memo = currentRows
        let query = trimmedFindQuery
        if let cut = memo.cut, cut.query == query { return cut }
        let visible = query.isEmpty ? memo.rows : memo.rows.filter { $0.matches(query) }
        let cut = RowCut(query: query, visible: visible,
                         asks: visible.filter { $0.ask != nil },
                         plain: visible.filter { $0.ask == nil },
                         ids: visible.map(\.id))
        memo.cut = cut
        return cut
    }

    /// Typing lands here: the query grows, and the first match becomes the
    /// keyboard selection so Return opens it straight away.
    func find(_ query: String) {
        findQuery = String(query.prefix(64))
        selectionByKeyboard = true
        selectedID = panelSelectableRows.first?.id
    }

    func appendFind(_ text: String) { find(findQuery + text) }

    /// ⌫ takes one character back; true when there was one to take.
    @discardableResult
    func deleteFindCharacter() -> Bool {
        guard !findQuery.isEmpty else { return false }
        find(String(findQuery.dropLast()))
        if findQuery.isEmpty { selectedID = nil }
        return true
    }

    /// Esc clears a query before it closes the panel.
    @discardableResult
    func clearFind() -> Bool {
        guard !findQuery.isEmpty else { return false }
        findQuery = ""
        selectedID = nil
        selectionByKeyboard = false
        navigatingControls = false
        return true
    }

    /// A key the find field takes: printable, no ⌘/⌃/⌥, and not a space
    /// opening a query (space alone is nothing to find).
    nonisolated static func isFindCharacter(_ text: String?, query: String) -> Bool {
        guard let text, text.count == 1, let scalar = text.unicodeScalars.first else { return false }
        if scalar == " " { return !query.isEmpty }
        return CharacterSet.alphanumerics.union(.punctuationCharacters).union(.symbols).contains(scalar)
    }
    /// What "Clear finished" acknowledges: finished runs, ended ones and
    /// anything the daemon has marked stale — the same rows
    /// `clear_completed {sessions: "all"}` clears daemon-side.
    var completedCount: Int { rows.filter { $0.activity.isClearable || $0.stale }.count }

    // MARK: Derived: quiet

    /// `state.focus` while a quiet is in effect; nil when the daemon says
    /// `"off"` (or sends nothing). The footer's label and the header's
    /// moon both read this, so neither can paint quiet the daemon denies.
    struct Quiet: Equatable {
        var mode: String
        /// `override` (this menu), `schedule`, or `focus` (macOS/named).
        var source: String?
        var until: Date?
        var untilFocus: CoreFocus.UntilFocus?
    }

    var quiet: Quiet? {
        guard let focus = core.focus,
              let mode = focus.mode,
              mode != "off", mode != "normal" else { return nil }
        return Quiet(mode: mode, source: focus.source,
                     until: focus.until.map { Date(timeIntervalSince1970: $0) },
                     untilFocus: focus.source == "override" ? focus.untilFocus : nil)
    }

    /// The footer's words: "Paused 52m", "Dimmed 1h" — the countdown
    /// drops its minutes past an hour so the longest case ("Asks only
    /// 23h") still leaves the footer's other buttons room. For a quiet
    /// with no clock on it, just the mode word.
    var quietLabel: String? {
        let stale = core.focusIsStale
        guard let quiet else { return stale ? "Quiet status unavailable" : nil }
        let word = Self.quietWord(quiet.mode)
        if stale { return "\(word) · stale" }
        if let focus = quiet.untilFocus { return Self.untilFocusSentence(word: word, focus) }
        guard let until = quiet.until else { return word }
        return Self.quietLabel(word: word, secondsLeft: until.timeIntervalSince(stalenessReference))
    }

    /// "Quiet until Sleep ends", and what it is still waiting for.
    nonisolated static func untilFocusSentence(word: String, _ focus: CoreFocus.UntilFocus) -> String {
        guard let name = focus.name else {
            return "\(word) until Focus ends" + (focus.started ? "" : ". No Focus is on yet.")
        }
        return "\(word) until \(name) ends" + (focus.started ? "" : ". \(name) hasn't started yet.")
    }

    /// The menu's first lines while quiet is on: what it is doing, and the
    /// latest it can run when a Focus decides the end.
    var quietStatus: [String] {
        guard let quiet else { return [] }
        let word = Self.quietWord(quiet.mode)
        if let focus = quiet.untilFocus {
            let sentence = Self.untilFocusSentence(word: word, focus)
            return [sentence] + (quiet.until.map { ["Ends by \(Self.clockTime($0)) at the latest"] } ?? [])
        }
        let from = quietIsOurs ? "" : quiet.source.map { " from \(Self.quietSourceWord($0))" } ?? ""
        guard let until = quiet.until else { return [word + from] }
        return ["\(word)\(from) until \(Self.clockTime(until))"]
    }

    /// The footer's countdown for a quiet with `secondsLeft` to run. The
    /// last half minute reads "1m", never "0m".
    nonisolated static func quietLabel(word: String, secondsLeft seconds: Double) -> String {
        if seconds <= 0 { return word }
        let minutes = max(1, Int(saturating: (seconds + 30) / 60))
        if minutes < 60 { return "\(word) \(minutes)m" }
        if minutes < 24 * 60 { return "\(word) \((minutes + 30) / 60)h" }
        return "\(word) \((minutes + 12 * 60) / (24 * 60))d"
    }

    /// The quiet can be ended from here only when this menu put it there;
    /// a schedule's or macOS Focus's quiet is not ours to cancel, and a
    /// button that silently failed would be worse than none.
    var quietIsOurs: Bool { quiet?.source == "override" }

    /// The mode the quiet presets use: `dark`, no sound, banner or light,
    /// unless the person ticked "Keep lights on". The key is new, so a mode
    /// remembered when Quiet kept the lights on is not carried over.
    var quietMode: String = UserDefaults.standard.string(forKey: "quietLights") ?? "dark" {
        didSet { UserDefaults.standard.set(quietMode, forKey: "quietLights") }
    }

    /// The quiet modes the menu and the palette offer, the plain one first.
    nonisolated static let quietModes: [(id: String, label: String)] = [
        ("dark", "Quiet"), ("mute", "Quiet, lights on"),
    ]

    nonisolated static func quietWord(_ mode: String) -> String {
        switch mode {
        case "dark": "Quiet"
        case "mute": "Quiet, lights on"
        case "dim": "Lights dimmed"
        case "asks_only": "Asks only"
        default: "Quiet"
        }
    }

    // MARK: Quiet until a Focus ends

    /// Which Focuses the menu can offer an end for.
    enum FocusChoices: Equatable {
        case unknown
        /// This Mac's own, by the names it gave them.
        case named([CoreFocus.UntilFocus])
        /// JR-Bar was not asked to read names.
        case namesOff
        /// It was, but macOS keeps the files from the background service.
        case namesBlocked
    }
    var focusChoices = FocusChoices.unknown

    func refreshFocusChoices() async {
        guard core.isLive else { return }
        guard settingsDocument?.bool("focus_named_rules_enabled") == true else {
            focusChoices = .namesOff
            return
        }
        guard let reply = try? await core.request("list_focuses", as: FocusRosterReply.self) else { return }
        let focuses = (reply.focuses ?? []).compactMap { focus in
            focus.name.map { CoreFocus.UntilFocus(id: focus.id, name: $0, started: false) }
        }
        focusChoices = reply.available == false || focuses.isEmpty ? .namesBlocked : .named(focuses)
    }

    /// Whether macOS lets JR-Bar see that some Focus is on.
    @ObservationIgnored var focusIsReadable: @MainActor () -> Bool = { PresenceReporter.systemFocus() != nil }

    /// Takes the person to the switch that lets the menu name their Focuses.
    func allowFocusNames() {
        if focusChoices == .namesBlocked {
            SetupModel.openSettingsPane(SetupModel.fullDiskAccessSettingsURL)
        } else {
            openSettings(page: .alerts)
        }
    }

    @discardableResult
    func quietUntilFocusEnds(_ focus: String) -> Task<QuietResult, Never> {
        requestQuiet(mode: quietMode, seconds: 0, untilFocus: focus)
    }

    /// `HH:mm` for "until 08:00" in the toast and the menu's preset label.
    nonisolated static func clockTime(_ date: Date) -> String {
        UsageTime.clock(date.timeIntervalSince1970)
    }

    /// Seconds to the next local 08:00 that is at least an hour away:
    /// what "Until 8:00 tomorrow" means at 06:45 as well as at 23:10.
    /// Shared by the quiet preset and the rows' "Snooze until tomorrow".
    nonisolated static func secondsUntilMorning(from now: Date = Date()) -> Int {
        let calendar = Calendar.current
        let components = DateComponents(hour: 8, minute: 0)
        var target = calendar.nextDate(after: now, matching: components, matchingPolicy: .nextTime)
            ?? now.addingTimeInterval(8 * 3600)
        if target.timeIntervalSince(now) < 3600 {
            target = calendar.nextDate(after: target, matching: components, matchingPolicy: .nextTime)
                ?? target.addingTimeInterval(86400)
        }
        return max(60, Int(target.timeIntervalSince(now)))
    }

    nonisolated static func secondsUntilTomorrowMorning(from now: Date, calendar: Calendar = .current) -> Int {
        let today = calendar.startOfDay(for: now)
        let tomorrow = calendar.date(byAdding: .day, value: 1, to: today) ?? today.addingTimeInterval(86400)
        let target = calendar.date(bySettingHour: 8, minute: 0, second: 0, of: tomorrow) ?? tomorrow
        return max(60, Int(target.timeIntervalSince(now)))
    }

    /// The wall-clock moment "Until 8:00" ends at, so the menu can name
    /// it instead of promising a guess.
    var morningTarget: Date {
        now.addingTimeInterval(TimeInterval(Self.secondsUntilMorning(from: now)))
    }

    /// "Until 08:00" when the target is today, "... tomorrow" when it is
    /// not -- before 07:00 the next 08:00 is this morning, and calling it
    /// tomorrow was a day wrong.
    nonisolated static func morningLabel(verb: String, target: Date) -> String {
        let time = clockTime(target)
        return Calendar.current.isDateInToday(target) ? "\(verb) \(time)" : "\(verb) \(time) tomorrow"
    }

    /// `state.focus.source` in the words the footer help uses.
    nonisolated static func quietSourceWord(_ source: String) -> String {
        switch source {
        case "override": return "this menu"
        case "schedule": return "the schedule"
        case "focus": return "macOS Focus"
        default: return source
        }
    }

    enum QuietResult: Equatable {
        case applied(String)
        case refused(String)
    }

    private(set) var isQuietChanging = false
    @ObservationIgnored var onManualQuietApplied: (@MainActor (Int) -> Void)?

    @discardableResult
    func quietFor(seconds: Int) -> Task<QuietResult, Never> {
        requestQuiet(mode: quietMode, seconds: seconds)
    }

    @discardableResult
    func endQuiet() -> Task<QuietResult, Never> {
        requestQuiet(mode: quietMode, seconds: 0)
    }

    @discardableResult
    func requestQuiet(mode: String, seconds: Int, untilFocus: String? = nil, feedback: Bool = true,
                      onApplied: (@MainActor (Date?) -> Void)? = nil) -> Task<QuietResult, Never> {
        guard !isQuietChanging else {
            let message = "Quiet is already changing. Try again when it finishes."
            if feedback { show(toast: message) }
            return Task { .refused(message) }
        }
        isQuietChanging = true
        return Task { [weak self] in
            guard let self else { return .refused("JR-Bar is no longer available.") }
            defer { self.isQuietChanging = false }
            let result: QuietResult
            do {
                let reply = try await self.core.quiet(mode: mode, seconds: seconds, indefinite: seconds == -1,
                                                      untilFocus: untilFocus)
                if !reply.ok {
                    let reason = reply.error?.sentence ?? "The background service refused that."
                    result = .refused("Quiet failed: \(reason)")
                } else if untilFocus != nil {
                    if case .object(let focus)? = reply.result?["until_focus"],
                       let id = focus["id"]?.stringValue, let started = focus["started"]?.boolValue {
                        self.onManualQuietApplied?(-1)
                        let chosen = CoreFocus.UntilFocus(id: id, name: focus["name"]?.stringValue, started: started)
                        result = .applied(Self.untilFocusSentence(word: Self.quietWord(mode), chosen))
                    } else {
                        result = .refused("Quiet failed: the background service returned an incomplete result.")
                    }
                } else if seconds == -1, reply.result?["indefinite"] == .bool(true), reply.result?["until"] == .null {
                    self.onManualQuietApplied?(seconds)
                    result = .applied("\(Self.quietWord(mode)) until you turn it off")
                } else if seconds <= 0, reply.result?["until"] == JSONValue.null {
                    if let onApplied { onApplied(nil) }
                    else { self.onManualQuietApplied?(seconds) }
                    result = .applied("Temporary quiet override ended.")
                } else if seconds > 0, case .number(let epoch)? = reply.result?["until"], epoch.isFinite,
                          let appliedMode = reply.result?["mode"]?.stringValue,
                          ["pause", "dim", "mute", "asks_only", "dark"].contains(appliedMode) {
                    let until = Date(timeIntervalSince1970: epoch)
                    if let onApplied { onApplied(until) }
                    else { self.onManualQuietApplied?(seconds) }
                    let message = until <= Date() ? "Quiet ended before confirmation."
                        : "\(Self.quietWord(appliedMode)) until \(Self.clockTime(until))"
                    result = .applied(message)
                } else {
                    result = .refused("Quiet failed: the background service returned an incomplete result.")
                }
            } catch {
                result = .refused("Quiet failed: \(MonitorWords.sentence)")
            }
            if feedback {
                switch result {
                case .applied(let message): self.show(toast: message)
                case .refused(let message): self.show(toast: message, kind: .refusal)
                }
            }
            return result
        }
    }

    // MARK: Derived: why this light

    /// "Amber pulse: Codex sidepulse-core is waiting on you (permission, 45 s)".
    /// The wait counts on `stalenessReference`: the notch card reads this
    /// line with the panel closed, where `now` stopped at the last close.
    var lightExplanation: LightExplanation? {
        guard core.isLive else { return nil }
        let settings = core.settings.map { SettingsDocument($0.document) }
        return LightExplainer.explain(lights: core.lights, state: core.state, settings: settings,
                                      now: stalenessReference)
    }

    func whyHover(_ hovering: Bool, frame: CGRect) {
        onWhyHover?(hovering, frame)
    }

    /// The light's session, through `SessionOpener` like a row's click: a
    /// peer's session is refused locally, and the panel closes only once
    /// the session is in front.
    func openExplainedSession() {
        guard let session = lightExplanation?.session else { return }
        openSession(session)
    }

    // MARK: Derived: usage and devices

    /// Providers that earn a full row: a window with something on it,
    /// from a source that is on and found.
    var usage: [CoreProviderUsage] {
        guard core.isLive else { return [] }
        let visible = core.usage.filter { $0.panelVisible && !Self.foldsIntoQuietRow($0) }
        return providerList.arranged(visible, provider: { $0.id }, surface: .panel)
    }
    /// The providers with nothing to say — every window at 0 %, no window
    /// at all, the source not found or switched off: one trailing row
    /// names them and opens the Usage Center, so they neither vanish
    /// silently nor take a 50 pt row each to say "nothing".
    var quietUsage: [CoreProviderUsage] {
        guard core.isLive else { return [] }
        let quiet = core.usage.filter { $0.panelVisible && Self.foldsIntoQuietRow($0) }
        return providerList.arranged(quiet, provider: { $0.id }, surface: .panel)
    }

    func runUsageAction(_ usage: CoreProviderUsage, action: String? = nil) {
        Task { [weak self] in
            guard let self else { return }
            do {
                if action == "sign_in" {
                    let result = try await self.core.signInProvider(usage.id, instance: usage.instance)
                    self.show(toast: result.message)
                    if let address = result.signInURL, let url = URL(string: address) {
                        DesktopServices.automatic.open(url)
                    }
                } else {
                    self.show(toast: try await self.core.providerAction(usage.id, instance: usage.instance, action: action))
                }
            } catch { self.show(toast: MonitorWords.reason(error), kind: .refusal) }
        }
    }
    var devices: [CoreDevice] { core.isLive ? core.devices : [] }

    /// Whether any provider's hooks are installed. False only when the
    /// daemon reports hooks and none is live or quiet, so a fresh install
    /// is told to connect a provider rather than to start an agent. An
    /// older daemon that reports nothing is given the benefit of the doubt.
    var hooksConnected: Bool {
        guard core.isLive, let hooks = core.state?.health?["hooks"]?.objectValue, !hooks.isEmpty else { return true }
        return hooks.values.contains { [.live, .quiet].contains(HookStatus($0.stringValue)) }
    }

    // MARK: Derived: hook feed health and unseen completions

    /// `state.unseen_completions`: ids of rows that finished since the
    /// user last looked — the daemon intersects it with the rows it still
    /// lists, so membership is all the "new" dot has to check.
    var unseenCompletionIDs: Set<String> {
        guard core.isLive else { return [] }
        return Set(core.state?.unseenCompletions ?? [])
    }

    /// How long a provider's hook feed may be silent while it still has
    /// live rows before the panel says so. Matches the daemon's own
    /// ingest-lag bound (`DEFAULT_INGEST_LAG_SECONDS`): past it, a feed
    /// that is not delivering is a fault, not a pause between events.
    nonisolated static let sourceQuietBound: TimeInterval = 5 * 60

    /// `health.sources` providers whose hook feed stopped delivering while
    /// they still have live rows — provider id → seconds since the feed
    /// last was heard. The gate is deliberately narrow: an installed-but-
    /// silent provider with nothing running is not a fault, and a remote
    /// row says nothing about this Mac's intake.
    var quietFeeds: [String: Double] {
        guard core.isLive, let state = core.state else { return [:] }
        var result: [String: Double] = [:]
        // The panel's clock: a `heard_at` moment keeps counting while the
        // panel is open and no frame arrives.
        let clock = now.timeIntervalSince1970
        for session in core.sessions where !session.isRemote {
            let activity = SessionActivity.reduce(session)
            guard activity == .working || activity == .waiting else { continue }
            guard let source = state.sourceHealth(for: session.provider, now: clock),
                  !source.fresh,
                  let age = source.heardAgeSeconds,
                  age.isFinite, age >= Self.sourceQuietBound else { continue }
            // Keyed the way `quietFeedText` reads it: the canonical
            // provider id, so a raw id that arrives mixed-case still
            // lands on its row.
            let provider = ProviderStyle.style(for: session.provider).id
            result[provider] = max(result[provider] ?? 0, age)
        }
        return result
    }

    /// "feed quiet 15m" for the topmost live row of a provider whose hook
    /// feed stopped arriving; nil on every other row, so the marker is
    /// once per provider, on the row that proves the silence matters.
    func quietFeedText(for row: SessionRow) -> String? {
        guard let age = quietFeeds[row.style.id],
              row.activity == .working || row.activity == .waiting,
              rows.first(where: {
                  $0.style.id == row.style.id && ($0.activity == .working || $0.activity == .waiting)
              })?.id == row.id
        else { return nil }
        let elapsed = Self.elapsed(since: now.addingTimeInterval(-age), now: now) ?? "\(Int(age))s"
        return "feed quiet \(elapsed)"
    }

    /// The two windows a usage row draws: the leading window — the
    /// most-exhausted measured lane (`UsageCenterStore.primaryWindow`),
    /// so a weekly at 100 % leads red instead of hiding behind 5 h
    /// headroom — and the 7 d window (else the next one) beside it.
    static func windows(of usage: CoreProviderUsage) -> (primary: CoreUsageWindow?, secondary: CoreUsageWindow?) {
        if usage.availability == "not_found" { return (nil, nil) }
        let primary = UsageCenterStore.primaryWindow(of: usage)
        let secondary = usage.windows.first { $0.shortName == "7d" && $0.id != primary?.id }
            ?? usage.windows.first { $0.id != primary?.id }
        return (primary, secondary)
    }

    /// A provider whose row would say nothing: no window, every window at
    /// 0 %, or a source that is switched off or was never found.
    static func foldsIntoQuietRow(_ usage: CoreProviderUsage) -> Bool {
        usage.foldsIntoQuietPanelRow
    }

    /// Why a provider sits in the quiet row, in the fewest words.
    static func quietWord(_ usage: CoreProviderUsage) -> String {
        switch usage.state?.lowercased() {
        case "disabled": return "off"
        case "source_not_found": return "not found"
        case "needs_sign_in": return "signed out"
        case "needs_consent": return usage.usageIsOff ? "usage off" : "needs consent"
        case let state? where state != "ready" && state != "stale" && usage.windows.isEmpty:
            return UsageStatus.sourceState(state).word.lowercased()
        default:
            guard usage.windows.isEmpty else { return "at 0%" }
            return usage.quotaSource ? "no windows" : "no quota source"
        }
    }

    /// The quiet row's second line: "at 0%" for one provider, else
    /// "2 at 0% · 1 not found", in the order the providers came.
    static func quietSummary(_ providers: [CoreProviderUsage]) -> String {
        let words = providers.map(quietWord)
        guard words.count > 1 else { return words.first ?? "" }
        var order: [String] = []
        var counts: [String: Int] = [:]
        for word in words {
            if counts[word] == nil { order.append(word) }
            counts[word, default: 0] += 1
        }
        return order.map { "\(counts[$0] ?? 0) \($0)" }.joined(separator: " · ")
    }

    /// The one thing a usage row's tag says, worst first. Nothing when
    /// the provider is on track.
    enum UsageTag: Equatable {
        /// The reading is old — the last refresh did not land.
        case stale
        /// The leading window is at or past 100 %.
        case usedUp
        /// The forecast runs dry before the window resets.
        case runsOut(String)
        /// The vendor's status feed reports an outage.
        case incident(String)

        var tone: Tone {
            switch self {
            case .stale: UsageStatus.stale.tone
            case .usedUp: UsageStatus.usedUp.tone
            case .runsOut: UsageStatus.runsOut.tone
            case .incident: UsageStatus.incident.tone
            }
        }

        var text: String {
            switch self {
            case .stale: return UsageStatus.stale.word
            case .usedUp: return UsageStatus.usedUp.word
            case .runsOut(let when): return "\(UsageStatus.runsOut.word) \(when)"
            case .incident: return UsageStatus.incident.word
            }
        }
    }

    static func usageTag(for usage: CoreProviderUsage, primary: CoreUsageWindow?, heldIdle: Bool, now: Date, runOutStyle: UsageRunOutStyle = .timeLeft) -> UsageTag? {
        if usage.isStale { return .stale }
        // Past its reset the figure is the old window's: the reset line says
        // so, and "Used up" would claim a limit that has already turned over.
        let resetPassed = primary?.resetsAt.map { resetHasPassed($0, now: now) } ?? false
        if !resetPassed, (primary?.usedPct ?? 0) >= 100 || usage.forecast?.pace?.lowercased() == "exhausted" { return .usedUp }
        // A held-idle provider's last slope is history, and a window that
        // resets before the forecast runs dry is on track.
        if !heldIdle, let exhaustsAt = usage.forecast?.exhaustsAt, exhaustsAt > now.timeIntervalSince1970,
           primary?.resetsAt.map({ exhaustsAt < $0 }) ?? true {
            return .runsOut(UsageTime.runOutWhen(at: exhaustsAt, now: now.timeIntervalSince1970, style: runOutStyle))
        }
        if let incident = usage.incident, !incident.isEmpty { return .incident(incident) }
        return nil
    }

    /// A stale reading's tag help: old, and the daemon's fix when it
    /// has one ("Reconnect Claude"), so the hover says what to do.
    static func staleHelp(action: String?) -> String {
        let old = "This reading is old. The last refresh did not land"
        guard let action = action?.trimmingCharacters(in: .whitespaces), !action.isEmpty else { return old }
        return "\(old). \(action) to get a new one."
    }

    /// A usage row's second line: "5h resets in 1h 02m · 7d resets in
    /// 3d 5h", plus "no room for +1" when one more agent would not fit
    /// before the reset. A stale reading with a fix-it (`action`,
    /// "Reconnect Claude", "Run grok login") leads with the fix, and a
    /// window already past its reset says nothing: the source is broken,
    /// so no new reading is on its way to wait for. With no reset to
    /// name, the fix-it beats the bare state word.
    static func usageResetLine(for usage: CoreProviderUsage, primary: CoreUsageWindow?, secondary: CoreUsageWindow?,
                               noRoomForOneMore: Bool, now: Date) -> String {
        if usage.statusText != nil {
            guard usage.lastGoodAgeSeconds != nil, let at = usage.readingAt,
                  let age = elapsed(since: Date(timeIntervalSince1970: at), now: now) else { return "No reading yet" }
            return "Read \(age) ago"
        }
        let action = usage.action?.trimmingCharacters(in: .whitespaces) ?? ""
        let fix = usage.staleFix
        var parts: [String] = fix.map { [$0] } ?? []
        for window in [primary, secondary].compactMap({ $0 }) {
            // The fix already leads, so a past window has nothing to add.
            if fix != nil, let resetsAt = window.resetsAt, resetHasPassed(resetsAt, now: now) { continue }
            if let text = countdown(to: window.resetsAt, now: now) { parts.append("\(window.shortName) \(text)") }
        }
        // An old reading's burn is history; the question it answers is
        // for a live one.
        if noRoomForOneMore, fix == nil { parts.append("no room for +1") }
        if parts.isEmpty {
            if !action.isEmpty { return action }
            if let state = usage.state, !state.isEmpty, state != "ready" { return UsageStatus.sourceState(state).word.lowercased() }
            return "no reset time"
        }
        return parts.joined(separator: " · ")
    }

    /// The slider's value: a local drag wins; devices that disagree show
    /// the brightest of them (the slider reads "Mixed"); else the Pro's
    /// brightness, else the lights document's.
    var brightness: Double {
        if let localBrightness { return localBrightness }
        if brightnessIsMixed, let brightest = brightnessReadings.map(\.fraction).max() { return brightest }
        if let pro = devices.first(where: { $0.kind == "pro" }), let value = pro.brightnessFraction { return value }
        if let any = devices.compactMap(\.brightnessFraction).first { return any }
        return core.lights?.hardware?.brightness ?? 0.8
    }

    var hasHardware: Bool { devices.contains { $0.kind == "pro" || $0.kind == "dot" } }

    /// What each present device says its brightness is, in the daemon's
    /// order.
    var brightnessReadings: [(name: String, fraction: Double)] {
        devices.compactMap { device in
            guard device.isPresent, let fraction = device.brightnessFraction else { return nil }
            return (device.name ?? Self.deviceWord(device.kind), fraction)
        }
    }

    /// The devices disagree by at least a whole percent, and no drag is
    /// in hand: one number on the slider would be true of one of them.
    /// A drag sets them all (`set_brightness "all"`), which ends it.
    var brightnessIsMixed: Bool {
        guard localBrightness == nil else { return false }
        return Set(brightnessReadings.compactMap { Int(clampingFinite: ($0.fraction * 100).rounded()) }).count > 1
    }

    /// "Pro 80% · Dot 40% · Screen Bar 100%".
    var brightnessBreakdown: String {
        brightnessReadings.map { "\($0.name) \(UsageNumber.roundedPercent($0.fraction * 100))" }.joined(separator: " · ")
    }

    nonisolated static func deviceWord(_ kind: String) -> String {
        switch kind {
        case "pro": return "Pro"
        case "dot": return "Dot"
        case "screen_bar": return SurfaceWords.screenBar
        default: return "Light device"
        }
    }

    // MARK: Actions

    /// A half-typed reply, keyed by the ask's request id. Persisted so
    /// closing the panel — or the app — mid-draft doesn't lose the text;
    /// clearing it takes a confirmed send, not just an edit.
    private struct ReplyDraft: Codable {
        var text: String
        var editedAt: TimeInterval
    }

    /// Kept small: a draft for an ask that no longer exists is clutter.
    private static let replyDraftsKey = "jrbar.askReplyDrafts.v1"
    private static let replyDraftLimit = 50
    private let draftsDefaults: UserDefaults
    private var replyDrafts: [String: ReplyDraft] = [:]

    /// The stable key: the request id while the episode is open, the
    /// ask's own id (session|summary|openedAt) when there is none.
    private static func draftKey(for ask: CoreAsk) -> String { ask.request ?? ask.id }

    func replyDraft(for ask: CoreAsk) -> String {
        replyDrafts[Self.draftKey(for: ask)]?.text ?? ""
    }

    func setReplyDraft(_ text: String, for ask: CoreAsk) {
        let key = Self.draftKey(for: ask)
        if text.isEmpty {
            replyDrafts.removeValue(forKey: key)
        } else {
            replyDrafts[key] = ReplyDraft(text: text, editedAt: Date().timeIntervalSince1970)
            if replyDrafts.count > Self.replyDraftLimit {
                // Oldest first: a draft whose ask resolved weeks ago is
                // the first to go.
                let overflow = replyDrafts.count - Self.replyDraftLimit
                for entry in replyDrafts.sorted(by: { $0.value.editedAt < $1.value.editedAt }).prefix(overflow) {
                    replyDrafts.removeValue(forKey: entry.key)
                }
            }
        }
        saveReplyDrafts()
    }

    /// How long an untouched draft is kept. It is words the person typed to
    /// an agent, stored in plain preferences; one for an ask that resolved
    /// elsewhere would otherwise sit there until fifty newer ones push it out.
    private static let replyDraftLife: TimeInterval = 3 * 86_400

    private func loadReplyDrafts() -> [String: ReplyDraft] {
        guard let data = draftsDefaults.data(forKey: Self.replyDraftsKey),
              let saved = try? JSONDecoder().decode([String: ReplyDraft].self, from: data) else { return [:] }
        let cutoff = Date().timeIntervalSince1970 - Self.replyDraftLife
        let kept = saved.filter { $0.value.editedAt >= cutoff }
        if kept.count != saved.count, let data = try? JSONEncoder().encode(kept) {
            draftsDefaults.set(data, forKey: Self.replyDraftsKey)
        }
        return kept
    }

    private func saveReplyDrafts() {
        guard let data = try? JSONEncoder().encode(replyDrafts) else { return }
        draftsDefaults.set(data, forKey: Self.replyDraftsKey)
    }

    /// While an answer for the ask's session is on the wire — from here or
    /// any other surface — the card's buttons are disabled, so a second
    /// click cannot post a second answer.
    func isAnswerPending(_ ask: CoreAsk) -> Bool { askDesk.isPending(ask.session) }

    /// Approve and Deny through the shared desk: the toast reports the
    /// daemon's verdict, not a guess — a refused answer leaves the ask
    /// open and says why — and how it went: through the agent's
    /// permission hook, or typed into the terminal. `request` pins the
    /// answer to the card's episode, so a session that moved on refuses
    /// `stale_request` rather than approving whatever is live now.
    func approve(_ ask: CoreAsk) { send(ask, .approve) }
    func deny(_ ask: CoreAsk) { send(ask, .deny) }

    /// The free-text reply a `replyable` ask asks for, sent as
    /// `reply_text` on the same `answer_ask` command. A daemon that cannot
    /// take text for this ask refuses, and the refusal is the toast. The
    /// draft clears only once the send is confirmed.
    func reply(_ ask: CoreAsk, text: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        send(ask, .reply(trimmed)) { [weak self] in self?.setReplyDraft("", for: ask) }
    }

    /// Always allow, from its own button only: the agent remembers the
    /// allow rule it offered (`CoreAsk.canAlwaysAllow`).
    func alwaysAllow(_ ask: CoreAsk) { send(ask, .always) }

    /// A click on one of a held question's options: the answer itself
    /// for a single-pick question, one more pick otherwise.
    func pick(_ label: String, in choice: CoreAskChoice, of ask: CoreAsk) {
        if let verdict = AskChoicePicks.oneClick(label, choices: ask.decision?.choices ?? []) {
            send(ask, verdict)
        } else {
            askDesk.toggle(label, in: choice, of: ask)
        }
    }

    func picks(for ask: CoreAsk) -> AskChoicePicks { askDesk.picks(for: ask) }

    func sendPicks(_ ask: CoreAsk) {
        guard let choices = ask.decision?.choices,
              let answers = askDesk.picks(for: ask).answers(choices) else {
            show(toast: "Pick an answer for every question first", kind: .refusal)
            return
        }
        send(ask, .choose(answers))
    }

    /// Every verdict the panel sends goes through the shared desk, so the
    /// notch, the Dock and a banner see the same answer in flight. A
    /// refusal the desk can name before sending is the toast at once;
    /// otherwise the outcome's line is, and `landed` runs only when the
    /// daemon took the answer.
    private func send(_ ask: CoreAsk, _ verdict: AskVerdict, landed: (@MainActor () -> Void)? = nil) {
        // An ask JR-Bar already answered takes no second verdict: the daemon
        // would refuse it, so the panel does not send one, and says what is
        // happening instead of pointing at the session's window.
        if let line = ask.decidedLine {
            show(toast: line, kind: .refusal)
            return
        }
        if let line = askDesk.refusal(ask, verdict) {
            show(toast: line, kind: .refusal)
            return
        }
        Task { [weak self] in
            guard let self else { return }
            let outcome = await self.askDesk.answer(ask, verdict)
            if outcome.ok { landed?() }
            self.showAnswer(outcome)
        }
    }

    /// The desk's line, and for the one refusal the user can fix a button
    /// into System Settings' Accessibility pane.
    private func showAnswer(_ outcome: AskAnswerDesk.Outcome) {
        guard outcome.code == "accessibility_required" else {
            show(toast: outcome.line, kind: outcome.ok ? .confirmation : .refusal)
            return
        }
        show(toast: outcome.line, actionTitle: "Open Settings") {
            if let url = URL(string: "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility") {
                DesktopServices.automatic.open(url)
            }
        }
    }

    /// `SessionOpener`, awaited so its refusal is heard: an ended session
    /// answers `not_found` and the panel must say so rather than closing
    /// as if a window had just been raised, and a running one the daemon
    /// cannot find is raised by the Dock's window locator. Success closes
    /// the panel as the row's click always did.
    func open(_ row: SessionRow) {
        // The Try it ask has no session to raise.
        if row.ask?.isDemo == true {
            show(toast: DemoAsk.summary)
            return
        }
        selectedID = row.id
        selectionByKeyboard = false
        openSession(row.id)
    }

    /// An open from a previous panel lifetime cannot close a reopened
    /// panel or put its refusal over the new selection.
    private func openSession(_ id: String) {
        let generation = panelGeneration
        openRequestGeneration &+= 1
        let request = openRequestGeneration
        let selection = selectedID
        let open = opener
        Task { [weak self] in
            guard self?.panelGeneration == generation, self?.openRequestGeneration == request,
                  self?.selectedID == selection else { return }
            let refusal = await open(id)
            guard let self, self.panelGeneration == generation,
                  self.openRequestGeneration == request, self.selectedID == selection else { return }
            if let refusal { self.show(toast: refusal, kind: .refusal) } else { self.onClose?() }
        }
    }

    /// `dismiss_session {session}` for a stuck or quiet row: the daemon
    /// hides it until it next speaks. Not offered where an ask is open —
    /// `SessionRow.isDismissible` is the gate the menu and ⌘⌫ share.
    func dismiss(_ row: SessionRow) {
        guard row.isDismissible else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                let reply = try await self.core.dismissSession(row.id)
                if reply.ok {
                    self.show(toast: "Dismissed \(row.label). It returns when it next speaks.")
                } else {
                    self.show(toast: reply.error?.sentence ?? "Could not dismiss \(row.label).", kind: .refusal)
                }
            } catch {
                self.show(toast: MonitorWords.sentence, kind: .refusal)
            }
        }
    }

    /// `dismiss_ask` for an ask that may be stale: the daemon takes that one
    /// ask off this Mac's surfaces. It is never an answer: nothing is sent
    /// to the agent, and its own prompt is where it was. Offered only where
    /// the daemon says the ask is dismissible (`CoreAsk.isDismissible`).
    func dismissStaleAsk(_ ask: CoreAsk) {
        guard ask.isDismissible, let session = ask.session else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                let reply = try await self.core.dismissAsk(session: session, request: ask.request)
                if reply.ok {
                    self.show(toast: "Dismissed. The agent was not told, and its own prompt is unchanged.")
                } else {
                    self.show(toast: reply.error?.sentence ?? "Could not dismiss that ask.", kind: .refusal)
                }
            } catch {
                self.show(toast: MonitorWords.sentence, kind: .refusal)
            }
        }
    }

    /// ⌘⌫ on the selected row: dismiss what can be dismissed, clear what
    /// is already finished/ended/stale. Returns false when the selection
    /// is pinned by an ask or is a remote row — nothing to take back.
    @discardableResult
    func dismissSelected() -> Bool {
        guard let row = rows.first(where: { $0.id == selectedID }) else { return false }
        if row.isDismissible {
            dismiss(row)
            return true
        }
        if row.ask == nil && !row.isRemote && (row.activity.isClearable || row.stale) {
            clear(row)
            return true
        }
        return false
    }

    /// The batch the daemon's last `clear_completed` reply named, and when
    /// it landed: while it is inside `EventPolicy.undoWindow` the footer
    /// offers Undo in place of "Clear finished".
    var undoOffer: (batch: String, at: Date, cleared: Int)? {
        didSet { undoOfferGeneration &+= 1 }
    }
    @ObservationIgnored private var undoOfferGeneration = 0
    @ObservationIgnored private var clearRequestGeneration = 0
    @ObservationIgnored var sendUndoClear: @MainActor (String) async throws -> CoreReply
    @ObservationIgnored var sendClearCompleted: @MainActor ([String]?) async throws -> CoreReply
    @ObservationIgnored private(set) var undoTask: Task<Void, Never>?

    /// True while the offer stands (the clock ticks every second the panel
    /// is open, so this goes false on its own).
    var canUndoClear: Bool {
        guard let undoOffer else { return false }
        return now.timeIntervalSince(undoOffer.at) < EventPolicy.undoWindow
    }

    /// "4:38": how long is left to take the clear back.
    var undoCountdown: String? {
        guard let undoOffer, canUndoClear else { return nil }
        let left = Int((EventPolicy.undoWindow - now.timeIntervalSince(undoOffer.at)).rounded(.up))
        return String(format: "%d:%02d", left / 60, left % 60)
    }

    /// `clear_completed {sessions: "all"}`: the daemon acknowledges every
    /// done, ended and stale row it listed. Undo is offered inline, in the
    /// footer, for the whole 300 s window rather than in a toast that is
    /// gone in two seconds.
    func clearCompleted() {
        guard completedCount > 0 else { show(toast: "Nothing to clear", kind: .confirmation); return }
        runClear(sessions: nil, expected: completedCount)
    }

    /// One `clear_completed` for the footer's "all" and a row's own
    /// "Clear": `sessions` nil asks for every clearable row, a list asks
    /// for just those. The reply's batch becomes the footer's Undo offer.
    private func runClear(sessions: [String]?, expected: Int? = nil) {
        clearRequestGeneration &+= 1
        let generation = clearRequestGeneration
        Task { [weak self] in
            guard let self else { return }
            do {
                let reply = try await self.sendClearCompleted(sessions)
                guard self.clearRequestGeneration == generation else { return }
                guard reply.ok else {
                    self.show(toast: "Clear failed: \(reply.error?.sentence ?? "The background service refused that.")", kind: .refusal)
                    return
                }
                let cleared = reply.result?["cleared"]?.arrayValue?.count ?? expected ?? sessions?.count ?? 0
                if let batch = reply.result?["batch"]?.stringValue {
                    self.undoOffer = (batch, Date(), cleared)
                    self.show(toast: cleared == 1 ? "Cleared 1 · Undo in the footer" : "Cleared \(cleared) · Undo in the footer", kind: .message)
                } else {
                    self.show(toast: "Cleared \(cleared)", kind: .confirmation)
                }
            } catch {
                guard self.clearRequestGeneration == generation else { return }
                self.show(toast: "Clear failed: \(MonitorWords.sentence)", kind: .refusal)
            }
        }
    }

    /// `undo_clear {batch}` for the offer that is standing.
    func undoClear() {
        guard let offer = undoOffer, canUndoClear else { return }
        undoOffer = nil
        let offerGeneration = undoOfferGeneration
        let clearGeneration = clearRequestGeneration
        undoTask = Task { [weak self] in
            guard let self else { return }
            var retainOfferOnFailure = true
            defer {
                if retainOfferOnFailure, self.undoOffer == nil,
                   self.undoOfferGeneration == offerGeneration,
                   self.clearRequestGeneration == clearGeneration,
                   Date().timeIntervalSince(offer.at) < EventPolicy.undoWindow {
                    self.undoOffer = offer
                }
            }
            do {
                let reply = try await self.sendUndoClear(offer.batch)
                guard self.undoOfferGeneration == offerGeneration,
                      self.clearRequestGeneration == clearGeneration else { return }
                if reply.ok {
                    retainOfferOnFailure = false
                    let count = reply.result?["restored"]?.arrayValue?.count ?? offer.cleared
                    self.show(toast: count == 1 ? "Restored 1 session" : "Restored \(count) sessions", kind: .confirmation)
                } else {
                    if let code = reply.error?.code, code == "expired" || code == "not_found" {
                        retainOfferOnFailure = false
                    }
                    self.show(toast: "Undo failed: \(reply.error?.sentence ?? "The background service refused that.")", kind: .refusal)
                }
            } catch {
                guard self.undoOfferGeneration == offerGeneration,
                      self.clearRequestGeneration == clearGeneration else { return }
                self.show(toast: "Undo failed: \(MonitorWords.sentence)", kind: .refusal)
            }
        }
    }

    /// The verdict a keyboard chord sends: ⌘↩ approves, ⌘D denies.
    /// `option` is ⌘1…⌘9 on a held question, counted from zero.
    enum AskChord: Equatable { case approve, deny, option(Int) }

    /// The label ⌘N answers with: the N-th option button the card shows.
    /// Only a question drawn as buttons takes it (one question, one pick, a
    /// few short labels), so a key never picks an option folded away in a
    /// menu, and only while the agent's hook still holds the question.
    nonisolated static func optionLabel(_ ask: CoreAsk, index: Int, now: Date = Date()) -> String? {
        guard AskVerbs.chooses(ask, at: now),
              case .buttons(let labels) = AskChoiceLayout.layout(ask.decision?.choices ?? []),
              labels.indices.contains(index) else { return nil }
        return labels[index]
    }

    enum AskChordTarget: Equatable {
        /// Nothing to answer here: the key is left to whoever else wants it.
        case none
        /// More than one ask could take the verdict and none is selected.
        case ambiguous
        case ask(id: String)
    }

    /// The ask ⌘↩ / ⌘D answer. The selected card wins. With none selected,
    /// a lone local ask that can take the verdict is the default, which
    /// keeps the one-keystroke flow for a single ask. With several, the
    /// person must move to one first: the shortcuts never answer a card
    /// the person is not looking at. Typing in a reply field keeps its own
    /// keys. `askRows` are only the asks the list is showing, so a query
    /// that filtered a card out cannot let a chord answer it unseen.
    nonisolated static func chordTarget(_ chord: AskChord, typingInField: Bool, selectedID: String?,
                                        askRows: [SessionRow], now: Date = Date(),
                                        navigatingControls: Bool = false) -> AskChordTarget {
        if typingInField || navigatingControls { return .none }
        if let selectedID, askRows.contains(where: { $0.id == selectedID }) { return .ask(id: selectedID) }
        var candidates: [String] = []
        for row in askRows where !row.isRemote {
            guard let ask = row.ask else { continue }
            let takesVerdict: Bool
            switch chord {
            case .approve: takesVerdict = AskVerbs.approves(ask)
            case .deny: takesVerdict = AskVerbs.denies(ask, at: now)
            case .option(let index): takesVerdict = optionLabel(ask, index: index, now: now) != nil
            }
            if takesVerdict { candidates.append(row.id) }
        }
        if candidates.count > 1 { return .ambiguous }
        guard let only = candidates.first else { return .none }
        return .ask(id: only)
    }

    /// The one card that carries a chord's glyph: the ask the chord answers, and
    /// no other. With several asks open and none selected the chord answers
    /// none of them, so no card advertises it; selecting a card (↑ ↓) makes it
    /// the owner, and its selection is the indication.
    nonisolated static func chordOwner(_ chord: AskChord, selectedID: String?, askRows: [SessionRow],
                                       now: Date = Date(), navigatingControls: Bool = false) -> String? {
        if case .ask(let id) = chordTarget(chord, typingInField: false, selectedID: selectedID, askRows: askRows,
                                           now: now, navigatingControls: navigatingControls) {
            return id
        }
        return nil
    }

    func chordOwner(_ chord: AskChord) -> String? {
        Self.chordOwner(chord, selectedID: selectedID, askRows: visibleAskRows,
                        navigatingControls: navigatingControls)
    }

    /// How long a freshly opened panel waits before a chord can answer.
    /// A link, the daemon or a hotkey can open the panel under the
    /// person's fingers; a ⌘↩ typed for another app a moment before
    /// the panel arrived must not land on its ask.
    nonisolated static let chordSettle: TimeInterval = 0.4

    /// Whether a chord may answer now: not a held key's repeat (holding ⌘↩
    /// would otherwise walk through every ask as each one leaves), and not
    /// in the first moments of the panel's arrival.
    nonisolated static func chordsArmed(isRepeat: Bool, openedAt: Date, now: Date) -> Bool {
        !isRepeat && now.timeIntervalSince(openedAt) >= chordSettle
    }

    /// ⌘↩ on the panel. True when the key was handled (an answer was sent,
    /// or the person was told to pick a card), false to let it through.
    /// An unarmed chord that would have answered is swallowed, unanswered.
    @discardableResult
    func approveSelectedAsk(typingInField: Bool = false, armed: Bool = true) -> Bool {
        answerFromKeyboard(.approve, typingInField: typingInField, armed: armed)
    }

    /// ⌘D on the panel, with the same contract.
    @discardableResult
    func denySelectedAsk(typingInField: Bool = false, armed: Bool = true) -> Bool {
        answerFromKeyboard(.deny, typingInField: typingInField, armed: armed)
    }

    /// ⌘1…⌘9 on the panel: the N-th option button of the selected held
    /// question (the lone one, when none is selected). `option` counts
    /// from zero. A card with no such button leaves the key alone.
    @discardableResult
    func chooseSelectedAsk(option: Int, typingInField: Bool = false, armed: Bool = true) -> Bool {
        answerFromKeyboard(.option(option), typingInField: typingInField, armed: armed)
    }

    private func answerFromKeyboard(_ chord: AskChord, typingInField: Bool, armed: Bool) -> Bool {
        let askRows = visibleAskRows
        let target = Self.chordTarget(chord, typingInField: typingInField, selectedID: selectedID,
                                      askRows: askRows, navigatingControls: navigatingControls)
        if case .option(let index) = chord, case .ask(let id) = target {
            // The selected card may be an ask with no option at that number.
            guard let ask = askRows.first(where: { $0.id == id })?.ask,
                  Self.optionLabel(ask, index: index) != nil else { return false }
        }
        if target != .none, !armed { return true }
        switch target {
        case .none:
            return false
        case .ambiguous:
            show(toast: Self.chordAmbiguousLine, kind: .refusal)
            return true
        case .ask(let id):
            guard let ask = askRows.first(where: { $0.id == id })?.ask else { return false }
            switch chord {
            case .approve: approve(ask)
            case .deny: deny(ask)
            case .option(let index):
                guard let label = Self.optionLabel(ask, index: index),
                      let choice = ask.decision?.choices.first else { return false }
                pick(label, in: choice, of: ask)
            }
            return true
        }
    }

    /// The toast that gets a row of its own; a brief confirmation floats.
    var readerToast: String? { toastWaitsForReader ? toast : nil }

    /// The ask heading's cue for choosing which card the keys answer.
    var askKeyCue: String? { visibleAskRows.count > 1 ? "↑ ↓ to choose" : nil }

    static let chordAmbiguousLine = "More than one ask is open. Move to one with ↑ ↓ first."

    /// `snooze {session, seconds}` — the daemon resolves the session's
    /// family work key, so one snooze covers every session in the family.
    /// `seconds: 0` lifts it.
    /// A live local run that is neither asking nor finished can be quieted
    /// ("quiet this run until it needs me"): working or idle.
    nonisolated static func canQuietRun(_ row: SessionRow) -> Bool {
        !row.isRemote && row.ask == nil && (row.activity == .working || row.activity == .idle)
    }

    /// The same mailbox snooze, said the way it lands on a working run:
    /// quiet until it needs you.
    func quietRun(_ row: SessionRow, seconds: Int) {
        guard Self.canQuietRun(row), seconds > 0 else { return }
        // This run alone — a worker quieted here leaves its family's
        // other runs speaking, which the family-wide snooze did not.
        core.quietRun(session: row.id, seconds: seconds)
        let until = Date().addingTimeInterval(TimeInterval(seconds))
        show(toast: "\(row.label) is quiet until \(Self.clockTime(until)) unless it asks")
    }

    func snooze(_ row: SessionRow, seconds: Int) {
        core.snooze(session: row.id, seconds: seconds)
        if seconds > 0 {
            let until = Date().addingTimeInterval(TimeInterval(seconds))
            show(toast: "Snoozed \(row.label) until \(Self.clockTime(until))")
        } else {
            show(toast: "Unsnoozed \(row.label)", kind: .confirmation)
        }
    }

    /// `clear_completed {sessions: [id]}` for one finished, ended or stale
    /// row. Same reply handling as "Clear finished": the batch is the undo
    /// offer in the footer.
    func clear(_ row: SessionRow) {
        guard row.activity.isClearable || row.stale else { return }
        runClear(sessions: [row.id])
    }

    /// The full working directory, on the pasteboard.
    func copyPath(_ row: SessionRow) {
        guard let cwd = row.cwd, !cwd.isEmpty else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(cwd, forType: .string)
        show(toast: "Copied \(cwd)", kind: .confirmation)
    }

    /// The working directory selected in a Finder window.
    func reveal(_ row: SessionRow) {
        guard let cwd = row.cwd, !cwd.isEmpty else { return }
        NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: cwd)
    }

    /// The slider's stream of values, throttled to one `set_brightness`
    /// per `brightnessInterval` while dragging (the first change goes out
    /// at once, the latest value follows on the next tick), and flushed
    /// immediately when the drag ends.
    static let brightnessInterval: TimeInterval = 0.12

    func setBrightness(_ value: Double, final: Bool) {
        // A drag that starts inside the last release's grace keeps its own
        // value: the earlier release's hand-back must not land mid-drag.
        brightnessHandBack?.cancel()
        brightnessHandBack = nil
        localBrightness = value
        let now = Date()
        if final || now.timeIntervalSince(brightnessSentAt) >= Self.brightnessInterval {
            brightnessFlush?.cancel()
            brightnessFlush = nil
            sendBrightness(value, final: final)
            return
        }
        guard brightnessFlush == nil else { return }   // a trailing send is already scheduled; it reads the latest value
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.brightnessFlush = nil
                if let latest = self.localBrightness { self.sendBrightness(latest, final: false) }
            }
        }
        brightnessFlush = work
        let wait = max(0, Self.brightnessInterval - now.timeIntervalSince(brightnessSentAt))
        DispatchQueue.main.asyncAfter(deadline: .now() + wait, execute: work)
    }

    private func sendBrightness(_ value: Double, final: Bool) {
        brightnessSentAt = Date()
        core.setBrightness(device: "all", value: value)
        if final {
            // Let the daemon's next state carry the value from here.
            let work = DispatchWorkItem { [weak self] in
                MainActor.assumeIsolated {
                    self?.brightnessHandBack = nil
                    self?.localBrightness = nil
                }
            }
            brightnessHandBack = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.6, execute: work)
        }
    }

    func toggleScreenBar() {
        screenBarShown.toggle()
        onToggleScreenBar?(screenBarShown)
    }

    func openKeepAwakeSettings() {
        onClose?()
        onOpenKeepAwake?()
    }

    func openSettings(page: SettingsStore.Page? = nil) {
        onClose?()
        onOpenSettings?(page)
    }

    func openHistory() {
        onClose?()
        onOpenHistory?()
    }

    func openOverview() {
        onClose?()
        onOpenOverview?()
    }

    func openUsageCenter(provider: String? = nil) {
        onClose?()
        onOpenUsageCenter?(provider)
    }

    func openEffects() {
        onClose?()
        onOpenEffects?()
    }

    func openControlCenter() {
        onClose?()
        onOpenControlCenter?()
    }

    func checkForUpdates() {
        onClose?()
        onCheckForUpdates?()
    }

    func openEvents() {
        onClose?()
        onOpenEvents?()
    }

    /// ⌘K in the panel, and the first item in More: the panel folds and
    /// the palette opens in its place.
    @ObservationIgnored weak var statusMenuBar: MenuBarUtility?

    var canShowHiddenMenuBarItems: Bool { statusMenuBar?.canShowHiddenItems == true }

    func showHiddenMenuBarItems() {
        onClose?()
        statusMenuBar?.showHiddenItems()
    }

    func openCommandPalette() {
        onClose?()
        onOpenPalette?()
    }

    func openWhatsNew() {
        onClose?()
        onOpenWhatsNew?()
    }

    /// A pad the daemon knows — approved, or seen by its HID probe — or
    /// the pad switched on in its settings: then the menus list Creator
    /// Micro. A Mac that never had one never sees the word.
    var hasCreatorMicro: Bool {
        guard let deck = core.state?.deck else { return false }
        return deck.device != nil || deck.settings.enabled
    }

    /// Runs one of the menus' shared verbs (`AppMenuCatalog`).
    func perform(_ verb: AppMenuVerb) {
        switch verb {
        case .commandPalette: openCommandPalette()
        case .history: openHistory()
        case .events: openEvents()
        case .overview: openOverview()
        case .usageCenter: openUsageCenter()
        case .effects: openEffects()
        case .creatorMicro: openControlCenter()
        case .whatsNew: openWhatsNew()
        case .checkForUpdates: checkForUpdates()
        case .settings: openSettings()
        case .quit: quit()
        }
    }

    func restartCore() {
        guard let onRestartCore else { return }
        onRestartCore()
        show(toast: MonitorWords.restartingNow, kind: .confirmation)
    }

    func quit() { onQuit?() }

    /// The toast's optional action (a small button inside the capsule) —
    /// set only by `show(toast:actionTitle:action:)`, cleared with the text.
    var toastAction: (title: String, run: () -> Void)?

    func show(toast text: String, kind: ToastLife.Kind = .message) {
        toastAction = nil
        present(toast: text, kind: kind)
    }

    /// A toast with a button (the refused-answer "Open Settings"); it stays
    /// up long enough to be read and clicked.
    func show(toast text: String, actionTitle: String, action: @escaping () -> Void) {
        toastAction = (actionTitle, action)
        present(toast: text, kind: .refusal)
    }

    /// How long the toast on screen was given, for a test.
    @ObservationIgnored private(set) var toastLifeSeconds: TimeInterval = 0
    /// Whether the toast on screen waits for a pointer or focus that is on it.
    private(set) var toastWaitsForReader = false
    /// The pointer or keyboard focus is on the toast: it stays until they leave.
    @ObservationIgnored private(set) var toastHeld = false

    /// The pointer or focus came onto the toast, or left it. While it is on
    /// the toast the toast stays; after it leaves the toast lingers a moment
    /// so the last words can be finished.
    func toastHold(_ holding: Bool) {
        guard toast != nil, holding != toastHeld else { return }
        toastHeld = holding
        toastClear?.cancel()
        toastClear = nil
        if !holding { scheduleToastClear(after: ToastLife.afterHold) }
    }

    /// A click on a toast puts it away.
    func dismissToast() {
        toastClear?.cancel()
        toastClear = nil
        toastHeld = false
        toast = nil
        toastAction = nil
    }

    private func scheduleToastClear(after life: TimeInterval) {
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.dismissToast() }
        }
        toastClear = work
        DispatchQueue.main.asyncAfter(deadline: .now() + life, execute: work)
    }

    /// Where a line that did not come from a panel click is said.
    enum FeedbackRoute: Equatable {
        /// The panel's toast: the panel is open, or a palette verb's
        /// ticket will hear the toast and say it in the palette's HUD.
        case toast
        /// The glass HUD on the screen under the pointer, since a closed
        /// panel's toast is seen by nobody.
        case hud
    }

    nonisolated static func feedbackRoute(panelOpen: Bool, paletteListening: Bool) -> FeedbackRoute {
        panelOpen || paletteListening ? .toast : .hud
    }

    private func present(toast text: String, kind: ToastLife.Kind) {
        toast = text
        // A palette verb's answer: the ticket it runs under hears it, so
        // the palette's HUD says this line and no other.
        PaletteVerbScope.ticket?.hear(text)
        toastClear?.cancel()
        toastHeld = false
        let hasAction = toastAction != nil
        toastLifeSeconds = ToastLife.seconds(text, kind: kind, hasAction: hasAction)
        toastWaitsForReader = ToastLife.waitsForReader(text, kind: kind, hasAction: hasAction)
        scheduleToastClear(after: toastLifeSeconds)
    }

    // MARK: Keyboard

    func moveSelection(by delta: Int) {
        let ids = panelSelectionIDs
        guard !ids.isEmpty else { return }
        navigatingControls = false
        selectionByKeyboard = true
        let current = ids.firstIndex { $0 == selectedID } ?? (delta > 0 ? -1 : ids.count)
        let next = min(ids.count - 1, max(0, current + delta))
        selectedID = ids[next]
    }

    func activateSelection() {
        if selectedID == Self.earlierSelectionID { earlierExpanded.toggle(); return }
        guard let row = panelSelectableRows.first(where: { $0.id == selectedID }) else { return }
        open(row)
    }

    // MARK: Formatting

    /// "45s" under a minute, then whole minutes ("11m", "1h 05m"): a
    /// list's ages step once a minute and keep their width.
    nonisolated static func elapsed(since date: Date?, now: Date) -> String? {
        date.map { date in
            let seconds = now.timeIntervalSince(date)
            return UsageTime.duration(seconds >= 60 ? (seconds / 60).rounded(.down) * 60 : seconds)
        }
    }

    nonisolated static func countdown(to epoch: Double?, now: Date) -> String? {
        epoch.map { UsageTime.countdown(to: $0, now: now) }
    }

    /// A window's reset for a source that may be broken, the panel's
    /// rule for every usage surface: past its reset, a stale source with
    /// a fix-it (`fix`, `CoreProviderUsage.staleFix`: "Reconnect
    /// Claude", "Run grok login") names the fix, because the new reading
    /// `countdown` would wait for never comes until someone acts. A
    /// healthy source, a stale one with no fix, and a reset still ahead
    /// read exactly as `countdown` words them.
    nonisolated static func countdown(to epoch: Double?, now: Date, fix: String?) -> String? {
        if let epoch, let fix, !fix.isEmpty, resetHasPassed(epoch, now: now) { return fix }
        return countdown(to: epoch, now: now)
    }

    /// Under a second to go is past: the whole seconds `countdown`
    /// counts down have run out.
    nonisolated static func resetHasPassed(_ epoch: Double, now: Date) -> Bool {
        epoch - now.timeIntervalSince1970 < 1
    }

    /// The daemon's `forecast.pace` as the outcome it names, not the
    /// race-course word it sends: "ahead of pace" used to read as headroom
    /// when it means the window runs dry early. A window that resets
    /// before it runs out is on track and says nothing.
    nonisolated static func paceHint(_ pace: String?) -> String? {
        switch pace?.lowercased() {
        case "ahead": return "runs out early"
        case "behind", "under": return nil
        case "on", "on_pace", "on-pace", "onpace", "steady": return "on pace"
        case "exhausted": return "used up"
        // A guarded pace already explains itself through the forecast's
        // `reason`; "guarded" as a bare hint would read like a verdict.
        case "guarded": return nil
        case nil, "": return nil
        default: return nil
        }
    }
}

extension PanelStore {
    func localProviderHealth(_ usage: CoreProviderUsage, at now: Double) -> String? {
        guard panelUsage.first(where: { $0.id == usage.id })?.identity == usage.identity else { return nil }
        return SessionFactWords.providerHealth(core.state?.health, provider: usage.id, now: now)
    }
}
