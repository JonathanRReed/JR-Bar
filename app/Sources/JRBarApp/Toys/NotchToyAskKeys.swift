import AppKit
import JRBarCore

/// The ask face for a person who does not use a pointer: the keyboard and
/// VoiceOver reach the same verbs the buttons are, through one door
/// (`performAskVerb`).
///
/// Hover never takes typing from the terminal. A person asks for the keyboard (the "Show the waiting ask"
/// shortcut, `engageAskKeyboard`), and only then does the island take
/// keys: Tab and the arrows move a ring over the verbs, Return
/// presses the one the ring is on, Esc lets go. No key answers an ask by
/// itself: engaging focuses nothing, Esc never denies, and an ask that
/// goes away takes the keyboard with it (`NotchAskFocus`).
extension NotchToy {
    /// How long an engaged keyboard waits for a key before it lets go, so
    /// a person who walked away never leaves the island holding typing.
    nonisolated static let askKeyIdle: TimeInterval = 15

    /// The verbs the ask face stands right now, in order.
    func askKeyVerbs(for notice: AlcoveNotice) -> [NotchAskVerbKey] {
        let live = liveAsk(for: notice)
        return NotchAskVerbPlan.verbs(live: live?.request?.isEmpty == false ? live : nil,
                                     verbs: askVerbs(for: notice), session: notice.session,
                                     hasDesk: cardModel.askDesk() != nil)
    }

    /// The ask capsule on screen, if the face is one.
    private var askCapsule: AlcoveNotice? {
        guard let capsule = activeCapsule, capsule.kind == .ask else { return nil }
        return capsule
    }

    /// Whether an ask face is up with a verb to reach: what the shortcut
    /// asks before it takes the keyboard rather than opening the card.
    var askKeyboardAvailable: Bool {
        guard isDrawingIsland, !foldEngaged, !islandExpanded, let capsule = askCapsule else { return false }
        return !askKeyVerbs(for: capsule).isEmpty
    }

    /// Hand the ask face the keyboard, because a person asked. Nothing is
    /// focused: they must move onto a verb before Return does anything.
    @discardableResult
    func engageAskKeyboard() -> Bool {
        guard askKeyboardAvailable, let capsule = askCapsule else { return false }
        releaseShelfKeyboard()
        releaseGlassShelfKeyboard()
        askFocus.clear()
        askKeyboardRequest = liveAsk(for: capsule)?.request
        askKeyboardEngaged = true
        armAskKeyIdle()
        island?.takeKeyboard()
        return true
    }

    /// Let the keyboard go back to whoever had it.
    func releaseAskKeyboard() {
        askKeyIdleWork?.cancel()
        askKeyIdleWork = nil
        askFocus.clear()
        askKeyboardRequest = nil
        guard askKeyboardEngaged else { return }
        askKeyboardEngaged = false
        island?.returnKeyboard()
    }

    private func armAskKeyIdle() {
        askKeyIdleWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.releaseAskKeyboard() }
        }
        askKeyIdleWork = work
        capsuleTimer(Self.askKeyIdle, work)
    }

    /// A key the island's window received while the keyboard is engaged.
    /// Every key is spent here (the window is key only because a person
    /// asked); none but a press on a focused verb does anything to the ask.
    /// The press, if one happened, is returned for tests to await.
    @discardableResult
    func askKey(_ key: NotchAskFocus.Key) -> Task<Void, Never>? {
        guard askKeyboardEngaged, let capsule = askCapsule else {
            releaseAskKeyboard()
            return nil
        }
        let request = liveAsk(for: capsule)?.request
        if let pinned = askKeyboardRequest, pinned != request {
            releaseAskKeyboard()
            return nil
        }
        askKeyboardRequest = request
        let order = askKeyVerbs(for: capsule)
        guard !order.isEmpty else {
            releaseAskKeyboard()
            return nil
        }
        armAskKeyIdle()
        switch askFocus.handle(key, order: order) {
        case .moved, .ignored:
            return nil
        case .release:
            releaseAskKeyboard()
            return nil
        case .press(let verb):
            return performAskVerb(verb, for: capsule, request: request)
        }
    }

    private func isCurrentAskCapsule(_ notice: AlcoveNotice) -> Bool {
        guard let capsule = askCapsule else { return false }
        return capsule.id == notice.id && capsule.ask?.request == notice.ask?.request
    }

    /// Only the request drawn by this capsule can still take an answer.
    func liveAskForAnswer(_ notice: AlcoveNotice, request: String?) -> CoreAsk? {
        guard isCurrentAskCapsule(notice) else { return nil }
        if let pinned = notice.ask?.request, pinned != request { return nil }
        return NotchIsland.liveAskForAnswer(session: notice.session, request: request, state: core.state)
    }

    /// The one door every way of pressing a verb goes through: the
    /// button's click, the keyboard's Return, VoiceOver's action. It
    /// checks the verb is still on the face (a lapsed hold, an answer in
    /// flight and an ask already decided all take verbs away) and then
    /// does what the button always did.
    @discardableResult
    func performAskVerb(_ verb: NotchAskVerbKey, for notice: AlcoveNotice,
                        request: String?) -> Task<Void, Never>? {
        guard isCurrentAskCapsule(notice), askKeyVerbs(for: notice).contains(verb) else { return nil }
        if verb == .open { return openCapsuleSession() }
        guard let live = liveAskForAnswer(notice, request: request),
              let desk = cardModel.askDesk(), !desk.isPending(live.session) else { return nil }
        let verdict: AskVerdict
        switch verb {
        case .open: return nil
        case .approve: verdict = .approve
        case .deny: verdict = .deny
        case .always: verdict = .always
        case .choice(let label):
            guard let choice = AskChoicePicks.oneClick(label, choices: live.decision?.choices ?? []) else { return nil }
            verdict = choice
        }
        return Task { [weak self] in
            guard let ask = self?.liveAskForAnswer(notice, request: request) else { return }
            _ = await desk.answer(ask, verdict)
        }
    }
}

extension NotchIsland {
    static func liveAskForAnswer(session: String?, request: String?, state: CoreState?) -> CoreAsk? {
        guard let session, let request, !request.isEmpty,
              let ask = liveAsk(session: session, state: state), ask.request == request else { return nil }
        return ask
    }
}
