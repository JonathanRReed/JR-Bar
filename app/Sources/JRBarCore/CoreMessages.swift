import Foundation

// Codable models for protocol 1 (docs/CORE-PROTOCOL.md). Every field the
// document shows is here; everything is optional unless the protocol makes
// it load-bearing, and unknown keys are ignored by construction (Codable
// synthesised decoders never reject extra members). Timestamps are Unix
// epoch seconds, as on the wire.

public enum CoreProtocol {
    public static let version = 1
    /// The newest `settings.schema` this build's controls were written
    /// against; a daemon above it gets a banner in the Settings window
    /// rather than silent blind writes.
    public static let knownSettingsSchema = 3
}

/// Decodes a structured row tolerantly: one malformed row drops out of the
/// list instead of failing the whole document. The daemon's schema moves
/// faster than a pinned decoder, and a version-skew row must not blank the
/// panel — or take the strip's program with it.
private func tolerantRows<T: Decodable>(_ type: T.Type, _ raw: [JSONValue]?) -> [T] {
    guard let raw else { return [] }
    return (try? ReplyDecoding.decode(LenientRows<T>.self, from: .array(raw)))?.values ?? []
}

// MARK: - hello

/// The challenge a daemon that holds an app secret puts in `hello`: a fresh
/// nonce for this connection, answered by the `auth` command.
public struct CoreHelloAuth: Codable, Hashable, Sendable {
    public var scheme: String
    public var nonce: String

    public init(scheme: String = "hmac-sha256", nonce: String) {
        self.scheme = scheme
        self.nonce = nonce
    }
}

public struct CoreHello: Codable, Hashable, Sendable {
    public var coreVersion: String?
    public var pid: Int?
    public var capabilities: [String]
    /// Present only when the daemon was started by the app and holds its
    /// secret; absent means nothing here can be proved to it.
    public var auth: CoreHelloAuth?
    /// The daemon incarnation's event stream and its journal's tail
    /// cursor. A reconnect that sees the SAME stream can ask
    /// `replay_events` for the frames the drop ate; a different stream
    /// is a restarted journal — anchor, never replay.
    public var stream: String?
    public var cursor: String?

    public init(coreVersion: String? = nil, pid: Int? = nil, capabilities: [String] = [],
                stream: String? = nil, cursor: String? = nil, auth: CoreHelloAuth? = nil) {
        self.coreVersion = coreVersion
        self.pid = pid
        self.capabilities = capabilities
        self.stream = stream
        self.cursor = cursor
        self.auth = auth
    }

    enum CodingKeys: String, CodingKey {
        case coreVersion = "core_version"
        case pid
        case capabilities
        case stream
        case cursor
        case auth
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        coreVersion = try c.decodeIfPresent(String.self, forKey: .coreVersion)
        pid = try c.decodeIfPresent(Int.self, forKey: .pid)
        capabilities = try c.decodeIfPresent([String].self, forKey: .capabilities) ?? []
        stream = try c.decodeIfPresent(String.self, forKey: .stream)
        cursor = try c.decodeIfPresent(String.self, forKey: .cursor)
        // A malformed challenge reads as none: the app then says the daemon
        // offers nothing to prove to, rather than failing the whole hello.
        auth = try? c.decodeIfPresent(CoreHelloAuth.self, forKey: .auth)
    }
}

// MARK: - state

public struct CoreAggregate: Codable, Hashable, Sendable {
    public var mode: String
    public var needsYou: Int
    public var active: Int
    public var ready: Int
    /// Sessions in a failed/blocked state — the daemon has always sent it;
    /// the header just never decoded it.
    public var failed: Int

    public init(mode: String = "idle", needsYou: Int = 0, active: Int = 0, ready: Int = 0, failed: Int = 0) {
        self.mode = mode
        self.needsYou = needsYou
        self.active = active
        self.ready = ready
        self.failed = failed
    }

    enum CodingKeys: String, CodingKey {
        case mode
        case needsYou = "needs_you"
        case active
        case ready
        case failed
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mode = try c.decodeIfPresent(String.self, forKey: .mode) ?? "idle"
        needsYou = try c.decodeIfPresent(Int.self, forKey: .needsYou) ?? 0
        active = try c.decodeIfPresent(Int.self, forKey: .active) ?? 0
        ready = try c.decodeIfPresent(Int.self, forKey: .ready) ?? 0
        failed = try c.decodeIfPresent(Int.self, forKey: .failed) ?? 0
    }
}

public struct CoreOrigin: Codable, Hashable, Sendable {
    public var kind: String?
    public var label: String?
    public var bundleId: String?

    enum CodingKeys: String, CodingKey {
        case kind, label
        case bundleId = "bundle_id"
    }
}

public struct CoreTerminal: Codable, Hashable, Sendable {
    public var app: String?
    public var bundleId: String?
    /// Decoded for forward headroom; nothing displays the tty — the row's
    /// "Open in …" action names `app` only.
    public var tty: String?

    enum CodingKeys: String, CodingKey {
        case app, tty
        case bundleId = "bundle_id"
    }
}

/// A pending question, either pinned in `state.asks` (with `session`) or
/// embedded in the session it belongs to (without).
public struct CoreAsk: Codable, Hashable, Sendable, Identifiable {
    public var session: String?
    public var kind: String?
    public var openedAt: Double?
    public var summary: String?
    /// The daemon's verdict on whether the answer chain can type a reply
    /// into this session (provider capability + a live target). nil on
    /// older daemons — treat as answerable to preserve old behaviour.
    public var answerable: Bool?
    /// Whether this ask accepts free text (a reply field instead of
    /// Approve/Deny).
    public var replyable: Bool?
    /// The exact episode this card answers (`request:v1:{…}`): a card
    /// that pins it has the daemon refuse the answer when the live
    /// request has moved on. nil on older daemons or unmodelled asks.
    public var request: String?
    /// The decide lane's hold: non-nil while the agent's own
    /// PermissionRequest hook is waiting on JR-Bar for a verdict. Such an
    /// ask is answerable from any terminal, and nothing is typed. nil on
    /// older daemons and for asks the lane does not hold.
    public var decision: CoreAskDecision?
    /// One bounded line of what the agent wants to run (the command, the
    /// file, the URL), for a held ask.
    public var preview: String?
    /// `"destructive"` when the command is the kind that loses work if it
    /// runs by mistake; a mark for the card, never a block.
    public var risk: String?
    /// What the card adds when the person expands it: the whole command, a
    /// file edit's size, a plan. nil when the one line says it all, and on
    /// older daemons. Read-only context; nothing is answered from it.
    public var detail: CoreAskDetail?
    /// The newest thing the ask's session said, in epoch seconds.
    public var lastActivityAt: Double?
    /// True once the ask is older than the "may be stale" mark and its
    /// session has been silent for as long. It is still an ask, still
    /// counted, still answerable where it was; surfaces say so with its
    /// age (`staleLine`) and offer Dismiss. False on older daemons.
    public var isStale: Bool
    /// Whether the daemon would accept `dismiss_ask` for it: stale, on a
    /// local session. A dismissal sends nothing to the agent.
    public var isDismissible: Bool
    public var isQuieted: Bool

    public var id: String { request ?? ((session ?? "") + "|" + (summary ?? "") + "|" + String(openedAt ?? 0)) }

    /// "may be stale · asked 9 hours ago" for a stale ask, nil otherwise.
    /// Every surface that shows the ask uses this one sentence.
    public func staleLine(now: Date) -> String? {
        guard isStale else { return nil }
        guard let opened = openedAt else { return "may be stale" }
        return "may be stale · asked \(Self.ageWords(now.timeIntervalSince1970 - opened)) ago"
    }

    /// An age in the words a person says ("12 minutes", "9 hours",
    /// "3 days"); the daemon's `ask_age_words` says the same.
    public static func ageWords(_ seconds: Double) -> String {
        UsageTime.spokenAge(seconds)
    }

    /// The agent's hook is holding this ask for JR-Bar's Approve/Deny.
    public var isHeldForDecision: Bool { decision.map { !$0.decided } ?? false }
    /// JR-Bar already answered this ask through the agent's hook, and the
    /// agent's own events have not closed the request yet, so the approved
    /// tool may still be running. The daemon says `answerable: false` for
    /// it, keeps its preview and risk mark, and refuses a second answer.
    public var isDecided: Bool { decision?.decided ?? false }
    /// What a surface says where the verbs were: nothing is being asked of
    /// the person, and nothing is typed. nil for an ask that is not decided.
    public var decidedLine: String? { isDecided ? "Answered, waiting for the agent" : nil }
    /// Still held at `now`: false once `hold_until` has come, when the
    /// agent's own prompt carries on and Always and the choices lapse
    /// with the hold. A hold with no deadline lasts until the daemon
    /// says it was decided.
    public func isHeld(at now: Date) -> Bool {
        guard isHeldForDecision else { return false }
        guard let holdUntil = decision?.holdUntil else { return true }
        return holdUntil > now.timeIntervalSince1970
    }
    /// Whether an "Always allow" (`answer_ask` decision `always`) can be sent.
    public var canAlwaysAllow: Bool { isHeldForDecision && (decision?.always ?? false) }
    /// A held multiple-choice ask: its options can be picked from any
    /// terminal (`answer_ask` decision `answer` with `answers`). Approve
    /// and Deny keep following `canAnswer`.
    public var canChoose: Bool { isHeldForDecision && !(decision?.choices.isEmpty ?? true) }
    public var isDestructive: Bool { risk == "destructive" }

    /// What the buttons may claim: assume yes when the daemon is too old
    /// to say, so nothing regresses against pre-0.8.2 cores.
    public var canAnswer: Bool { answerable ?? true }
    public var wantsTextReply: Bool { replyable ?? false }

    public init(session: String? = nil, kind: String? = nil, openedAt: Double? = nil, summary: String? = nil,
                answerable: Bool? = nil, replyable: Bool? = nil, request: String? = nil,
                decision: CoreAskDecision? = nil, preview: String? = nil, risk: String? = nil,
                lastActivityAt: Double? = nil, isStale: Bool = false, isDismissible: Bool = false,
                detail: CoreAskDetail? = nil, isQuieted: Bool = false) {
        self.session = session
        self.kind = kind
        self.openedAt = openedAt
        self.summary = summary
        self.answerable = answerable
        self.replyable = replyable
        self.request = request
        self.decision = decision
        self.preview = preview
        self.risk = risk
        self.detail = detail
        self.lastActivityAt = lastActivityAt
        self.isStale = isStale
        self.isDismissible = isDismissible
        self.isQuieted = isQuieted
    }

    enum CodingKeys: String, CodingKey {
        case session, kind, summary, answerable, replyable, request
        case decision, preview, risk, detail
        case openedAt = "opened_at"
        case lastActivityAt = "last_activity_at"
        case isStale = "stale"
        case isDismissible = "dismissible"
        case isQuieted = "quieted"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        session = try c.decodeIfPresent(String.self, forKey: .session)
        kind = try c.decodeIfPresent(String.self, forKey: .kind)
        openedAt = c.optional(Double.self, forKey: .openedAt)
        summary = c.optional(String.self, forKey: .summary)
        answerable = try c.decodeIfPresent(Bool.self, forKey: .answerable)
        replyable = try c.decodeIfPresent(Bool.self, forKey: .replyable)
        request = try c.decodeIfPresent(String.self, forKey: .request)
        decision = c.optional(CoreAskDecision.self, forKey: .decision)
        preview = c.optional(String.self, forKey: .preview)
        risk = c.optional(String.self, forKey: .risk)
        detail = c.optional(CoreAskDetail.self, forKey: .detail).flatMap { $0 }.flatMap { $0.isEmpty ? nil : $0 }
        lastActivityAt = c.optional(Double.self, forKey: .lastActivityAt)
        isStale = c.optional(Bool.self, forKey: .isStale) ?? false
        isDismissible = c.optional(Bool.self, forKey: .isDismissible) ?? false
        isQuieted = c.optional(Bool.self, forKey: .isQuieted) ?? false
    }
}

/// `ask.detail` (docs/CORE-PROTOCOL.md): what an expanded ask shows beyond
/// its one line. Text is already capped and masked by the daemon.
public struct CoreAskDetail: Codable, Hashable, Sendable {
    /// The whole shell command, when the line cut or flattened it.
    public var command: String?
    /// An `ExitPlanMode` plan.
    public var plan: String?
    /// A file edit's size.
    public var edit: CoreAskEdit?
    /// The daemon's cap cut the text.
    public var truncated: Bool

    public init(command: String? = nil, plan: String? = nil, edit: CoreAskEdit? = nil, truncated: Bool = false) {
        self.command = command
        self.plan = plan
        self.edit = edit
        self.truncated = truncated
    }

    public var isEmpty: Bool { command == nil && plan == nil && edit == nil }

    enum CodingKeys: String, CodingKey { case command, plan, edit, truncated }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let commandText = (try? c.decodeIfPresent(String.self, forKey: .command)) ?? nil
        let planText = (try? c.decodeIfPresent(String.self, forKey: .plan)) ?? nil
        command = commandText.flatMap { $0.isEmpty ? nil : $0 }
        plan = planText.flatMap { $0.isEmpty ? nil : $0 }
        edit = (try? c.decodeIfPresent(CoreAskEdit.self, forKey: .edit)) ?? nil
        truncated = (try? c.decodeIfPresent(Bool.self, forKey: .truncated)) ?? false
    }
}

/// `ask.detail.edit`: how many files an edit touches and how many lines it
/// adds and removes, counted by the daemon from the hook's own input.
public struct CoreAskEdit: Codable, Hashable, Sendable {
    /// `edit`, `write` or `patch`.
    public var verb: String
    public var files: Int
    public var added: Int
    public var removed: Int
    public var paths: [String]

    public init(verb: String = "edit", files: Int, added: Int, removed: Int, paths: [String] = []) {
        self.verb = verb
        self.files = files
        self.added = added
        self.removed = removed
        self.paths = paths
    }

    /// "edit: 2 files, +14/-3". A write only adds, so it says "+14".
    public var summary: String {
        let noun = files == 1 ? "1 file" : "\(files) files"
        let lines = verb == "write" ? "+\(added)" : "+\(added)/-\(removed)"
        return "\(verb): \(noun), \(lines)"
    }

    enum CodingKeys: String, CodingKey { case verb, files, added, removed, paths }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        verb = (try? c.decodeIfPresent(String.self, forKey: .verb)) ?? "edit"
        files = max(0, (try? c.decodeIfPresent(Int.self, forKey: .files)) ?? 0)
        added = max(0, (try? c.decodeIfPresent(Int.self, forKey: .added)) ?? 0)
        removed = max(0, (try? c.decodeIfPresent(Int.self, forKey: .removed)) ?? 0)
        paths = (try? c.decodeIfPresent([String].self, forKey: .paths)) ?? []
    }
}

extension CoreAsk {
    /// The plan of an `ExitPlanMode` approval. Its answer is the person's,
    /// in the session: JR-Bar shows the plan and opens the session.
    public var isPlanApproval: Bool { detail?.plan != nil }
    /// There is more to show than the one line, so the card offers a chevron.
    public var hasDetail: Bool { detail != nil }
}

/// `ask.decision` (docs/CORE-PROTOCOL.md, "The decide lane").
public struct CoreAskDecision: Codable, Hashable, Sendable {
    /// Epoch at which the hold lapses and the agent's own prompt carries on.
    public var holdUntil: Double?
    /// An "Always allow" can be sent (Claude, with an allow rule offered).
    public var always: Bool
    /// Answered from JR-Bar. It stays true until the agent's own events
    /// close the request (the tool finished, or the turn ended), however
    /// long the approved tool runs; the daemon lets it go at the ask's outer
    /// lifetime (7 days).
    public var decided: Bool
    /// The questions of a held multiple-choice ask (Claude's
    /// AskUserQuestion), in the agent's order. Empty for a yes/no ask.
    public var choices: [CoreAskChoice]

    public init(holdUntil: Double? = nil, always: Bool = false, decided: Bool = false,
                choices: [CoreAskChoice] = []) {
        self.holdUntil = holdUntil
        self.always = always
        self.decided = decided
        self.choices = choices
    }

    enum CodingKeys: String, CodingKey {
        case always, decided, choices
        case holdUntil = "hold_until"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        holdUntil = try? c.decodeIfPresent(Double.self, forKey: .holdUntil)
        always = (try? c.decodeIfPresent(Bool.self, forKey: .always)) ?? false
        decided = (try? c.decodeIfPresent(Bool.self, forKey: .decided)) ?? false
        choices = (try? c.decodeIfPresent([CoreAskChoice].self, forKey: .choices)) ?? []
    }
}

/// One question of a held multiple-choice ask (`ask.decision.choices[]`).
/// The answer names `question` exactly and picks from `options` exactly:
/// `answers: {question: label}`, or a list of labels when `multi`.
public struct CoreAskChoice: Codable, Hashable, Sendable {
    public var question: String
    /// The agent's short chip for the question ("Framework"), when given.
    public var header: String?
    public var options: [String]
    public var multi: Bool

    public init(question: String, header: String? = nil, options: [String], multi: Bool = false) {
        self.question = question
        self.header = header
        self.options = options
        self.multi = multi
    }
}

public struct CoreSessionOpenTarget: Codable, Hashable, Sendable {
    public var kind: String
    public var value: String
    public var reason: String
}

/// Optional local observations. Missing facts remain unknown.
public struct CoreClaudeActivity: Codable, Hashable, Sendable {
    public struct Tasks: Codable, Hashable, Sendable {
        public var completed: Int
        public var observedTotal: Int
        public init(completed: Int, observedTotal: Int) {
            self.completed = completed
            self.observedTotal = observedTotal
        }
        enum CodingKeys: String, CodingKey { case completed; case observedTotal = "observed_total" }
    }
    public var model: String?
    public var tasks: Tasks?
    public var idleTeammates: Int?
    public var quotaAutoResume: String?
    public init(model: String? = nil, tasks: Tasks? = nil, idleTeammates: Int? = nil, quotaAutoResume: String? = nil) {
        self.model = model
        self.tasks = tasks
        self.idleTeammates = idleTeammates
        self.quotaAutoResume = quotaAutoResume
    }
    enum CodingKeys: String, CodingKey {
        case model, tasks
        case idleTeammates = "idle_teammates"
        case quotaAutoResume = "quota_auto_resume"
    }
}

public enum CoreSessionPhase: String, Codable, Sendable {
    case thinking, tool, waiting, idle, unknown
}

public enum CoreSessionAskKind: String, Codable, Sendable {
    case permission, input, approval, review, dialog
}

public struct CoreSession: Codable, Hashable, Sendable, Identifiable {
    public var id: String
    public var provider: String
    public var kind: String
    public var parent: String?
    public var label: String?
    /// The daemon's 8-character handle for the session (`short_id`), shown
    /// when the label is missing or is itself a UUID.
    public var shortId: String?
    public var project: String?
    public var cwd: String?
    /// Decoded for `SessionActivity.reduce` and the light explainer; the
    /// raw word is never displayed.
    public var mode: String?
    /// Decoded for `SessionActivity.reduce` and the light explainer; the
    /// raw word is never displayed.
    public var lifecycle: String?
    /// Decoded for `SessionActivity.reduce` (`user` counts as waiting);
    /// never displayed verbatim.
    public var nextActor: String?
    public var since: Double?
    /// Decoded for the light explainer's ordering and "… ago" phrasing;
    /// not itself displayed.
    public var updatedAt: Double?
    public var startedAt: Double?
    public var lastActivityAt: Double?
    public var phase: CoreSessionPhase?
    public var askKind: CoreSessionAskKind?
    public var t3ThreadId: String?
    public var stale: Bool
    public var pid: Int?
    public var origin: CoreOrigin?
    public var ask: CoreAsk?
    public var terminal: CoreTerminal?
    public var workers: Int
    /// How many of a main row's `workers` are waiting on a request that
    /// stays quiet because sub-agent asks are off (`workers_waiting`). nil
    /// when the daemon did not say (an older one, or a row that is not a
    /// main session): nothing is shown for that, never a zero. Information
    /// only: it is never an ask, and nothing lights, sounds or answers
    /// because of it.
    public var workersWaiting: Int?
    /// The family mailbox's active snooze (`snoozed_until`), when one
    /// covers this session.
    public var snoozedUntil: Double?
    /// A peer Mac's row (`remote:<machine>:` id namespace): not locally
    /// actionable — nothing here can raise its window or type its answer.
    public var remote: Bool
    /// The hook's last word for the session: the canonical event name
    /// (`PreToolUse`, `PostToolUse`, …), the tool it was about when one
    /// applied, and the message it carried. Facts, not state — a finished
    /// row's `event` is history rather than something happening now, and
    /// `message` can carry agent prose, so it needs bounding before it
    /// renders anywhere.
    public var event: String?
    public var tool: String?
    public var message: String?
    /// The separated record axes on the live session row — the same
    /// `session_axes` the roster carries, so a surface reading
    /// `state.sessions` (the tank) sees review/freshness without a
    /// roster fetch. nil on older daemons.
    public var axes: CoreSessionAxes?

    public var failureSignalUntil: Double?
    public var sourceIntegration: String?
    public var openTarget: CoreSessionOpenTarget?
    public var openTargetReason: String?
    public var groupId: String?
    public var unlinkedWorker: Bool
    /// False when working summarizes the group rather than this session.
    public var quotaWorking: Bool?
    /// Listed as working, but silent with no tool open: the daemon's word,
    /// and not counted as working anywhere. `updatedAt` is its last signal.
    public var quiet: Bool
    public var claudeActivity: CoreClaudeActivity?

    public init(id: String, provider: String, kind: String = "main", parent: String? = nil, label: String? = nil,
                shortId: String? = nil, cwd: String? = nil, mode: String? = nil, lifecycle: String? = nil, nextActor: String? = nil,
                since: Double? = nil, updatedAt: Double? = nil, stale: Bool = false, pid: Int? = nil,
                origin: CoreOrigin? = nil, ask: CoreAsk? = nil, terminal: CoreTerminal? = nil, workers: Int = 0,
                workersWaiting: Int? = nil, snoozedUntil: Double? = nil, remote: Bool = false,
                event: String? = nil, tool: String? = nil, message: String? = nil,
                axes: CoreSessionAxes? = nil, sourceIntegration: String? = nil,
                groupId: String? = nil, unlinkedWorker: Bool = false, failureSignalUntil: Double? = nil,
                quotaWorking: Bool? = nil, quiet: Bool = false, project: String? = nil, claudeActivity: CoreClaudeActivity? = nil) {
        self.id = id
        self.provider = ProviderID.canonical(provider)
        self.kind = kind
        self.parent = parent
        self.label = label
        self.shortId = shortId
        self.project = project
        self.cwd = cwd
        self.mode = mode
        self.lifecycle = lifecycle
        self.nextActor = nextActor
        self.since = since
        self.updatedAt = updatedAt
        self.stale = stale
        self.pid = pid
        self.origin = origin
        self.ask = ask
        self.terminal = terminal
        self.workers = workers
        self.workersWaiting = workersWaiting
        self.snoozedUntil = snoozedUntil
        self.remote = remote
        self.event = event
        self.tool = tool
        self.message = message
        self.axes = axes
        self.failureSignalUntil = failureSignalUntil
        self.groupId = groupId
        self.unlinkedWorker = unlinkedWorker
        self.quotaWorking = quotaWorking
        self.quiet = quiet
        self.claudeActivity = claudeActivity
        self.sourceIntegration = sourceIntegration
    }

    enum CodingKeys: String, CodingKey {
        case id, provider, kind, parent, label, project, cwd, mode, lifecycle, since, stale, pid, origin, ask, terminal, workers, remote
        case event, tool, message, axes, quiet
        case failureSignalUntil = "failure_signal_until"
        case groupId = "group_id"
        case unlinkedWorker = "unlinked_worker"
        case quotaWorking = "quota_working"
        case claudeActivity = "claude_activity"
        case sourceIntegration = "source_integration"
        case openTarget = "open_target"
        case openTargetReason = "open_target_reason"
        case workersWaiting = "workers_waiting"
        case shortId = "short_id"
        case nextActor = "next_actor"
        case updatedAt = "updated_at"
        case startedAt = "started_at"
        case lastActivityAt = "last_activity_at"
        case phase
        case askKind = "ask_kind"
        case t3ThreadId = "t3_thread_id"
        case snoozedUntil = "snoozed_until"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        provider = ProviderID.canonical(c.optional(String.self, forKey: .provider) ?? "unknown")
        kind = c.optional(String.self, forKey: .kind) ?? "main"
        parent = c.optional(String.self, forKey: .parent)
        label = c.optional(String.self, forKey: .label)
        shortId = c.optional(String.self, forKey: .shortId)
        project = c.optional(String.self, forKey: .project)
        cwd = c.optional(String.self, forKey: .cwd)
        mode = c.optional(String.self, forKey: .mode)
        lifecycle = c.optional(String.self, forKey: .lifecycle)
        nextActor = c.optional(String.self, forKey: .nextActor)
        since = c.optional(Double.self, forKey: .since)
        updatedAt = c.optional(Double.self, forKey: .updatedAt)
        startedAt = c.optional(Double.self, forKey: .startedAt)
        lastActivityAt = c.optional(Double.self, forKey: .lastActivityAt)
        phase = c.optional(CoreSessionPhase.self, forKey: .phase)
        askKind = c.optional(CoreSessionAskKind.self, forKey: .askKind)
        t3ThreadId = c.optional(String.self, forKey: .t3ThreadId)
        stale = try c.decodeIfPresent(Bool.self, forKey: .stale) ?? false
        pid = c.optional(Int.self, forKey: .pid)
        origin = c.optional(CoreOrigin.self, forKey: .origin)
        ask = try c.decodeIfPresent(CoreAsk.self, forKey: .ask)
        terminal = c.optional(CoreTerminal.self, forKey: .terminal)
        workers = c.optional(Int.self, forKey: .workers) ?? 0
        // Additive: absent from an older daemon, and a value of the wrong
        // type reads as "not said" rather than losing the row.
        workersWaiting = c.optional(Int.self, forKey: .workersWaiting).map { max(0, $0) }
        snoozedUntil = c.optional(Double.self, forKey: .snoozedUntil)
        remote = c.optional(Bool.self, forKey: .remote) ?? false
        event = c.optional(String.self, forKey: .event)
        tool = c.optional(String.self, forKey: .tool)
        message = c.optional(String.self, forKey: .message)
        axes = c.optional(CoreSessionAxes.self, forKey: .axes)
        failureSignalUntil = c.optional(Double.self, forKey: .failureSignalUntil)
        groupId = c.optional(String.self, forKey: .groupId)
        unlinkedWorker = c.optional(Bool.self, forKey: .unlinkedWorker) ?? false
        quotaWorking = c.optional(Bool.self, forKey: .quotaWorking)
        quiet = c.optional(Bool.self, forKey: .quiet) ?? false
        claudeActivity = c.optional(CoreClaudeActivity.self, forKey: .claudeActivity)
        sourceIntegration = c.optional(String.self, forKey: .sourceIntegration)
        openTarget = c.optional(CoreSessionOpenTarget.self, forKey: .openTarget)
        openTargetReason = c.optional(String.self, forKey: .openTargetReason)
    }
}

// MARK: Roster (W02/W08)

/// `list_roster`'s separated record axes (S7.3): execution outcome,
/// review state and freshness are three facts, never one colour.
public struct CoreSessionAxes: Codable, Hashable, Sendable {
    /// `succeeded` / `failed` / `unreported` (ended with no terminal
    /// word) / `none` (still running) / `unknown`.
    public var outcome: String?
    /// `pending` (still running) / `unreviewed` / `reviewed`.
    public var review: String?
    /// `live` / `delayed` / `unknown` — how fresh the row's own clock is,
    /// independent of outcome.
    public var freshness: String?

    public init(outcome: String? = nil, review: String? = nil, freshness: String? = nil) {
        self.outcome = outcome
        self.review = review
        self.freshness = freshness
    }
}

/// One `list_roster` row: the same `session_document` the panel shows,
/// plus the roster-only facts the panel's filter would have hidden.
public struct CoreRosterEntry: Codable, Hashable, Sendable, Identifiable {
    public var session: CoreSession
    /// `activity_model.RECORD_SCHEMA_VERSION` the daemon wrote.
    public var schema: Int
    /// A live ask pins the row against panel aging.
    public var pinned: Bool
    /// What the panel's aging filter would do with this row
    /// (`live` / `completion` / `hidden`) — a fact about the row, never a
    /// removal of it.
    public var visibility: String?
    public var axes: CoreSessionAxes?

    public var id: String { session.id }

    public init(session: CoreSession, schema: Int = 0, pinned: Bool = false,
                visibility: String? = nil, axes: CoreSessionAxes? = nil) {
        self.session = session
        self.schema = schema
        self.pinned = pinned
        self.visibility = visibility
        self.axes = axes
    }

    enum CodingKeys: String, CodingKey { case schema, pinned, visibility, axes }

    public init(from decoder: Decoder) throws {
        session = try CoreSession(from: decoder)
        let c = try decoder.container(keyedBy: CodingKeys.self)
        schema = (try? c.decodeIfPresent(Int.self, forKey: .schema)) ?? 0
        pinned = (try? c.decodeIfPresent(Bool.self, forKey: .pinned)) ?? false
        visibility = try? c.decodeIfPresent(String.self, forKey: .visibility)
        axes = try? c.decodeIfPresent(CoreSessionAxes.self, forKey: .axes)
    }
}

/// `list_roster`'s totals over the FULL retained set — computed before
/// scoping, so a scoped answer still reports what exists.
public struct CoreRosterCounts: Codable, Hashable, Sendable {
    public var total: Int
    public var workers: Int
    /// Rows carrying a live ask.
    public var attention: Int
    public var live: Int
    public var finished: Int
    /// Rows the panel's aging would hide — the roster's independence
    /// made visible.
    public var hiddenFromPanel: Int
    /// How many rows this scoped answer carried — `total` minus the
    /// scope cut.
    public var listed: Int

    enum CodingKeys: String, CodingKey {
        case total, workers, attention, live, finished, listed
        case hiddenFromPanel = "hidden_from_panel"
    }

    public init(total: Int = 0, workers: Int = 0, attention: Int = 0, live: Int = 0,
                finished: Int = 0, hiddenFromPanel: Int = 0, listed: Int = 0) {
        self.total = total
        self.workers = workers
        self.attention = attention
        self.live = live
        self.finished = finished
        self.hiddenFromPanel = hiddenFromPanel
        self.listed = listed
    }
}

/// The `list_roster` answer: the scoped cut plus the honest bounds.
public struct CoreRoster: Codable, Hashable, Sendable {
    public var sessions: [CoreRosterEntry]
    public var counts: CoreRosterCounts
    /// What the roster covers (the collector's retention); deeper
    /// history is `list_history`'s job — the document says so.
    public var coverage: JSONValue?

    enum CodingKeys: String, CodingKey { case sessions, counts, coverage }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        sessions = tolerantRows(
            CoreRosterEntry.self,
            try c.decodeIfPresent([JSONValue].self, forKey: .sessions)
        )
        counts = (try? c.decodeIfPresent(CoreRosterCounts.self, forKey: .counts)) ?? CoreRosterCounts()
        coverage = try? c.decodeIfPresent(JSONValue.self, forKey: .coverage)
    }
}

/// One `session_timeline` item — a transcript row projected for the
/// inspector: message, tool_use/tool_result (paired by `toolUseId`),
/// turn_end. `at` is the row's own stamp (occurrence); `recordedAt`
/// stays nil — per-row ingestion time was never kept (S7.2).
public struct CoreTimelineItem: Codable, Hashable, Sendable, Identifiable {
    public var id: Int { seq }
    public var seq: Int
    public var at: Double?
    /// Always nil on transcript rows — ingestion time is not recorded.
    public var recordedAt: Double?
    public var kind: String
    public var role: String?
    public var name: String?
    public var text: String?
    public var toolUseId: String?
    public var isError: Bool?
    public var sidechain: Bool?
    public var model: String?
    public var uuid: String?
    public var parentUuid: String?
    public var origin: String?
    /// Tool output and assistant text are untrusted content — never
    /// rendered as a command or an approval (T44).
    public var untrusted: Bool?

    enum CodingKeys: String, CodingKey {
        case seq, at, kind, role, name, text, model, uuid, origin, untrusted
        case recordedAt = "recorded_at"
        case toolUseId = "tool_use_id"
        case isError = "is_error"
        case sidechain
        case parentUuid = "parent_uuid"
    }

    public init(seq: Int, at: Double? = nil, kind: String, role: String? = nil,
                name: String? = nil, text: String? = nil, toolUseId: String? = nil,
                isError: Bool? = nil, sidechain: Bool? = nil, model: String? = nil,
                uuid: String? = nil, parentUuid: String? = nil,
                origin: String? = nil, untrusted: Bool? = nil,
                recordedAt: Double? = nil) {
        self.seq = seq
        self.at = at
        self.recordedAt = recordedAt
        self.kind = kind
        self.role = role
        self.name = name
        self.text = text
        self.toolUseId = toolUseId
        self.isError = isError
        self.sidechain = sidechain
        self.model = model
        self.uuid = uuid
        self.parentUuid = parentUuid
        self.origin = origin
        self.untrusted = untrusted
    }
}

/// A `session_timeline` page: the newest `limit` items before the
/// caller's `before` cursor, the next cursor for an older page, and the
/// named gaps (`transcript_not_found`, `unsupported_provider`,
/// `timeline_item_cap:N`).
public struct CoreTimelinePage: Codable, Hashable, Sendable {
    public var events: [CoreTimelineItem]
    public var hasMore: Bool
    public var nextBefore: Int?
    public var total: Int
    public var provider: String?
    public var file: String?
    public var gaps: [String]

    public init(events: [CoreTimelineItem] = [], hasMore: Bool = false,
                nextBefore: Int? = nil, total: Int = 0,
                provider: String? = nil, file: String? = nil,
                gaps: [String] = []) {
        self.events = events
        self.hasMore = hasMore
        self.nextBefore = nextBefore
        self.total = total
        self.provider = provider
        self.file = file
        self.gaps = gaps
    }

    enum CodingKeys: String, CodingKey {
        case events, gaps, total, source
        case hasMore = "has_more"
        case nextBefore = "next_before"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        events = tolerantRows(
            CoreTimelineItem.self,
            try c.decodeIfPresent([JSONValue].self, forKey: .events)
        )
        hasMore = (try? c.decodeIfPresent(Bool.self, forKey: .hasMore)) ?? false
        nextBefore = try? c.decodeIfPresent(Int.self, forKey: .nextBefore)
        total = (try? c.decodeIfPresent(Int.self, forKey: .total)) ?? events.count
        gaps = (try? c.decodeIfPresent([String].self, forKey: .gaps)) ?? []
        let source = try? c.decodeIfPresent(JSONValue.self, forKey: .source)
        provider = source?["provider"]?.stringValue
        file = source?["file"]?.stringValue
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(events, forKey: .events)
        try c.encode(hasMore, forKey: .hasMore)
        try c.encodeIfPresent(nextBefore, forKey: .nextBefore)
        try c.encode(total, forKey: .total)
        try c.encode(gaps, forKey: .gaps)
        var source: [String: JSONValue] = [:]
        if let provider { source["provider"] = .string(provider) }
        if let file { source["file"] = .string(file) }
        try c.encode(JSONValue.object(source), forKey: .source)
    }
}

/// One side of a `compare_sessions` document: the roster row's axes,
/// the transcript aggregate, and the ledger's interruption counts.
/// `activity` is nil with a named gap when no transcript exists;
/// `artifacts` is the files the run's edit tools named once its
/// transcript was read (nil otherwise); `model` is always nil.
public struct CoreRunSide: Codable, Hashable, Sendable {
    public var displayLabel: String {
        SessionLabel.display(label: label, shortId: nil, id: id,
                             provider: provider ?? id.components(separatedBy: ":").first ?? "", cwd: cwd)
    }

    public var id: String
    public var label: String?
    public var provider: String?
    public var cwd: String?
    public var lifecycle: String?
    public var mode: String?
    public var axes: CoreSessionAxes?
    public var remote: Bool
    public var activity: CoreRunActivity?
    public var interruptions: CoreRunInterruptions
    public var artifacts: CoreRunArtifacts?
    public var gaps: [String]

    enum CodingKeys: String, CodingKey {
        case id, label, provider, cwd, lifecycle, mode, axes, remote
        case activity, interruptions, artifacts, gaps
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        label = try? c.decodeIfPresent(String.self, forKey: .label)
        provider = try? c.decodeIfPresent(String.self, forKey: .provider)
        cwd = try? c.decodeIfPresent(String.self, forKey: .cwd)
        lifecycle = try? c.decodeIfPresent(String.self, forKey: .lifecycle)
        mode = try? c.decodeIfPresent(String.self, forKey: .mode)
        axes = try? c.decodeIfPresent(CoreSessionAxes.self, forKey: .axes)
        remote = (try? c.decodeIfPresent(Bool.self, forKey: .remote)) ?? false
        activity = try? c.decodeIfPresent(CoreRunActivity.self, forKey: .activity)
        interruptions = (try? c.decodeIfPresent(CoreRunInterruptions.self, forKey: .interruptions))
            ?? CoreRunInterruptions()
        artifacts = try? c.decodeIfPresent(CoreRunArtifacts.self, forKey: .artifacts)
        gaps = (try? c.decodeIfPresent([String].self, forKey: .gaps)) ?? []
    }
}

/// The transcript aggregate for one side: message/tool counts, tool
/// failures and retried calls, the tool histogram, and the run's span.
public struct CoreRunActivity: Codable, Hashable, Sendable {
    public var userMessages: Int
    public var assistantMessages: Int
    public var toolUses: Int
    public var toolFailures: Int
    public var retriedTools: Int
    public var turnEnds: Int
    public var sidechainRows: Int
    public var tools: [String: Int]
    public var span: CoreRunSpan?
    public var file: String?

    enum CodingKeys: String, CodingKey {
        case counts, tools, span, file
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let counts = try? c.decodeIfPresent(JSONValue.self, forKey: .counts)
        userMessages = counts?["user_messages"]?.intValue ?? 0
        assistantMessages = counts?["assistant_messages"]?.intValue ?? 0
        toolUses = counts?["tool_uses"]?.intValue ?? 0
        toolFailures = counts?["tool_failures"]?.intValue ?? 0
        retriedTools = counts?["retried_tools"]?.intValue ?? 0
        turnEnds = counts?["turn_ends"]?.intValue ?? 0
        sidechainRows = counts?["sidechain_rows"]?.intValue ?? 0
        tools = (try? c.decodeIfPresent([String: Int].self, forKey: .tools)) ?? [:]
        span = try? c.decodeIfPresent(CoreRunSpan.self, forKey: .span)
        file = try? c.decodeIfPresent(String.self, forKey: .file)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(JSONValue.object([
            "user_messages": .number(Double(userMessages)),
            "assistant_messages": .number(Double(assistantMessages)),
            "tool_uses": .number(Double(toolUses)),
            "tool_failures": .number(Double(toolFailures)),
            "retried_tools": .number(Double(retriedTools)),
            "turn_ends": .number(Double(turnEnds)),
            "sidechain_rows": .number(Double(sidechainRows)),
        ]), forKey: .counts)
        try c.encode(tools, forKey: .tools)
        try c.encodeIfPresent(span, forKey: .span)
        try c.encodeIfPresent(file, forKey: .file)
    }
}

/// `span{first_at,last_at,duration_s}` — the transcript's own bounds.
public struct CoreRunSpan: Codable, Hashable, Sendable {
    public var firstAt: Double?
    public var lastAt: Double?
    public var durationS: Double?

    enum CodingKeys: String, CodingKey {
        case firstAt = "first_at", lastAt = "last_at", durationS = "duration_s"
    }
}

/// Ledger-derived interruption counts for the run's agent id.
public struct CoreRunInterruptions: Codable, Hashable, Sendable {
    public var asked: Int
    public var blocked: Int
    public var completed: Int

    public init(asked: Int = 0, blocked: Int = 0, completed: Int = 0) {
        self.asked = asked
        self.blocked = blocked
        self.completed = completed
    }
}

/// `compare_sessions`: two sides plus `shared` facts and `warnings` —
/// `not_a_controlled_benchmark` is always present (S7.4: uncontrolled
/// runs are not a fair model comparison).
public struct CoreRunComparison: Codable, Hashable, Sendable {
    public var a: CoreRunSide
    public var b: CoreRunSide
    public var sharedProvider: Bool
    public var sharedWorkspace: Bool
    /// Always nil — the roster tracks no per-session model.
    public var sharedModel: Bool?
    public var warnings: [String]
    public var gaps: [String]
    public var generatedAt: Double?

    enum CodingKeys: String, CodingKey {
        case a, b, warnings, gaps, shared
        case generatedAt = "generated_at"
    }

    private enum SharedKeys: String, CodingKey { case provider, workspace, model }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        a = try c.decode(CoreRunSide.self, forKey: .a)
        b = try c.decode(CoreRunSide.self, forKey: .b)
        warnings = (try? c.decodeIfPresent([String].self, forKey: .warnings)) ?? []
        gaps = (try? c.decodeIfPresent([String].self, forKey: .gaps)) ?? []
        generatedAt = try? c.decodeIfPresent(Double.self, forKey: .generatedAt)
        let shared = try? c.nestedContainer(keyedBy: SharedKeys.self, forKey: .shared)
        sharedProvider = (try? shared?.decodeIfPresent(Bool.self, forKey: .provider)) ?? false
        sharedWorkspace = (try? shared?.decodeIfPresent(Bool.self, forKey: .workspace)) ?? false
        sharedModel = try? shared?.decodeIfPresent(Bool.self, forKey: .model)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode(a, forKey: .a)
        try c.encode(b, forKey: .b)
        try c.encode(warnings, forKey: .warnings)
        try c.encode(gaps, forKey: .gaps)
        try c.encodeIfPresent(generatedAt, forKey: .generatedAt)
        var shared = c.nestedContainer(keyedBy: SharedKeys.self, forKey: .shared)
        try shared.encode(sharedProvider, forKey: .provider)
        try shared.encode(sharedWorkspace, forKey: .workspace)
        try shared.encodeIfPresent(sharedModel, forKey: .model)
    }
}

/// The `replay_events` reply for the Replay surface: journaled event
/// frames plus the coverage the view must state — `retained`/`dropped`
/// are the journal's bounds, `resyncRequired`+`reason` the honest
/// refusal a foreign/expired cursor gets.
public struct CoreReplayPage: Hashable, Sendable {
    public var events: [CoreEvent]
    public var stream: String?
    public var retained: Int
    public var dropped: Int
    public var resyncRequired: Bool
    public var reason: String?
    public var cursor: String?

    public init(events: [CoreEvent] = [], stream: String? = nil,
                retained: Int = 0, dropped: Int = 0,
                resyncRequired: Bool = false, reason: String? = nil,
                cursor: String? = nil) {
        self.events = events
        self.stream = stream
        self.retained = retained
        self.dropped = dropped
        self.resyncRequired = resyncRequired
        self.reason = reason
        self.cursor = cursor
    }
}

public struct CoreDevice: Codable, Hashable, Sendable, Identifiable {
    public var id: String
    public var kind: String
    public var name: String?
    public var path: String?
    public var leds: Int?
    public var connected: Bool?
    public var enabled: Bool?
    /// As sent: the Pro reports a percent (79), the lights document a
    /// fraction (0.79). `brightnessFraction` normalises.
    public var brightness: Double?
    public var linked: Bool?
    /// Decoded for forward headroom; nothing displays the device's last
    /// write time.
    public var lastWrite: Double?
    public var error: String?
    /// How the writes are going (`state.devices[].write_health`), nil
    /// before the first one: the card can say why the strip looks wrong.
    public var writeHealth: CoreWriteHealth?

    public init(id: String, kind: String, name: String? = nil, path: String? = nil, leds: Int? = nil,
                connected: Bool? = nil, enabled: Bool? = nil, brightness: Double? = nil, linked: Bool? = nil,
                lastWrite: Double? = nil, error: String? = nil, writeHealth: CoreWriteHealth? = nil) {
        self.id = id
        self.kind = kind
        self.name = name
        self.path = path
        self.leds = leds
        self.connected = connected
        self.enabled = enabled
        self.brightness = brightness
        self.linked = linked
        self.lastWrite = lastWrite
        self.error = error
        self.writeHealth = writeHealth
    }

    public var brightnessFraction: Double? {
        guard let brightness else { return nil }
        return brightness > 1.0 ? min(1, brightness / 100.0) : max(0, brightness)
    }

    /// Screen Bar rows say `enabled`, hardware rows say `connected`.
    public var isPresent: Bool { connected ?? enabled ?? false }

    enum CodingKeys: String, CodingKey {
        case id, kind, name, path, leds, connected, enabled, brightness, linked, error
        case lastWrite = "last_write"
        case writeHealth = "write_health"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "unknown"
        name = try c.decodeIfPresent(String.self, forKey: .name)
        path = try c.decodeIfPresent(String.self, forKey: .path)
        leds = try c.decodeIfPresent(Int.self, forKey: .leds)
        connected = try c.decodeIfPresent(Bool.self, forKey: .connected)
        enabled = try c.decodeIfPresent(Bool.self, forKey: .enabled)
        brightness = try c.decodeIfPresent(Double.self, forKey: .brightness)
        linked = try c.decodeIfPresent(Bool.self, forKey: .linked)
        lastWrite = try c.decodeIfPresent(Double.self, forKey: .lastWrite)
        error = try c.decodeIfPresent(String.self, forKey: .error)
        // Tolerant: a malformed health line must never cost the device row.
        writeHealth = try? c.decodeIfPresent(CoreWriteHealth.self, forKey: .writeHealth)
    }
}

/// `state.devices[].write_health`: the last write's latency, how many
/// programs the safety compiler had to change, and how many never reached
/// the device -- with the last refusal's reason. Counts since the daemon
/// started.
public struct CoreWriteHealth: Codable, Hashable, Sendable {
    public var latencyMs: Int?
    public var writes: Int?
    public var transformed: Int?
    public var refused: Int?
    public var lastRefusal: String?
    public var lastRefusalAt: Double?
    /// The latest attempt never reached the device: failing now, not once.
    public var failing: Bool?

    enum CodingKeys: String, CodingKey {
        case writes, transformed, refused, failing
        case latencyMs = "latency_ms"
        case lastRefusal = "last_refusal"
        case lastRefusalAt = "last_refusal_at"
    }
}

/// One usage window of one provider.
///
/// A window the account does not have is **absent** — no entry at all. A
/// window that exists but whose provider stated no number is **unknown**:
/// it arrives with `used_pct: null`, and `usedPct` is nil. Reading that as
/// zero drew a full green bar and said "plenty left" about a window nobody
/// had measured, which is a confident lie; every consumer has to render it
/// as unknown (CORE-PROTOCOL, "Three states, never two").
public struct CoreUsageWindow: Codable, Hashable, Sendable, Identifiable {
    /// The daemon's window key (`five-hour`, `weekly`, `daily`, `credits`, …) when it sends one.
    public var key: String?
    public var name: String
    /// How much of the window is spent, 0…100 — nil when the provider
    /// stated no number. Never substitute a number for nil.
    public var usedPct: Double?
    public var resetsAt: Double?
    /// Per-window pace projection; the daemon emits it for every measured
    /// window, not only the primary one.
    public var forecast: CoreUsageForecast?
    /// False when the provider's own catalog does not know this lane:
    /// evidence, never an applicable constraint (it must not drive the
    /// featured-window pick or an interruption).
    public var bindable: Bool
    /// Which source read this window when the daemon says (`claude-oauth`,
    /// `claude-statusline`, `cliproxy`, `opencode-go-api`); nil from a
    /// daemon that predates the field.
    public var source: String? = nil
    /// True for a figure the provider reports only for reference (OpenCode
    /// Go's monthly window): a line under the rings, never a ring. False
    /// from a daemon that predates the field.
    public var detail: Bool = false
    public var elapsed: Bool = false
    public var lastUsedPct: Double? = nil

    var hasMalformedQuota = false

    public var id: String { key ?? name }

    /// The panel's short label for the window: `5h`, `7d`, `Daily`, `Monthly`, `Credits`.
    public var shortName: String { UsageWindowLabel.short(id: key, name: name) }

    /// The expanded label for captions and tooltips: `5-hour`, `7-day`, or
    /// the daemon's own name when it is already a word.
    public var longName: String { UsageWindowLabel.long(id: key, name: name) }

    /// The window exists and nobody said how full it is.
    public var isUnknown: Bool { usedPct == nil }

    /// The percent column: `42%`, or an em dash when there is no reading.
    /// Every surface uses the same two characters for "unknown".
    public var percentText: String { UsageNumber.used(usedPct) }

    /// What VoiceOver and the tooltips say: "42 percent used", or
    /// "no reading" — never "0 percent used".
    public var spokenPercent: String { UsageWindowLabel.spoken(usedPct) }

    public init(key: String? = nil, name: String, usedPct: Double?, resetsAt: Double? = nil,
                forecast: CoreUsageForecast? = nil, bindable: Bool = true) {
        self.key = key
        self.name = name
        self.usedPct = usedPct
        self.resetsAt = resetsAt
        self.forecast = forecast
        self.bindable = bindable
    }

    enum CodingKeys: String, CodingKey {
        case name, bindable
        case key = "id"
        case usedPct = "used_pct"
        case resetsAt = "resets_at"
        case forecast
        case source
        case detail
        case elapsed
        case lastUsedPct = "last_used_pct"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        var malformedQuota = false
        key = c.optional(String.self, forKey: .key, malformed: &malformedQuota)
        name = c.optional(String.self, forKey: .name, malformed: &malformedQuota) ?? key ?? "?"
        // `null` is the daemon saying "the window exists, nobody measured
        // it". A malformed value is no better a reading than a missing one,
        // and neither may become a number.
        usedPct = c.optional(Double.self, forKey: .usedPct, malformed: &malformedQuota)
        resetsAt = c.optional(Double.self, forKey: .resetsAt, malformed: &malformedQuota)
        forecast = c.optional(CoreUsageForecast.self, forKey: .forecast, malformed: &malformedQuota)
        bindable = c.optional(Bool.self, forKey: .bindable, malformed: &malformedQuota) ?? true
        source = c.optional(String.self, forKey: .source)
        detail = c.optional(Bool.self, forKey: .detail, malformed: &malformedQuota) ?? false
        elapsed = c.optional(Bool.self, forKey: .elapsed, malformed: &malformedQuota) ?? false
        lastUsedPct = c.optional(Double.self, forKey: .lastUsedPct, malformed: &malformedQuota)
        hasMalformedQuota = malformedQuota || [usedPct, resetsAt, lastUsedPct].contains { $0?.isFinite == false }
        if elapsed || hasMalformedQuota { usedPct = nil }
    }
}

public struct CoreUsageForecast: Codable, Hashable, Sendable {
    public var exhaustsAt: Double?
    public var pace: String?
    /// Why a `guarded` pace has no date (T28): `insufficient_samples`,
    /// `insufficient_span`, `reset_boundary`, `stale_samples`,
    /// `clock_regressed`. Nil on a real pace.
    public var reason: String?
    public var samples: Int?
    public var ratePctPerHour: Double?
    /// This Mac's agents spending the window now; nil when nobody counted.
    public var working: Int?

    public init(exhaustsAt: Double? = nil, pace: String? = nil, reason: String? = nil,
                samples: Int? = nil, ratePctPerHour: Double? = nil, working: Int? = nil) {
        self.exhaustsAt = exhaustsAt
        self.pace = pace
        self.reason = reason
        self.samples = samples
        self.ratePctPerHour = ratePctPerHour
        self.working = working
    }

    enum CodingKeys: String, CodingKey {
        case pace, reason, samples, working
        case exhaustsAt = "exhausts_at"
        case ratePctPerHour = "rate_pct_per_hour"
    }
}

/// `usage.providers[].tokens`: the provider's own counters at
/// `observed_at` — input, cached-input and output tokens for whatever
/// period the provider reports on. They ride the provider's `fidelity`:
/// a stale or derived snapshot's counts are stale or derived counts, and
/// a snapshot that counted nothing sends zeroes rather than omitting the
/// block.
public struct CoreUsageTokens: Codable, Hashable, Sendable {
    public var input: Int
    public var cachedInput: Int
    public var output: Int

    /// Everything the provider counted, cache reads included.
    public var total: Int { input.saturatingAdd(cachedInput).saturatingAdd(output) }

    public init(input: Int = 0, cachedInput: Int = 0, output: Int = 0) {
        self.input = input
        self.cachedInput = cachedInput
        self.output = output
    }

    enum CodingKeys: String, CodingKey {
        case input, output
        case cachedInput = "cached_input"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        // Counters are integers on the wire; a daemon that sends a float
        // loses nothing by having it truncated.
        func counter(_ key: CodingKeys) throws -> Int {
            guard c.contains(key) else { return 0 }
            if let value = try? c.decode(Int.self, forKey: key) { return max(0, value) }
            let number = try c.decode(Double.self, forKey: key)
            guard let count = Int(clampingFinite: number, to: 0...Int.max) else {
                throw DecodingError.dataCorruptedError(forKey: key, in: c, debugDescription: "Invalid token count.")
            }
            return count
        }
        input = try counter(.input)
        cachedInput = try counter(.cachedInput)
        output = try counter(.output)
    }
}

/// The daemon's pick for "the lane worth watching" (S6.4): the least
/// headroom among windows the provider's own catalog knows (`bindable`)
/// and actually measured. `reason` is `only_measured` or
/// `least_headroom`; `candidates` is how many windows were eligible.
public struct CoreConstrainedLane: Codable, Hashable, Sendable {
    public var id: String?
    public var name: String
    public var usedPct: Double?
    public var resetsAt: Double?
    public var reason: String?
    public var candidates: Int

    public init(id: String? = nil, name: String, usedPct: Double? = nil, resetsAt: Double? = nil,
                reason: String? = nil, candidates: Int = 0) {
        self.id = id
        self.name = name
        self.usedPct = usedPct
        self.resetsAt = resetsAt
        self.reason = reason
        self.candidates = candidates
    }

    enum CodingKeys: String, CodingKey {
        case id, name, reason, candidates
        case usedPct = "used_pct"
        case resetsAt = "resets_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try? c.decodeIfPresent(String.self, forKey: .id)
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? "?"
        usedPct = try? c.decodeIfPresent(Double.self, forKey: .usedPct)
        resetsAt = try? c.decodeIfPresent(Double.self, forKey: .resetsAt)
        reason = try? c.decodeIfPresent(String.self, forKey: .reason)
        candidates = (try? c.decodeIfPresent(Int.self, forKey: .candidates)) ?? 0
    }

    /// One clause explaining the pick — never a bare enum word.
    public var explanation: String {
        switch reason {
        case "only_measured": return "the only measured window"
        case "least_headroom":
            return candidates > 1 ? "least headroom of \(candidates) measured windows" : "least headroom"
        default: return "most constrained window"
        }
    }
}

public struct CoreProviderUsage: Codable, Hashable, Sendable, Identifiable {
    public var id: String
    public var windows: [CoreUsageWindow]
    public var fidelity: String?
    public var state: String?
    public var forecast: CoreUsageForecast?
    /// Plan, account label and fidelity when the daemon knows them
    /// (app-proposed; `usage_history` carries the same block).
    public var account: UsageAccount?
    /// The daemon's fix-it hint when the source is not `ready` ("Reconnect
    /// Claude", "Run grok login") and the reason word behind it
    /// (`authentication_required`, `browser_session_not_imported`).
    public var action: String?
    public var reason: String?
    /// Which configured account this reading belongs to — two accounts of
    /// one provider arrive as two rows sharing `id`, distinguished here.
    public var instance: String?
    public var instanceLabel: String? = nil
    /// False when the provider has no quota source at all (Pi, Kiro, …):
    /// a "meters" checkbox for it would be a dead control.
    public var quotaSource: Bool
    /// The provider's token counters at `observed_at`; absent when the
    /// daemon predates the field, present (possibly all-zero) otherwise.
    public var tokens: CoreUsageTokens?
    /// The daemon's own cost estimate for the snapshot's period — an
    /// estimate from list prices, never an invoice.
    public var estimatedCostUSD: Double?
    /// A credit balance, for providers that bill in credits rather than
    /// percent-of-window.
    public var creditsRemaining: Double?
    /// When the daemon last asked the provider (epoch seconds). A failed
    /// poll moves it to now while the card keeps its last good numbers, so
    /// it is the age of the attempt, not of the reading: `readingAt` is the
    /// age a stale lane should name.
    public var observedAt: Double?
    /// When the numbers, tokens and cost on this row were actually read
    /// (epoch seconds), never later than `observedAt`. Equal to it on a live
    /// reading and earlier on a stale one that kept its last good numbers.
    /// Nil from a daemon that predates the field.
    public var readAt: Double?
    /// The window the daemon says is worth watching — least headroom of
    /// the applicable measured lanes, with its reason — so the card can
    /// lead with it and say why (S6.4). Nil when nothing applicable was
    /// measured.
    public var constrained: CoreConstrainedLane?
    /// The provider status feed's live incident ("Anthropic: Elevated
    /// errors") — the daemon already stamps it on the snapshot and drops
    /// it the moment the feed goes quiet or stale, so a non-nil value
    /// here is current by construction. An outage on the vendor's side,
    /// never a quota verdict.
    public var incident: String?
    /// Unused limit-reset credits the provider reports (a Codex reset
    /// credit): a count to show, never something the app redeems. Nil
    /// when no source stated one.
    public var tokenHistoryState: String? = nil
    public var resetCredits: Int? = nil
    public var availability: String? = nil
    public var statusText: String? = nil
    public var lastGoodAgeSeconds: Double? = nil
    public var panelVisible: Bool = true
    public var actionKind: String? = nil
    var hasMalformedQuota = false

    /// An absent provider has no panel row to show. Explicitly hidden rows
    /// keep their control so the person can restore them.
    public var canSetPanelVisibility: Bool { availability != "absent" }

    public init(id: String, windows: [CoreUsageWindow] = [], fidelity: String? = nil, state: String? = nil, forecast: CoreUsageForecast? = nil,
                account: UsageAccount? = nil, action: String? = nil, reason: String? = nil,
                instance: String? = nil, instanceLabel: String? = nil, quotaSource: Bool = true, tokens: CoreUsageTokens? = nil,
                estimatedCostUSD: Double? = nil, creditsRemaining: Double? = nil, observedAt: Double? = nil,
                constrained: CoreConstrainedLane? = nil, incident: String? = nil, readAt: Double? = nil) {
        self.id = id
        self.windows = windows
        self.fidelity = fidelity
        self.state = state
        self.forecast = forecast
        self.account = account
        self.action = action
        self.reason = reason
        self.instance = instance
        self.instanceLabel = instanceLabel
        self.quotaSource = quotaSource
        self.tokens = tokens
        self.estimatedCostUSD = estimatedCostUSD
        self.creditsRemaining = creditsRemaining
        self.observedAt = observedAt
        self.readAt = readAt
        self.constrained = constrained
        self.incident = incident
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        var malformedQuota = false
        id = try c.decode(String.self, forKey: .id)
        windows = c.optional([CoreUsageWindow].self, forKey: .windows, malformed: &malformedQuota) ?? []
        fidelity = c.optional(String.self, forKey: .fidelity, malformed: &malformedQuota)
        state = c.optional(String.self, forKey: .state, malformed: &malformedQuota)
        forecast = c.optional(CoreUsageForecast.self, forKey: .forecast, malformed: &malformedQuota)
        account = c.optional(UsageAccount.self, forKey: .account)
        action = c.optional(String.self, forKey: .action)
        reason = c.optional(String.self, forKey: .reason)
        instance = try c.decodeIfPresent(String.self, forKey: .instance)
        instanceLabel = c.optional(String.self, forKey: .instanceLabel)
        quotaSource = c.optional(Bool.self, forKey: .quotaSource, malformed: &malformedQuota) ?? true
        tokens = c.optional(CoreUsageTokens.self, forKey: .tokens, malformed: &malformedQuota)
        estimatedCostUSD = c.optional(Double.self, forKey: .estimatedCostUSD, malformed: &malformedQuota)
        creditsRemaining = c.optional(Double.self, forKey: .creditsRemaining, malformed: &malformedQuota)
        observedAt = c.optional(Double.self, forKey: .observedAt).flatMap { $0.isFinite ? $0 : nil }
        readAt = c.optional(Double.self, forKey: .readAt).flatMap { $0.isFinite ? $0 : nil }
        constrained = c.optional(CoreConstrainedLane.self, forKey: .constrained, malformed: &malformedQuota)
        incident = c.optional(String.self, forKey: .incident)
        tokenHistoryState = c.optional(String.self, forKey: .tokenHistoryState)
        let credits = c.optional(Int.self, forKey: .resetCredits, malformed: &malformedQuota)
        resetCredits = credits.map { max(0, $0) }
        availability = c.optional(String.self, forKey: .availability)
        statusText = c.optional(String.self, forKey: .statusText)
        lastGoodAgeSeconds = c.optional(Double.self, forKey: .lastGoodAgeSeconds, malformed: &malformedQuota)
        panelVisible = c.optional(Bool.self, forKey: .panelVisible) ?? true
        actionKind = c.optional(String.self, forKey: .actionKind)
        hasMalformedQuota = malformedQuota || windows.contains(where: \.hasMalformedQuota)
            || [estimatedCostUSD, creditsRemaining, lastGoodAgeSeconds].contains { $0?.isFinite == false }
        if hasMalformedQuota {
            state = "stale"
            fidelity = "stale"
            windows = []
            forecast = nil
            tokens = nil
            estimatedCostUSD = nil
            creditsRemaining = nil
            resetCredits = nil
            constrained = nil
            observedAt = nil
            readAt = nil
            lastGoodAgeSeconds = nil
        }
    }

    /// A status needs its own panel row even when no window has a number.
    public var foldsIntoQuietPanelRow: Bool {
        if statusText != nil { return false }
        if windows.isEmpty { return true }
        if let state = state?.lowercased(), state == "disabled" || state == "source_not_found" { return true }
        if isStale || incident?.isEmpty == false { return false }
        return windows.allSatisfy { ($0.usedPct ?? 1) < 0.5 }
    }

    /// Stable identity across multi-account rows of the same provider;
    /// the default instance collapses to the bare id.
    public var identity: String {
        guard let instance, !instance.isEmpty, instance != "default" else { return id }
        return "\(id)|\(instance)"
    }

    enum CodingKeys: String, CodingKey {
        case id, windows, fidelity, state, forecast, account, action, reason, instance, tokens, constrained, incident
        case instanceLabel = "instance_label"
        case quotaSource = "quota_source"
        case estimatedCostUSD = "estimated_cost_usd"
        case creditsRemaining = "credits_remaining"
        case observedAt = "observed_at"
        case readAt = "read_at"
        case resetCredits = "reset_credits"
        case availability
        case statusText = "status_text"
        case lastGoodAgeSeconds = "last_good_age_seconds"
        case panelVisible = "panel_visible"
        case actionKind = "action_kind"
        case tokenHistoryState = "token_history_state"
    }

    /// When these numbers were read: `readAt`, else `observedAt` (a daemon
    /// that predates the field read them when it observed). The age a card
    /// says "read ... ago" from.
    public var readingAt: Double? { readAt ?? observedAt }

    /// `not_signed_in`, `signed_out`, `unauthenticated`, `no_auth`: the CLI
    /// has to log in before the daemon can read anything.
    public var isSignedOut: Bool {
        guard let state = state?.lowercased() else { return false }
        return state.contains("sign") || state.contains("auth") || state.contains("login")
    }

    /// The person has not turned this provider's usage on (`needs_consent`
    /// with reason `usage_not_turned_on`): nothing was asked and no sign-in
    /// was read, so the card says so instead of showing a number.
    public var usageIsOff: Bool {
        reason == Self.usageOffReason
    }

    /// The daemon's reason word for it (`provider_usage_platform.USAGE_OFF_REASON`).
    public static let usageOffReason = "usage_not_turned_on"

    /// Anything the daemon did not measure directly (`derived`, `estimated`, …).
    public var isDerived: Bool {
        guard let fidelity else { return false }
        return fidelity != "official"
    }

    /// The daemon marks the reading stale, by state or by fidelity: the
    /// last refresh did not land, so the figures are the last ones that
    /// did.
    public var isStale: Bool {
        state?.lowercased() == "stale" || fidelity?.lowercased() == "stale"
    }

    /// A broken source's fix: the daemon's fix-it ("Reconnect Claude",
    /// "Run grok login") on a stale reading, trimmed. Nil for a healthy
    /// source, and for a stale one with nothing to do about it. A
    /// window past its reset names this instead of waiting for a new
    /// reading, since none comes until the person acts.
    public var staleFix: String? {
        guard isStale, let action = action?.trimmingCharacters(in: .whitespaces), !action.isEmpty else { return nil }
        return action
    }

    /// The card's problem is a sign-in, so **Fix sign-in** is its one button:
    /// the provider is signed out, or its last read failed on authentication
    /// (a stale card whose copy of the sign-in expired). Any other not-ready
    /// state keeps the daemon's own fix-it.
    public var offersSignInFix: Bool {
        if isSignedOut { return true }
        return reason?.lowercased() == "authentication_required"
    }

    /// One click signs this account in again. An access or import step the
    /// daemon also sends as a sign-in keeps its own words.
    public var signsInWithOneClick: Bool {
        let otherSteps: [String?] = ["claude_keychain_access_lost", "browser_consent_required", "browser_session_not_imported",
                          "browser_token_unavailable"]
        return ["sign_in", "resign_in"].contains(actionKind) && !otherSteps.contains(reason)
    }

    /// The window every surface leads with — the Usage Center's
    /// headline, the menu-bar meter, the notch card's meter, the Screen
    /// Bar's ear ring: the daemon's `constrained` pick when it names a
    /// real window (least headroom of the applicable measured lanes),
    /// the same least-headroom rule computed locally when it does not,
    /// else the 5h convention. A weekly lane at 100 % outranks a 5h
    /// lane with headroom: the tighter constraint is always the story,
    /// never the shorter clock. One rule, one place — a provider can
    /// never read 17 % in the notch and 100 % in the menu bar.
    public var headlineWindow: CoreUsageWindow? {
        if let constrained,
           let match = windows.first(where: { $0.id == constrained.id || $0.name == constrained.name }) {
            return match
        }
        let measured = windows.filter { $0.bindable && $0.usedPct != nil }
        if let worst = measured.max(by: { ($0.usedPct ?? 0) < ($1.usedPct ?? 0) }) {
            return worst
        }
        return conventionalWindow
    }

    /// The 5h convention: what the pick would be before exhaustion is
    /// consulted — the baseline a "Watching it" note compares against
    /// when the constrained pick differs.
    public var conventionalWindow: CoreUsageWindow? {
        windows.first { $0.name.lowercased() == "5h" } ?? windows.first
    }
}

public struct CoreUsage: Codable, Hashable, Sendable {
    public var privacyMode: Bool?
    public var refreshedAt: Double?
    public var providers: [CoreProviderUsage]

    public init(refreshedAt: Double? = nil, providers: [CoreProviderUsage] = [], privacyMode: Bool? = nil) {
        self.privacyMode = privacyMode
        self.refreshedAt = refreshedAt
        self.providers = providers
    }

    enum CodingKeys: String, CodingKey {
        case privacyMode = "privacy_mode"
        case providers
        case refreshedAt = "refreshed_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        privacyMode = try c.decodeIfPresent(Bool.self, forKey: .privacyMode)
        refreshedAt = try c.decodeIfPresent(Double.self, forKey: .refreshedAt)
        guard refreshedAt?.isFinite != false else {
            throw DecodingError.dataCorruptedError(forKey: .refreshedAt, in: c, debugDescription: "Invalid quota timestamp.")
        }
        let rows = c.contains(.providers) ? try c.decode(LenientRows<CoreProviderUsage>.self, forKey: .providers) : nil
        providers = (rows?.values ?? []).firstRows(by: \.identity)
    }
}

public struct CoreClosedLid: Codable, Hashable, Sendable {
    public var policy: String?
    public var holding: Bool?
    public var helperInstalled: Bool?
    /// The lid as the daemon last read it; nil while it has no reading.
    public var lidClosed: Bool?
    /// The daemon asks for sleep when the hold drops with the lid shut.
    public var sleepsOnRelease: Bool?
    public var lastSleepAt: Double?
    public var sleepError: String?
    public var error: String?

    enum CodingKeys: String, CodingKey {
        case policy, holding, error
        case helperInstalled = "helper_installed"
        case lidClosed = "lid_closed"
        case sleepsOnRelease = "sleeps_on_release"
        case lastSleepAt = "last_sleep_at"
        case sleepError = "sleep_error"
    }
}

extension CoreClosedLid {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        policy = c.optional(String.self, forKey: .policy)
        holding = c.optional(Bool.self, forKey: .holding)
        helperInstalled = c.optional(Bool.self, forKey: .helperInstalled)
        lidClosed = c.optional(Bool.self, forKey: .lidClosed)
        sleepsOnRelease = c.optional(Bool.self, forKey: .sleepsOnRelease)
        lastSleepAt = c.optional(Double.self, forKey: .lastSleepAt)
        sleepError = c.optional(String.self, forKey: .sleepError)
        error = c.optional(String.self, forKey: .error)
    }
}

/// The person's own keep-awake request (`state.power.hold.lease`): for a
/// duration (`until` is its end), until the named sessions finish
/// (`kind == "agents"`, `until` is the backstop), until turned off
/// (`kind == "indefinite"`, no `until`), or while one process runs
/// (`kind == "process"`: `pid`, and `label`, its short name — never its
/// arguments; `until` is the day-long backstop).
public struct CoreAwakeLease: Codable, Hashable, Sendable {
    public var kind: String?
    public var startedAt: Double?
    public var until: Double?
    public var sessions: [String]?
    public var display: Bool?
    public var source: String?
    public var pid: Int?
    public var label: String?

    enum CodingKeys: String, CodingKey {
        case kind, until, sessions, display, source, pid, label
        case startedAt = "started_at"
    }

    public init(kind: String? = nil, startedAt: Double? = nil, until: Double? = nil,
                sessions: [String]? = nil, display: Bool? = nil, source: String? = nil,
                pid: Int? = nil, label: String? = nil) {
        self.kind = kind
        self.startedAt = startedAt
        self.until = until
        self.sessions = sessions
        self.display = display
        self.source = source
        self.pid = pid
        self.label = label
    }

    public var waitsOnAgents: Bool { kind == "agents" }
    public var waitsOnProcess: Bool { kind == "process" }

    /// Seconds left on a duration lease; nil for the other two shapes,
    /// whose end is not a countdown.
    public func remaining(now: Double) -> Double? {
        guard kind == "duration", let until else { return nil }
        return max(0, until - now)
    }
}

extension CoreAwakeLease {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = c.optional(String.self, forKey: .kind)
        startedAt = c.optional(Double.self, forKey: .startedAt)
        until = c.optional(Double.self, forKey: .until)
        sessions = c.optional([String].self, forKey: .sessions)
        display = c.optional(Bool.self, forKey: .display)
        source = c.optional(String.self, forKey: .source)
        pid = c.optional(Int.self, forKey: .pid)
        label = c.optional(String.self, forKey: .label)
    }
}

/// `state.power.hold`: why the Mac is (or is not) held awake. `state` is
/// the chip's three words -- `off`, `agents` (the agents hold it; `agents`
/// counts them), `manual` (a lease is in force). `suspended` names a yield
/// that took the hold away (`thermal`, `battery`) while the demand stands.
public struct CoreAwakeHold: Codable, Hashable, Sendable {
    public var state: String?
    public var agents: Int?
    public var active: Bool?
    public var display: Bool?
    public var graceUntil: Double?
    public var lease: CoreAwakeLease?
    public var suspended: String?
    public var thermal: String?
    public var persistenceError: String?
    public var releaseFailed: Bool?

    enum CodingKeys: String, CodingKey {
        case state, agents, active, display, lease, suspended, thermal
        case graceUntil = "grace_until"
        case persistenceError = "persistence_error"
        case releaseFailed = "release_failed"
    }

    public var isManual: Bool { state == "manual" }
    public var isHeldByAgents: Bool { state == "agents" }
    public var isOff: Bool { state == nil || state == "off" }
}

extension CoreAwakeHold {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        state = c.optional(String.self, forKey: .state)
        agents = c.optional(Int.self, forKey: .agents)
        active = c.optional(Bool.self, forKey: .active)
        display = c.optional(Bool.self, forKey: .display)
        graceUntil = c.optional(Double.self, forKey: .graceUntil)
        lease = c.optional(CoreAwakeLease.self, forKey: .lease)
        suspended = c.optional(String.self, forKey: .suspended)
        thermal = c.optional(String.self, forKey: .thermal)
        persistenceError = c.optional(String.self, forKey: .persistenceError)
        releaseFailed = c.optional(Bool.self, forKey: .releaseFailed)
    }
}

/// The last time a hold let go for a reason worth reading
/// (`state.power.last_release`): a lease ending on time or when its agents
/// finished, a yield to heat or the battery floor, a closed-lid stretch,
/// or a sleep the daemon asked for.
public struct CorePowerRelease: Codable, Hashable, Sendable {
    public var kind: String?
    public var reason: String?
    public var at: Double?
    public var duration: Double?
    /// Runs the activity ledger saw finish during a closed-lid stretch.
    public var finished: Int?
    /// When the daemon's sleep landed, on a `slept` release.
    public var sleptAt: Double?

    enum CodingKeys: String, CodingKey {
        case kind, reason, at, duration, finished
        case sleptAt = "slept_at"
    }
}

extension CorePowerRelease {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        kind = c.optional(String.self, forKey: .kind)
        reason = c.optional(String.self, forKey: .reason)
        at = c.optional(Double.self, forKey: .at)
        duration = c.optional(Double.self, forKey: .duration)
        finished = c.optional(Int.self, forKey: .finished)
        sleptAt = c.optional(Double.self, forKey: .sleptAt)
    }
}

/// `state.power.battery.runway`: will the run holding the Mac awake
/// outlast the battery. `short` only on battery, with agents working and a
/// hold up, under half an hour left. `adapterShort` while the charger is in
/// and the battery still falls under the agents' load, with
/// `fullSpeedWatts` the adapter this Mac charges at full speed on.
public struct CoreBatteryRunway: Codable, Hashable, Sendable {
    public var agents: Int?
    public var minutesLeft: Int?
    public var short: Bool?
    public var adapterShort: Bool?
    public var fullSpeedWatts: Double?

    enum CodingKeys: String, CodingKey {
        case agents, short
        case minutesLeft = "minutes_left"
        case adapterShort = "adapter_short"
        case fullSpeedWatts = "full_speed_watts"
    }
}

extension CoreBatteryRunway {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        agents = c.optional(Int.self, forKey: .agents)
        minutesLeft = c.optional(Int.self, forKey: .minutesLeft)
        short = c.optional(Bool.self, forKey: .short)
        adapterShort = c.optional(Bool.self, forKey: .adapterShort)
        fullSpeedWatts = c.optional(Double.self, forKey: .fullSpeedWatts)
    }
}

/// `state.power.battery`: the daemon's battery reading (nil on a Mac with
/// no battery). Estimates are nil while macOS is still estimating.
public struct CoreBattery: Codable, Hashable, Sendable {
    public var percent: Int?
    public var charging: Bool?
    public var plugged: Bool?
    public var minutesLeft: Int?
    public var minutesToFull: Int?
    public var healthPercent: Int?
    public var cycleCount: Int?
    public var temperatureC: Double?
    public var condition: String?
    public var drawWatts: Double?
    public var adapterWatts: Double?
    public var runway: CoreBatteryRunway?

    enum CodingKeys: String, CodingKey {
        case percent, charging, plugged, condition, runway
        case minutesLeft = "minutes_left"
        case minutesToFull = "minutes_to_full"
        case healthPercent = "health_percent"
        case cycleCount = "cycle_count"
        case temperatureC = "temperature_c"
        case drawWatts = "draw_watts"
        case adapterWatts = "adapter_watts"
    }
}

extension CoreBattery {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        percent = c.optional(Int.self, forKey: .percent)
        charging = c.optional(Bool.self, forKey: .charging)
        plugged = c.optional(Bool.self, forKey: .plugged)
        minutesLeft = c.optional(Int.self, forKey: .minutesLeft)
        minutesToFull = c.optional(Int.self, forKey: .minutesToFull)
        healthPercent = c.optional(Int.self, forKey: .healthPercent)
        cycleCount = c.optional(Int.self, forKey: .cycleCount)
        temperatureC = c.optional(Double.self, forKey: .temperatureC)
        condition = c.optional(String.self, forKey: .condition)
        drawWatts = c.optional(Double.self, forKey: .drawWatts)
        adapterWatts = c.optional(Double.self, forKey: .adapterWatts)
        runway = c.optional(CoreBatteryRunway.self, forKey: .runway)
    }
}

public struct CorePower: Codable, Hashable, Sendable {
    public var keepAwake: Bool?
    public var closedLid: CoreClosedLid?
    public var hold: CoreAwakeHold?
    public var lastRelease: CorePowerRelease?
    public var battery: CoreBattery?

    enum CodingKeys: String, CodingKey {
        case keepAwake = "keep_awake"
        case closedLid = "closed_lid"
        case hold
        case lastRelease = "last_release"
        case battery
    }
}

extension CorePower {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        keepAwake = c.optional(Bool.self, forKey: .keepAwake)
        closedLid = c.optional(CoreClosedLid.self, forKey: .closedLid)
        hold = c.optional(CoreAwakeHold.self, forKey: .hold)
        lastRelease = c.optional(CorePowerRelease.self, forKey: .lastRelease)
        battery = c.optional(CoreBattery.self, forKey: .battery)
    }
}

/// The `hold_awake` command's arguments: exactly one shape -- a duration,
/// until a time, until the agents finish, or until turned off -- plus
/// whether the screen is held too and which surface asked.
public struct CoreAwakeRequest: Hashable, Sendable {
    public enum Shape: Hashable, Sendable {
        case seconds(Double)
        case until(Double)
        /// A local `HH:MM` ("08:00"): the daemon resolves the next one in
        /// the Mac's own zone.
        case untilTime(String)
        /// Every main session running now, or the named ones.
        case untilAgentsFinish(sessions: [String]?)
        case indefinite
        /// While this process runs (`jrbar awake -- …`), named by `label`.
        case whileRunning(pid: Int, label: String?)
    }

    public var shape: Shape
    public var display: Bool
    public var source: String

    public init(_ shape: Shape, display: Bool = false, source: String = "app") {
        self.shape = shape
        self.display = display
        self.source = source
    }

    public var arguments: [String: JSONValue] {
        var args: [String: JSONValue] = ["display": .bool(display), "source": .string(source)]
        switch shape {
        case .seconds(let seconds): args["seconds"] = .number(seconds)
        case .until(let epoch): args["until"] = .number(epoch)
        case .untilTime(let clock): args["until_time"] = .string(clock)
        case .untilAgentsFinish(let sessions):
            args["until_agents_idle"] = .bool(true)
            if let sessions { args["sessions"] = .array(sessions.map(JSONValue.string)) }
        case .indefinite: args["indefinite"] = .bool(true)
        case .whileRunning(let pid, let label):
            args["pid"] = .number(Double(pid))
            if let label { args["label"] = .string(label) }
        }
        return args
    }
}

/// The `presence` command's arguments: what the app senses right now. The
/// daemon treats a report as current for three minutes, so a sender renews
/// it at least every minute while a sensor is live.
public struct CorePresenceReport: Hashable, Sendable {
    public var mic: Bool
    public var camera: Bool
    public var screenShared: Bool
    public var locked: Bool?
    public var idleSeconds: Double?
    /// INFocusStatusCenter's `isFocused`, from the app's own grant.
    public var focus: Bool?
    /// When a calendar meeting in progress ends.
    public var meetingUntil: Double?
    /// The app's own Calendar reading for the "glow before events" signal:
    /// `.some(nil)` says "nothing coming", `nil` sends nothing and leaves
    /// the daemon on its own EventKit read.
    public var nextEventStart: Double??
    /// Identifiers of the reminders due now, from the app's own read.
    public var remindersDue: [String]?

    public init(mic: Bool = false, camera: Bool = false, screenShared: Bool = false,
                locked: Bool? = nil, idleSeconds: Double? = nil, focus: Bool? = nil, meetingUntil: Double? = nil,
                nextEventStart: Double?? = nil, remindersDue: [String]? = nil) {
        self.mic = mic
        self.camera = camera
        self.screenShared = screenShared
        self.locked = locked
        self.idleSeconds = idleSeconds
        self.focus = focus
        self.meetingUntil = meetingUntil
        self.nextEventStart = nextEventStart
        self.remindersDue = remindersDue
    }

    public var sensingCall: Bool { mic || camera || screenShared }

    public var arguments: [String: JSONValue] {
        var args: [String: JSONValue] = [
            "mic": .bool(mic), "camera": .bool(camera), "screen_shared": .bool(screenShared),
        ]
        if let locked { args["locked"] = .bool(locked) }
        if let idleSeconds { args["idle_seconds"] = .number(max(0, idleSeconds)) }
        if let focus { args["focus"] = .bool(focus) }
        if let meetingUntil { args["meeting_until"] = .number(meetingUntil) }
        if let nextEventStart { args["next_event_start"] = nextEventStart.map(JSONValue.number) ?? .null }
        if let remindersDue { args["reminders_due"] = .array(remindersDue.prefix(32).map(JSONValue.string)) }
        return args
    }
}

/// `state.presence`: the one presence fact every surface reads the same
/// way. `onCall` is a live microphone, camera or screen share the app
/// reported (and renewed); `quiet` is what the daemon did about it
/// (`sounds`, a quiet mode word, or `off`); `escalationCeiling` is the
/// stage the ladder holds at (1 on a call); `celebrationsHeld` asks
/// Confetti and every other celebration to hold its burst.
public struct CorePresence: Codable, Hashable, Sendable {
    public var onCall: Bool?
    public var mic: Bool?
    public var camera: Bool?
    public var screenShared: Bool?
    public var since: Double?
    public var inMeeting: Bool?
    public var meetingUntil: Double?
    public var away: Bool?
    public var fresh: Bool?
    public var quiet: String?
    public var escalationCeiling: Int?
    public var celebrationsHeld: Bool?

    enum CodingKeys: String, CodingKey {
        case mic, camera, since, away, fresh, quiet
        case onCall = "on_call"
        case screenShared = "screen_shared"
        case inMeeting = "in_meeting"
        case meetingUntil = "meeting_until"
        case escalationCeiling = "escalation_ceiling"
        case celebrationsHeld = "celebrations_held"
    }

    public var isOnCall: Bool { onCall == true }
    public var holdsCelebrations: Bool { celebrationsHeld == true }
}

public struct CoreFocus: Codable, Hashable, Sendable {
    public var observedActive: Bool?
    public var observedIdentifiers: [String]?

    public var mode: String?
    public var source: String?
    public var until: Double?
    /// The quiet policy's own effect axes. A call's default quiet
    /// (`source == "call"`) leaves `mode` at `off` and takes only the
    /// sounds, so `audibleAllowed == false` is how a reader learns it.
    public var bannerAllowed: Bool?
    public var audibleAllowed: Bool?
    /// Which kinds of event may reach a banner or a sound right now
    /// (`all`, `critical`, `asks` or `none`): the daemon's outbound
    /// admission. `display` is the lights' own axis and is not decoded here.
    public var outbound: String?
    public var summary: String?
    /// Whether the daemon's helper can read which Focus is on (it needs
    /// Full Disk Access of its own); nil until it has tried.
    public var namedReadable: Bool?

    public var overrideRevision: String?

    /// The Focus whose end ends the quiet set by hand. `id` is `any`, with
    /// no name, for whichever Focus is on.
    public struct UntilFocus: Codable, Hashable, Sendable {
        public var id: String
        public var name: String?
        public var started: Bool

        public init(id: String, name: String?, started: Bool) {
            self.id = id
            self.name = name
            self.started = started
        }
    }
    public var untilFocus: UntilFocus?

    /// Quiet the person asked for by hand that lets nothing out: an ask then
    /// waits in the panel and the menu bar count instead of opening the notch.
    public var holdsAsks: Bool { source == "override" && outbound == "none" }

    enum CodingKeys: String, CodingKey {
        case untilFocus = "until_focus"
        case mode, source, until, summary, outbound
        case bannerAllowed = "banner_allowed"
        case audibleAllowed = "audible_allowed"
        case namedReadable = "named_readable"
        case observedActive = "observed_active"
        case observedIdentifiers = "observed_identifiers"
        case overrideRevision = "override_revision"
    }

    /// False only when the daemon says sounds are off right now.
    public var soundsAllowed: Bool { audibleAllowed != false }

    /// The event kinds that are asks to the daemon's admission: an ask
    /// opening and the escalation ladder that climbs for it.
    static let askKinds: Set<String> = ["ask_opened", "escalation_stage"]

    /// Whether `outbound` lets an event of this kind reach a banner or a
    /// sound. `asks` admits the asks, `critical` adds failures, `none`
    /// admits nothing, and every other kind (completions, quota) is
    /// courtesy, admitted only under `all`. A document without the key, or
    /// with a word this build does not know, admits everything, so an old
    /// daemon keeps the behaviour it always had.
    public func admitsOutbound(kind: String) -> Bool {
        switch outbound?.lowercased() {
        case "none": return false
        case "asks": return Self.askKinds.contains(kind)
        case "critical": return Self.askKinds.contains(kind) || kind == "failed"
        default: return true
        }
    }
}

extension CoreFocus {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        observedActive = c.optional(Bool.self, forKey: .observedActive)
        observedIdentifiers = c.optional([String].self, forKey: .observedIdentifiers)
        mode = c.optional(String.self, forKey: .mode)
        source = c.optional(String.self, forKey: .source)
        until = c.optional(Double.self, forKey: .until)
        bannerAllowed = c.optional(Bool.self, forKey: .bannerAllowed)
        audibleAllowed = c.optional(Bool.self, forKey: .audibleAllowed)
        outbound = c.optional(String.self, forKey: .outbound)
        summary = c.optional(String.self, forKey: .summary)
        namedReadable = c.optional(Bool.self, forKey: .namedReadable)
        overrideRevision = c.optional(String.self, forKey: .overrideRevision)
        untilFocus = c.optional(UntilFocus.self, forKey: .untilFocus)
    }
}

public struct CoreEscalation: Codable, Hashable, Sendable {
    public var stage: String?
    public var since: Double?

    public init(stage: String? = nil, since: Double? = nil) {
        self.stage = stage
        self.since = since
    }

    /// `"none"` 0, `"ramp"`/`"light"` 1, `"menu_bar"` 2, `"final"`/`"chime"`/
    /// `"takeover"` 3; digits as themselves. Unknown words are 0.
    public static func stageNumber(_ text: String?) -> Int {
        guard let text = text?.trimmingCharacters(in: .whitespaces).lowercased(), !text.isEmpty else { return 0 }
        if let number = Int(text) { return max(0, min(3, number)) }
        switch text {
        case "none", "off", "fresh": return 0
        case "ramp", "light", "1": return 1
        case "menu_bar", "menubar", "menu-bar", "flash": return 2
        case "final", "chime", "takeover", "loud": return 3
        default: return 0
        }
    }

    public var stageNumber: Int { Self.stageNumber(stage) }
}

extension CoreEscalation {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        stage = c.optional(String.self, forKey: .stage)
        since = c.optional(Double.self, forKey: .since)
    }
}

/// One remote peer as of the daemon's last refresh (`state.peers`).
/// Facts only: reachable or not, how many rows it published, and the
/// failure word when it did not answer.
public struct CorePeer: Codable, Hashable, Sendable, Identifiable {
    public var machine: String
    public var host: String?
    public var reachable: Bool
    public var rows: Int
    public var failure: String?

    public var id: String { machine }

    public init(machine: String, host: String? = nil, reachable: Bool = false, rows: Int = 0, failure: String? = nil) {
        self.machine = machine
        self.host = host
        self.reachable = reachable
        self.rows = rows
        self.failure = failure
    }

    enum CodingKeys: String, CodingKey {
        case machine, host, reachable, rows, failure
    }
}

public struct CoreLineageEvidence: Codable, Hashable, Sendable {
    public var child: String
    public var parent: String
    public var harness: String
    public var observedAt: Double

    enum CodingKeys: String, CodingKey {
        case child, parent, harness
        case observedAt = "observed_at"
    }
}

public struct CoreAgentGroup: Codable, Hashable, Sendable, Identifiable {
    public var id: String
    public var rootWorkKey: String
    public var rootProvider: String
    public var members: [String]
    public var lineageEvidence: [CoreLineageEvidence]

    public var workerCount: Int { max(0, members.count - 1) }

    enum CodingKeys: String, CodingKey {
        case id, members
        case rootWorkKey = "root_work_key"
        case rootProvider = "root_provider"
        case lineageEvidence = "lineage_evidence"
    }
}

public struct CoreState: Codable, Hashable, Sendable {
    public var generation: Int
    public var now: Double?
    public var deviceInventoryPending: Bool?
    public var deviceInventorySlow: Bool?
    public var deviceInventoryError: String?
    public var aggregate: CoreAggregate
    public var sessions: [CoreSession]
    public var agentGroups: [CoreAgentGroup]
    public var asks: [CoreAsk]
    public var hasAlertingAsks: Bool {
        asks.contains { !$0.isQuieted } || mainSessions.contains { $0.ask?.isQuieted == false }
    }
    public var devices: [CoreDevice]
    public var usage: CoreUsage?
    public var power: CorePower?
    public var focus: CoreFocus?
    public var escalation: CoreEscalation?
    public var health: JSONValue?
    public var settingsGeneration: Int?
    /// The Creator Micro 2 deck (app-proposed extension, see app/README.md).
    public var deck: DeckState?
    /// Sessions the daemon keeps out of `sessions` (acknowledged
    /// completions, older ended runs) that `list_history` still has; nil
    /// from a daemon that does not count them.
    public var hiddenCount: Int?
    /// Moves when the effect registry, packs or assignments change, so the
    /// Effect Studio can reload its catalog without reconnecting.
    public var catalogGeneration: Int?
    /// `unseen_completions`: ids of listed sessions that finished since
    /// the user last looked — the daemon intersects it with the rows it
    /// still lists, so membership is all a "new" marker has to check.
    public var unseenCompletions: [String]
    /// `peers`: the remote-peers fleet as of the last refresh — absent
    /// while the feature is off, one row per discovered peer otherwise.
    public var peers: [CorePeer]?
    /// `presence`: on a call, in a meeting, away; nil from an older daemon.
    public var presence: CorePresence?
    /// `provider_updates`: what each agent CLI's updater last did, keyed by
    /// provider id. Absent from an older daemon, and a provider with no
    /// entry has never been updated or checked: both read as unknown.
    public var providerUpdates: [String: ProviderUpdateStatus]
    /// `firmware`: the firmware update job, present only while one exists.
    public var firmware: FirmwareJob?
    /// Slices whose latest wire values could not be read.
    var malformedSlices: Set<CodingKeys> = []
    private static let rosterSlices: Set<CodingKeys> = [.sessions, .asks, .aggregate]
    public var rosterIsStale: Bool { !malformedSlices.isDisjoint(with: Self.rosterSlices) }
    var staleAsks: [CoreAsk] = []

    public init(generation: Int = 0, now: Double? = nil, aggregate: CoreAggregate = CoreAggregate(),
                sessions: [CoreSession] = [], asks: [CoreAsk] = [], devices: [CoreDevice] = [], usage: CoreUsage? = nil,
                power: CorePower? = nil, focus: CoreFocus? = nil, escalation: CoreEscalation? = nil,
                health: JSONValue? = nil, settingsGeneration: Int? = nil, deck: DeckState? = nil, hiddenCount: Int? = nil,
                catalogGeneration: Int? = nil, unseenCompletions: [String] = [], peers: [CorePeer]? = nil,
                presence: CorePresence? = nil, providerUpdates: [String: ProviderUpdateStatus] = [:],
                firmware: FirmwareJob? = nil, agentGroups: [CoreAgentGroup] = []) {
        self.generation = generation
        self.now = now
        self.aggregate = aggregate
        self.sessions = sessions
        self.agentGroups = agentGroups
        self.asks = asks
        self.devices = devices
        self.usage = usage
        self.power = power
        self.focus = focus
        self.escalation = escalation
        self.health = health
        self.settingsGeneration = settingsGeneration
        self.deck = deck
        self.hiddenCount = hiddenCount
        self.catalogGeneration = catalogGeneration
        self.unseenCompletions = unseenCompletions
        self.peers = peers
        self.presence = presence
        self.providerUpdates = providerUpdates
        self.firmware = firmware
    }

    enum CodingKeys: String, CodingKey {
        case generation, now, aggregate, sessions, asks, devices, usage, power, focus, escalation, health, deck, firmware
        case deviceInventoryPending = "devices_loading"
        case deviceInventorySlow = "devices_loading_slow"
        case deviceInventoryError = "devices_error"
        case agentGroups = "agent_groups"
        case providerUpdates = "provider_updates"
        case settingsGeneration = "settings_generation"
        case hiddenCount = "hidden_count"
        case catalogGeneration = "catalog_generation"
        case unseenCompletions = "unseen_completions"
        case peers
        case presence
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        generation = try c.decodeIfPresent(Int.self, forKey: .generation) ?? 0
        var malformed: Set<CodingKeys> = []
        func read<T: Decodable>(_ type: T.Type, _ key: CodingKeys) -> T? {
            do {
                if Self.rosterSlices.contains(key), c.contains(key) { return try c.decode(type, forKey: key) }
                return try c.decodeIfPresent(type, forKey: key)
            }
            catch {
                malformed.insert(key)
                logDroppedValue(type, at: c.codingPath + [key])
                return nil
            }
        }
        now = read(Double.self, .now)
        deviceInventoryPending = read(Bool.self, .deviceInventoryPending)
        deviceInventorySlow = read(Bool.self, .deviceInventorySlow)
        deviceInventoryError = read(String.self, .deviceInventoryError)
        aggregate = read(CoreAggregate.self, .aggregate) ?? CoreAggregate()
        let sessionRows = read(LenientRows<CoreSession>.self, .sessions)
        sessions = (sessionRows?.values ?? []).firstRows(by: \.id)
        if sessionRows?.discarded == true { malformed.insert(.sessions) }
        agentGroups = read(LenientRows<CoreAgentGroup>.self, .agentGroups)?.values ?? []
        let askRows = read(LenientRows<CoreAsk>.self, .asks)
        asks = askRows?.values ?? []
        if askRows?.discarded == true { malformed.insert(.asks) }
        devices = read(LenientRows<CoreDevice>.self, .devices)?.values ?? []
        usage = read(CoreUsage.self, .usage)
        power = read(CorePower.self, .power)
        focus = read(CoreFocus.self, .focus)
        escalation = read(CoreEscalation.self, .escalation)
        health = read(JSONValue.self, .health)
        settingsGeneration = read(Int.self, .settingsGeneration)
        deck = read(DeckState.self, .deck)
        if let count = try? c.decodeIfPresent(Int.self, forKey: .hiddenCount) {
            hiddenCount = max(0, count)
        } else if let count = read(Double.self, .hiddenCount) {
            hiddenCount = Int(clampingFinite: count, to: 0...Int.max)
        }
        catalogGeneration = read(Int.self, .catalogGeneration)
        unseenCompletions = read(LenientRows<String>.self, .unseenCompletions)?.values ?? []
        peers = read(LenientRows<CorePeer>.self, .peers)?.values
        presence = read(CorePresence.self, .presence)
        let updates = read([String: JSONValue].self, .providerUpdates)
        providerUpdates = (updates ?? [:]).compactMapValues { ProviderUpdateStatus($0) }
        if let raw = read(JSONValue.self, .firmware), !raw.isNull {
            firmware = FirmwareJob(raw)
            if firmware == nil {
                malformed.insert(.firmware)
                logDroppedValue(FirmwareJob.self, at: c.codingPath + [CodingKeys.firmware])
            }
        }
        malformedSlices = malformed
    }

    /// Marks every kept usage reading stale: the daemon sent usage this
    /// build could not read, so the last good numbers stand, said as old.
    mutating func markUsageStale() {
        usage?.privacyMode = nil
        for index in usage?.providers.indices ?? 0..<0 {
            usage?.providers[index].fidelity = "stale"
            usage?.providers[index].account?.label = nil
            usage?.providers[index].instanceLabel = nil
        }
    }

    mutating func keepLastGoodProviders(from previous: CoreUsage?) {
        guard var usage, let previous, usage.providers.contains(where: \.hasMalformedQuota) else { return }
        let last = Dictionary(previous.providers.map { ($0.identity, $0) }, uniquingKeysWith: { first, _ in first })
        for index in usage.providers.indices where usage.providers[index].hasMalformedQuota {
            guard var provider = last[usage.providers[index].identity] else { continue }
            if provider.readingAt == nil { provider.readAt = previous.refreshedAt }
            provider.state = "stale"
            provider.fidelity = "stale"
            if usage.privacyMode != false {
                provider.account?.label = nil
                provider.instanceLabel = nil
            }
            usage.providers[index] = provider
        }
        self.usage = usage
    }

    mutating func markRosterStale() {
        staleAsks = asks
        asks = []
        aggregate = CoreAggregate()
        for index in sessions.indices {
            sessions[index].stale = true
            sessions[index].ask = nil
            sessions[index].mode = nil
            sessions[index].lifecycle = nil
            sessions[index].nextActor = nil
            sessions[index].workers = 0
            sessions[index].workersWaiting = nil
            sessions[index].snoozedUntil = nil
        }
    }

    /// Puts back the last good value of each slice this frame could not
    /// read; the slices that did read stand as sent.
    mutating func keepLastGoodSlices(from previous: CoreState) {
        for key in malformedSlices {
            switch key {
            case .aggregate: break
            case .sessions: sessions = previous.sessions
            case .agentGroups: agentGroups = previous.agentGroups
            case .asks: asks = previous.rosterIsStale ? previous.staleAsks : previous.asks
            case .devices: devices = previous.devices
            case .deviceInventoryPending: deviceInventoryPending = previous.deviceInventoryPending
            case .deviceInventorySlow: deviceInventorySlow = previous.deviceInventorySlow
            case .deviceInventoryError: deviceInventoryError = previous.deviceInventoryError
            case .usage:
                usage = previous.usage
                markUsageStale()
            case .power: power = previous.power
            case .focus: focus = previous.focus
            case .escalation: escalation = previous.escalation
            case .health: health = previous.health
            case .settingsGeneration: settingsGeneration = previous.settingsGeneration
            case .deck: deck = previous.deck
            case .hiddenCount: hiddenCount = previous.hiddenCount
            case .catalogGeneration: catalogGeneration = previous.catalogGeneration
            case .unseenCompletions: unseenCompletions = previous.unseenCompletions
            case .peers: peers = previous.peers
            case .presence: presence = previous.presence
            case .providerUpdates: providerUpdates = previous.providerUpdates
            case .firmware: firmware = previous.firmware
            case .generation, .now: break
            }
        }
    }

    /// Sessions the panel lists: `kind == "main"`. Workers roll up into their parent's badge.
    public var mainSessions: [CoreSession] { sessions.filter { $0.kind == "main" || $0.parent == nil } }

    public func session(withID id: String) -> CoreSession? { sessions.first { $0.id == id } }

    /// Asks whose session the daemon no longer lists — cleared, or
    /// acknowledged out from under a request that is still open. The
    /// aggregate counts them and the light is about them, so the panel
    /// gives them a row of their own rather than dropping them.
    public var orphanAsks: [CoreAsk] {
        guard !asks.isEmpty else { return [] }
        let known = Set(sessions.map(\.id))
        return asks.filter { ask in
            guard let session = ask.session, !session.isEmpty else { return true }
            return !known.contains(session)
        }
    }

    /// Sub-agent sessions that carry an open ask the daemon published. The
    /// daemon puts a worker's ask in `asks` only while sub-agent asks are on,
    /// and then it counts in `aggregate.needs_you` like a main session's. The
    /// panel lists main sessions, so without a row of its own such an ask
    /// would raise an alert for something the panel cannot show: it joins
    /// `mainSessions` and `orphanAsks` as the third kind of row. A worker with
    /// no parent is already a main row, so it is not repeated here.
    public var askingWorkers: [CoreSession] {
        Self.askingWorkers(in: sessions, asks: asks)
    }

    public static func askingWorkers(in sessions: [CoreSession], asks: [CoreAsk]) -> [CoreSession] {
        guard !asks.isEmpty else { return [] }
        let asking = Set(asks.compactMap(\.session).filter { !$0.isEmpty })
        return sessions.filter { $0.isChildWorker && asking.contains($0.id) }
    }

    /// `health.sources[provider]` decoded: whether the provider's hook
    /// feed is still delivering (`fresh`) and how many seconds since the
    /// last event it accepted, nil when it never has. `health` stays a
    /// reserved JSONValue subtree — this is the part of it consumers need
    /// typed.
    ///
    /// The age comes from `heard_at` when the daemon sends it: the moment
    /// itself stays put between frames, so the age is measured against
    /// `now` (the caller's clock; else the document's own `now`) and
    /// keeps counting while the daemon sends nothing new. A daemon that
    /// sends only `heard_age_seconds` is read as before.
    public func sourceHealth(for provider: String, now: Double? = nil) -> (fresh: Bool, heardAgeSeconds: Double?)? {
        guard let source = health?["sources"]?[provider]?.objectValue else { return nil }
        let fresh = source["fresh"]?.boolValue ?? false
        if let heardAt = source["heard_at"]?.doubleValue, heardAt.isFinite,
           let reference = now ?? self.now {
            return (fresh, max(0, reference - heardAt))
        }
        return (fresh, source["heard_age_seconds"]?.doubleValue)
    }
}

// MARK: - lights

/// What the daemon says about the `why` it chose: the session the light
/// is about, its label and provider, how long it has been in that state,
/// and the dimming applied on top (`why_detail`, every field optional).
public struct CoreWhyDetail: Codable, Hashable, Sendable {
    public var session: String?
    public var label: String?
    public var provider: String?
    public var secondsInState: Double?
    public var brightnessFactor: Double?
    /// Names of the dimming sources in effect (`idle_dim`, `battery`, …).
    public var dimming: [String]

    public init(session: String? = nil, label: String? = nil, provider: String? = nil, secondsInState: Double? = nil,
                brightnessFactor: Double? = nil, dimming: [String] = []) {
        self.session = session
        self.label = label
        self.provider = provider
        self.secondsInState = secondsInState
        self.brightnessFactor = brightnessFactor
        self.dimming = dimming
    }

    enum CodingKeys: String, CodingKey {
        case session, label, provider, dimming
        case secondsInState = "seconds_in_state"
        case brightnessFactor = "brightness_factor"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        session = try c.decodeIfPresent(String.self, forKey: .session)
        label = try c.decodeIfPresent(String.self, forKey: .label)
        provider = try c.decodeIfPresent(String.self, forKey: .provider)
        secondsInState = try c.decodeIfPresent(Double.self, forKey: .secondsInState)
        brightnessFactor = try c.decodeIfPresent(Double.self, forKey: .brightnessFactor)
        // Strings today; objects with a name/kind/reason are read for their word.
        let raw = (try? c.decodeIfPresent([JSONValue].self, forKey: .dimming)) ?? []
        dimming = raw.compactMap { value -> String? in
            switch value {
            case .string(let text): return text
            case .object(let object):
                for key in ["name", "kind", "reason", "id"] {
                    if case .string(let text)? = object[key] { return text }
                }
                return nil
            default: return nil
            }
        }
    }
}

public struct CoreLightSurface: Codable, Hashable, Sendable {
    public var program: String
    public var stripTransfer: CoreStripTransfer?
    public var sourceLedCount: Int?
    public var ledCount: Int?
    /// Epoch seconds at which the program's t=0 happened on the strip.
    public var anchor: Double?
    public var motion: String?
    public var staticFallback: String?
    public var brightness: Double?
    public var why: String?
    public var whyDetail: CoreWhyDetail?
    /// `dot` only, and only while a role is actually driving the Dot
    /// (`docs/CORE-PROTOCOL.md`, "The Dot's role"): `extend` or `asks`.
    /// Absent when the Dot renders its own display, and never on a preview.
    public var role: String?
    /// Additive: the ambient cue staged on this surface right now
    /// (`{id, name}`, "Work passed to another agent"), so a sweep has a name; nil when
    /// none plays, and on daemons that predate it.
    public var cue: CoreLightCue?

    public init(program: String, ledCount: Int? = nil, anchor: Double? = nil, motion: String? = nil,
                staticFallback: String? = nil, brightness: Double? = nil, why: String? = nil,
                whyDetail: CoreWhyDetail? = nil, role: String? = nil, cue: CoreLightCue? = nil,
                stripTransfer: CoreStripTransfer? = nil, sourceLedCount: Int? = nil) {
        self.program = program
        self.stripTransfer = stripTransfer
        self.sourceLedCount = sourceLedCount
        self.ledCount = ledCount
        self.anchor = anchor
        self.motion = motion
        self.staticFallback = staticFallback
        self.brightness = brightness
        self.why = why
        self.whyDetail = whyDetail
        self.role = role
        self.cue = cue
    }

    enum CodingKeys: String, CodingKey {
        case program, anchor, motion, brightness, why, role, cue
        case ledCount = "led_count"
        case staticFallback = "static_fallback"
        case whyDetail = "why_detail"
        case stripTransfer = "strip_transfer"
        case sourceLedCount = "source_led_count"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        program = try c.decodeIfPresent(String.self, forKey: .program) ?? ""
        stripTransfer = try? c.decodeIfPresent(CoreStripTransfer.self, forKey: .stripTransfer)
        sourceLedCount = try c.decodeIfPresent(Int.self, forKey: .sourceLedCount)
        ledCount = try c.decodeIfPresent(Int.self, forKey: .ledCount)
        anchor = try c.decodeIfPresent(Double.self, forKey: .anchor)
        motion = try c.decodeIfPresent(String.self, forKey: .motion)
        staticFallback = try c.decodeIfPresent(String.self, forKey: .staticFallback)
        brightness = try c.decodeIfPresent(Double.self, forKey: .brightness)
        why = try c.decodeIfPresent(String.self, forKey: .why)
        whyDetail = try? c.decodeIfPresent(CoreWhyDetail.self, forKey: .whyDetail)
        role = try c.decodeIfPresent(String.self, forKey: .role)
        cue = try? c.decodeIfPresent(CoreLightCue.self, forKey: .cue)
    }
}

/// `lights.surfaces.<name>.cue`: the ambient cue a surface is playing.
public struct CoreLightCue: Codable, Hashable, Sendable {
    public var id: String
    public var name: String

    public init(id: String, name: String) {
        self.id = id
        self.name = name
    }
}

/// `lights.auto_dim`: the decision behind the `auto_dim` dimming word.
/// `mode` is the setting, `source` the reader that produced `factor`
/// (ambient without a sensor falls back to `display`), `available` false
/// when the mode's own source could not be read, `reading` the raw value
/// (lux, the display fraction, or minutes since midnight).
public struct CoreAutoDim: Codable, Hashable, Sendable {
    public var mode: String
    public var source: String
    public var factor: Double?
    public var available: Bool
    public var reading: Double?
    /// Additive: the sensor's unsmoothed value behind an ambient `reading`
    /// (the daemon smooths shadows out of it); nil on daemons without it.
    public var raw: Double?

    public init(mode: String = "off", source: String = "off", factor: Double? = nil, available: Bool = true,
                reading: Double? = nil, raw: Double? = nil) {
        self.mode = mode
        self.source = source
        self.factor = factor
        self.available = available
        self.reading = reading
        self.raw = raw
    }

    enum CodingKeys: String, CodingKey { case mode, source, factor, available, reading, raw }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        mode = try c.decodeIfPresent(String.self, forKey: .mode) ?? "off"
        source = try c.decodeIfPresent(String.self, forKey: .source) ?? mode
        factor = try? c.decodeIfPresent(Double.self, forKey: .factor)
        available = try c.decodeIfPresent(Bool.self, forKey: .available) ?? true
        reading = try? c.decodeIfPresent(Double.self, forKey: .reading)
        raw = try? c.decodeIfPresent(Double.self, forKey: .raw)
    }

    /// The setting is doing something.
    public var isActive: Bool { mode != "off" }
}

/// `lights.dot_link`: the daemon's own word for the Pro + Dot link —
/// which of `off`, `no_dot`, `no_strip`, `beacon`, `solo`, `linked` or
/// `failed` applies right now, the `dot_role` behind it, and the linked
/// write's error class when the last one failed. The states a settings
/// toggle cannot express (`no_strip`, `failed`) are why this exists; it
/// is nil on daemons that predate it, and the app falls back to the
/// `devices_linked` setting then.
public struct CoreDotLink: Codable, Hashable, Sendable {
    public var state: String
    public var role: String?
    public var error: String?
    /// Additive (`linked` only): how far the Dot's phase is from the
    /// strip's, predicted from fresh reads of its own clock (ms, signed:
    /// positive is ahead). nil before the first timed Dot write.
    public var phaseErrorMs: Double?
    /// The Dot's clock in device-ms per real ms (0.9734 is 2.66% slow);
    /// `clockSource` is `measured`, `warm` (the last saved rate), `frozen`
    /// (fresh reads stopped moving) or `off` (clock correction is off).
    public var clockRate: Double?
    public var clockSource: String?
    /// `linked_sync_tolerance_ms` in effect.
    public var toleranceMs: Double?
    /// When the Dot was last written on the strip's beat (epoch seconds),
    /// and how many Dot-only re-anchors the last hour needed.
    public var lastSyncAt: Double?
    public var syncWritesHour: Int?
    /// How the last Dot write was rotated: `exact`, `snapped` (at a line
    /// boundary, to fit the firmware's budget) or `unrotated`.
    public var rotation: String?
    /// While Check sync runs, when it ends (epoch seconds).
    public var checkUntil: Double?
    /// `dot_extend_style` in effect, and the period lock's rung
    /// (`brightest`, `average`, `soft`, `static`, `continue`).
    public var style: String?
    public var rung: String?

    public init(state: String, role: String? = nil, error: String? = nil) {
        self.state = state
        self.role = role
        self.error = error
    }

    enum CodingKeys: String, CodingKey {
        case state, role, error
        case phaseErrorMs = "phase_error_ms"
        case clockRate = "clock_rate"
        case clockSource = "clock_source"
        case toleranceMs = "tolerance_ms"
        case lastSyncAt = "last_sync_at"
        case syncWritesHour = "sync_writes_hour"
        case rotation
        case checkUntil = "check_until"
        case style, rung
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        state = try c.decodeIfPresent(String.self, forKey: .state) ?? "off"
        role = try c.decodeIfPresent(String.self, forKey: .role)
        error = try c.decodeIfPresent(String.self, forKey: .error)
        phaseErrorMs = try? c.decodeIfPresent(Double.self, forKey: .phaseErrorMs)
        clockRate = try? c.decodeIfPresent(Double.self, forKey: .clockRate)
        clockSource = try? c.decodeIfPresent(String.self, forKey: .clockSource)
        toleranceMs = try? c.decodeIfPresent(Double.self, forKey: .toleranceMs)
        lastSyncAt = try? c.decodeIfPresent(Double.self, forKey: .lastSyncAt)
        syncWritesHour = try? c.decodeIfPresent(Int.self, forKey: .syncWritesHour)
        rotation = try? c.decodeIfPresent(String.self, forKey: .rotation)
        checkUntil = try? c.decodeIfPresent(Double.self, forKey: .checkUntil)
        style = try? c.decodeIfPresent(String.self, forKey: .style)
        rung = try? c.decodeIfPresent(String.self, forKey: .rung)
    }
}

/// `lights.device_receipts[device id]`: what a device's card should say
/// that no setting explains. Today, that another writer changed the
/// device's program (found by a fresh read at the reassert cadence), and
/// whether JR-Bar has stopped rewriting it rather than fight.
public struct CoreDeviceReceipt: Codable, Hashable, Sendable {
    public var foreignWriteAt: Double?
    public var foreignWrites: Int
    public var paused: Bool

    enum CodingKeys: String, CodingKey {
        case foreignWriteAt = "foreign_write_at"
        case foreignWrites = "foreign_writes"
        case paused
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        foreignWriteAt = try? c.decodeIfPresent(Double.self, forKey: .foreignWriteAt)
        foreignWrites = (try? c.decodeIfPresent(Int.self, forKey: .foreignWrites)) ?? 0
        paused = (try? c.decodeIfPresent(Bool.self, forKey: .paused)) ?? false
    }
}

public struct CoreLights: Codable, Hashable, Sendable {
    public var generation: Int? = nil
    public var deviceWriteHealth: [String: CoreWriteHealth] = [:]
    public var surfaces: [String: CoreLightSurface]
    public var linked: Bool?
    /// Additive (protocol 1, schema 3): the `devices_linked` setting in
    /// effect with both a Pro and a Dot connected, the measured gap between
    /// their write completions, and the auto-dim decision.
    public var devicesLinked: Bool?
    public var linkedSkewMs: Double?
    /// When `linkedSkewMs` was measured (epoch seconds); the two travel
    /// together or not at all.
    public var linkedSkewAt: Double?
    public var dotLink: CoreDotLink?
    public var autoDim: CoreAutoDim?
    /// Additive: true while Water is on show for one agent working alone,
    /// the only time the app reads the lid for the lights.
    public var lidMotion: Bool?
    /// Additive: per-device receipts (`CoreDeviceReceipt`), keyed by id.
    public var deviceReceipts: [String: CoreDeviceReceipt] = [:]

    public init(surfaces: [String: CoreLightSurface] = [:], linked: Bool? = nil, devicesLinked: Bool? = nil,
                linkedSkewMs: Double? = nil, linkedSkewAt: Double? = nil,
                dotLink: CoreDotLink? = nil, autoDim: CoreAutoDim? = nil) {
        self.surfaces = surfaces
        self.linked = linked
        self.devicesLinked = devicesLinked
        self.linkedSkewMs = linkedSkewMs
        self.linkedSkewAt = linkedSkewAt
        self.dotLink = dotLink
        self.autoDim = autoDim
    }

    enum CodingKeys: String, CodingKey {
        case surfaces, linked
        case generation
        case deviceWriteHealth = "device_write_health"
        case devicesLinked = "devices_linked"
        case linkedSkewMs = "linked_skew_ms"
        case linkedSkewAt = "linked_skew_at"
        case dotLink = "dot_link"
        case autoDim = "auto_dim"
        case lidMotion = "lid_motion"
        case deviceReceipts = "device_receipts"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        generation = try? c.decodeIfPresent(Int.self, forKey: .generation)
        deviceWriteHealth = (try? c.decodeIfPresent([String: CoreWriteHealth].self, forKey: .deviceWriteHealth)) ?? [:]
        surfaces = (try c.decodeIfPresent([String: ReadableSurface].self, forKey: .surfaces) ?? [:])
            .compactMapValues(\.surface)
        linked = try c.decodeIfPresent(Bool.self, forKey: .linked)
        devicesLinked = try? c.decodeIfPresent(Bool.self, forKey: .devicesLinked)
        linkedSkewMs = try? c.decodeIfPresent(Double.self, forKey: .linkedSkewMs)
        linkedSkewAt = try? c.decodeIfPresent(Double.self, forKey: .linkedSkewAt)
        dotLink = try? c.decodeIfPresent(CoreDotLink.self, forKey: .dotLink)
        autoDim = try? c.decodeIfPresent(CoreAutoDim.self, forKey: .autoDim)
        lidMotion = try? c.decodeIfPresent(Bool.self, forKey: .lidMotion)
        deviceReceipts = (try? c.decodeIfPresent([String: CoreDeviceReceipt].self, forKey: .deviceReceipts)) ?? [:]
    }

    /// One surface, or nil when it cannot be read: the others still count.
    private struct ReadableSurface: Decodable {
        let surface: CoreLightSurface?
        init(from decoder: Decoder) throws { surface = try? CoreLightSurface(from: decoder) }
    }

    public var screenBar: CoreLightSurface? { surfaces["screen_bar"] }
    public var hardware: CoreLightSurface? { surfaces["hardware"] }
    public var dot: CoreLightSurface? { surfaces["dot"] }
}

// MARK: - event

public struct CoreEvent: Codable, Hashable, Sendable, Identifiable {
    public var id: String
    public var kind: String
    public var session: String?
    public var label: String?
    public var at: Double?
    public var sound: String?
    public var notify: Bool?
    /// Additive fields: the provider behind the event, a one-line detail
    /// (the ask summary, the quota window), and the escalation stage
    /// (`escalation_stage` events; 0...3, or a stage name).
    public var provider: String?
    /// Account behind a provider event; absent means the default account.
    public var instance: String?
    public var instanceLabel: String? = nil
    public var detail: String?
    public var stage: Int?
    /// `deck_input`: the observed control (`{index, kind, at}`, nested
    /// because the envelope's `kind` is the event kind). `deck_receipt`:
    /// the receipt `code` and its `message`.
    public var input: DeckInput?
    public var code: String?
    public var message: String?
    /// `usage_history_ready`: the range (`7d`, `30d`, …) whose scan finished
    /// for `provider`; nil means every range.
    public var range: String?

    /// `usage_history_ready {provider, range?}`: the daemon's background
    /// scan for `usage_history` has fresh rows; a client that asked earlier
    /// and got a partial or slow answer should ask again. `notify: false`;
    /// a daemon that never sends it costs nothing.
    public static let usageHistoryReadyKind = "usage_history_ready"
    public static let usageHistoryFailedKind = "usage_history_failed"

    /// `quota_reset`'s lane (`"weekly"`, `"5h-weekly"`, …): the quota
    /// window that reset. Confetti can celebrate any confirmed quota lane.
    public var lane: String?

    /// `quota_reset`'s stable fact identity — the same id the daemon's
    /// celebration delivery and usage hooks carry (`provider:lane:digest`).
    /// Unlike the journal's `id`/`cursor`, it survives a daemon restart,
    /// so the Confetti dedup can tell a re-offered reset from a new one.
    public var eventId: String?

    /// A durable reset offered again by the daemon, outside cursor replay.
    /// Receipt-aware consumers decide whether it is still owed.
    public var isDurableResetReplay: Bool {
        guard kind == "quota_reset", cursor == nil, notify == false,
              let eventId, !eventId.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return false }
        return id == eventId
    }

    /// `list_history` rows and `completed` events: seconds the session ran
    /// when the daemon knows both ends of it. nil for events without a
    /// measured span.
    public var duration: Double?

    /// `completed`: the first line of the agent's last message, already
    /// stripped of markdown and scrubbed by the daemon. nil when the session
    /// ended without one.
    public var summary: String?

    /// The resume point this frame carries: `<stream>:<event id>`. The
    /// last cursor a client saw is what it replays from after a drop.
    public var cursor: String?

    /// `ask_opened` / `ask_resolved`: the episode's canonical request
    /// identity — every surface keys the same request to the same
    /// interruption episode, and a resolution only closes its own ask.
    public var request: String?

    /// `milestone`: the completion count the odometer just crossed (the
    /// latest, when one batch crossed several). The lights, Confetti and
    /// the Aquarium celebrate the same number.
    public var count: Int?
    public static let milestoneKind = "milestone"

    /// `open_window`: the app window a deck key asked for, by its link
    /// name (`overview`, `usage`, `control-center`).
    public var window: String?
    /// `open_window {window}` and `reveal_ask`: a Creator Micro key asked
    /// the app for one of its windows or for the waiting ask. The app runs
    /// them the way it runs a `jrbar://` link; revealing an ask never
    /// answers it.
    public static let openWindowKind = "open_window"
    public static let revealAskKind = "reveal_ask"

    public init(id: String, kind: String, session: String? = nil, label: String? = nil, at: Double? = nil, sound: String? = nil,
                notify: Bool? = nil, provider: String? = nil, detail: String? = nil, stage: Int? = nil,
                input: DeckInput? = nil, code: String? = nil, message: String? = nil, range: String? = nil,
                lane: String? = nil, duration: Double? = nil, cursor: String? = nil, request: String? = nil,
                count: Int? = nil, window: String? = nil, eventId: String? = nil, summary: String? = nil, instance: String? = nil, instanceLabel: String? = nil) {
        self.id = id
        self.kind = kind
        self.session = session
        self.label = label
        self.at = at
        self.sound = sound
        self.notify = notify
        self.provider = provider
        self.instance = instance
        self.instanceLabel = instanceLabel
        self.detail = detail
        self.stage = stage
        self.input = input
        self.code = code
        self.message = message
        self.range = range
        self.lane = lane
        self.duration = duration
        self.cursor = cursor
        self.request = request
        self.count = count
        self.window = window
        self.eventId = eventId
        self.summary = summary
    }

    enum CodingKeys: String, CodingKey {
        case id, kind, session, label, at, sound, notify, provider, detail, stage, input, code, message, range, lane, duration, cursor, request
        case instanceLabel = "instance_label"
        case summary, instance
        case count
        case window
        case eventId = "event_id"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decodeIfPresent(String.self, forKey: .id) ?? UUID().uuidString
        kind = try c.decodeIfPresent(String.self, forKey: .kind) ?? "unknown"
        session = try c.decodeIfPresent(String.self, forKey: .session)
        label = try c.decodeIfPresent(String.self, forKey: .label)
        at = try c.decodeIfPresent(Double.self, forKey: .at)
        sound = try c.decodeIfPresent(String.self, forKey: .sound)
        notify = try c.decodeIfPresent(Bool.self, forKey: .notify)
        provider = try c.decodeIfPresent(String.self, forKey: .provider)
        instance = try c.decodeIfPresent(String.self, forKey: .instance)
        instanceLabel = try? c.decodeIfPresent(String.self, forKey: .instanceLabel)
        detail = try c.decodeIfPresent(String.self, forKey: .detail)
        if let number = try? c.decodeIfPresent(Int.self, forKey: .stage) {
            stage = number
        } else if let text = try? c.decodeIfPresent(String.self, forKey: .stage) {
            stage = CoreEscalation.stageNumber(text)
        } else {
            stage = nil
        }
        input = try? c.decodeIfPresent(DeckInput.self, forKey: .input)
        code = try? c.decodeIfPresent(String.self, forKey: .code)
        message = try? c.decodeIfPresent(String.self, forKey: .message)
        range = try? c.decodeIfPresent(String.self, forKey: .range)
        lane = try? c.decodeIfPresent(String.self, forKey: .lane)
        duration = try? c.decodeIfPresent(Double.self, forKey: .duration)
        cursor = try? c.decodeIfPresent(String.self, forKey: .cursor)
        request = try? c.decodeIfPresent(String.self, forKey: .request)
        count = try? c.decodeIfPresent(Int.self, forKey: .count)
        window = try? c.decodeIfPresent(String.self, forKey: .window)
        eventId = try? c.decodeIfPresent(String.self, forKey: .eventId)
        summary = try? c.decodeIfPresent(String.self, forKey: .summary)
    }

    /// `deck_receipt` as a receipt value.
    public var receipt: DeckReceipt? {
        guard kind == "deck_receipt", let code else { return nil }
        return DeckReceipt(code: code, message: message, at: at)
    }
}

// MARK: - settings

public struct CoreSettings: Codable, Hashable, Sendable {
    public var generation: Int
    public var schema: Int?
    public var document: JSONValue

    public init(generation: Int = 0, schema: Int? = nil, document: JSONValue = .object([:])) {
        self.generation = generation
        self.schema = schema
        self.document = document
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        generation = try c.decodeIfPresent(Int.self, forKey: .generation) ?? 0
        schema = try c.decodeIfPresent(Int.self, forKey: .schema)
        document = try c.decodeIfPresent(JSONValue.self, forKey: .document) ?? .object([:])
    }
}

// MARK: - reply

public struct CoreReplyError: Codable, Hashable, Sendable, Error, LocalizedError {
    public static let tokenHistoryOffMessage = "Token history is off"
    public var isTokenHistoryDisabled: Bool { code == "disabled" }

    public var code: String
    public var message: String?

    /// What a person reads: the daemon's own message as a sentence, else
    /// plain words for the code. Never the code itself.
    public var sentence: String {
        if let message = message?.trimmingCharacters(in: .whitespacesAndNewlines), !message.isEmpty {
            // A message that opens with a setting key keeps its case.
            let opener = message.prefix(while: { !$0.isWhitespace })
            let keyed = opener.contains("_") || opener.contains(".")
            let first = keyed ? message : message.prefix(1).uppercased() + message.dropFirst()
            return ".!?…".contains(first.last ?? " ") ? first : first + "."
        }
        return Self.codeWords[code] ?? "The background service refused that. Details are in the log."
    }

    public var errorDescription: String? { sentence }

    /// Plain words for the reply codes that can arrive without a message.
    static let codeWords: [String: String] = [
        "not_found": "That is no longer there.",
        "invalid_args": "The background service did not accept that value.",
        "invalid_value": "The background service did not accept that value.",
        "bad_command": "This background service does not know that command. Update JR-Bar.",
        "unknown_command": "This background service does not know that command. Update JR-Bar.",
        "busy": "The background service is busy. Try again in a moment.",
        "unauthenticated": "The background service did not accept this app. Restart the background service from the panel.",
        "disabled": "That is turned off.",
        "provider_unavailable": "That provider's usage source is not available.",
        "frame_too_large": "That request was too large for the background service.",
        "internal": "The background service hit an error. Details are in the log.",
        "timeout": "The background service did not answer in time. Try again.",
    ]

    public init(code: String, message: String? = nil) {
        self.code = code
        self.message = message
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        code = try c.decodeIfPresent(String.self, forKey: .code) ?? "error"
        message = try c.decodeIfPresent(String.self, forKey: .message)
    }
}

public struct CoreReply: Codable, Hashable, Sendable {
    public var id: String
    public var ok: Bool
    public var result: JSONValue?
    public var error: CoreReplyError?

    public init(id: String, ok: Bool, result: JSONValue? = nil, error: CoreReplyError? = nil) {
        self.id = id
        self.ok = ok
        self.result = result
        self.error = error
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decodeIfPresent(String.self, forKey: .id) ?? ""
        ok = try c.decodeIfPresent(Bool.self, forKey: .ok) ?? false
        result = try c.decodeIfPresent(JSONValue.self, forKey: .result)
        error = try c.decodeIfPresent(CoreReplyError.self, forKey: .error)
    }
}

// MARK: - log

public struct CoreLog: Codable, Hashable, Sendable {
    public var level: String?
    public var message: String?
    public var at: Double?
}

// MARK: - command (app → daemon)

public struct CoreCommand: Codable, Hashable, Sendable {
    public var id: String
    public var name: String
    public var args: [String: JSONValue]

    public init(id: String, name: String, args: [String: JSONValue] = [:]) {
        self.id = id
        self.name = name
        self.args = args
    }

    enum CodingKeys: String, CodingKey { case t, v, id, name, args }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        name = try c.decode(String.self, forKey: .name)
        args = try c.decodeIfPresent([String: JSONValue].self, forKey: .args) ?? [:]
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.container(keyedBy: CodingKeys.self)
        try c.encode("command", forKey: .t)
        try c.encode(CoreProtocol.version, forKey: .v)
        try c.encode(id, forKey: .id)
        try c.encode(name, forKey: .name)
        try c.encode(args, forKey: .args)
    }
}

// MARK: - envelope

/// One decoded daemon → app frame.
public enum CoreMessage: Hashable, Sendable {
    case hello(CoreHello)
    indirect case state(CoreState)
    case stateDelta(CoreStateDelta)
    case lights(CoreLights)
    case event(CoreEvent)
    case settings(CoreSettings)
    case reply(CoreReply)
    case log(CoreLog)
    /// A type this build does not know (or a protocol version it does not
    /// speak). Kept so callers can count or log it; never an error.
    case unknown(type: String, version: Int?)
}

// MARK: - Provider management (W06: `list_providers`, `provider_consent`)

/// One granted browser consent as `list_providers`/`provider_consent`
/// report it: the exact provider + browser + profile + field scope.
public struct ProviderConsentRow: Codable, Hashable, Sendable {
    public var browser: String
    public var profile: String
    public var domains: [String]
    public var fields: [String]
    public var backgroundRepair: Bool
    public var grantedAt: Double
    public var sourceInstanceID: String

    enum CodingKeys: String, CodingKey {
        case browser, profile, domains, fields
        case backgroundRepair = "background_repair"
        case grantedAt = "granted_at"
        case sourceInstanceID = "source_instance_id"
    }
}

/// The reply to `provider_action action="resign_in"`: the daemon's own
/// account of what the re-pull did, plus a sign-in page when the remedy
/// is one only the user can complete.
public struct ProviderResignInResult: Hashable, Sendable {
    public var message: String
    public var signInURL: String?

    public init(message: String, signInURL: String? = nil) {
        self.message = message
        self.signInURL = signInURL
    }
}

/// What `provider_sign_in` did (`docs/CORE-PROTOCOL.md`). The app shows
/// `message` as it is; the outcome only decides how it is styled and
/// whether a page is opened. A word this build does not know reads as
/// `unavailable`: the sentence still tells the person what happened.
public enum ProviderSignInOutcome: String, Codable, Hashable, Sendable {
    /// A stored or CLI-held sign-in is current again.
    case renewed
    /// The owner's terminal is open on the provider's own sign-in command.
    case openedTerminal = "opened_terminal"
    /// The sign-in was already current; the card refreshes.
    case alreadyOK = "already_ok"
    /// The card's own staged action ran (Devin's rejected token cleared and
    /// its browser session read again, a token page named, where Antigravity signs
    /// in): `message` says what it did or what to do next, and `signInURL`
    /// is the token page to open.
    case staged
    /// Nothing JR-Bar can do; `message` is the advice.
    case unavailable
    /// The renewal timed out, or the terminal could not be opened.
    case failed

    public init(wire: String?) {
        self = wire.flatMap(ProviderSignInOutcome.init(rawValue:)) ?? .unavailable
    }

    /// Whether the person has something left to do themselves. A staged
    /// action's sentence may be either a result or a next step, so it is
    /// neither: it is shown as information.
    public var needsPerson: Bool { self == .openedTerminal || self == .unavailable || self == .failed }
}

/// The reply to `provider_sign_in`.
public struct ProviderSignInResult: Hashable, Sendable {
    public var provider: String
    public var instance: String
    public var outcome: ProviderSignInOutcome
    public var message: String
    /// The command a terminal was opened on, as a person types it
    /// (`grok login`); nil otherwise.
    public var command: String?
    public var signInURL: String?

    public init(provider: String, instance: String = "default", outcome: ProviderSignInOutcome,
                message: String, command: String? = nil, signInURL: String? = nil) {
        self.provider = provider
        self.instance = instance
        self.outcome = outcome
        self.message = message
        self.command = command
        self.signInURL = signInURL
    }

    /// Tolerant: a reply missing a field still yields what it has.
    public init(_ value: JSONValue?, provider: String) {
        self.init(
            provider: value?["provider"]?.stringValue ?? provider,
            instance: value?["instance"]?.stringValue ?? "default",
            outcome: ProviderSignInOutcome(wire: value?["outcome"]?.stringValue),
            message: value?["message"]?.stringValue ?? "",
            command: value?["command"]?.stringValue,
            signInURL: value?["sign_in_url"]?.stringValue
        )
    }
}

/// `state.provider_updates[provider].phase`. A phase this build does not
/// know reads as `idle`.
public enum ProviderUpdatePhase: String, Codable, Hashable, Sendable {
    case idle, running, updated, unchanged, failed
    /// The updater wanted a terminal and the daemon opened one on it.
    case needsTerminal = "needs_terminal"

    public init(wire: String?) {
        self = wire.flatMap(ProviderUpdatePhase.init(rawValue:)) ?? .idle
    }
}

/// What one agent CLI's updater last did (`state.provider_updates`).
public struct ProviderUpdateStatus: Codable, Hashable, Sendable {
    public var phase: ProviderUpdatePhase
    public var fromVersion: String?
    public var toVersion: String?
    /// A newer version the npm registry offers. Set only while the person
    /// has turned on update checks, and only when it is newer than the one
    /// installed: non-nil means "an update is available".
    public var latestVersion: String?
    /// One plain sentence, ready to show ("Updated 2.1.285 to 2.1.290").
    public var message: String
    public var finishedAt: Double?
    public var updatable: Bool?
    public var updateAdvice: String?
    public var upToDateVersion: String?

    public init(phase: ProviderUpdatePhase = .idle, fromVersion: String? = nil, toVersion: String? = nil,
                latestVersion: String? = nil, message: String = "", finishedAt: Double? = nil,
                updatable: Bool? = nil, updateAdvice: String? = nil, upToDateVersion: String? = nil) {
        self.phase = phase
        self.fromVersion = fromVersion
        self.toVersion = toVersion
        self.latestVersion = latestVersion
        self.message = message
        self.finishedAt = finishedAt
        self.updatable = updatable
        self.updateAdvice = updateAdvice
        self.upToDateVersion = upToDateVersion
    }

    /// Tolerant: absent fields are nil, an unknown phase is `idle`, and
    /// something that is not an object is no entry at all.
    public init?(_ value: JSONValue) {
        guard value.objectValue != nil else { return nil }
        func text(_ key: String) -> String? {
            guard let string = value[key]?.stringValue, !string.isEmpty else { return nil }
            return string
        }
        self.init(
            phase: ProviderUpdatePhase(wire: value["phase"]?.stringValue),
            fromVersion: text("from_version"),
            toVersion: text("to_version"),
            latestVersion: text("latest_version"),
            message: value["message"]?.stringValue ?? "",
            finishedAt: value["finished_at"]?.doubleValue,
            updatable: value["updatable"]?.boolValue,
            updateAdvice: text("update_advice"),
            upToDateVersion: text("up_to_date_version")
        )
    }

    public init(from decoder: Decoder) throws {
        let value = try JSONValue(from: decoder)
        guard let status = ProviderUpdateStatus(value) else {
            throw DecodingError.dataCorrupted(.init(codingPath: decoder.codingPath,
                                                    debugDescription: "provider_updates entry is not an object"))
        }
        self = status
    }

    enum CodingKeys: String, CodingKey {
        case phase, message, updatable
        case updateAdvice = "update_advice"
        case upToDateVersion = "up_to_date_version"
        case fromVersion = "from_version"
        case toVersion = "to_version"
        case latestVersion = "latest_version"
        case finishedAt = "finished_at"
    }

    public var isRunning: Bool { phase == .running }

    /// An update is on offer: a newer version is known and none is running.
    public var updateAvailable: Bool { latestVersion != nil && phase != .running }
}

/// The reply to `provider_update`: the worker started, or a plain refusal
/// that is a sentence to show, not an error to throw.
public struct ProviderUpdateStart: Hashable, Sendable {
    public var provider: String
    public var started: Bool
    /// `no_updater`, `not_installed` or `busy` when it did not start.
    public var reason: String?
    public var message: String

    public init(provider: String, started: Bool, reason: String? = nil, message: String = "") {
        self.provider = provider
        self.started = started
        self.reason = reason
        self.message = message
    }

    public init(_ value: JSONValue?, provider: String) {
        self.init(
            provider: value?["provider"]?.stringValue ?? provider,
            started: value?["started"]?.boolValue ?? false,
            reason: value?["reason"]?.stringValue,
            message: value?["message"]?.stringValue ?? ""
        )
    }
}

/// The credential command acknowledges one account without returning its key.
public struct ProviderCredentialReceipt: Codable, Hashable, Sendable {
    public var provider: String
    public var instance: String
    public var account: String
    public var available: Bool
    public var removed: Bool?

    public init(provider: String, instance: String, account: String, available: Bool, removed: Bool? = nil) {
        self.provider = provider
        self.instance = instance
        self.account = account
        self.available = available
        self.removed = removed
    }

    public func matches(provider: String, instance: String, account: String, available: Bool) -> Bool {
        self.provider == provider && self.instance == instance && self.account == account && self.available == available
    }
}

/// Whether a credential account exists — never the secret itself.
public struct ProviderCredentialRow: Codable, Hashable, Sendable {
    public var account: String
    public var available: Bool
}

/// The per-provider usage switch inside a `list_providers` row
/// (`usage_consent`): whether the person has turned this provider's usage
/// read on, and the plain words the daemon wrote for what turning it on
/// lets JR-Bar do. The app shows `summary` and `detail` verbatim, so the
/// sentence in Setup, Settings and the docs is one sentence.
public struct ProviderUsageConsent: Codable, Hashable, Sendable {
    public var granted: Bool
    public var version: Int
    /// `setup`, `settings`, `cli`, `usage_center`, or `migration` (an
    /// upgrade kept a provider that was on and already returning usage).
    public var source: String?
    /// "Show Claude usage?"
    public var question: String
    /// The Setup sentence: who is asked, with whose sign-in, and what else
    /// is (not) sent.
    public var summary: String
    /// The Settings line: the same, with the exact hosts.
    public var detail: String
    /// Who is asked; empty when nothing leaves the Mac.
    public var hosts: [String]
    public var credential: String
    /// The consent version this daemon reads usage under. A saved consent
    /// below it (`version`) is not a consent: `granted` is false and the
    /// person turns it on again.
    public var requiredVersion: Int

    public init(granted: Bool = false, version: Int = 0, source: String? = nil, question: String = "",
                summary: String = "", detail: String = "", hosts: [String] = [], credential: String = "",
                requiredVersion: Int = 0) {
        self.granted = granted
        self.version = version
        self.requiredVersion = requiredVersion
        self.source = source
        self.question = question
        self.summary = summary
        self.detail = detail
        self.hosts = hosts
        self.credential = credential
    }

    /// The person turned this on for an earlier version of what JR-Bar
    /// reads: the switch is off and asks to be turned on again.
    public var needsRenewal: Bool {
        !granted && version > 0 && version < requiredVersion
    }

    /// What Settings says under a switch whose consent is too old.
    public static let renewalLine = "You turned this on for an earlier version of what JR-Bar reads. Turn it on again to keep reading usage."

    enum CodingKeys: String, CodingKey {
        case granted, version, source, question, summary, detail, hosts, credential
        case requiredVersion = "required_version"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        granted = (try? c.decodeIfPresent(Bool.self, forKey: .granted)) ?? false
        version = (try? c.decodeIfPresent(Int.self, forKey: .version)) ?? 0
        source = try? c.decodeIfPresent(String.self, forKey: .source)
        question = (try? c.decodeIfPresent(String.self, forKey: .question)) ?? ""
        summary = (try? c.decodeIfPresent(String.self, forKey: .summary)) ?? ""
        detail = (try? c.decodeIfPresent(String.self, forKey: .detail)) ?? ""
        hosts = (try? c.decodeIfPresent([String].self, forKey: .hosts)) ?? []
        credential = (try? c.decodeIfPresent(String.self, forKey: .credential)) ?? ""
        requiredVersion = (try? c.decodeIfPresent(Int.self, forKey: .requiredVersion)) ?? 0
    }
}

/// `list_providers` row: what the daemon knows and can do for one
/// provider — enabled flag, live source state, the source ladder,
/// consents and credential availability. Inspection rows never include secrets.
public struct ProviderRow: Codable, Hashable, Sendable {
    public var id: String
    /// The configured source instance this row inspects ("default" for
    /// the single-account case).
    public var instance: String
    public var label: String
    public var enabled: Bool
    /// The usage switch. Nil from a daemon that predates it, which then has
    /// nothing for the app to ask.
    public var usageConsent: ProviderUsageConsent?
    public var menuVisible: Bool
    public var browserSourcesEnabled: Bool
    public var supportsBrowserSources: Bool
    public var supportsLocalTokens: Bool
    public var supportsQuota: Bool
    /// The daemon's word on whether a second configured account could
    /// read a *different* account — only where a source is per-instance
    /// (stored credential or consented browser session). Governs the
    /// "Add account" affordance.
    public var supportsInstances: Bool
    public var sourceOrder: [String]
    public var options: [String: String]
    public var consents: [ProviderConsentRow]
    public var credentials: [ProviderCredentialRow]
    /// A stored credential whose provenance says "browser import" — the
    /// only credential a consent revoke may remove (T26).
    public var importedCredential: Bool
    public var state: String?
    public var reason: String?
    public var action: String?
    public var accountLabel: String?
    public var observedAt: Double?

    /// `id|instance` for non-default instances — the same composite the
    /// usage rows use, so a card can find its manage row directly.
    public var identity: String {
        instance.isEmpty || instance == "default" ? id : "\(id)|\(instance)"
    }

    enum CodingKeys: String, CodingKey {
        case id, instance, label, enabled, options, consents, credentials, state, reason, action
        case usageConsent = "usage_consent"
        case menuVisible = "menu_visible"
        case browserSourcesEnabled = "browser_sources_enabled"
        case supportsBrowserSources = "supports_browser_sources"
        case supportsLocalTokens = "supports_local_tokens"
        case supportsQuota = "supports_quota"
        case supportsInstances = "supports_instances"
        case sourceOrder = "source_order"
        case importedCredential = "imported_credential"
        case accountLabel = "account_label"
        case observedAt = "observed_at"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        instance = c.optional(String.self, forKey: .instance) ?? "default"
        label = c.optional(String.self, forKey: .label) ?? id
        enabled = c.optional(Bool.self, forKey: .enabled) ?? false
        usageConsent = c.optional(ProviderUsageConsent.self, forKey: .usageConsent)
        menuVisible = c.optional(Bool.self, forKey: .menuVisible) ?? true
        browserSourcesEnabled = c.optional(Bool.self, forKey: .browserSourcesEnabled) ?? false
        supportsBrowserSources = c.optional(Bool.self, forKey: .supportsBrowserSources) ?? false
        supportsLocalTokens = c.optional(Bool.self, forKey: .supportsLocalTokens) ?? false
        supportsQuota = c.optional(Bool.self, forKey: .supportsQuota) ?? false
        supportsInstances = c.optional(Bool.self, forKey: .supportsInstances) ?? false
        sourceOrder = c.optional([String].self, forKey: .sourceOrder) ?? []
        options = c.optional([String: String].self, forKey: .options) ?? [:]
        consents = c.rows(ProviderConsentRow.self, forKey: .consents)
        credentials = c.rows(ProviderCredentialRow.self, forKey: .credentials)
        importedCredential = c.optional(Bool.self, forKey: .importedCredential) ?? false
        state = c.optional(String.self, forKey: .state)
        reason = c.optional(String.self, forKey: .reason)
        action = c.optional(String.self, forKey: .action)
        accountLabel = c.optional(String.self, forKey: .accountLabel)
        observedAt = c.optional(Double.self, forKey: .observedAt)
    }
}

// MARK: - usage_graph

/// The `usage_graph` reply: one shared-axis chart model — strided day
/// labels, per-provider series on a single `scaleMax`, the day-grid
/// heatmap, and the disclosures the scan names for itself — plus the
/// summary line (`"Last 30 days: Claude 12.3M · 45 sessions"`).
public struct CoreUsageGraphDocument: Codable, Hashable, Sendable {
    public var graph: CoreUsageGraph
    public var summary: String

    public init(graph: CoreUsageGraph = CoreUsageGraph(), summary: String = "") {
        self.graph = graph
        self.summary = summary
    }

    enum CodingKeys: String, CodingKey { case graph, summary }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        graph = try c.decode(CoreUsageGraph.self, forKey: .graph)
        summary = c.optional(String.self, forKey: .summary) ?? ""
    }
}

/// The chart model: `labels`/`values` are index-aligned, one slot per
/// calendar day oldest→newest. A series value `< 0` is a gap day —
/// before the provider had any samples — and the line must break
/// there rather than pretend a flat zero.
public struct CoreUsageGraph: Codable, Hashable, Sendable {
    public static let maximumDays = 3660
    public var days: Int
    public var periodLabel: String
    /// `tokens` | `cost` | `sessions` | `percent`.
    public var metric: String
    public var labels: [String]
    public var series: [Series]
    public var scaleMax: Double
    public var heatmap: CoreUsageHeatmap?
    /// The resolved request set — the providers the daemon charted.
    /// Series omits a checked-but-empty provider; this echo is what
    /// the picker's checkmarks key on.
    public var providers: [String]
    /// Providers whose local history is incomplete for this range —
    /// the pane names them rather than imply full coverage.
    public var partialProviderIds: [String]
    /// `api_equivalent_estimate` when `metric == cost`: the chart is
    /// pricing the transcripts, not billing the subscription.
    public var costSemantics: String?
    public var costCoverage: CoreUsageCostCoverage?
    public var sourceStatistics: [CoreUsageSourceStatistic]
    public var readingFiles: Int

    public struct Series: Codable, Hashable, Sendable {
        public var providerId: String
        /// Percent mode charts one series per (provider, instance): two
        /// rows can share `providerId`, so anything keying on it alone
        /// would merge them into one fabricated line. Non-percent
        /// series omit it entirely.
        public var sourceInstanceId: String?
        public var sourceId: String?
        /// The daemon's display name — `provider · instance` for a
        /// non-default instance, the bare provider otherwise.
        public var label: String?
        /// Cost graphs distinguish known zero rates from missing prices.
        public var hasPricedUsage: Bool?
        public var values: [Double]

        /// The chart's identity for this row: `provider` when no
        /// instance was sent, `provider·instance` when it was — unique
        /// across the multi-instance rows percent mode emits.
        public var seriesKey: String {
            guard let instance = sourceInstanceId else { return providerId }
            return "\(providerId)·\(instance)"
        }

        public init(providerId: String, sourceInstanceId: String? = nil,
                    label: String? = nil, values: [Double], hasPricedUsage: Bool? = nil,
                    sourceId: String? = nil) {
            self.providerId = providerId
            self.sourceInstanceId = sourceInstanceId
            self.sourceId = sourceId
            self.label = label
            self.values = values
            self.hasPricedUsage = hasPricedUsage
        }
    }

    public init() {
        days = 7; periodLabel = ""; metric = "tokens"
        labels = []; series = []; scaleMax = 1
        heatmap = nil; providers = []; partialProviderIds = []; costSemantics = nil; costCoverage = nil
        sourceStatistics = []; readingFiles = 0
    }

    enum CodingKeys: String, CodingKey {
        case days, metric, labels, series, heatmap, providers
        case periodLabel = "period_label"
        case scaleMax = "scale_max"
        case partialProviderIds = "partial_provider_ids"
        case costSemantics = "cost_semantics"
        case costCoverage = "cost_coverage"
        case sourceStatistics = "source_statistics"
        case readingFiles = "reading_files"
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        days = min(Self.maximumDays, max(0, (try? c.decodeIfPresent(Int.self, forKey: .days)) ?? 7))
        periodLabel = (try? c.decodeIfPresent(String.self, forKey: .periodLabel)) ?? ""
        metric = (try? c.decodeIfPresent(String.self, forKey: .metric)) ?? "tokens"
        labels = (try? c.decodeIfPresent([String].self, forKey: .labels)) ?? []
        scaleMax = (try? c.decodeIfPresent(Double.self, forKey: .scaleMax)) ?? 1
        heatmap = try? c.decodeIfPresent(CoreUsageHeatmap.self, forKey: .heatmap)
        providers = c.rows(String.self, forKey: .providers).firstRows(by: { $0 })
        partialProviderIds = (try? c.decodeIfPresent([String].self, forKey: .partialProviderIds)) ?? []
        readingFiles = max(0, (try? c.decodeIfPresent(Int.self, forKey: .readingFiles)) ?? 0)
        costSemantics = try? c.decodeIfPresent(String.self, forKey: .costSemantics)
        costCoverage = metric == "cost"
            ? try? c.decodeIfPresent(CoreUsageCostCoverage.self, forKey: .costCoverage) : nil
        sourceStatistics = tolerantRows(
            CoreUsageSourceStatistic.self,
            try? c.decodeIfPresent([JSONValue].self, forKey: .sourceStatistics)
        )
        series = c.rows(Series.self, forKey: .series)
            .filter { !$0.providerId.isEmpty }
            .firstRows(by: \.seriesKey)
    }
}

extension CoreUsageGraph.Series {
    enum CodingKeys: String, CodingKey {
        case values, label
        case providerId = "provider_id"
        case sourceInstanceId = "source_instance_id"
        case sourceId = "source_id"
        case hasPricedUsage = "has_priced_usage"
    }

    private struct Reading: Decodable {
        let value: Double

        init(from decoder: Decoder) throws {
            do {
                value = try decoder.singleValueContainer().decode(Double.self)
            } catch {
                logDroppedValue(Double.self, at: decoder.codingPath)
                value = -1
            }
        }
    }

    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        providerId = try c.decode(String.self, forKey: .providerId)
        values = try c.decode([Reading].self, forKey: .values).map(\.value)
        sourceInstanceId = c.optional(String.self, forKey: .sourceInstanceId)
        sourceId = c.optional(String.self, forKey: .sourceId)
        label = c.optional(String.self, forKey: .label)
        hasPricedUsage = c.optional(Bool.self, forKey: .hasPricedUsage)
    }
}

/// The GitHub-style day grid beside the chart: one cell per calendar
/// day per provider plus an `aggregate` row, `intensity` 0–4.
public struct CoreUsageHeatmap: Codable, Hashable, Sendable {
    /// ISO `YYYY-MM-DD`, oldest→newest, local calendar days.
    public var days: [String]
    public var providers: [String: Provider]
    public var aggregate: Provider
    public var timezone: String

    enum CodingKeys: String, CodingKey { case days, providers, aggregate, timezone }

    public struct Provider: Codable, Hashable, Sendable {
        public var providerId: String
        public var cells: [Cell]
        public var totals: Totals
        /// `available` | `unavailable` — no records observed at all.
        public var dataStatus: String

        public struct Totals: Codable, Hashable, Sendable {
            public var tokens: Int
            public var sessions: Int
        }

        public struct Cell: Codable, Hashable, Sendable {
            public var day: String
            public var tokens: Int
            public var sessions: Int
            public var intensity: Int
            public var color: String
            public var accessibilityLabel: String

            enum CodingKeys: String, CodingKey {
                case day, tokens, sessions, intensity, color
                case accessibilityLabel = "accessibility_label"
            }
        }

        enum CodingKeys: String, CodingKey {
            case cells, totals
            case providerId = "provider_id"
            case dataStatus = "data_status"
        }
    }
}

extension CoreUsageHeatmap {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        days = try c.decode([String].self, forKey: .days)
        providers = c.entries(Provider.self, forKey: .providers)
        aggregate = try c.decode(Provider.self, forKey: .aggregate)
        timezone = c.optional(String.self, forKey: .timezone) ?? ""
    }
}

extension CoreUsageHeatmap.Provider {
    public init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        providerId = try c.decode(String.self, forKey: .providerId)
        cells = c.rows(Cell.self, forKey: .cells)
        totals = try c.decode(Totals.self, forKey: .totals)
        dataStatus = c.optional(String.self, forKey: .dataStatus) ?? "unavailable"
    }
}
