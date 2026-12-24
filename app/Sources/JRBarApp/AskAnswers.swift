import Foundation
import JRBarCore
import Observation

/// Answering an ask, the same everywhere it can be answered — the
/// panel's ask rows, the notch's capsule and card rows, the palette,
/// the Dock preview, the Rail's pill and a banner's Approve or Deny.
/// What each surface may offer
/// is read off the ask alone (`AskVerbs`), what a click sends is one
/// `AskVerdict`, and what the person is told afterwards is one line
/// (`AskAnswerLine`) that says how the answer went: through the agent's
/// own permission hook, or typed into its terminal.
///
/// Nothing here answers on its own. Every verdict starts from an
/// explicit click, and Always allow only ever from its own button.

enum AskVerdict: Equatable, Sendable {
    case approve
    case deny
    /// The decide lane's Always allow: the agent's own offered allow
    /// rule, remembered by the agent. Only while `canAlwaysAllow`.
    case always
    /// A held question's picks, as `answer_ask` takes them: the question
    /// text → one label, or a list of labels for a multi-select.
    case choose([String: JSONValue])
    /// Words for an ask that wants them (`wantsTextReply`), typed into
    /// the session as `reply_text` on an approving `answer_ask`.
    case reply(String)

    /// The `answer_ask` decision word.
    var decision: String {
        switch self {
        case .approve, .reply: return "approve"
        case .deny: return "deny"
        case .always: return "always"
        case .choose: return "answer"
        }
    }

    /// The `answers` a pick carries; nil for the bare verdicts.
    var answers: [String: JSONValue]? {
        if case .choose(let answers) = self { return answers }
        return nil
    }
}

/// Which verbs an ask can take from outside its own window — read off
/// the daemon's flags, never guessed. A peer's ask takes none of them;
/// callers check `CoreSession.isRemoteID` before this. The hold's verbs
/// (Always allow, a question's options, a question's Deny) end at its
/// `hold_until` (`CoreAsk.isHeld(at:)`): after that the agent's own
/// prompt carries on and the hook can no longer take them.
///
/// An ask JR-Bar already answered (`CoreAsk.isDecided`) takes none of
/// them, whatever else the daemon says about it: a newer app talking to
/// an older daemon that still calls it answerable must not draw a verb
/// on the notch, the Dock or the Rail. Always allow and the choices
/// already end with the hold (`isHeldForDecision` is false once decided);
/// the rest check it here, so every surface shares the one rule.
enum AskVerbs {
    /// Approve where the daemon can deliver a yes. Never on a question:
    /// a bare allow answers nothing there — its options do. Never on an
    /// ask already answered.
    static func approves(_ ask: CoreAsk) -> Bool {
        !ask.isDecided && ask.canAnswer && !ask.wantsTextReply && !ask.canChoose
    }

    /// Deny wherever Approve is, and on a held question too: the hook
    /// declines it the way Esc does, whatever hosts the session.
    static func denies(_ ask: CoreAsk) -> Bool { denies(ask, at: Date()) }

    static func denies(_ ask: CoreAsk, at now: Date) -> Bool {
        guard !ask.isDecided else { return false }
        return (ask.canAnswer && !ask.wantsTextReply) || chooses(ask, at: now)
    }

    /// Always allow, only while the hook holds an ask that offers it.
    static func alwaysAllows(_ ask: CoreAsk) -> Bool { alwaysAllows(ask, at: Date()) }

    static func alwaysAllows(_ ask: CoreAsk, at now: Date) -> Bool {
        ask.canAlwaysAllow && ask.isHeld(at: now) && !ask.canChoose
    }

    /// A held question's options can be picked while the hold stands.
    static func chooses(_ ask: CoreAsk) -> Bool { chooses(ask, at: Date()) }

    static func chooses(_ ask: CoreAsk, at now: Date) -> Bool { ask.canChoose && ask.isHeld(at: now) }

    /// A typed reply, where the ask wants words and the daemon can take
    /// them. Not once the ask has been answered.
    static func replies(_ ask: CoreAsk) -> Bool { !ask.isDecided && ask.canAnswer && ask.wantsTextReply }

    /// Whether `verdict` may be sent for `ask` at all — the desk's gate,
    /// the same one the buttons are drawn behind. A pick must name every
    /// question with labels the agent offered; a reply must say something.
    /// An ask already answered allows no verdict at all.
    static func allows(_ verdict: AskVerdict, on ask: CoreAsk) -> Bool {
        guard !ask.isDecided else { return false }
        switch verdict {
        case .approve: return approves(ask)
        case .deny: return denies(ask)
        case .always: return alwaysAllows(ask)
        case .choose(let answers):
            guard chooses(ask), let choices = ask.decision?.choices else { return false }
            return AskChoicePicks(answers: answers, choices: choices)?.isComplete(choices) ?? false
        case .reply(let text):
            return replies(ask) && !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
        }
    }

    /// Why `allows` said no, in the words of the button that was clicked:
    /// a held question wants one of its options, an Always allow needs a
    /// rule the agent offered, a reply needs words. Anything else is the
    /// session's own window — except for an ask already answered, where
    /// nothing is being asked and the line says the agent is being waited
    /// for (`CoreAsk.decidedLine`), as the panel does.
    static func refusal(_ verdict: AskVerdict, on ask: CoreAsk) -> String {
        if let line = ask.decidedLine { return line }
        switch verdict {
        case .approve, .always:
            if chooses(ask) { return "Pick one of its options" }
            if case .always = verdict, approves(ask) {
                return "This one has no rule to remember — approve it once instead"
            }
        case .choose:
            if chooses(ask) { return "Pick an answer for every question first" }
        case .reply:
            if replies(ask) { return "Type a reply first" }
        case .deny:
            break
        }
        return "Answer this one in the session's window"
    }

    /// Any verb at all to draw beside the ask.
    static func any(_ ask: CoreAsk) -> Bool {
        approves(ask) || denies(ask) || alwaysAllows(ask) || chooses(ask)
    }
}

/// The yes and no verbs in the one order every surface draws them: Always
/// Allow apart at the left edge, then Deny, then Approve.
enum AskVerb: CaseIterable, Hashable {
    case always, deny, approve

    static func offered(on ask: CoreAsk, at now: Date = Date()) -> [AskVerb] {
        allCases.filter { verb in
            switch verb {
            case .always: AskVerbs.alwaysAllows(ask, at: now)
            case .deny: AskVerbs.denies(ask, at: now)
            case .approve: AskVerbs.approves(ask)
            }
        }
    }

    var title: String {
        switch self {
        case .always: "Always Allow"
        case .deny: "Deny"
        case .approve: "Approve"
        }
    }

    var verdict: AskVerdict {
        switch self {
        case .always: .always
        case .deny: .deny
        case .approve: .approve
        }
    }
}

/// The decide lane's hold as the verbs' ring: how much of the window the
/// hook holds an ask for is left. The daemon holds for `span` seconds
/// (`DECISION_HOLD_SECONDS`); at `hold_until` the agent's own prompt
/// carries on, and Always and the choices go with the hold.
enum AskHold {
    static let span: TimeInterval = 45

    /// 1 → 0 across the hold's last `span` seconds; nil when the ask is
    /// not held at `now` or its hold names no end.
    static func remaining(_ ask: CoreAsk, at now: Date) -> Double? {
        guard ask.isHeld(at: now), let until = ask.decision?.holdUntil else { return nil }
        return min(1, max(0, (until - now.timeIntervalSince1970) / span))
    }

    /// Under Reduce Motion the ring steps in ninths — five seconds at the
    /// daemon's hold — rather than draining every second; it only reads
    /// empty once the hold is over.
    static func stepped(_ fraction: Double, steps: Int = 9) -> Double {
        (min(1, max(0, fraction)) * Double(steps)).rounded(.up) / Double(steps)
    }

    /// When the hold lapses, for the one-shot re-render that takes its
    /// verbs away; nil when there is nothing to lapse.
    static func end(_ ask: CoreAsk, at now: Date) -> Date? {
        guard ask.isHeld(at: now), let until = ask.decision?.holdUntil else { return nil }
        return Date(timeIntervalSince1970: until)
    }

    /// Whole seconds of the hold left, for the words beside the ring.
    static func secondsLeft(_ ask: CoreAsk, at now: Date) -> Int? {
        guard let end = end(ask, at: now) else { return nil }
        return max(1, Int(end.timeIntervalSince(now).rounded(.up)))
    }

    /// What the ring is, in words beside it: "40s left".
    static func words(_ ask: CoreAsk, at now: Date) -> String? {
        secondsLeft(ask, at: now).map { "\($0)s left" }
    }

    /// The ring's tooltip and what VoiceOver says for it.
    static func help(_ ask: CoreAsk, at now: Date) -> String? {
        guard let seconds = secondsLeft(ask, at: now) else { return nil }
        return "JR-Bar is holding this ask for \(seconds) more \(seconds == 1 ? "second" : "seconds"). Then the agent's own prompt takes over."
    }
}

/// A held question's picks so far: question text → the labels picked.
/// A single-pick question holds one label (a second pick replaces it),
/// a multi-select any number (a second pick of the same label takes it
/// back). What goes on the wire keeps the agent's own option order.
struct AskChoicePicks: Equatable, Sendable {
    private(set) var picked: [String: [String]] = [:]

    init() {}

    /// Picks read back from a verdict's `answers` — nil when a label is
    /// not one the question offers or a question is not the agent's.
    init?(answers: [String: JSONValue], choices: [CoreAskChoice]) {
        for (question, value) in answers {
            guard let choice = choices.first(where: { $0.question == question }) else { return nil }
            let labels: [String]
            if let one = value.stringValue {
                labels = [one]
            } else if let values = value.arrayValue, choice.multi {
                let many = values.compactMap(\.stringValue)
                guard many.count == values.count else { return nil }
                labels = many
            } else {
                return nil
            }
            guard !labels.isEmpty, labels.allSatisfy(choice.options.contains) else { return nil }
            picked[question] = labels
        }
    }

    func labels(for choice: CoreAskChoice) -> [String] { picked[choice.question] ?? [] }

    func isPicked(_ label: String, in choice: CoreAskChoice) -> Bool {
        labels(for: choice).contains(label)
    }

    /// A label only the question offers counts; anything else is ignored.
    mutating func toggle(_ label: String, in choice: CoreAskChoice) {
        guard choice.options.contains(label) else { return }
        var labels = picked[choice.question] ?? []
        if choice.multi {
            if let index = labels.firstIndex(of: label) { labels.remove(at: index) } else { labels.append(label) }
        } else {
            labels = labels == [label] ? [] : [label]
        }
        picked[choice.question] = labels.isEmpty ? nil : labels
    }

    func answered(_ choices: [CoreAskChoice]) -> Int {
        choices.filter { !labels(for: $0).isEmpty }.count
    }

    /// Every question has a pick — the daemon refuses anything less.
    func isComplete(_ choices: [CoreAskChoice]) -> Bool {
        !choices.isEmpty && answered(choices) == choices.count
    }

    /// `answer_ask`'s `answers`: a label for a single pick, the labels in
    /// the agent's option order for a multi-select. nil until complete.
    func answers(_ choices: [CoreAskChoice]) -> [String: JSONValue]? {
        guard isComplete(choices) else { return nil }
        var out: [String: JSONValue] = [:]
        for choice in choices {
            let labels = labels(for: choice)
            if choice.multi {
                out[choice.question] = .array(choice.options.filter(labels.contains).map(JSONValue.string))
            } else if let label = labels.first {
                out[choice.question] = .string(label)
            }
        }
        return out
    }

    /// The verdict a single click on `label` is, when that click is the
    /// whole answer: one single-pick question. nil when it only adds to
    /// the picks (several questions, a multi-select).
    static func oneClick(_ label: String, choices: [CoreAskChoice]) -> AskVerdict? {
        guard choices.count == 1, let choice = choices.first, !choice.multi,
              choice.options.contains(label) else { return nil }
        return .choose([choice.question: .string(label)])
    }
}

/// How a held question's options fit a row.
enum AskChoiceLayout: Equatable {
    /// One single-pick question with a few short labels: a button each,
    /// and a click is the answer.
    case buttons([String])
    /// Anything more — several questions, a multi-select, many or long
    /// labels: one menu that holds them.
    case menu

    static func layout(_ choices: [CoreAskChoice], maxButtons: Int = 3,
                       maxCharacters: Int = 30) -> AskChoiceLayout {
        guard choices.count == 1, let choice = choices.first, !choice.multi,
              (1...maxButtons).contains(choice.options.count),
              choice.options.reduce(0, { $0 + $1.count }) <= maxCharacters else { return .menu }
        return .buttons(choice.options)
    }

    static func menuTitle(_ choices: [CoreAskChoice], picks: AskChoicePicks) -> String {
        if choices.count == 1, choices.first?.multi == false { return "Choose…" }
        let done = picks.answered(choices)
        return done == 0 ? "Answer…" : "Answer (\(done)/\(choices.count))"
    }
}

/// The line an answer earns, where the click happened.
enum AskAnswerLine {
    /// `mechanism: "permission_hook"` — the agent's own hook took it.
    static let hookPhrase = "sent through the agent's permission hook"
    /// `synthetic_keystroke` / `synthetic_text` — typed into the session.
    static let terminalPhrase = "typed into the terminal"

    /// How the reply says the answer went; nil for a daemon that does
    /// not say (the line then claims nothing about the route).
    static func how(_ reply: CoreReply) -> String? {
        switch reply.result?["mechanism"]?.stringValue {
        case "permission_hook": return hookPhrase
        case "synthetic_keystroke", "synthetic_text": return terminalPhrase
        default: return nil
        }
    }

    /// "Approved · sent through the agent's permission hook".
    static func sent(_ verdict: AskVerdict, reply: CoreReply) -> String {
        let what: String
        switch verdict {
        case .approve: what = "Approved"
        case .deny: what = "Denied"
        case .always: what = "Always allowed"
        case .choose(let answers):
            if answers.count == 1, let label = answers.values.first?.stringValue {
                what = "Answered “\(label)”"
            } else {
                what = "Answered"
            }
        case .reply: return replied(reply)
        }
        return how(reply).map { "\(what) · \($0)" } ?? what
    }

    /// A typed reply that went out.
    static func replied(_ reply: CoreReply) -> String {
        "Reply sent · \(how(reply) ?? terminalPhrase)"
    }
}

/// The answer desk every surface shares — the panel's verbs and its
/// reply field and a banner's Approve and Deny send here, and so do the
/// notch, the Dock preview and the Rail's Always allow and picks — so
/// one pending set dims every copy of an ask's buttons while its answer
/// is on the wire and a multi-question pick started in one place
/// finishes in another. The panel owns it; the app delegate publishes
/// it as `shared`.
@MainActor
@Observable
final class AskAnswerDesk {
    /// The panel's desk, published by the app delegate. nil draws none
    /// of the desk's verbs — a surface without it offers what it always
    /// did.
    static var shared: AskAnswerDesk?

    /// How long a line stays under its ask.
    static let noteLife: TimeInterval = 4

    struct Note: Equatable {
        let text: String
        /// A refusal: the ask is still open.
        let refused: Bool
    }

    struct Outcome: Equatable {
        let ok: Bool
        let line: String
        /// The daemon's refusal code, for a surface that can offer the
        /// fix (the panel's "Open Settings" on `accessibility_required`).
        var code: String? = nil
    }

    /// The daemon call — `CoreModel.answerAskNow(session:decision:…)` in
    /// production; tests stage the reply.
    @ObservationIgnored var send: @MainActor (_ session: String, _ verdict: AskVerdict,
                                              _ request: String?) async throws -> CoreReply
    /// Where the Try it ask goes when it is "answered": taken down, and
    /// nothing sent (`DemoAsk`). Tests hand in their own.
    @ObservationIgnored var demo: DemoAskStore = .shared
    /// A verdict the daemon took — the notch steps its capsule down now
    /// rather than waiting for `ask_resolved`.
    @ObservationIgnored var onAnswered: @MainActor (_ session: String, _ request: String?) -> Void = { _, _ in }

    private(set) var pending: Set<String> = []
    /// When each in-flight answer left — the wait rule's clock for the
    /// panel's ask card (an orb from 2 s, a beam from 3 s).
    private(set) var pendingStarts: [String: Date] = [:]
    /// The clock `pendingStarts` reads; tests drive their own.
    @ObservationIgnored var clock: @MainActor () -> Date = { Date() }
    /// Session → the last answer's line.
    private(set) var notes: [String: Note] = [:]
    /// Ask (by its request pin) → the picks so far.
    private(set) var picks: [String: AskChoicePicks] = [:]
    @ObservationIgnored private var noteTokens: [String: UUID] = [:]
    @ObservationIgnored var noteTimer: @MainActor (TimeInterval, DispatchWorkItem) -> Void = { delay, work in
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    init(send: @escaping @MainActor (String, AskVerdict, String?) async throws -> CoreReply) {
        self.send = send
    }

    /// A reply rides `reply_text` on an approving `answer_ask`; every
    /// other verdict is its decision word.
    convenience init(core: CoreModel) {
        self.init(send: { [weak core] session, verdict, request in
            guard let core else { throw CoreClientError.notConnected }
            if case .reply(let text) = verdict {
                return try await core.answerAskNow(session: session, approve: true, replyText: text,
                                                   request: request)
            }
            return try await core.answerAskNow(session: session, decision: verdict.decision,
                                               answers: verdict.answers, request: request)
        })
    }

    func isPending(_ session: String?) -> Bool { session.map(pending.contains) ?? false }
    func pendingSince(_ session: String?) -> Date? { session.flatMap { pendingStarts[$0] } }
    func note(for session: String?) -> Note? { session.flatMap { notes[$0] } }

    private static func pickKey(_ ask: CoreAsk) -> String { ask.request ?? ask.id }

    func picks(for ask: CoreAsk) -> AskChoicePicks { picks[Self.pickKey(ask)] ?? AskChoicePicks() }

    func discardPicks(for ask: CoreAsk) { picks[Self.pickKey(ask)] = nil }

    /// Adds or takes back one label — nothing is sent.
    func toggle(_ label: String, in choice: CoreAskChoice, of ask: CoreAsk) {
        var current = picks(for: ask)
        current.toggle(label, in: choice)
        picks[Self.pickKey(ask)] = current
        // A pick for an ask that has since gone is clutter.
        if picks.count > 16 { picks = picks.filter { $0.key == Self.pickKey(ask) } }
    }

    /// The collected picks, sent — refused here when a question has none.
    @discardableResult
    func sendPicks(for ask: CoreAsk) async -> Outcome {
        guard let choices = ask.decision?.choices, let answers = picks(for: ask).answers(choices) else {
            let line = "Pick an answer for every question first"
            return Outcome(ok: false, line: line)
        }
        return await answer(ask, .choose(answers))
    }

    /// Why `verdict` would be refused before anything is sent — no
    /// session, a peer's ask, a verb the ask cannot take here, or an
    /// answer for the session already on its way; nil when it may go.
    /// A surface can say it at once, without waiting on a send.
    func refusal(_ ask: CoreAsk, _ verdict: AskVerdict) -> String? {
        guard let session = ask.session, !session.isEmpty else { return Self.noSession }
        if CoreSession.isRemoteID(session) {
            return "Runs on \(CoreSession.remoteMachine(inID: session) ?? "another Mac") — answer it there"
        }
        guard AskVerbs.allows(verdict, on: ask) else { return AskVerbs.refusal(verdict, on: ask) }
        return pending.contains(session) ? "An answer is already on its way" : nil
    }

    static let noSession = "This ask has no session left to answer"

    /// One verdict, from a click. Refused before any send when the ask
    /// cannot take it here or an answer for the session is already on
    /// its way; the daemon's refusal otherwise, never a guessed success.
    @discardableResult
    func answer(_ ask: CoreAsk, _ verdict: AskVerdict) async -> Outcome {
        // The demo is the app's own and has no agent: it is put away, and
        // nothing is sent to the daemon, whatever the verdict.
        if ask.isDemo { return demo.finish(verdict) }
        if let line = refusal(ask, verdict) { return Outcome(ok: false, line: line) }
        guard let session = ask.session else { return Outcome(ok: false, line: Self.noSession) }
        pending.insert(session)
        pendingStarts[session] = clock()
        defer {
            pending.remove(session)
            pendingStarts[session] = nil
        }
        clearNote(for: session)
        do {
            let reply = try await send(session, verdict, ask.request)
            if reply.ok {
                let line = AskAnswerLine.sent(verdict, reply: reply)
                discardPicks(for: ask)
                setNote(Note(text: line, refused: false), for: session)
                onAnswered(session, ask.request)
                return Outcome(ok: true, line: line)
            }
            let line = NotchAskRefusal.line(for: reply.error)
            setNote(Note(text: line, refused: true), for: session)
            return Outcome(ok: false, line: line, code: reply.error?.code)
        } catch {
            let line = Self.line(for: error)
            setNote(Note(text: line, refused: true), for: session)
            return Outcome(ok: false, line: line)
        }
    }

    /// Said when the background service never confirmed: a timeout or a dropped
    /// connection may come after the answer went out, so the line does not
    /// claim the ask is still open.
    static let unconfirmedLine = "Not confirmed — check the session before answering again"

    /// What a failed send says: nothing left the app for a connection that
    /// was never there; for a wait that ran out, nobody knows.
    static func line(for error: Error) -> String {
        switch error as? CoreClientError {
        case .timeout, .disconnected: return unconfirmedLine
        default: return NotchAskRefusal.unreachable
        }
    }

    private func setNote(_ note: Note, for session: String) {
        notes[session] = note
        let token = UUID()
        noteTokens[session] = token
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.noteTokens[session] == token else { return }
                self.clearNote(for: session)
            }
        }
        noteTimer(Self.noteLife, work)
    }

    private func clearNote(for session: String) {
        notes[session] = nil
        noteTokens[session] = nil
    }
}
