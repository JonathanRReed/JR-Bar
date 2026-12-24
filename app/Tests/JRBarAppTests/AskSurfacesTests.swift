import AppKit
import Darwin
import Foundation
import SwiftUI
import Testing
import UserNotifications
@testable import JRBarApp
@testable import JRBarCore

/// Asks answered from every surface: the palette's ask rows, the panel's
/// guards, the Rail's pill, History's Resume, the Overview's New Session
/// Here, the hook doctor's line, and "quiet while watching" taking the
/// daemon's tab-level word. Nothing here opens a window, plays a sound
/// or reaches a daemon.
@Suite("Ask surfaces", .hangGuard)
@MainActor
struct AskSurfacesTests {
    @MainActor
    final class Log {
        var calls: [String] = []
    }

    private let now = Date(timeIntervalSince1970: 1_800_000_000)
    static let single = CoreAskChoice(question: "Which database?", options: ["Postgres", "SQLite"])
    static let multi = CoreAskChoice(question: "Which checks?", header: "Checks", options: ["Lint", "Tests"], multi: true)

    private func row(_ id: String, ask: CoreAsk?, remote: Bool = false, mode: String = "waiting") -> SessionRow {
        SessionRow(session: CoreSession(id: id, provider: "claude", label: id, cwd: "/Users/me/src/\(id)",
                                        mode: mode, since: now.timeIntervalSince1970 - 60, ask: ask,
                                        remote: remote),
                   pinnedAsk: nil)
    }

    private func verbs(_ log: Log, picks: AskChoicePicks = AskChoicePicks()) -> AgentPaletteVerbs {
        var verbs = AgentPaletteVerbs(
            open: { log.calls.append("open:\($0.id)") },
            approve: { log.calls.append("approve:\($0.request ?? "")") },
            deny: { log.calls.append("deny:\($0.request ?? "")") },
            snooze: { _, _ in }, copyPath: { _ in }, reveal: { _ in }, dismiss: { _ in }, clear: { _ in })
        verbs.alwaysAllow = { log.calls.append("always:\($0.request ?? "")") }
        verbs.pick = { label, choice, _ in log.calls.append("pick:\(choice.question):\(label)") }
        verbs.picks = { _ in picks }
        verbs.sendPicks = { log.calls.append("send:\($0.request ?? "")") }
        return verbs
    }

    private func held(always: Bool = false, choices: [CoreAskChoice] = [], answerable: Bool = true,
                      preview: String? = nil, risk: String? = nil) -> CoreAsk {
        CoreAsk(session: "claude:s1", summary: "Bash", answerable: answerable, request: "r1",
                decision: CoreAskDecision(holdUntil: 2e9, always: always, choices: choices),
                preview: preview, risk: risk)
    }

    /// Polls until `done`, counting turns as well as seconds: the whole
    /// suite shares one main actor, and a loaded machine can stall it
    /// for longer than any clock budget — once it is free again the
    /// hops queued behind the stall still get their turns before this
    /// gives up. Each hop lands in a blink when nothing is in the way.
    static func waitFor(_ done: () -> Bool) async {
        while !done(), !Task.isCancelled { await drainMainQueue() }
    }

    @Test("every surface lists Always Allow, then Deny, then Approve")
    func oneOrder() throws {
        var ask = held(always: true)
        #expect(AskVerb.offered(on: ask) == [.always, .deny, .approve])
        ask.session = "claude:fix"
        func order(_ labels: [String]) -> [String] {
            labels.compactMap { label in AskVerb.allCases.map(\.title).first { label.hasPrefix($0) } }
        }
        let expected = ["Always Allow", "Deny", "Approve"]
        let item = AgentPaletteRows.askItem(row: row("claude:fix", ask: ask), ask: ask, now: now, verbs: verbs(Log()))
        #expect(order(item.actions.map(\.title)) == expected)

        let panelStore = WindowsRenderProofTests.panelStore(AskDetailSurfaceTests.state([ask]))
        let desk = panelStore.askDesk
        let panel = NSHostingView(rootView: WindowsRenderProofTests.panel(panelStore).frame(width: 372))
        let rail = NSHostingView(rootView: RailAskVerbs(ask: ask, desk: desk).frame(width: 260))
        for host in [panel, rail] as [NSView] {
            host.frame.size = host.fittingSize
            host.layoutSubtreeIfNeeded()
            #expect(order(PolishRound2Tests.buttonLabels(host)) == expected)
        }
    }

    @Test("⌘↩ in the palette never passes to an ask that arrived under the highlight")
    func paletteHighlightStaysOffANewAsk() {
        func item(_ session: String, _ request: String) -> PaletteItem {
            var ask = held()
            ask.session = session
            ask.request = request
            return AgentPaletteRows.askItem(row: row(session, ask: ask), ask: ask, now: now, verbs: verbs(Log()))
        }
        let plain = PaletteItem(id: "plain", title: "Plain", icon: .symbol("circle", .gray), kind: "Test",
                                section: .menuBar, actions: [])
        let model = PaletteModel()
        model.load(items: [item("claude:a", "one"), plain], usage: PaletteUsage(), now: now)
        #expect(model.selected?.askID == "one")
        model.reload(items: [item("claude:a", "one"), item("claude:b", "two"), plain])
        #expect(model.selected?.askID == "one", "the same ask keeps the highlight")
        model.reload(items: [item("claude:a", "three"), plain])
        #expect(model.selectedID == "plain", "a new ask on the same row does not inherit it")
        model.reload(items: [item("claude:b", "two")])
        #expect(model.selectedID == nil)
    }

    // MARK: Palette

    @Test("Always Allow is its own verb in the action panel, on no chord, beside Approve and Deny")
    func paletteAlways() {
        let log = Log()
        let ask = held(always: true)
        let item = AgentPaletteRows.askItem(row: row("claude:s1", ask: ask), ask: ask, now: now, verbs: verbs(log))
        let always = item.actions.first { $0.id == "always" }
        #expect(always?.title == "Always Allow")
        #expect(always.map { item.shortcut(for: $0) } == .some(nil), "remembering a rule is never a keystroke")
        #expect(item.action(for: .secondary)?.id == "approve")
        _ = always?.run()
        #expect(log.calls == ["always:r1"])
        let once = held(always: false)
        #expect(!AgentPaletteRows.askItem(row: row("claude:s1", ask: once), ask: once, now: now, verbs: verbs(log))
            .actions.contains { $0.id == "always" })
    }

    @Test("a held question lists its options by name: no Approve, Deny on ⌘D, and ⌘↩ lands on no option")
    func paletteQuestion() {
        let log = Log()
        let ask = held(choices: [Self.single], answerable: false)
        let item = AgentPaletteRows.askItem(row: row("claude:s1", ask: ask), ask: ask, now: now, verbs: verbs(log))
        #expect(!item.actions.contains { $0.id == "approve" })
        #expect(item.action(for: .command("d"))?.id == "deny")
        #expect(item.action(for: .secondary) == nil, "an answer is always picked by name")
        #expect(item.actions.filter { $0.id.hasPrefix("answer.") }.map(\.title)
                == ["Answer “Postgres”", "Answer “SQLite”"])
        #expect(item.accessibilityNote == nil, "a question answers here whatever hosts it")
        _ = item.actions.first { $0.id == "answer.1" }?.run()
        #expect(log.calls == ["pick:Which database?:SQLite"])
    }

    @Test("several parts pick with the palette up, and Send Answers appears once each has one")
    func paletteMultiPart() {
        let log = Log()
        let ask = held(choices: [Self.single, Self.multi])
        let open = AgentPaletteRows.askItem(row: row("claude:s1", ask: ask), ask: ask, now: now, verbs: verbs(log))
        let picks = open.actions.filter { $0.id.hasPrefix("pick.") }
        #expect(picks.count == 4)
        let pickingKeepsOpen = picks.allSatisfy { $0.keepsOpen }
        #expect(pickingKeepsOpen, "a pick runs with the palette up")
        #expect(!open.actions.contains { $0.id == "sendAnswers" })
        var chosen = AskChoicePicks()
        chosen.toggle("SQLite", in: Self.single)
        chosen.toggle("Tests", in: Self.multi)
        let ready = AgentPaletteRows.askItem(row: row("claude:s1", ask: ask), ask: ask, now: now,
                                             verbs: verbs(log, picks: chosen))
        #expect(ready.actions.first { $0.id == "pick.1.1" }?.title == "Unpick “Tests” · Checks")
        let send = ready.actions.first { $0.id == "sendAnswers" }
        #expect(send?.keepsOpen == false)
        _ = send?.run()
        #expect(log.calls == ["send:r1"])
    }

    @Test("the row says what would run, is found by it, and marks a destructive command")
    func paletteRisk() {
        let log = Log()
        let ask = held(preview: "rm -rf build", risk: "destructive")
        let item = AgentPaletteRows.askItem(row: row("claude:s1", ask: ask), ask: ask, now: now, verbs: verbs(log))
        #expect(item.subtitle == "Bash: rm -rf build")
        #expect(item.tags.contains(PaletteTag(text: "Destructive", tone: .alert)))
        #expect(item.accessibilityNote == AskRiskMark.help)
        #expect(PaletteRanking.rank([item], query: "rm -rf", usage: PaletteUsage(), now: now).count == 1)
    }

    @Test("a typed destructive verb finds its row but never becomes Return")
    func paletteDenyNeverPromoted() {
        let log = Log()
        let ask = CoreAsk(session: "claude:fix-ci", summary: "Run tests", answerable: true, request: "r")
        let item = AgentPaletteRows.askItem(row: row("claude:fix-ci", ask: ask), ask: ask, now: now, verbs: verbs(log))
        let typed = PaletteRanking.rank([item], query: "deny fix", usage: PaletteUsage(), now: now)
        #expect(typed.first?.id == item.id, "the row still matches through Deny")
        #expect(typed.first?.primary?.id == "open", "Return stays the safe verb")
        #expect(typed.first?.action(for: .command("d"))?.id == "deny", "Deny keeps its own chord")
        // Any destructive verb, not just Deny.
        let clear = PaletteItem(id: "x", title: "fix-ci", icon: .symbol("circle", .gray), kind: "Session",
                                section: .sessions, actions: [
                                    PaletteAction(id: "open", title: "Open", symbol: "circle") { nil },
                                    PaletteAction(id: "clear", title: "Clear", symbol: "circle",
                                                  isDestructive: true) { nil },
                                ])
        #expect(PaletteRanking.promoting("clear", in: clear).primary?.id == "open")
    }

    @Test("typing \"allow fix\" finds the row through Always Allow but Return stays Open")
    func paletteAlwaysNeverPromoted() {
        let log = Log()
        let ask = held(always: true)
        let item = AgentPaletteRows.askItem(row: row("fix-ci", ask: ask), ask: ask, now: now, verbs: verbs(log))
        for query in ["allow fix", "always fix", "al fix"] {
            #expect(PaletteRanking.match(item, query: query)?.verbID == "always",
                    "\(query) reaches the row only through Always Allow")
            let typed = PaletteRanking.rank([item], query: query, usage: PaletteUsage(), now: now)
            #expect(typed.first?.id == item.id, "\(query) still lists the row")
            #expect(typed.first?.primary?.id == "open", "\(query): Return stays the safe verb")
            #expect(typed.first?.action(for: .primary)?.id != "always")
            #expect(typed.first?.action(for: .secondary)?.id == "approve", "⌘↩ keeps Approve, once")
        }
        #expect(log.calls.isEmpty)
    }

    @Test("two menu items with the same path and title get ids of their own, stable across queries")
    func menuIDs() {
        let app = AppMenuPaletteSource.MenuApp(pid: 1, name: "Safari", bundleID: "com.apple.Safari")
        let entries = [
            AppMenuEntry(indexPath: [5, 0], parents: ["Window"], title: "Untitled", shortcut: nil),
            AppMenuEntry(indexPath: [5, 1], parents: ["Window"], title: "Untitled", shortcut: nil),
            AppMenuEntry(indexPath: [1, 0], parents: ["File"], title: "Untitled", shortcut: nil),
        ]
        let ids = AppMenuPaletteSource.rowIDs(for: entries, app: app)
        #expect(Set(ids).count == 3)
        #expect(ids[0] == "menu.com.apple.Safari.Window/Untitled")
        #expect(ids[1] == "menu.com.apple.Safari.Window/Untitled#2")
        let rows = AppMenuPaletteSource.items(for: "untitled", entries: entries, app: app, press: { _, _ in })
        #expect(Set(rows.map(\.id)).count == rows.count)
        #expect(Set(rows.map(\.id)) == Set(ids))

        let colliding = [
            AppMenuEntry(indexPath: [5, 0], parents: ["Window"], title: "Untitled", shortcut: nil),
            AppMenuEntry(indexPath: [5, 1], parents: ["Window"], title: "Untitled", shortcut: nil),
            AppMenuEntry(indexPath: [5, 2], parents: ["Window"], title: "Untitled#2", shortcut: nil),
        ]
        let collidingIDs = AppMenuPaletteSource.rowIDs(for: colliding, app: app)
        #expect(Set(collidingIDs).count == 3)
        #expect(collidingIDs[0] == "menu.com.apple.Safari.Window/Untitled")
        #expect(collidingIDs[2] == "menu.com.apple.Safari.Window/Untitled#2")

        let reversed = [colliding[2], colliding[0], colliding[1]]
        let reversedIDs = AppMenuPaletteSource.rowIDs(for: reversed, app: app)
        #expect(Set(reversedIDs).count == 3)
        #expect(reversedIDs[0] == "menu.com.apple.Safari.Window/Untitled#2")
    }

    @Test("slower sources land in source order as each answers; searching holds until the last")
    func searchAnswers() {
        func item(_ id: String) -> PaletteItem {
            PaletteItem(id: id, title: id, icon: .symbol("circle", .gray), kind: "T", section: .history,
                        actions: [])
        }
        var answers = PaletteSearchAnswers(count: 3)
        answers.record([item("c")], at: 2)
        #expect(answers.items.map(\.id) == ["c"])
        #expect(!answers.isComplete)
        answers.record([item("a")], at: 0)
        answers.record([], at: 1)
        answers.record([item("z")], at: 9)
        #expect(answers.items.map(\.id) == ["a", "c"])
        #expect(answers.isComplete)
        let model = PaletteModel()
        model.load(items: [], usage: PaletteUsage())
        model.query = "abc"
        model.setSearchResults([item("c")], for: "abc", finished: false)
        #expect(model.searching)
        #expect(model.searchResults.map(\.id) == ["c"])
        model.setSearchResults([item("a"), item("c")], for: "abc")
        #expect(!model.searching)
    }

    @Test("one slow source never holds another's hits back")
    func slowSourceDoesNotBlock() async {
        let controller = PaletteController()
        controller.presentsWindow = false
        let hit = PaletteItem(id: "fast.hit", title: "fast", icon: .symbol("circle", .gray), kind: "T",
                              section: .history, actions: [])
        // The slow read outlasts the test; closing the palette cancels it.
        let slow = PaletteClosureSource(build: { [] }, search: { _ in
            _ = try? await TestEvents<Void>().next()
            return []
        })
        let fast = PaletteClosureSource(build: { [] }, search: { _ in [hit] })
        controller.sources = { [slow, fast] }
        controller.open()
        defer { controller.close() }
        controller.model.query = "fas"
        controller.queryChanged()
        await Self.waitFor { !controller.model.searchResults.isEmpty }
        #expect(controller.model.searchResults.map(\.id) == ["fast.hit"], "the fast source's hit is listed")
        #expect(controller.model.searching, "the slow one is still reading")
    }

    // MARK: A verb's own toast

    @Test("a verb's ticket hears the toasts it raised — now or from its task — and no other")
    func ticketHearsOnlyItsVerb() async {
        let store = PanelStore(core: CoreModel(), draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                               screenBarShown: false)
        let ticket = PaletteVerbTicket()
        PaletteVerbScope.$ticket.withValue(ticket) {
            store.show(toast: "now")
            _ = Task { @MainActor in store.show(toast: "later") }
        }
        store.show(toast: "unrelated")
        await Self.waitFor { ticket.lines.count >= 2 }
        #expect(ticket.lines == ["now", "later"])
    }

    @Test("a verb run from a key monitor — no task around it — still passes its ticket to the tasks it starts")
    func ticketOutsideATask() async {
        let store = PanelStore(core: CoreModel(), draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                               screenBarShown: false)
        let ticket = PaletteVerbTicket()
        await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    PaletteVerbScope.$ticket.withValue(ticket) {
                        _ = Task { @MainActor in
                            store.show(toast: "from the task")
                            done.resume()
                        }
                    }
                }
            }
        }
        #expect(ticket.lines == ["from the task"])
    }

    @Test("a verb that raises no toast lets its ticket go as soon as it has run")
    func silentVerbFreesItsTicket() {
        let controller = PaletteController()
        controller.presentsWindow = false
        controller.toastFeed = { nil }
        var ran = false
        weak var seen: PaletteVerbTicket?
        let action = PaletteAction(id: "go", title: "Go", symbol: "circle") {
            ran = PaletteVerbScope.ticket != nil
            seen = PaletteVerbScope.ticket
            return nil
        }
        let item = PaletteItem(id: "x", title: "x", icon: .symbol("circle", .gray), kind: "T",
                               section: .history, actions: [action])
        controller.run(action, of: item)
        #expect(ran, "the verb ran under a ticket")
        #expect(seen == nil, "nothing holds a silent verb's ticket once it has run")
    }

    // MARK: Panel

    @Test("⌘↩ on a held question sends nothing and says to pick an option")
    func panelApproveOnQuestion() {
        let store = PanelStore(core: CoreModel(), draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                               screenBarShown: false)
        store.approve(held(choices: [Self.single]))
        #expect(store.toast == "Pick one of its options")
        #expect(!store.isAnswerPending(held(choices: [Self.single])))
        store.alwaysAllow(held(always: false))
        #expect(store.toast == "This one has no rule to remember — approve it once instead")
    }

    @Test("with the panel closed, the light's why counts the wait on the wall clock, not the panel's")
    func whyLineClockWhileClosed() throws {
        let core = CoreModel()
        core.handle(.connected)
        let opened = Date().timeIntervalSince1970 - 150
        let surface = CoreLightSurface(program: "#FF3A00 1.6s pulse\nrepeat", ledCount: 8, motion: "beat",
                                       staticFallback: "#FF3A00", why: "needs_you")
        core.apply(.lights(CoreLights(surfaces: ["hardware": surface, "screen_bar": surface])))
        core.apply(.state(CoreState(
            sessions: [CoreSession(id: "codex:1", provider: "codex", label: "sidepulse-core", mode: "waiting",
                                   lifecycle: "active", since: opened,
                                   ask: CoreAsk(kind: "permission", openedAt: opened, summary: "Run"))],
            asks: [CoreAsk(session: "codex:1", kind: "permission", openedAt: opened, summary: "Run")])))
        let store = PanelStore(core: core, draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                               screenBarShown: false)
        // The panel last closed an hour ago: its clock stopped there.
        store.now = Date().addingTimeInterval(-3_600)
        let reason = try #require(store.lightExplanation?.reason)
        #expect(reason.hasSuffix("(permission, 2m 30s)"), "\(reason)")
        #expect(store.screenBarFocus.explanation == reason, "the notch card reads the same line")
    }

    @Test("the glass card opens through the one opener and keeps a refusal to read")
    func notchCardOpensThroughTheOpener() async {
        let presenter = NotchCardPresenter(model: makeTestCardModel())
        // A loaded parallel run can take longer than the note's 4 s life.
        presenter.model.openNoteLife = 3600
        let log = Log()
        presenter.openSession = { id in
            log.calls.append(id)
            return id == "claude:done" ? "That session is gone" : nil
        }
        await presenter.open("claude:done").value
        #expect(presenter.model.openRefusals["claude:done"] == "That session is gone")
        await presenter.open("claude:run").value
        #expect(log.calls == ["claude:done", "claude:run"])
        #expect(presenter.model.openRefusals["claude:run"] == nil)
        // The row's click and the header's Open take the same path.
        presenter.model.onOpenRow?("claude:row")
        await Self.waitFor { log.calls.count >= 3 }
        #expect(log.calls.last == "claude:row")
    }

    // MARK: Rail

    @Test("the Rail's ask pill holds across the gap and while pointed at, and a plain label never does")
    func railPillHold() {
        #expect(DeckRailPillHold.cell(hovered: 3, pillCell: 1, pillHovered: true, interactive: true, inGrace: false) == 3)
        #expect(DeckRailPillHold.cell(hovered: nil, pillCell: 1, pillHovered: false, interactive: true, inGrace: true) == 1)
        #expect(DeckRailPillHold.cell(hovered: nil, pillCell: 1, pillHovered: true, interactive: true, inGrace: false) == 1)
        #expect(DeckRailPillHold.cell(hovered: nil, pillCell: 1, pillHovered: false, interactive: true, inGrace: false) == nil)
        #expect(DeckRailPillHold.cell(hovered: nil, pillCell: 1, pillHovered: true, interactive: false, inGrace: true) == nil)
    }

    @Test("an asking key's pill carries its live ask; a peer's or an unanswerable one draws no verbs")
    func railPillAsk() {
        let core = CoreModel()
        let ask = CoreAsk(session: "claude:session:r", kind: "permission", summary: "Run", answerable: true,
                          decision: CoreAskDecision(always: true))
        core.apply(.state(CoreState(
            sessions: [CoreSession(id: "claude:session:r", provider: "claude", mode: "waiting")], asks: [ask])))
        let store = DeckStore(core: core)
        let asking = DeckSlot(index: 0, session: "claude:session:r", state: .inputRequired)
        #expect(store.ask(for: asking)?.canAlwaysAllow == true)
        #expect(store.ask(for: DeckSlot(index: 1, session: "claude:session:r", state: .active)) == nil)
        #expect(DeckStore.pillAnswers(store.ask(for: asking)))
        #expect(!DeckStore.pillAnswers(CoreAsk(session: "claude:x", summary: "Run", answerable: false)))
        #expect(!DeckStore.pillAnswers(CoreAsk(session: "remote:studio:claude:x", summary: "Run", answerable: true)))
        #expect(!DeckStore.pillAnswers(nil))
    }

    // MARK: History and Overview

    @Test("Resume is offered on an ended local row of an agent that can resume, never on a live or peer one")
    func historyResume() {
        let core = CoreModel()
        core.apply(.state(CoreState(sessions: [CoreSession(id: "claude:live", provider: "claude", mode: "working")],
                                    asks: [])))
        let store = HistoryStore(core: core)
        #expect(store.canResume(CoreHistoryRow(at: 1, kind: "completed", provider: "claude", session: "claude:done")))
        #expect(store.canResume(CoreHistoryRow(at: 1, kind: "ended", session: "codex:session:z")),
                "the provider read off the agent id")
        #expect(!store.canResume(CoreHistoryRow(at: 1, kind: "started", provider: "claude", session: "claude:live")),
                "a running session opens instead")
        #expect(!store.canResume(CoreHistoryRow(at: 1, kind: "ended", provider: "antigravity", session: "antigravity:x")))
        #expect(!store.canResume(CoreHistoryRow(at: 1, kind: "ended", provider: "claude",
                                                session: "remote:studio:claude:x")))
        #expect(!store.canResume(CoreHistoryRow(at: 1, kind: "quota_crossed", provider: "claude")))
        #expect(HistoryStore.resumedText(.object(["raised": .string("new_tab"), "app": .string("Ghostty")]),
                                         title: "fix-ci") == "Resumed fix-ci in a new Ghostty tab")
        #expect(HistoryStore.resumedText(.object(["raised": .string("tab"), "app": .string("Terminal")]),
                                         title: "fix-ci") == "fix-ci was still running. Raised it in Terminal")
    }

    @Test("History and the Overview open through the session opener, and its refusal is what they show")
    func pastOpensThroughTheOpener() async {
        let log = Log()
        let live = CoreSession(id: "claude:live", provider: "claude", label: "fix-ci", mode: "working")
        let core = CoreModel()
        core.apply(.state(CoreState(sessions: [live], asks: [])))
        let opener: @MainActor (String) async -> String? = { id in
            log.calls.append("open:\(id)")
            return id == live.id ? nil : "Could not open that session"
        }

        let history = HistoryStore(core: core)
        history.opener = opener
        history.open(CoreHistoryRow(at: 1, kind: "completed", provider: "claude", session: "claude:done"))
        #expect(log.calls.isEmpty, "an ended row has nothing to open — Resume is its verb")
        history.open(CoreHistoryRow(at: 2, kind: "started", provider: "claude", session: live.id))
        await Self.waitFor { !log.calls.isEmpty }
        #expect(log.calls == ["open:claude:live"])
        #expect(history.notice == nil, "an open that landed says nothing")
        await history.open(session: "claude:gone")
        #expect(history.notice == HistoryStore.Notice(text: "Could not open that session", isError: true))

        let overview = OverviewStore(core: core)
        overview.opener = opener
        overview.roster = [CoreRosterEntry(session: live)]
        await overview.openSession(live.id)
        #expect(overview.actionStatus == "Opened fix-ci")
        #expect(!overview.actionIsError)
        await overview.openSession("claude:gone")
        #expect(overview.actionStatus == "Could not open that session")
        #expect(overview.actionIsError)
    }

    @Test("New Session Here is for a local row with a folder, of an agent whose CLI the daemon starts")
    func overviewNewSession() {
        let store = OverviewStore(core: CoreModel())
        func entry(_ provider: String, cwd: String? = "/Users/me/src/app", remote: Bool = false) -> CoreRosterEntry {
            CoreRosterEntry(session: CoreSession(id: "\(provider):x", provider: provider, cwd: cwd, remote: remote))
        }
        #expect(store.canStartHere(entry("claude")))
        #expect(store.canStartHere(entry("codex")))
        #expect(!store.canStartHere(entry("antigravity")))
        #expect(!store.canStartHere(entry("claude", cwd: nil)))
        #expect(!store.canStartHere(entry("claude", remote: true)))
        #expect(OverviewStore.startedText(.object(["raised": .string("new_tab"), "app": .string("Ghostty")]),
                                          provider: "claude", cwd: "/Users/me/src/app")
                == "Started Claude in a new Ghostty tab at src/app")
        #expect(OverviewStore.startedText(nil, provider: "codex", cwd: "/tmp/x").hasPrefix("Started Codex at"))
    }

    @Test("the Overview's Approve and Deny go through the desk, pinned to the ask, in the panel's words")
    func overviewAnswersThroughTheDesk() async {
        let log = Log()
        let desk = AskAnswerDesk(send: { session, verdict, request in
            log.calls.append("\(verdict.decision):\(session):\(request ?? "")")
            return CoreReply(id: "1", ok: true, result: .object(["mechanism": .string("permission_hook")]))
        })
        let store = OverviewStore(core: CoreModel(), desk: desk)
        func entry(_ ask: CoreAsk) -> CoreRosterEntry {
            CoreRosterEntry(session: CoreSession(id: "claude:s1", provider: "claude", mode: "waiting", ask: ask))
        }

        // The roster's ask carries no session of its own: the row's id fills it.
        await store.answerAsk(entry: entry(CoreAsk(summary: "Bash", answerable: true, request: "r1")), approve: true)
        #expect(log.calls == ["approve:claude:s1:r1"])
        #expect(store.actionStatus == "Approved · sent through the agent's permission hook")
        #expect(!store.actionIsError)

        // A held question takes no bare yes — the desk refuses before sending — but Deny declines it.
        let question = held(choices: [Self.single])
        await store.answerAsk(entry: entry(question), approve: true)
        #expect(log.calls == ["approve:claude:s1:r1"])
        #expect(store.actionIsError)
        await store.answerAsk(entry: entry(question), approve: false)
        #expect(log.calls == ["approve:claude:s1:r1", "deny:claude:s1:r1"])
        #expect(store.actionStatus == "Denied · sent through the agent's permission hook")

        // A peer's ask never reaches the desk.
        var peer = entry(CoreAsk(summary: "Bash", answerable: true, request: "r2"))
        peer.session.remote = true
        await store.answerAsk(entry: peer, approve: true)
        #expect(log.calls.count == 2)
        #expect(store.actionIsError)
    }

    // MARK: Hook doctor

    @Test("the hook doctor's report reads per provider, and a missing permission hook asks for Repair")
    func hooksDoctor() {
        let report: JSONValue = .object(["providers": .array([
            .object(["provider": .string("claude"), "installed": .bool(true), "hook_events": .number(12),
                     "registered": .array([.string("shim")]), "would_install": .string("shim"),
                     "decide": .string("missing"), "last_event_at": .number(now.timeIntervalSince1970 - 240),
                     "pending_lines": .number(3)]),
            .object(["provider": .string("codex"), "installed": .bool(true), "hook_events": .number(1),
                     "registered": .array([.string("shim")]), "decide": .string("installed"),
                     "last_event_at": .null]),
            .object(["provider": .string("pi"), "installed": .bool(true), "hook_events": .number(4),
                     "registered": .array([.string("legacy")]), "would_install": .string("shim")]),
            .object(["provider": .string("grok"), "installed": .bool(false)]),
            .object(["label": .string("no id")]),
        ])])
        let entries = HooksDoctor.entries(from: report)
        #expect(entries.count == 4)
        let claude = entries["claude"]!
        #expect(HooksDoctor.repairReason(claude)?.hasPrefix("Answering from JR-Bar isn't hooked up") == true)
        #expect(HooksDoctor.line(claude, now: now) == "12 events hooked · last event 4m ago · 3 queued")
        let codex = entries["codex"]!
        #expect(HooksDoctor.repairReason(codex) == nil)
        #expect(HooksDoctor.line(codex, now: now) == "1 event hooked · no event yet · answers from JR-Bar")
        #expect(HooksDoctor.repairReason(entries["pi"]!)?.hasPrefix("Runs an older hook command") == true)
        #expect(HooksDoctor.line(entries["grok"]!, now: now) == nil, "the row already says Not installed")
        #expect(HooksDoctor.repairReason(entries["grok"]!) == nil, "Install, not Repair")
    }

    // MARK: Quiet while watching

    @Test("the daemon's word decides when it has one; nil keeps the app's own rule")
    func watchingRule() {
        #expect(AskingPane.watching(local: false, inFront: true))
        #expect(!AskingPane.watching(local: true, inFront: false))
        #expect(AskingPane.watching(local: true, inFront: nil))
        #expect(!AskingPane.watching(local: false, inFront: nil))
        #expect(AskingPane.inFront(from: CoreReply(id: "1", ok: true, result: .object(["in_front": .bool(true)]))) == true)
        #expect(AskingPane.inFront(from: CoreReply(id: "1", ok: true, result: .object(["in_front": .bool(false)]))) == false)
        #expect(AskingPane.inFront(from: CoreReply(id: "1", ok: true, result: .object(["in_front": .null]))) == nil)
        #expect(AskingPane.inFront(from: CoreReply(id: "1", ok: false)) == nil)
        #expect(AskingPane.inFront(from: nil) == nil)
        let verdict = AskingPane.Verdict(session: "s", inFront: false, frontmostPID: 7, at: now)
        #expect(verdict.speaks(for: "s", frontmostPID: 7, now: now.addingTimeInterval(1)))
        #expect(!verdict.speaks(for: "s", frontmostPID: 8, now: now), "another app came forward")
        #expect(!verdict.speaks(for: "t", frontmostPID: 7, now: now))
        #expect(!verdict.speaks(for: "s", frontmostPID: 7, now: now.addingTimeInterval(AskingPane.verdictLife)))
    }

    /// `frontmostIsHost: false` is a host the app's bundle rule does not
    /// know — its pid still on the session's ancestry, so the daemon is
    /// the one who can tell. `elsewhere` puts an unrelated app in front.
    private func watchedCoordinator(inFront: Bool?, frontmostIsHost: Bool, elsewhere: Bool = false,
                                    asked: Log = Log()) -> EventCoordinator {
        let core = CoreModel()
        let session = "claude:session:w"
        core.apply(.state(CoreState(
            sessions: [CoreSession(id: session, provider: "claude", mode: "waiting", pid: Int(getpid()),
                                   terminal: CoreTerminal(app: "Tests", bundleId: "dev.jr.tests"))],
            asks: [CoreAsk(session: session, summary: "Run")])))
        let coordinator = EventCoordinator(core: core, hudAnchor: { nil })
        let parent = AskingPane.parentPID(getpid())
        coordinator.frontmostApp = {
            if elsewhere { return ("com.apple.Safari", 4242) }
            return frontmostIsHost ? ("dev.jr.tests", parent) : ("com.apple.Safari", parent)
        }
        coordinator.sessionInFront = { session in
            asked.calls.append(session)
            return inFront
        }
        return coordinator
    }

    @Test("an unrelated app in front of a known process skips session_in_front: the daemon could only say no")
    func elsewhereSkipsTheRoundTrip() async throws {
        let asked = Log()
        let coordinator = watchedCoordinator(inFront: true, frontmostIsHost: false, elsewhere: true, asked: asked)
        coordinator.handle(CoreEvent(id: "e1", kind: "escalation_stage", session: "claude:session:w", stage: 2))
        #expect(await waitForObservedState { coordinator.isPulsing })
        #expect(asked.calls.isEmpty)
        #expect(coordinator.isPulsing, "not watching: the stage keeps its noise")
        #expect(AskingPane.frontmostElsewhere(sessionPID: Int(getpid()), frontmostPID: 4242))
        #expect(!AskingPane.frontmostElsewhere(sessionPID: Int(getpid()), frontmostPID: getpid()))
        #expect(!AskingPane.frontmostElsewhere(sessionPID: Int(getpid()),
                                               frontmostPID: AskingPane.parentPID(getpid())))
        #expect(!AskingPane.frontmostElsewhere(sessionPID: nil, frontmostPID: 4242), "no process: ask")
        #expect(!AskingPane.frontmostElsewhere(sessionPID: Int(getpid()), frontmostPID: nil))
    }

    @Test("an answered ask forgets the stage it was escalating")
    func resolvedForgetsTheStage() {
        let coordinator = watchedCoordinator(inFront: nil, frontmostIsHost: true)
        coordinator.handle(CoreEvent(id: "e1", kind: "escalation_stage", session: "claude:session:w", stage: 2))
        #expect(coordinator.lastEscalation?.session == "claude:session:w")
        coordinator.handle(CoreEvent(id: "e2", kind: "ask_resolved", session: "claude:session:other"))
        #expect(coordinator.lastEscalation != nil, "another session's answer leaves it")
        coordinator.handle(CoreEvent(id: "e3", kind: "ask_resolved", session: "claude:session:w"))
        #expect(coordinator.lastEscalation == nil)
    }

    private func settle(_ coordinator: EventCoordinator, until: () -> Bool) async {
        await Self.waitFor(until)
    }

    @Test("the terminal app is in front but the daemon proves another tab: the stage's pulse comes back")
    func otherTabKeepsNoise() async {
        let coordinator = watchedCoordinator(inFront: false, frontmostIsHost: true)
        coordinator.handle(CoreEvent(id: "e1", kind: "escalation_stage", session: "claude:session:w", stage: 2))
        #expect(!coordinator.isPulsing, "the app's rule quiets it at first")
        await settle(coordinator) { coordinator.isPulsing }
        #expect(coordinator.isPulsing, "the owner is in another tab — the pulse speaks up")
        #expect(coordinator.inFrontVerdict?.inFront == false)
    }

    @Test("proof the session's own tab is in front quiets the stage; no word keeps the app's rule")
    func ownTabQuiets() async {
        let proven = watchedCoordinator(inFront: true, frontmostIsHost: false)
        proven.handle(CoreEvent(id: "e1", kind: "escalation_stage", session: "claude:session:w", stage: 2))
        #expect(proven.isPulsing)
        await settle(proven) { !proven.isPulsing }
        #expect(!proven.isPulsing)
        let unknown = watchedCoordinator(inFront: nil, frontmostIsHost: true)
        unknown.handle(CoreEvent(id: "e2", kind: "escalation_stage", session: "claude:session:w", stage: 2))
        await settle(unknown) { unknown.inFrontVerdict != nil }
        #expect(unknown.inFrontVerdict?.inFront == nil)
        #expect(!unknown.isPulsing, "cannot be told: the app's rule stands")
    }

    // MARK: Banners

    @Test("a banner answers only the ask it was posted for, and through the desk")
    func bannerAnswersThroughDesk() async {
        let core = CoreModel()
        let session = "claude:session:b"
        core.apply(.state(CoreState(
            sessions: [CoreSession(id: session, provider: "claude", mode: "waiting")],
            asks: [CoreAsk(session: session, summary: "Run", answerable: true, request: "r2")])))
        let coordinator = EventCoordinator(core: core, hudAnchor: { nil })
        let log = Log()
        coordinator.askDesk = AskAnswerDesk(send: { _, verdict, request in
            log.calls.append("\(verdict)|\(request ?? "")")
            return CoreReply(id: "1", ok: true)
        })
        let replaced = await coordinator.answerFromBanner(session: session, request: "r1", approve: true)
        #expect(replaced == NotificationBridge.replacedLine)
        #expect(log.calls.isEmpty, "the banner's ask was replaced: nothing is sent")
        let landed = await coordinator.answerFromBanner(session: session, request: "r2", approve: false)
        #expect(landed == nil)
        #expect(log.calls == ["\(AskVerdict.deny)|r2"], "pinned to the live request")
        let gone = await coordinator.answerFromBanner(session: "claude:session:none", request: "r9", approve: true)
        #expect(gone == NotificationBridge.replacedLine)
        let unpinned = await coordinator.answerFromBanner(session: session, request: nil, approve: true)
        #expect(unpinned == NotificationBridge.unpinnedLine, "a banner with no request never answers the live ask")
        #expect(log.calls.count == 1, "nothing more was sent")
    }

    @Test("an ask banner offers Approve and Deny only where Approve would land")
    func bannerCategory() {
        #expect(EventCoordinator.bannerCategory(for: CoreAsk(session: "s", summary: "Run", answerable: true, request: "r1")) == .ask)
        #expect(EventCoordinator.bannerCategory(for: CoreAsk(session: "s", summary: "Run", answerable: true)) == .plain,
                "no request to pin the buttons to")
        #expect(EventCoordinator.bannerCategory(for: held(choices: [Self.single])) == .plain, "a held question")
        #expect(EventCoordinator.bannerCategory(
            for: CoreAsk(session: "s", summary: "?", answerable: true, replyable: true)) == .plain, "wants words")
        #expect(EventCoordinator.bannerCategory(for: CoreAsk(session: "s", summary: "Run", answerable: false)) == .plain)
        #expect(EventCoordinator.bannerCategory(for: nil) == .plain, "an ask never seen")
        let asks = [CoreAsk(session: "s", summary: "Run", request: "r1")]
        #expect(NotificationBridge.liveAsk(session: "s", request: "r1", in: asks) != nil)
        #expect(NotificationBridge.liveAsk(session: "s", request: "r0", in: asks) == nil)
        #expect(NotificationBridge.liveAsk(session: "s", request: nil, in: asks) != nil, "an unpinned banner")
    }

    @Test("an ask banner stays time-sensitive when its category drops Approve and Deny")
    func askBannerUrgency() {
        let plainAsk = NotificationBridge.interruptionLevel(category: .plain, timeSensitive: true)
        #expect(plainAsk == UNNotificationInterruptionLevel.timeSensitive, "a held question still breaks through Focus")
        let actionable = NotificationBridge.interruptionLevel(category: .ask, timeSensitive: nil)
        #expect(actionable == UNNotificationInterruptionLevel.timeSensitive)
        let quiet = NotificationBridge.interruptionLevel(category: .plain, timeSensitive: nil)
        #expect(quiet == UNNotificationInterruptionLevel.active, "every other banner stays active")
    }

    @Test("a cached grant posts straight away, with no system read")
    func grantedPostsWithoutARead() {
        let authorized = NotificationBridge.gate(for: .authorized, rechecked: false)
        #expect(authorized == NotificationBridge.AuthorizationGate.send)
        let provisional = NotificationBridge.gate(for: .provisional, rechecked: false)
        #expect(provisional == NotificationBridge.AuthorizationGate.send)
    }

    @Test("a cached denial is re-read before it is believed")
    func deniedIsReReadFirst() {
        let believed = NotificationBridge.gate(for: .denied, rechecked: false)
        #expect(believed == NotificationBridge.AuthorizationGate.recheck)
    }

    @Test("a denial confirmed by the system stays skipped and never re-prompts")
    func confirmedDenialSkips() {
        let confirmed = NotificationBridge.gate(for: .denied, rechecked: true)
        #expect(confirmed == NotificationBridge.AuthorizationGate.skip)
    }

    @Test("a re-read that finds the grant sends")
    func reReadFindsTheGrant() {
        let authorized = NotificationBridge.gate(for: .authorized, rechecked: true)
        #expect(authorized == NotificationBridge.AuthorizationGate.send)
        let provisional = NotificationBridge.gate(for: .provisional, rechecked: true)
        #expect(provisional == NotificationBridge.AuthorizationGate.send)
    }

    @Test("an undecided notification grant never prompts on delivery")
    func undecidedDoesNotPrompt() {
        let first = NotificationBridge.gate(for: .notDetermined, rechecked: false)
        #expect(first == NotificationBridge.AuthorizationGate.recheck)
        let again = NotificationBridge.gate(for: .notDetermined, rechecked: true)
        #expect(again == NotificationBridge.AuthorizationGate.skip)
    }

    @Test("the daemon going away shrinks a takeover card back to its capsule")
    func resetReleasesTakeover() {
        var toysState = ToysState()
        toysState.notch = NotchSettings(enabled: true, provider: .jrbar, islandEnabled: true)
        let core = CoreModel()
        let session = "claude:session:t"
        core.apply(.state(CoreState(
            sessions: [CoreSession(id: session, provider: "claude", ask: CoreAsk(summary: "Run"))],
            asks: [CoreAsk(session: session, openedAt: 1, summary: "Run", answerable: true, request: "r1")])))
        let toys = ToysStore(core: core, settings: SettingsStore(core: core), state: toysState,
                             cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        toys.notch.islandVisible = true
        let coordinator = EventCoordinator(core: core, hudAnchor: { nil })
        coordinator.toys = toys
        toys.notch.noteTakeover(CoreEvent(id: "e", kind: "escalation_stage", session: session, stage: 3))
        #expect(toys.notch.activeCapsule?.takeover == true)
        coordinator.reset()
        #expect(toys.notch.activeCapsule?.takeover == false)
    }
}
