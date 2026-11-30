import AppKit
import Foundation
import Observation
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// The palette's rows past the menu bar: what each source says, which
/// verbs it offers where, and that each verb lands on the owning
/// store's path. Nothing here opens a window or touches the system.
@Suite("Palette sources")
@MainActor
struct PaletteSourcesTests {
    @MainActor
    final class Log {
        var calls: [String] = []
    }

    private let now = Date(timeIntervalSince1970: 1_800_000_000)

    private func agentVerbs(_ log: Log) -> AgentPaletteVerbs {
        AgentPaletteVerbs(
            open: { log.calls.append("open:\($0.id)") },
            approve: { log.calls.append("approve:\($0.request ?? "")") },
            deny: { log.calls.append("deny:\($0.request ?? "")") },
            snooze: { log.calls.append("snooze:\($0.id):\($1)") },
            copyPath: { log.calls.append("copy:\($0.id)") },
            reveal: { log.calls.append("reveal:\($0.id)") },
            dismiss: { log.calls.append("dismiss:\($0.id)") },
            clear: { log.calls.append("clear:\($0.id)") })
    }

    private func session(_ id: String, mode: String = "working", lifecycle: String? = nil,
                         ask: CoreAsk? = nil, remote: Bool = false, stale: Bool = false) -> SessionRow {
        SessionRow(session: CoreSession(id: id, provider: "claude", label: "Sample task", cwd: "/synthetic/Sample",
                                        mode: mode, lifecycle: lifecycle,
                                        since: now.timeIntervalSince1970 - 300, stale: stale,
                                        ask: ask, remote: remote),
                   pinnedAsk: nil)
    }

    // MARK: Agents

    @Test("an answerable ask: Return opens, ⌘↩ approves, ⌘D denies — through the panel's verbs")
    func askAnswerable() {
        let log = Log()
        let ask = CoreAsk(session: "claude:s1", summary: "Run npm test", answerable: true, request: "req-1")
        let item = AgentPaletteRows.askItem(row: session("claude:s1", mode: "waiting", ask: ask),
                                            ask: ask, now: now, verbs: agentVerbs(log))
        #expect(item.urgent)
        #expect(item.section == .needsYou)
        #expect(item.subtitle == "Run npm test")
        #expect(item.primary?.title == "Open session")
        #expect(item.action(for: .secondary)?.title == "Approve")
        #expect(item.action(for: .command("d"))?.title == "Deny")
        #expect(item.actions.first { $0.id == "deny" }?.isDestructive == true)
        _ = item.action(for: .secondary)?.run()
        _ = item.action(for: .command("d"))?.run()
        _ = item.primary?.run()
        #expect(log.calls == ["approve:req-1", "deny:req-1", "open:claude:s1"])
    }

    @Test("no Approve or Deny where the daemon says an answer cannot land, and the row says why")
    func askNotAnswerable() {
        let log = Log()
        let ghostty = CoreAsk(session: "claude:s1", summary: "Edit file", answerable: false)
        let blocked = AgentPaletteRows.askItem(row: session("claude:s1", mode: "waiting", ask: ghostty),
                                               ask: ghostty, now: now, verbs: agentVerbs(log))
        #expect(!blocked.actions.contains { $0.id == "approve" || $0.id == "deny" })
        #expect(blocked.accessibilityNote == "Answer it in the session's own window")
        let text = CoreAsk(session: "claude:s2", summary: "Which branch?", answerable: true, replyable: true)
        let typed = AgentPaletteRows.askItem(row: session("claude:s2", mode: "waiting", ask: text),
                                             ask: text, now: now, verbs: agentVerbs(log))
        #expect(!typed.actions.contains { $0.id == "approve" })
        let peer = CoreAsk(session: "remote:studio:claude:s3", summary: "Run", answerable: true)
        let remote = AgentPaletteRows.askItem(
            row: session("remote:studio:claude:s3", mode: "waiting", ask: peer, remote: true),
            ask: peer, now: now, verbs: agentVerbs(log))
        #expect(!remote.actions.contains { $0.id == "approve" || $0.id == "snooze" })
    }

    @Test("an ask that wants words gets Reply… on ⌘↩: its field starts from the panel's draft and sends through the panel")
    func askReply() {
        let log = Log()
        var verbs = agentVerbs(log)
        verbs.reply = { log.calls.append("reply:\($0.request ?? ""):\($1)") }
        verbs.replyDraft = { _ in "use the" }
        verbs.setReplyDraft = { log.calls.append("draft:\($1)") }
        let ask = CoreAsk(session: "claude:s2", summary: "Which branch?", answerable: true, replyable: true,
                          request: "req-2")
        let item = AgentPaletteRows.askItem(row: session("claude:s2", mode: "waiting", ask: ask),
                                            ask: ask, now: now, verbs: verbs)
        #expect(item.primary?.title == "Open session", "Return still only opens")
        let reply = item.action(for: .secondary)
        #expect(reply?.title == "Reply…")
        #expect(!item.actions.contains { $0.id == "approve" || $0.id == "deny" }, "words, not a verdict")
        #expect(reply?.input?.prompt == "Reply to Sample task…")
        #expect(reply?.input?.submitTitle == "Send reply")
        #expect(reply?.input?.initial() == "use the")
        #expect(reply?.run() == nil)
        #expect(log.calls.isEmpty, "picking Reply… sends nothing by itself")
        reply?.input?.onChange?("use the main branch")
        #expect(reply?.input?.submit("use the main branch") == nil, "the panel's toast is the answer")
        #expect(log.calls == ["draft:use the main branch", "reply:req-2:use the main branch"])
        #expect(item.accessibilityNote == nil)
        #expect(PaletteRanking.rank([item], query: "reply sample", usage: PaletteUsage(), now: now)
            .first?.primary?.title == "Reply…")
        // Where the words cannot land, no field opens.
        let blocked = CoreAsk(session: "claude:s3", summary: "Which?", answerable: false, replyable: true)
        let noText = AgentPaletteRows.askItem(row: session("claude:s3", mode: "waiting", ask: blocked),
                                              ask: blocked, now: now, verbs: verbs)
        #expect(!noText.actions.contains { $0.id == "reply" })
        #expect(noText.accessibilityNote == "Answer it in the session's own window")
        let peer = CoreAsk(session: "remote:studio:claude:s4", summary: "Which?", answerable: true, replyable: true)
        let remote = AgentPaletteRows.askItem(
            row: session("remote:studio:claude:s4", mode: "waiting", ask: peer, remote: true),
            ask: peer, now: now, verbs: verbs)
        #expect(!remote.actions.contains { $0.id == "reply" })
        let orphan = CoreAsk(session: nil, summary: "Which?", answerable: true, replyable: true)
        let lost = AgentPaletteRows.askItem(row: session("claude:s5", mode: "waiting", ask: orphan),
                                            ask: orphan, now: now, verbs: verbs)
        #expect(!lost.actions.contains { $0.id == "reply" }, "no session left to type into")
    }

    @Test("a typed “approve” runs Approve, and a lone letter never does")
    func askVerbSearch() {
        let log = Log()
        let ask = CoreAsk(session: "claude:fix-ci", summary: "Run tests", answerable: true, request: "r")
        let item = AgentPaletteRows.askItem(row: session("claude:fix-ci", mode: "waiting", ask: ask),
                                            ask: ask, now: now, verbs: agentVerbs(log))
        let typed = PaletteRanking.rank([item], query: "approve sample", usage: PaletteUsage(), now: now)
        #expect(typed.first?.primary?.title == "Approve")
        #expect(typed.first?.action(for: .secondary)?.title == "Approve", "Approve keeps its own ⌘↩")
        let letter = PaletteRanking.rank([item], query: "a", usage: PaletteUsage(), now: now)
        #expect(letter.first?.primary?.title != "Approve")
    }

    @Test("a session row: state tag, path verbs, snooze, and Clear only where the panel clears")
    func sessionRow() {
        let log = Log()
        let working = AgentPaletteRows.sessionItem(row: session("claude:w"), now: now, verbs: agentVerbs(log))
        #expect(working.section == .sessions)
        #expect(working.tags.first == PaletteTag(text: "Working", tone: .accent))
        #expect(working.actions.map(\.id)
                == ["open", "copyPath", "reveal", "snooze", "snoozeMorning", "snoozeFor", "dismiss"])
        #expect(working.action(for: PaletteShortcut(.delete, .command))?.id == "dismiss")
        let done = AgentPaletteRows.sessionItem(row: session("claude:d", mode: "completed", lifecycle: "completed"),
                                                now: now, verbs: agentVerbs(log))
        #expect(done.tags.first == PaletteTag(text: "Done", tone: .positive))
        #expect(done.action(for: PaletteShortcut(.delete, .command))?.id == "clear")
        #expect(!done.actions.contains { $0.id == "dismiss" })
        _ = done.action(for: PaletteShortcut(.delete, .command))?.run()
        _ = done.action(for: .commandShift("c"))?.run()
        #expect(log.calls == ["clear:claude:d", "copy:claude:d"])
    }

    @Test("Snooze for… takes a typed length on sessions and asks, and refuses anything else")
    func snoozeForTypedLength() {
        let log = Log()
        let working = AgentPaletteRows.sessionItem(row: session("claude:w"), now: now, verbs: agentVerbs(log))
        let field = working.actions.first { $0.id == "snoozeFor" }?.input
        #expect(field?.prompt == "Snooze Sample task for… 45m, 2h, 1:30")
        #expect(field?.accepts("2h") == true)
        #expect(field?.accepts("soon") == false)
        #expect(field?.accepts("30h") == false, "a day at most")
        _ = field?.submit("1:30")
        let ask = CoreAsk(session: "claude:a", summary: "Run", answerable: true)
        let asking = AgentPaletteRows.askItem(row: session("claude:a", mode: "waiting", ask: ask), ask: ask,
                                              now: now, verbs: agentVerbs(log))
        _ = asking.actions.first { $0.id == "snoozeFor" }?.input?.submit("45m")
        #expect(log.calls == ["snooze:claude:w:5400", "snooze:claude:a:2700"])
        let peer = AgentPaletteRows.sessionItem(row: session("remote:studio:claude:p", remote: true),
                                                now: now, verbs: agentVerbs(log))
        #expect(!peer.actions.contains { $0.id == "snoozeFor" }, "a peer's session is not ours to snooze")
    }

    @Test("roster verbs appear only when they would do something; a dead daemon gets one honest row")
    func agentCommands() {
        let log = Log()
        let verbs = AgentPaletteRows.CommandVerbs(
            restart: { log.calls.append("restart") }, openPanel: { log.calls.append("panel") },
            clearFinished: { log.calls.append("clear") }, undoClear: { log.calls.append("undo") })
        let quiet = AgentPaletteRows.commandItems(
            .init(live: true, connection: "", canRestart: true, completed: 0, undoable: nil), verbs: verbs)
        #expect(quiet.isEmpty)
        let busy = AgentPaletteRows.commandItems(
            .init(live: true, connection: "", canRestart: true, completed: 3, undoable: 2), verbs: verbs)
        #expect(busy.map(\.id) == ["agents.clearFinished", "agents.undoClear"])
        #expect(busy[0].subtitle == "3 done, ended or stale")
        #expect(busy[1].subtitle == "Puts back the 2 sessions just cleared")
        _ = busy[0].primary?.run()
        _ = busy[1].primary?.run()
        let offline = AgentPaletteRows.commandItems(
            .init(live: false, connection: "Monitor not connected: refused", canRestart: true,
                  completed: 3, undoable: nil), verbs: verbs)
        #expect(offline.map(\.id) == ["agents.offline"])
        #expect(offline[0].subtitle == "Monitor not connected: refused")
        #expect(offline[0].actions.map(\.id) == ["restart", "panel"])
        _ = offline[0].primary?.run()
        let unsupervised = AgentPaletteRows.commandItems(
            .init(live: false, connection: "", canRestart: false, completed: 0, undoable: nil), verbs: verbs)
        #expect(unsupervised[0].actions.map(\.id) == ["panel"], "no restart the app cannot make")
        #expect(log.calls == ["clear", "undo", "restart"])
    }

    // MARK: Quiet

    @Test("quiet presets run the remembered mode on Return, every other mode one ⌘K away")
    func quietRows() {
        let log = Log()
        let verbs = QuietPaletteVerbs(quiet: { log.calls.append("\($0):\($1)") },
                                      end: { log.calls.append("end") })
        let items = QuietPaletteRows.items(mode: "dim", quietLabel: nil, quietIsOurs: false, now: now, verbs: verbs)
        #expect(items.map(\.id) == ["quiet.1h", "quiet.morning", "quiet.forever"])
        let hour = items[0]
        #expect(hour.title == "Quiet for 1 hour")
        #expect(hour.subtitle == "Pause alerts — pauses banners and sounds")
        #expect(hour.primary?.title == "Pause alerts for 1 hour")
        #expect(hour.actions.count == PanelStore.quietModes.count)
        _ = hour.primary?.run()
        _ = hour.actions.first { $0.id == "dark" }?.run()
        #expect(log.calls == ["mute:3600", "dark:3600"])
        #expect(items[1].title.hasPrefix("Quiet Until"))
    }

    @Test("End quiet appears only for a quiet this app set")
    func quietEnd() {
        let verbs = QuietPaletteVerbs(quiet: { _, _ in }, end: {})
        let ours = QuietPaletteRows.items(mode: "pause", quietLabel: "Paused 52m", quietIsOurs: true,
                                          now: now, verbs: verbs)
        #expect(ours.first?.id == "quiet.end")
        #expect(ours.first?.subtitle == "Paused 52m")
        let focus = QuietPaletteRows.items(mode: "pause", quietLabel: "Paused", quietIsOurs: false,
                                           now: now, verbs: verbs)
        #expect(!focus.contains { $0.id == "quiet.end" }, "a Focus's quiet is not ours to end")
    }

    // MARK: Typed arguments

    @Test("the buddy and Fold have their card's verbs in the palette")
    func toyRows() throws {
        var calls: [String] = []
        let verbs = BuddyPaletteVerbs(pet: { calls.append("pet") }, floatFree: { calls.append("float") },
                                      dock: { calls.append("dock") }, setOn: { calls.append("on:\($0)") })
        let docked = try #require(ToyPaletteRows.buddy(isOn: true, isFree: false, verbs: verbs).first)
        #expect(docked.actions.map(\.id) == ["pet", "float", "toggle"])
        let floating = try #require(ToyPaletteRows.buddy(isOn: true, isFree: true, verbs: verbs).first)
        #expect(floating.actions.map(\.id) == ["pet", "dock", "toggle"])
        #expect(floating.subtitle == "Floating on the desktop")
        let off = try #require(ToyPaletteRows.buddy(isOn: false, isFree: false, verbs: verbs).first)
        #expect(off.actions.map(\.id) == ["toggle"], "a buddy that is off offers only its switch")
        for action in docked.actions + floating.actions.filter({ $0.id == "dock" }) { _ = action.run() }
        _ = off.actions[0].run()
        #expect(calls == ["pet", "float", "on:false", "dock", "on:true"])

        var tried = 0
        #expect(ToyPaletteRows.fold(isOn: false) { tried += 1 }.isEmpty, "the demo needs the toy on")
        let fold = try #require(ToyPaletteRows.fold(isOn: true) { tried += 1 }.first)
        _ = fold.actions.first?.run()
        #expect(tried == 1)
    }

    @Test("the rival table knows the newer menu bar, notch and keep-awake apps")
    func rivalsCatchUp() {
        func names(_ role: UtilityRivals.Role, running: [(String?, String?)]) -> [String] {
            UtilityRivals.running(for: role, in: running.map { (bundleID: $0.0, name: $0.1) }).map(\.name)
        }
        #expect(names(.menuBar, running: [("com.stonerl.Thaw", "Thaw")]) == ["Thaw"])
        #expect(names(.menuBar, running: [(nil, "IceMelt")]) == ["IceMelt"])
        #expect(names(.notch, running: [(nil, "Vibe Island"), (nil, "Claude Island"), (nil, "Notchi")])
                == ["Vibe Island", "Vibe Notch", "Notchi"])
        #expect(names(.keepAwake, running: [(nil, "Keepresso")]) == ["Keepresso"])
        #expect(names(.menuBar, running: [(nil, "Finder")]).isEmpty)
        let known = UtilityRivals.known.map(\.name)
        #expect(Set(known).count == known.count, "each rival once")
    }

    @Test("awake takes a length or a time of day, and nothing vaguer")
    func typedAwake() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "America/Chicago"))
        // Saturday 14 November 2026, 3:20 PM in Chicago.
        let now = try #require(calendar.date(from: DateComponents(year: 2026, month: 11, day: 14, hour: 15, minute: 20)))
        func awake(_ text: String) -> PaletteArguments.Awake? { PaletteArguments.awake(text, now: now, calendar: calendar) }
        func hours(_ h: Double) -> Int { Int(h * 3600) }

        #expect(awake("awake 45m") == .init(seconds: 45 * 60, until: nil))
        #expect(awake("keep awake for 2h")?.seconds == hours(2))
        #expect(awake("caffeinate 1:30")?.seconds == 90 * 60)
        #expect(awake("Stay Awake 90 minutes")?.seconds == 90 * 60)

        #expect(awake("awake until 6pm")?.seconds == hours(2) + 40 * 60)
        #expect(awake("awake till 18:30")?.seconds == hours(3) + 10 * 60)
        #expect(awake("awake until 6:30 pm")?.seconds == hours(3) + 10 * 60)
        #expect(awake("awake until 6")?.seconds == hours(2) + 40 * 60, "a bare six is the next six: this evening")
        #expect(awake("awake until 3")?.seconds == hours(11) + 40 * 60, "three has passed this afternoon: three in the morning")
        #expect(awake("awake until 9am")?.seconds == hours(17) + 40 * 60, "tomorrow morning")
        #expect(awake("awake until noon")?.seconds == hours(20) + 40 * 60)
        #expect(awake("awake until midnight")?.seconds == hours(8) + 40 * 60)
        #expect(awake("awake until 6pm")?.until == calendar.date(from: DateComponents(year: 2026, month: 11, day: 14, hour: 18)))

        #expect(awake("awake until 3:20pm")?.seconds == hours(24), "this very minute means this time tomorrow")
        for nonsense in ["awake", "awake until", "awake until soon", "awake 0", "awake 25h", "awake until 25:00",
                         "awake until 6:75", "awake until 13pm", "awaken 45m", "wake 45m",
                         "quiet 45m", "awake until 123456", "awake until -6"] {
            #expect(awake(nonsense) == nil, "“\(nonsense)”")
        }
    }

    @Test("a typed Keep Awake row says when it ends and starts exactly that long a hold")
    func typedAwakeRow() throws {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = try #require(TimeZone(identifier: "America/Chicago"))
        let now = try #require(calendar.date(from: DateComponents(year: 2026, month: 11, day: 14, hour: 15, minute: 20)))
        var held: [Int] = []
        let rows = ControlCenterPaletteRows.typedItems(query: "awake 45m", now: now, calendar: calendar) { held.append($0) }
        let row = try #require(rows.first)
        #expect(rows.count == 1)
        #expect(row.title == "Keep Awake for 45 minutes")
        #expect(row.actions.first?.run() != nil)
        #expect(held == [45 * 60])
        let until = ControlCenterPaletteRows.typedItems(query: "awake until 6pm", now: now, calendar: calendar) { held.append($0) }
        #expect(until.first?.title.hasPrefix("Keep Awake until") == true)
        #expect(until.first?.subtitle == "The Mac stays awake for 2 hours 40 minutes")
        #expect(ControlCenterPaletteRows.typedItems(query: "awake", now: now, calendar: calendar) { _ in }.isEmpty)
    }

    @Test("a typed length reads the ways people write one, and nothing else")
    func typedDurations() {
        #expect(PaletteArguments.duration("45") == 45 * 60, "a bare number is minutes")
        #expect(PaletteArguments.duration("45m") == 45 * 60)
        #expect(PaletteArguments.duration("45 min") == 45 * 60)
        #expect(PaletteArguments.duration("90 minutes") == 90 * 60)
        #expect(PaletteArguments.duration("2h") == 2 * 3600)
        #expect(PaletteArguments.duration("2 hours") == 2 * 3600)
        #expect(PaletteArguments.duration("1.5h") == 90 * 60)
        #expect(PaletteArguments.duration("1h30") == 90 * 60, "minutes after hours may go bare")
        #expect(PaletteArguments.duration("1h 30m") == 90 * 60)
        #expect(PaletteArguments.duration("1:30") == 90 * 60)
        #expect(PaletteArguments.duration("24h") == 24 * 3600)
        for nonsense in ["", "0", "25h", "1:5", "1:75", "30m1h", "45m30", "2x", "h", "1h2h", "1h30m20",
                         "-5", "1.2.3", "forty", "1:-5", "-1:30"] {
            #expect(PaletteArguments.duration(nonsense) == nil, "“\(nonsense)”")
        }
        // Past Int.max as minutes, as hours, and as hours before a colon:
        // each keystroke of a held digit key parses, so none may trap.
        for huge in ["99999999999999999999", "99999999999999999999h", "999999999999999999:00",
                     String(repeating: "9", count: 400), "1h" + String(repeating: "9", count: 400)] {
            #expect(PaletteArguments.duration(huge) == nil, "“\(huge)”")
        }
        #expect(PaletteArguments.durationLabel(45 * 60) == "45 minutes")
        #expect(PaletteArguments.durationLabel(60) == "1 minute")
        #expect(PaletteArguments.durationLabel(3600) == "1 hour")
        #expect(PaletteArguments.durationLabel(90 * 60) == "1 hour 30 minutes")
    }

    @Test("a quiet command names its mode or leaves the remembered one, and needs a length")
    func typedQuietCommand() {
        #expect(PaletteArguments.quiet("quiet 45m")?.seconds == 45 * 60)
        #expect(PaletteArguments.quiet("quiet 45m")?.mode == .some(nil), "“quiet” keeps the remembered mode")
        #expect(PaletteArguments.quiet("Dim for 2h")?.mode == "dim")
        #expect(PaletteArguments.quiet("asks only 1:30")?.mode == "asks_only")
        #expect(PaletteArguments.quiet("mute 1h 30m")?.seconds == 90 * 60)
        #expect(PaletteArguments.quiet("quiet") == nil)
        #expect(PaletteArguments.quiet("quiet for") == nil)
        #expect(PaletteArguments.quiet("quiet mode") == nil)
        #expect(PaletteArguments.quiet("dark mode") == nil, "Dark mode is a toggle, not a quiet")
        #expect(PaletteArguments.quiet("hide 1p") == nil)
        #expect(PaletteArguments.quiet("quiet 99999999999999999999") == nil)
        #expect(PaletteArguments.quiet("dim for 999999999999999999:00") == nil)
    }

    @Test("a typed brightness is a whole percent after the command's name")
    func typedBrightnessCommand() {
        #expect(PaletteArguments.brightness("brightness 40") == 0.4)
        #expect(PaletteArguments.brightness("LED 40%") == 0.4)
        #expect(PaletteArguments.brightness("leds to 75") == 0.75)
        #expect(PaletteArguments.brightness("led brightness 0") == 0)
        #expect(PaletteArguments.brightness("brightness") == nil)
        #expect(PaletteArguments.brightness("brightness 400") == nil)
        #expect(PaletteArguments.brightness("brightness 4 0") == nil)
        #expect(PaletteArguments.brightness("screen brightness 40") == nil)
    }

    @Test("“quiet 45m” is one row: its mode on Return, every other mode behind ⌘K, the minute it ends named")
    func typedQuietRow() {
        let log = Log()
        let verbs = QuietPaletteVerbs(quiet: { log.calls.append("\($0):\($1)") }, end: {})
        let rows = QuietPaletteRows.typedItems(query: "quiet 45m", mode: "dim", now: now, verbs: verbs)
        #expect(rows.count == 1)
        let row = rows[0]
        #expect(row.id == "quiet.typed")
        #expect(row.title == "Quiet for 45 minutes")
        let ends = PanelStore.clockTime(now.addingTimeInterval(45 * 60))
        #expect(row.subtitle == "Pause alerts — pauses banners and sounds, until \(ends)")
        #expect(row.primary?.title == "Pause alerts for 45 minutes")
        #expect(row.actions.count == PanelStore.quietModes.count)
        _ = row.primary?.run()
        let named = QuietPaletteRows.typedItems(query: "mute for 2h", mode: "dim", now: now, verbs: verbs)
        #expect(named.first?.primary?.title == "Pause alerts for 2 hours", "a named mode leads")
        _ = named.first?.primary?.run()
        #expect(log.calls == ["mute:2700", "mute:7200"])
        // A preset's length is that preset's row — its habit included.
        #expect(QuietPaletteRows.typedItems(query: "quiet 60", mode: "dim", now: now, verbs: verbs)
            .first?.id == "quiet.1h")
        #expect(QuietPaletteRows.typedItems(query: "quiet", mode: "dim", now: now, verbs: verbs).isEmpty)
    }

    @Test("“brightness 40” sets exactly that, and only with a strip or Dot to set")
    func typedBrightnessRow() {
        let log = Log()
        let verbs = LightsPaletteVerbs(setScene: { _ in }, setBrightness: { log.calls.append("b:\($0)") },
                                       setScreenBar: { _ in })
        let rows = LightsPaletteRows.typedItems(query: "brightness 40", brightness: 0.6, verbs: verbs)
        #expect(rows.map(\.title) == ["Set LED Brightness to 40%"])
        #expect(rows.first?.subtitle == "Now 60%")
        #expect(rows.first?.primary?.run() == "Brightness 40%")
        #expect(log.calls == ["b:0.4"])
        #expect(LightsPaletteRows.typedItems(query: "brightness 40", brightness: nil, verbs: verbs).isEmpty)
    }

    @Test("typed rows lead Results and stand in for the row they are")
    func typedRowsLeadResults() {
        let verbs = QuietPaletteVerbs(quiet: { _, _ in }, end: {})
        let presets = QuietPaletteRows.items(mode: "pause", quietLabel: nil, quietIsOurs: false, now: now,
                                             verbs: verbs)
        let controller = PaletteController()
        controller.presentsWindow = false
        controller.sources = {
            [PaletteClosureSource(build: { presets }, typed: {
                QuietPaletteRows.typedItems(query: $0, mode: "pause", now: self.now, verbs: verbs)
            })]
        }
        controller.open()
        defer { controller.close() }
        controller.model.query = "quiet 90"
        #expect(controller.model.rows.first?.title == "Quiet for 1 hour 30 minutes",
                "a title the fuzzy match would never find still leads")
        #expect(controller.model.selectedID == "quiet.typed")
        controller.model.query = "quiet 1h"
        #expect(controller.model.rows.filter { $0.id == "quiet.1h" }.count == 1, "said once")
        #expect(controller.model.rows.first?.subtitle?.contains("until") == true, "the typed one")
        controller.model.query = "quiet"
        #expect(!controller.model.rows.contains { $0.id == "quiet.typed" })
    }

    // MARK: Lights

    @Test("scenes mark the live one; brightness is a menu of steps; the Screen Bar says its state")
    func lightsRows() {
        let log = Log()
        let verbs = LightsPaletteVerbs(setScene: { log.calls.append("scene:\($0)") },
                                       setBrightness: { log.calls.append("b:\($0)") },
                                       setScreenBar: { log.calls.append("bar:\($0)") })
        let items = LightsPaletteRows.items(activeScene: "focus", brightness: 0.6, screenBarShown: true,
                                            verbs: verbs)
        let focus = items.first { $0.id == "scene.focus" }
        #expect(focus?.tags == [PaletteTag(text: "Current", tone: .accent)])
        #expect(items.first { $0.id == "scene.calm" }?.tags.isEmpty == true)
        #expect(items.first { $0.id == "scene.night" }?.primary?.run() == "Scene: Night")
        let brightness = items.first { $0.id == "lights.brightness" }
        #expect(brightness?.opensActions == true)
        #expect(brightness?.subtitle == "Now 60%")
        #expect(brightness?.actions.map(\.title) == ["10%", "25%", "50%", "75%", "100%"])
        #expect(brightness?.actions[2].run() == "Brightness 50%")
        let bar = items.first { $0.id == "lights.screenBar" }
        #expect(bar?.primary?.title == "Hide Screen Bar")
        _ = bar?.primary?.run()
        #expect(log.calls == ["scene:night", "b:0.5", "bar:false"])
        // No strip or Dot attached: no brightness row to lie with.
        let bare = LightsPaletteRows.items(activeScene: "calm", brightness: nil, screenBarShown: false,
                                           verbs: verbs)
        #expect(!bare.contains { $0.id == "lights.brightness" })
    }

    @Test("Why this light says the panel's headline, raises the session it is about, and copies with its details")
    func whyLightRow() {
        let log = Log()
        let verbs = WhyLightPaletteVerbs(openSession: { log.calls.append("open:\($0)") },
                                         copy: { log.calls.append("copy:\($0)") })
        let explanation = LightExplanation(
            why: "waiting", kind: .waiting, motion: "Amber pulse",
            reason: "Codex sidepulse-core is waiting on you (permission, 45 s)", session: "codex:core",
            details: [.init(label: "Program", value: "ask_pulse"), .init(label: "Brightness", value: "60%")])
        let items = WhyLightPaletteRows.items(explanation: explanation, verbs: verbs)
        #expect(items.map(\.id) == ["lights.why"])
        #expect(items[0].subtitle == "Amber pulse: Codex sidepulse-core is waiting on you (permission, 45 s)")
        #expect(items[0].icon == .symbol("questionmark.bubble.fill", .semantic(.ask)))
        #expect(items[0].primary?.title == "Open session")
        _ = items[0].primary?.run()
        #expect(items[0].action(for: .commandShift("c"))?.run() == "Copied why this light")
        #expect(log.calls == [
            "open:codex:core",
            "copy:Amber pulse: Codex sidepulse-core is waiting on you (permission, 45 s)\nProgram: ask_pulse\nBrightness: 60%",
        ])
        let idle = LightExplanation(why: "idle", kind: .idle, motion: "Dim ember", reason: "Nothing running")
        #expect(WhyLightPaletteRows.items(explanation: idle, verbs: verbs).first?.primary?.title
                == "Copy explanation", "no session, nothing to raise")
        #expect(WhyLightPaletteRows.items(explanation: nil, verbs: verbs).isEmpty)
        #expect(PaletteRanking.rank(items, query: "why", usage: PaletteUsage(), now: now).count == 1)
    }

    // MARK: Control Center

    @Test("toggles show the read-back state; verbs say what they will do; restarts are named")
    func controlCenterRows() {
        let log = Log()
        let items = ControlCenterPaletteRows.items(
            isOn: [.darkMode: true, .keepAwake: false],
            applying: [.hiddenFiles]) { log.calls.append($0.rawValue) }
        #expect(items.count == SystemToggle.allCases.count)
        let dark = items.first { $0.id == "system.darkMode" }
        #expect(dark?.tags == [PaletteTag(text: "On", tone: .positive)])
        #expect(dark?.primary?.title == "Turn Off")
        #expect(dark?.primary?.run() == "Turning Dark mode off")
        let awake = items.first { $0.id == "system.keepAwake" }
        #expect(awake?.primary?.run() == "Keep Awake on")
        #expect(items.first { $0.id == "system.hiddenFiles" }?.tags == [PaletteTag(text: "Applying…")])
        let dock = items.first { $0.id == "system.dockAutoHide" }
        #expect(dock?.subtitle == nil, "the Dock flips live through its own driver: no restart")
        #expect(items.first { $0.id == "system.hiddenFiles" }?.subtitle == "Restarts Finder")
        #expect(dock?.primary?.title == "Toggle", "no read-back yet: no claim")
        let lock = items.first { $0.id == "system.lock" }
        #expect(lock?.tags.isEmpty == true, "a verb has no state")
        #expect(lock?.primary?.run() == nil)
        #expect(log.calls == ["darkMode", "keepAwake", "lock"])
        #expect(PaletteRanking.rank(items, query: "caffeinate", usage: PaletteUsage(), now: now).first?.id
                == "system.keepAwake")
    }

    // MARK: Usage

    @Test("usage rows lead with the headline window's percent and tone it by headroom")
    func usageRows() {
        let window = CoreUsageWindow(key: "five-hour", name: "5h", usedPct: 92,
                                     resetsAt: now.timeIntervalSince1970 + 3600)
        let provider = CoreProviderUsage(id: "claude", windows: [window])
        let log = Log()
        let items = UsagePaletteRows.items(usage: [provider], now: now) { log.calls.append($0) }
        #expect(items.first?.title == "Claude Usage")
        #expect(items.first?.tags.first == PaletteTag(text: "92% used", tone: .warning))
        #expect(items.first?.subtitle == "5h · \(UsageTime.resetLine(window.resetsAt, now: now.timeIntervalSince1970))")
        _ = items.first?.primary?.run()
        #expect(log.calls == ["claude"])
    }

    // MARK: Aquarium

    @Test("Feed the tank shows only with a fish to feed; the tank's switch reads its state")
    func aquariumRows() {
        let log = Log()
        let verbs = AquariumPaletteVerbs(feed: { log.calls.append("feed"); return "Fed 3 fish" },
                                         setOpen: { log.calls.append("open:\($0)") })
        let fed = AquariumPaletteRows.items(fishCount: 3, isOn: false, verbs: verbs)
        #expect(fed.first?.title == "Feed the tank")
        #expect(fed.first?.subtitle == "A pellet for each of 3 fish")
        #expect(fed.first?.primary?.run() == "Fed 3 fish")
        #expect(fed.last?.primary?.title == "Show Aquarium")
        _ = fed.last?.primary?.run()
        #expect(log.calls == ["feed", "open:true"])
        let empty = AquariumPaletteRows.items(fishCount: 0, isOn: true, verbs: verbs)
        #expect(empty.map(\.id) == ["aquarium.window"])
        #expect(empty.first?.primary?.title == "Show Aquarium")
        _ = empty.first?.primary?.run()
        #expect(log.calls.last == "open:true")
        #expect(empty.first?.actions.last?.title == "Turn Aquarium off")
        _ = empty.first?.actions.last?.run()
        #expect(log.calls.last == "open:false")
    }

    // MARK: Confetti

    @Test("Confetti fires on Return whatever the toy's switch says; ⌘↩ flips the automatic bursts")
    func confettiRow() {
        let log = Log()
        let verbs = ConfettiPaletteVerbs(fire: { log.calls.append("fire") },
                                         setAutomatic: { log.calls.append("auto:\($0)") })
        let off = ConfettiPaletteRows.items(automatic: false, verbs: verbs)
        #expect(off.map(\.id) == ["toys.confetti"])
        #expect(off[0].section == .toys)
        #expect(off[0].tags.isEmpty, "no Off tag on a row that still fires")
        #expect(off[0].primary?.title == "Fire confetti")
        #expect(off[0].primary?.run() == nil, "the burst is its own proof")
        #expect(off[0].secondary?.title == "Turn On Automatic Bursts")
        #expect(off[0].secondary?.run() == "Automatic confetti on")
        let on = ConfettiPaletteRows.items(automatic: true, verbs: verbs)
        #expect(on[0].secondary?.title == "Turn Off Automatic Bursts")
        _ = on[0].secondary?.run()
        #expect(log.calls == ["fire", "auto:true", "auto:false"])
        #expect(PaletteRanking.rank(off, query: "tada", usage: PaletteUsage(), now: now).count == 1)
    }

    // MARK: History

    private func historyVerbs(_ log: Log) -> HistoryPaletteVerbs {
        HistoryPaletteVerbs(
            show: { log.calls.append("show:\($0.kind):\($1)") },
            search: { log.calls.append("search:\($0)") },
            isLive: { $0 == "claude:live" },
            openSession: { log.calls.append("session:\($0)") })
    }

    @Test("history hits match the window's own filter, newest first, and a live session opens")
    func historyRows() {
        let log = Log()
        let rows = [
            CoreHistoryRow(at: now.timeIntervalSince1970 - 7200, kind: "completed", provider: "claude",
                           session: "claude:old", label: "flaky build"),
            CoreHistoryRow(at: now.timeIntervalSince1970 - 600, kind: "failed", provider: "claude",
                           session: "claude:live", label: "flaky build", detail: "exit 1"),
            CoreHistoryRow(at: now.timeIntervalSince1970 - 60, kind: "asked", provider: "codex",
                           session: "codex:x", label: "docs"),
        ]
        let items = HistoryPaletteRows.items(query: " flaky ", rows: rows, now: now, verbs: historyVerbs(log))
        #expect(items.map(\.title) == ["flaky build", "flaky build", "Search History for “flaky”"])
        #expect(items[0].tags == [PaletteTag(text: "Failed", tone: .alert), PaletteTag(text: "10m ago")])
        #expect(items[0].subtitle == "exit 1")
        #expect(items[0].section == .history)
        #expect(items[0].actions.map(\.id) == ["show", "session"])
        #expect(items[1].actions.map(\.id) == ["show"], "an ended run has nothing to open")
        _ = items[0].primary?.run()
        _ = items[0].secondary?.run()
        _ = items[2].primary?.run()
        #expect(log.calls == ["show:failed:flaky", "session:claude:live", "search:flaky"])
        #expect(HistoryPaletteRows.items(query: "fl", rows: rows, now: now, verbs: historyVerbs(log)).isEmpty)
    }

    @Test("the palette's Open session goes through SessionOpener, and a refusal is the verb's HUD line")
    func openSessionThroughOpener() async {
        let log = Log()
        let ticket = PaletteVerbTicket()
        let refused = PaletteVerbScope.$ticket.withValue(ticket) {
            PaletteWiring.openSession("remote:studio:claude:x") { id in
                log.calls.append("open:\(id)")
                return "Running on studio — open it there"
            }
        }
        await refused.value
        #expect(log.calls == ["open:remote:studio:claude:x"])
        #expect(ticket.lines == ["Running on studio — open it there"])

        let opened = PaletteVerbScope.$ticket.withValue(ticket) {
            PaletteWiring.openSession("claude:live") { _ in nil }
        }
        await opened.value
        #expect(ticket.lines.count == 1, "a session in front says nothing")
    }

    /// The fetches a history source made.
    @MainActor
    final class Fetches {
        var count = 0
        var live = true
    }

    @Test("history is fetched once per open, and says nothing while the monitor is away")
    func historySourceFetches() async {
        let log = Log()
        let fetches = Fetches()
        let source = HistoryPaletteSource(load: {
            fetches.count += 1
            guard fetches.live else { return nil }
            return [CoreHistoryRow(at: 1, kind: "completed", label: "release notes")]
        }, verbs: historyVerbs(log))
        source.prepare()
        #expect(await source.results(for: "re").isEmpty, "too short to fetch")
        #expect(fetches.count == 0)
        #expect(await source.results(for: "release").map(\.id).first == "history.1.0|completed||release notes|")
        #expect(await source.results(for: "notes").count == 2)
        #expect(fetches.count == 1, "one fetch serves the open")
        source.prepare()
        fetches.live = false
        #expect(await source.results(for: "release").isEmpty, "no monitor, no History rows")
        #expect(fetches.count == 2)
    }

    // MARK: The frontmost app's menus

    @Test("a key equivalent reads the way the menu draws it")
    func menuShortcutText() {
        #expect(AppMenuReader.shortcutText(char: "s", modifiers: 0, glyph: nil) == "⌘S")
        #expect(AppMenuReader.shortcutText(char: "S", modifiers: 1, glyph: nil) == "⇧⌘S")
        #expect(AppMenuReader.shortcutText(char: "f", modifiers: 4 | 2, glyph: nil) == "⌃⌥⌘F")
        #expect(AppMenuReader.shortcutText(char: "q", modifiers: 8 | 4, glyph: nil) == "⌃Q", "no-command bit")
        #expect(AppMenuReader.shortcutText(char: nil, modifiers: 0, glyph: 0x17) == "⌘⌫")
        #expect(AppMenuReader.shortcutText(char: nil, modifiers: 0, glyph: 0x999) == nil)
        #expect(AppMenuReader.shortcutText(char: nil, modifiers: nil, glyph: nil) == nil)
    }

    /// The pressed paths, for a menu source's verbs.
    final class PressLog: @unchecked Sendable {
        private let lock = NSLock()
        private var _pressed: [[Int]] = []
        var pressed: [[Int]] { lock.lock(); defer { lock.unlock() }; return _pressed }
        func add(_ path: [Int]) { lock.lock(); _pressed.append(path); lock.unlock() }
    }

    @Test("menu items rank by title, then by path; a pick presses its own path")
    func menuItems() {
        let entries = [
            AppMenuEntry(indexPath: [1, 0], parents: ["File"], title: "New Window", shortcut: "⌘N"),
            AppMenuEntry(indexPath: [1, 4, 2], parents: ["File", "Export"], title: "PDF…", shortcut: nil),
            AppMenuEntry(indexPath: [2, 3], parents: ["Edit"], title: "Paste and Match Style",
                         shortcut: "⌥⇧⌘V"),
        ]
        let log = PressLog()
        let app = AppMenuPaletteSource.MenuApp(pid: 42, name: "Pages", bundleID: "com.apple.iWork.Pages")
        let hits = AppMenuPaletteSource.items(for: "export pdf", entries: entries, app: app) { _, path in
            log.add(path)
        }
        #expect(hits.map(\.title) == ["PDF…"])
        #expect(hits.first?.subtitle == "File › Export")
        #expect(hits.first?.section.title == "Pages Menus")
        #expect(hits.first?.kind == "Menu Item")
        _ = hits.first?.primary?.run()
        #expect(log.pressed == [[1, 4, 2]])
        let paste = AppMenuPaletteSource.items(for: "paste", entries: entries, app: app) { _, _ in }
        #expect(paste.first?.tags == [PaletteTag(text: "⌥⇧⌘V")])
    }

    /// The reads a menu source made.
    actor ReadCount {
        var count = 0
        func add() { count += 1 }
    }

    @Test("the menu source reads once per open, only once a query is long enough, and never JR-Bar's own")
    func menuSourceReads() async {
        let reads = ReadCount()
        let source = AppMenuPaletteSource()
        source.trusted = { true }
        source.frontmost = { .init(pid: 4242, name: "Pages", bundleID: "com.apple.iWork.Pages") }
        source.read = { _ in
            await reads.add()
            return [AppMenuEntry(indexPath: [1, 0], parents: ["File"], title: "Save", shortcut: "⌘S")]
        }
        source.prepare()
        #expect(await source.results(for: "s").isEmpty, "one letter is too short")
        #expect(await source.results(for: "sa").map(\.title) == ["Save"])
        #expect(await source.results(for: "sav").map(\.title) == ["Save"])
        #expect(await reads.count == 1, "the read is shared by the open's queries")
        source.prepare()
        _ = await source.results(for: "save")
        #expect(await reads.count == 2, "a new open reads afresh")
        source.frontmost = { .init(pid: ProcessInfo.processInfo.processIdentifier, name: "JR-Bar", bundleID: nil) }
        source.prepare()
        #expect(await source.results(for: "save").isEmpty, "JR-Bar's own menus are not listed")
        source.trusted = { false }
        source.frontmost = { .init(pid: 4242, name: "Pages", bundleID: "com.apple.iWork.Pages") }
        source.prepare()
        #expect(await source.results(for: "save").isEmpty, "no Accessibility, no read")
    }

    @Test("slower sources' hits group under their own headings after the ranked results")
    func modelGroupsSearchResults() {
        let model = PaletteModel()
        model.load(items: [PaletteItem(id: "a", title: "Save Scene", icon: .symbol("circle", .gray),
                                       kind: "Scene", section: .lights, actions: [])],
                   usage: PaletteUsage(), now: now)
        model.query = "sav"
        let menu = PaletteSection(id: "appMenu", title: "Pages Menus", order: 95)
        model.setSearchResults([
            PaletteItem(id: "menu.1", title: "Save", icon: .symbol("circle", .gray), kind: "Menu Item",
                        section: menu, actions: []),
            PaletteItem(id: "history.1", title: "saved notes", icon: .symbol("circle", .gray),
                        kind: "History", section: .history, actions: []),
            PaletteItem(id: "menu.2", title: "Save As…", icon: .symbol("circle", .gray), kind: "Menu Item",
                        section: menu, actions: []),
        ], for: "sav")
        #expect(model.sections.map(\.section.id) == ["results", "appMenu", "history"])
        #expect(model.sections[1].items.map(\.id) == ["menu.1", "menu.2"])
    }

    // MARK: Windows and Settings

    @Test("every window and Settings page is a row")
    func windowRows() {
        let log = Log()
        let verbs = PaletteWindowVerbs(
            overview: { log.calls.append("overview") }, usageCenter: {}, history: {}, effects: {},
            deck: {}, replay: {},
            panel: {}, checkForUpdates: {}, settings: { log.calls.append("settings:\($0.rawValue)") },
            whatsNew: { log.calls.append("whatsNew") })
        let with = WindowPaletteRows.items(verbs: verbs)
        #expect(PaletteRanking.rank(with, query: "overview", usage: PaletteUsage(), now: now).first?.id == "open.overview")
        #expect(PaletteRanking.rank(with, query: "control center", usage: PaletteUsage(), now: now).first?.id == "open.deck")
        #expect(PaletteRanking.rank(with, query: "effect studio", usage: PaletteUsage(), now: now).first?.id == "open.effects")
        #expect(with.first { $0.id == "open.overview" }?.title == "Agents")
        #expect(PaletteRanking.rank(with, query: "usage overview", usage: PaletteUsage(), now: now).first?.id == "open.usage")
        _ = with.first { $0.id == "open.overview" }?.primary?.run()
        let whatsNew = PaletteRanking.rank(with, query: "release notes", usage: PaletteUsage(), now: now).first
        #expect(whatsNew?.id == "open.whatsNew")
        #expect(whatsNew?.kind == "Window")
        _ = whatsNew?.primary?.run()
        let pages = WindowPaletteRows.settingsItems { log.calls.append("settings:\($0.rawValue)") }
        #expect(pages.first { $0.id == "settings.notifications" }?.keywords.contains("agent overview") == true)
        #expect(pages.count == SettingsStore.Chapter.allCases.count, "every old page is still one palette row")
        let hit = PaletteRanking.rank(pages, query: "screen bar", usage: PaletteUsage(), now: now).first
        #expect(hit?.id == "settings.devices")
        _ = hit?.primary?.run()
        #expect(log.calls == ["overview", "whatsNew", "settings:devices"])
    }

    @Test("the palette's What's New takes the route jrbar://window/whats-new takes")
    func whatsNewRoutesLikeTheLink() async {
        let router = AppCommandRouter.shared
        let saved = router.openWindow
        defer { router.openWindow = saved }
        var opened: [AppCommand.AppWindow] = []
        router.openWindow = { opened.append($0) }
        let windows = PaletteWiring.Windows(
            overview: {}, usageCenter: { _ in }, history: {}, effects: {}, deck: {}, replay: {},
            panel: {}, checkForUpdates: {}, settings: { _ in })
        windows.whatsNew()
        let clock = ContinuousClock()
        let deadline = clock.now.advanced(by: .seconds(5))
        while opened.isEmpty, clock.now < deadline, !Task.isCancelled { await Task.yield() }
        #expect(opened == [.whatsNew])
        #expect(AppCommand.parse(URL(string: "jrbar://window/whats-new")!) == .window(.whatsNew))
    }

    // MARK: Live rows

    /// An observable fact a source reads — the stand-in for the
    /// daemon's state or a toggle's read-back.
    @MainActor
    @Observable
    final class Fact {
        var asks = 0
    }

    @Test("rows re-gather while the palette is up when something a source read changes")
    func liveRegather() async {
        let fact = Fact()
        let controller = PaletteController()
        controller.presentsWindow = false
        let prepared = Log()
        controller.sources = {
            [PaletteClosureSource(prepare: { prepared.calls.append("prepare") }, build: {
                (0..<fact.asks).map { i in
                    PaletteItem(id: "ask.\(i)", title: "ask \(i)", icon: .symbol("circle", .gray),
                                kind: "Ask", section: .needsYou, actions: [], urgent: true)
                }
            })]
        }
        controller.open()
        defer { controller.close() }
        #expect(prepared.calls == ["prepare"])
        #expect(controller.model.rows.isEmpty)
        fact.asks = 2
        for _ in 0..<200 where controller.model.rows.count != 2 { await Task.yield() }
        #expect(controller.model.rows.map(\.id) == ["ask.0", "ask.1"])
        #expect(prepared.calls == ["prepare"], "a re-gather never re-prepares")
    }

    @Test("an ask row keeps the end of a long command, where it says what it does")
    func askSubtitleKeepsTheCommandsEnd() {
        let command = "cd /tmp/some-synthetic-project && make clean && make all && find . -name build -type d -prune -exec rm -rf {} +"
        let line = AgentPaletteRows.askSubtitle(summary: "Run a command in the working folder of this session", preview: command)
        #expect(line.hasSuffix("-exec rm -rf {} +"))
        #expect(line.contains("…"))
        #expect(line.count < 130)
        #expect(AgentPaletteRows.askSubtitle(summary: "Run it", preview: "ls") == "Run it — ls")
        #expect(AgentPaletteRows.askSubtitle(summary: "Needs your answer", preview: nil) == "Needs your answer")
    }
}
