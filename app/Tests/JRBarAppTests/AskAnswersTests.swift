import Foundation
import Testing
import JRBarCore
@testable import JRBarApp

/// Answering an ask from any surface: which verbs an ask can take, what
/// a pick puts on the wire, what the line after it says, and the shared
/// desk that sends Always allow and a held question's answers.
@Suite("Ask answers", .hangGuard)
@MainActor
struct AskAnswersTests {
    static let session = "claude:session:s1"

    @Test("answer notes expire on the injected clock and older expiry cannot erase a newer note")
    func noteExpiryUsesManualTime() async {
        let timers = ManualTimers()
        let desk = AskAnswerDesk(send: { _, _, _ in CoreReply(id: "1", ok: false) })
        desk.noteTimer = { delay, work in timers.arm(delay, work) }
        _ = await desk.answer(Self.held(), .approve)
        #expect(desk.note(for: Self.session) != nil)
        timers.advance(by: 3)
        _ = await desk.answer(Self.held(), .approve)
        timers.advance(by: 1)
        #expect(desk.note(for: Self.session) != nil)
        timers.advance(by: 3)
        #expect(desk.note(for: Self.session) == nil)
    }

    static let single = CoreAskChoice(question: "Which database?", header: "Database",
                                      options: ["Postgres", "SQLite"])
    static let multi = CoreAskChoice(question: "Which checks?", options: ["Lint", "Tests", "Types"], multi: true)

    static func held(always: Bool = false, choices: [CoreAskChoice] = [], answerable: Bool? = true,
                     decided: Bool = false, request: String? = "r1", preview: String? = nil,
                     risk: String? = nil) -> CoreAsk {
        CoreAsk(session: session, kind: "permission", summary: "Bash", answerable: answerable,
                request: request,
                decision: CoreAskDecision(holdUntil: 2e9, always: always, decided: decided, choices: choices),
                preview: preview, risk: risk)
    }

    // MARK: Verbs

    @Test("a held ask offers Always only when the agent offered a rule, and never on a question")
    func alwaysGate() {
        #expect(AskVerbs.alwaysAllows(Self.held(always: true)))
        #expect(!AskVerbs.alwaysAllows(Self.held(always: false)))
        #expect(!AskVerbs.alwaysAllows(Self.held(always: true, decided: true)), "answered a moment ago")
        #expect(!AskVerbs.alwaysAllows(CoreAsk(session: Self.session, summary: "Bash", answerable: true)),
                "an ask the hook does not hold has nothing to remember")
        #expect(!AskVerbs.alwaysAllows(Self.held(always: true, choices: [Self.single])))
    }

    @Test("a held question trades Approve for its options and keeps Deny whatever hosts it")
    func questionVerbs() {
        let question = Self.held(choices: [Self.single], answerable: false)
        #expect(AskVerbs.chooses(question))
        #expect(!AskVerbs.approves(question), "a bare yes answers nothing")
        #expect(AskVerbs.denies(question), "the hook declines it like Esc, even from Ghostty")
        let plain = CoreAsk(session: Self.session, summary: "Bash", answerable: false)
        #expect(!AskVerbs.denies(plain) && !AskVerbs.approves(plain) && !AskVerbs.any(plain))
        let reply = CoreAsk(session: Self.session, summary: "?", answerable: true, replyable: true)
        #expect(!AskVerbs.approves(reply) && !AskVerbs.denies(reply), "a reply ask wants words")
    }

    @Test("Always and a question's options leave with the hold; Approve on a question never comes")
    func holdLapses() {
        let until = Date(timeIntervalSince1970: 1_000)
        let offered = CoreAsk(session: Self.session, summary: "Bash", answerable: true, request: "r1",
                              decision: CoreAskDecision(holdUntil: 1_000, always: true))
        #expect(AskVerbs.alwaysAllows(offered, at: until.addingTimeInterval(-1)))
        #expect(!AskVerbs.alwaysAllows(offered, at: until), "the hold is over at hold_until")
        #expect(AskVerbs.approves(offered), "Approve stays: it types into the session once the hook lets go")
        #expect(AskVerbs.alwaysAllows(Self.held(always: true)), "a hold still ahead keeps its verbs")

        let question = CoreAsk(session: Self.session, summary: "Pick", answerable: false, request: "r2",
                               decision: CoreAskDecision(holdUntil: 1_000, choices: [Self.single]))
        #expect(AskVerbs.chooses(question, at: until.addingTimeInterval(-1)))
        #expect(AskVerbs.denies(question, at: until.addingTimeInterval(-1)))
        #expect(!AskVerbs.chooses(question, at: until))
        #expect(!AskVerbs.denies(question, at: until), "the hook no longer holds it to decline")
        #expect(!AskVerbs.approves(question))
    }

    @Test("the hold's ring drains over its last 45 s, steps in ninths under Reduce Motion, and ends at hold_until")
    func holdRing() {
        let ask = CoreAsk(session: Self.session, summary: "Bash", answerable: true,
                          decision: CoreAskDecision(holdUntil: 1_000, always: true))
        #expect(AskHold.remaining(ask, at: Date(timeIntervalSince1970: 955)) == 1)
        #expect(AskHold.remaining(ask, at: Date(timeIntervalSince1970: 977.5)) == 0.5)
        #expect(AskHold.remaining(ask, at: Date(timeIntervalSince1970: 1_000)) == nil, "lapsed: no ring")
        #expect(AskHold.remaining(ask, at: Date(timeIntervalSince1970: 900)) == 1, "more than a hold left is full")
        #expect(AskHold.end(ask, at: Date(timeIntervalSince1970: 990)) == Date(timeIntervalSince1970: 1_000))
        #expect(AskHold.help(ask, at: Date(timeIntervalSince1970: 967.5))?.contains("33 more seconds") == true)
        let unheld = CoreAsk(session: Self.session, summary: "Bash", answerable: true)
        #expect(AskHold.remaining(unheld, at: Date()) == nil)
        let endless = CoreAsk(session: Self.session, summary: "Bash", decision: CoreAskDecision(always: true))
        #expect(AskHold.remaining(endless, at: Date()) == nil, "a hold with no deadline draws no ring")
        #expect(AskHold.stepped(0.5) == 5.0 / 9)
        #expect(AskHold.stepped(0.01) == 1.0 / 9, "empty only once the hold is over")
        #expect(AskHold.stepped(1) == 1)
    }

    @Test("a pick is allowed only when it names every question with offered labels")
    func pickGate() {
        let ask = Self.held(choices: [Self.single, Self.multi])
        #expect(!AskVerbs.allows(.choose(["Which database?": .string("Postgres")]), on: ask))
        #expect(AskVerbs.allows(.choose(["Which database?": .string("Postgres"),
                                         "Which checks?": .array([.string("Lint")])]), on: ask))
        #expect(!AskVerbs.allows(.choose(["Which database?": .string("MySQL"),
                                          "Which checks?": .array([.string("Lint")])]), on: ask))
        #expect(!AskVerbs.allows(.choose(["Which database?": .array([.string("Postgres"), .string("SQLite")]),
                                          "Which checks?": .array([.string("Lint")])]), on: ask),
                "two labels for a single-pick question")
    }

    @Test("a multi-select rejects non-string items instead of silently dropping them")
    func mixedChoiceValuesAreRefused() async {
        let answers: [String: JSONValue] = ["Which checks?": .array([.string("Lint"), .number(1)])]
        #expect(AskChoicePicks(answers: answers, choices: [Self.multi]) == nil)
        let sent = Sent()
        let desk = desk(sent) { Self.reply(mechanism: "permission_hook") }
        let outcome = await desk.answer(Self.held(choices: [Self.multi]), .choose(answers))
        #expect(!outcome.ok)
        #expect(sent.calls.isEmpty)
    }

    // MARK: Picks

    @Test("a single-pick question holds one label; a multi-select toggles, in the agent's order on the wire")
    func picks() {
        var picks = AskChoicePicks()
        picks.toggle("Postgres", in: Self.single)
        picks.toggle("SQLite", in: Self.single)
        #expect(picks.labels(for: Self.single) == ["SQLite"])
        picks.toggle("Types", in: Self.multi)
        picks.toggle("Lint", in: Self.multi)
        picks.toggle("MySQL", in: Self.single)
        #expect(picks.labels(for: Self.single) == ["SQLite"], "an unoffered label is ignored")
        #expect(picks.isComplete([Self.single, Self.multi]))
        #expect(picks.answers([Self.single, Self.multi]) == [
            "Which database?": .string("SQLite"),
            "Which checks?": .array([.string("Lint"), .string("Types")]),
        ])
        picks.toggle("Lint", in: Self.multi)
        picks.toggle("Types", in: Self.multi)
        #expect(!picks.isComplete([Self.single, Self.multi]))
        #expect(picks.answers([Self.single, Self.multi]) == nil)
        #expect(picks.answered([Self.single, Self.multi]) == 1)
    }

    @Test("one click answers a single single-pick question; anything more only picks")
    func oneClick() {
        #expect(AskChoicePicks.oneClick("Postgres", choices: [Self.single])
                == .choose(["Which database?": .string("Postgres")]))
        #expect(AskChoicePicks.oneClick("Lint", choices: [Self.multi]) == nil)
        #expect(AskChoicePicks.oneClick("Postgres", choices: [Self.single, Self.multi]) == nil)
        #expect(AskChoicePicks.oneClick("MySQL", choices: [Self.single]) == nil)
    }

    @Test("short single-pick options are buttons; many, long or several questions are a menu")
    func layout() {
        #expect(AskChoiceLayout.layout([Self.single]) == .buttons(["Postgres", "SQLite"]))
        #expect(AskChoiceLayout.layout([Self.multi]) == .menu)
        #expect(AskChoiceLayout.layout([Self.single, Self.multi]) == .menu)
        let many = CoreAskChoice(question: "Q", options: ["a", "b", "c", "d"])
        #expect(AskChoiceLayout.layout([many]) == .menu)
        let long = CoreAskChoice(question: "Q", options: ["A very long first option", "And another long one"])
        #expect(AskChoiceLayout.layout([long]) == .menu)
        var picks = AskChoicePicks()
        #expect(AskChoiceLayout.menuTitle([Self.single], picks: picks) == "Choose…")
        #expect(AskChoiceLayout.menuTitle([Self.single, Self.multi], picks: picks) == "Answer…")
        picks.toggle("Lint", in: Self.multi)
        #expect(AskChoiceLayout.menuTitle([Self.single, Self.multi], picks: picks) == "Answer (1/2)")
    }

    // MARK: The line after

    static func reply(mechanism: String?) -> CoreReply {
        CoreReply(id: "c1", ok: true, result: .object(mechanism.map { ["mechanism": .string($0)] } ?? [:]))
    }

    @Test("the line says whether the agent's hook or the terminal took the answer")
    func mechanismLine() {
        #expect(AskAnswerLine.sent(.approve, reply: Self.reply(mechanism: "permission_hook"))
                == "Approved · sent through the agent's permission hook")
        #expect(AskAnswerLine.sent(.approve, reply: Self.reply(mechanism: "synthetic_keystroke"))
                == "Approved · typed into the terminal")
        #expect(AskAnswerLine.sent(.deny, reply: Self.reply(mechanism: "permission_hook"))
                == "Denied · sent through the agent's permission hook")
        #expect(AskAnswerLine.sent(.always, reply: Self.reply(mechanism: "permission_hook"))
                == "Always allowed · sent through the agent's permission hook")
        #expect(AskAnswerLine.sent(.choose(["Q": .string("Postgres")]), reply: Self.reply(mechanism: "permission_hook"))
                == "Answered “Postgres” · sent through the agent's permission hook")
        #expect(AskAnswerLine.sent(.approve, reply: Self.reply(mechanism: nil)) == "Approved",
                "a daemon that does not say is not guessed at")
        #expect(AskAnswerLine.replied(Self.reply(mechanism: "synthetic_text")) == "Reply sent · typed into the terminal")
    }

    @Test("Always and a pick put their own decision word on the wire, pinned; answers ride only with answer")
    func wireArgs() {
        let always = CoreModel.answerAskArgs(session: Self.session, decision: "always", request: "r1")
        #expect(always["decision"] == .string("always"))
        #expect(always["request"] == .string("r1"))
        #expect(always["answers"] == nil)
        #expect(always["only_if_frontmost"] == .bool(false))
        let answer = CoreModel.answerAskArgs(session: Self.session, decision: "answer",
                                             answers: ["Q": .string("A")], request: nil)
        #expect(answer["answers"] == .object(["Q": .string("A")]))
        #expect(answer["request"] == nil)
        let stray = CoreModel.answerAskArgs(session: Self.session, decision: "approve", answers: ["Q": .string("A")])
        #expect(stray["answers"] == nil, "a bare verdict never carries picks")
    }

    // MARK: The desk

    final class Sent {
        var calls: [(session: String, verdict: AskVerdict, request: String?)] = []
    }

    func desk(_ sent: Sent, reply: @escaping @MainActor () throws -> CoreReply) -> AskAnswerDesk {
        AskAnswerDesk(send: { session, verdict, request in
            sent.calls.append((session, verdict, request))
            return try reply()
        })
    }

    @Test("Always allow goes out once, pinned to its request, and its line names the hook")
    func deskAlways() async {
        let sent = Sent()
        var answered: [String] = []
        let desk = desk(sent) { Self.reply(mechanism: "permission_hook") }
        desk.onAnswered = { session, _ in answered.append(session) }
        let outcome = await desk.answer(Self.held(always: true), .always)
        #expect(outcome.ok)
        #expect(outcome.line == "Always allowed · sent through the agent's permission hook")
        #expect(sent.calls.count == 1)
        #expect(sent.calls.first?.verdict == .always && sent.calls.first?.request == "r1")
        #expect(answered == [Self.session], "the notch hears the answer landed")
        #expect(desk.note(for: Self.session)?.refused == false)
    }

    @Test("nothing is sent for a verb the ask cannot take, a peer's ask, or a second click")
    func deskRefusesBeforeSending() async {
        let sent = Sent()
        let desk = desk(sent) { Self.reply(mechanism: "permission_hook") }
        #expect(await desk.answer(Self.held(always: false), .always).ok == false)
        var remote = Self.held(always: true)
        remote.session = "remote:studio:claude:session:x"
        let refused = await desk.answer(remote, .always)
        #expect(!refused.ok && refused.line.contains("studio"))
        #expect(await desk.answer(Self.held(choices: [Self.single]), .choose(["Which database?": .string("MySQL")])).ok == false)
        #expect(sent.calls.isEmpty)

        // A second click while the first answer is still on its way —
        // the double click on the notch, Dock or Rail — sends nothing.
        let inFlight = Sent()
        var gate: CheckedContinuation<Void, Never>?
        let slow = AskAnswerDesk(send: { session, verdict, request in
            inFlight.calls.append((session, verdict, request))
            // Only the first send waits: a second that got through would
            // come straight back and fail the count, never hang.
            if inFlight.calls.count == 1 { await withCheckedContinuation { gate = $0 } }
            return Self.reply(mechanism: "permission_hook")
        })
        let first = Task { await slow.answer(Self.held(always: true), .always) }
        await AskSurfacesTests.waitFor { gate != nil }
        #expect(slow.isPending(Self.session), "the first answer is on its way")
        let second = await slow.answer(Self.held(always: true), .always)
        #expect(!second.ok && second.line == "An answer is already on its way")
        guard let open = gate else {
            Issue.record("the first send never started")
            return
        }
        open.resume()
        #expect(await first.value.ok)
        #expect(inFlight.calls.count == 1, "the second click sent nothing")
        #expect(!slow.isPending(Self.session))
    }

    @Test("a refusal is the daemon's, the ask stays open, and the picks survive it")
    func deskRefusal() async {
        let sent = Sent()
        let desk = desk(sent) {
            CoreReply(id: "c", ok: false, error: CoreReplyError(code: "stale_request", message: "replaced"))
        }
        let ask = Self.held(choices: [Self.single, Self.multi])
        desk.toggle("Postgres", in: Self.single, of: ask)
        desk.toggle("Lint", in: Self.multi, of: ask)
        let outcome = await desk.sendPicks(for: ask)
        #expect(!outcome.ok)
        #expect(outcome.line == NotchAskRefusal.line(for: CoreReplyError(code: "stale_request", message: "replaced")))
        #expect(desk.note(for: Self.session)?.refused == true)
        #expect(desk.picks(for: ask).isComplete([Self.single, Self.multi]), "a refused send keeps the picks")
        #expect(sent.calls.first?.verdict == .choose(["Which database?": .string("Postgres"),
                                                      "Which checks?": .array([.string("Lint")])]))
    }

    @Test("Send Answers with a question still open sends nothing")
    func deskIncomplete() async {
        let sent = Sent()
        let desk = desk(sent) { Self.reply(mechanism: "permission_hook") }
        let ask = Self.held(choices: [Self.single, Self.multi])
        desk.toggle("Postgres", in: Self.single, of: ask)
        #expect(await desk.sendPicks(for: ask).ok == false)
        #expect(sent.calls.isEmpty)
    }

    @Test("a landed answer clears its picks; a thrown send says the monitor is away")
    func deskClearsAndUnreachable() async {
        let sent = Sent()
        let ok = desk(sent) { Self.reply(mechanism: "permission_hook") }
        let ask = Self.held(choices: [Self.multi])
        ok.toggle("Tests", in: Self.multi, of: ask)
        #expect(await ok.sendPicks(for: ask).ok)
        #expect(ok.picks(for: ask).answered([Self.multi]) == 0)
        let away = desk(sent) { throw CoreClientError.notConnected }
        let outcome = await away.answer(Self.held(always: true), .always)
        #expect(!outcome.ok && outcome.line == NotchAskRefusal.unreachable)
    }

    @Test("a send that timed out or dropped may have landed, so it never says the ask is still open")
    func deskUnconfirmed() async {
        for failure in [CoreClientError.timeout, .disconnected] {
            let desk = desk(Sent()) { throw failure }
            let outcome = await desk.answer(Self.held(always: true), .always)
            #expect(!outcome.ok)
            #expect(outcome.line == AskAnswerDesk.unconfirmedLine, "\(failure)")
            #expect(!outcome.line.contains("still open"))
        }
    }

    @Test("a reply is its own verdict: words, for an ask that wants them, sent once and pinned")
    func deskReply() async {
        let sent = Sent()
        let desk = desk(sent) { Self.reply(mechanism: "synthetic_text") }
        let wants = CoreAsk(session: Self.session, summary: "Which branch?", answerable: true, replyable: true,
                            request: "r1")
        #expect(AskVerbs.allows(.reply("main"), on: wants))
        #expect(!AskVerbs.allows(.reply("  \n"), on: wants), "a blank reply says nothing")
        #expect(!AskVerbs.allows(.reply("main"), on: Self.held(always: true)), "a permission ask takes a verdict")
        #expect(desk.refusal(wants, .reply(" ")) == "Type a reply first")
        #expect(AskVerdict.reply("main").decision == "approve" && AskVerdict.reply("main").answers == nil)
        let outcome = await desk.answer(wants, .reply("main"))
        #expect(outcome.ok)
        #expect(outcome.line == "Reply sent · typed into the terminal")
        #expect(sent.calls.count == 1)
        #expect(sent.calls.first?.verdict == .reply("main") && sent.calls.first?.request == "r1")
    }

    @Test("a refusal before sending says what the clicked button needed")
    func deskRefusalWords() {
        let desk = desk(Sent()) { Self.reply(mechanism: nil) }
        #expect(desk.refusal(Self.held(choices: [Self.single]), .approve) == "Pick one of its options")
        #expect(desk.refusal(Self.held(always: false), .always)
                == "This one has no rule to remember — approve it once instead")
        #expect(desk.refusal(Self.held(choices: [Self.single, Self.multi]),
                             .choose(["Which database?": .string("Postgres")]))
                == "Pick an answer for every question first")
        #expect(desk.refusal(CoreAsk(session: Self.session, summary: "Bash", answerable: false), .approve)
                == "Answer this one in the session's window")
        #expect(desk.refusal(CoreAsk(summary: "Bash"), .deny) == AskAnswerDesk.noSession)
        #expect(desk.refusal(Self.held(always: true), .always) == nil)
    }

    @Test("a daemon refusal carries its code, so a surface can offer the fix")
    func deskRefusalCode() async {
        let desk = desk(Sent()) {
            CoreReply(id: "c", ok: false, error: CoreReplyError(code: "accessibility_required", message: "helper"))
        }
        let outcome = await desk.answer(Self.held(always: true), .approve)
        #expect(!outcome.ok && outcome.code == "accessibility_required")
        #expect(outcome.line == NotchAskRefusal.line(for: CoreReplyError(code: "accessibility_required")))
    }

    // MARK: The row's copy

    @Test("the preview line is dropped when it only repeats the summary")
    func previewLine() {
        #expect(Self.held(preview: "rm -rf build").previewLine == "rm -rf build")
        #expect(Self.held(preview: "  ").previewLine == nil)
        #expect(Self.held(preview: "Bash").previewLine == nil, "the summary already says it")
        #expect(Self.held(risk: "destructive").isDestructive)
    }
}
