import Foundation
import Observation
import SwiftUI
import Synchronization
import Testing
@testable import JRBarApp
@testable import JRBarCore
@testable import JRBarUI

/// What a person reads and is told to do, pinned across every surface that says it:
/// Settings page names, the one stopped-service state, stale rows, toasts, which
/// ask a key answers and what the hold ring is. Synthetic data only; nothing
/// here waits on a clock or reaches the daemon.
@Suite("Words and states, app surfaces")
@MainActor
struct WordsAndStatesAppTests {
    // MARK: UX-1 Settings page names

    @Test("the sidebar reads its titles from the one list of page names")
    func sidebarReadsTheList() {
        #expect(SettingsStore.Page.sidebarPages.map(\.title) == SettingsPageNames.sidebar)
        #expect(SettingsStore.Page.advanced.title == SettingsPageNames.advanced)
    }

    private static let sources: URL = URL(fileURLWithPath: #filePath)
        .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        .appendingPathComponent("Sources")

    /// Notch-owned captions keep the words they had: the notch is hands-off, so this file's
    /// one stale page name is reported rather than fixed.
    private static let notchOwned: Set<String> = ["SystemTogglesStore.swift"]

    private static let nameAfterSettings = try! NSRegularExpression(
        pattern: #"(?<!System )Settings\s*[›>]\s*([A-Z][A-Za-z]*(?: & [A-Z][A-Za-z]*)?)"#)
    private static let retiredNames = try! NSRegularExpression(
        pattern: #"Agents & Usage|Devices & Lighting|Alerts & Sounds|Utilities & Toys|Effect Studio"#)

    private static func swiftFiles() -> [URL] {
        let walker = FileManager.default.enumerator(at: sources, includingPropertiesForKeys: nil)
        return (walker?.allObjects as? [URL] ?? []).filter { $0.pathExtension == "swift" }
    }

    /// Source lines with comments dropped: a doc comment may keep history, a string may not.
    private static func codeLines(_ url: URL) -> [(Int, String)] {
        guard let text = try? String(contentsOf: url, encoding: .utf8) else { return [] }
        return text.components(separatedBy: "\n").enumerated().compactMap { index, line in
            let trimmed = line.trimmingCharacters(in: .whitespaces)
            if trimmed.hasPrefix("//") || trimmed.hasPrefix("*") || trimmed.hasPrefix("/*") { return nil }
            let code = line.range(of: " // ").map { String(line[..<$0.lowerBound]) } ?? line
            return (index + 1, code)
        }
    }

    @Test("no string points at a Settings page the sidebar does not show")
    func stringsNameOnlyReachablePages() {
        var offenders: [String] = []
        for url in Self.swiftFiles() where !Self.notchOwned.contains(url.lastPathComponent) {
            for (number, line) in Self.codeLines(url) {
                let range = NSRange(line.startIndex..., in: line)
                for match in Self.nameAfterSettings.matches(in: line, range: range) {
                    guard let name = Range(match.range(at: 1), in: line).map({ String(line[$0]) }) else { continue }
                    if !SettingsPageNames.reachable.contains(name) {
                        offenders.append("\(url.lastPathComponent):\(number) names “\(name)”")
                    }
                }
                for match in Self.retiredNames.matches(in: line, range: range) {
                    offenders.append("\(url.lastPathComponent):\(number) says “\((line as NSString).substring(with: match.range))”")
                }
            }
        }
        #expect(offenders.isEmpty, "\(offenders.joined(separator: "\n"))")
    }

    @Test("the source scan sees the sources it guards")
    func scanFindsTheSources() {
        #expect(Self.swiftFiles().count > 200)
        #expect(Self.swiftFiles().contains { $0.lastPathComponent == "SettingsStore.swift" })
    }

    // MARK: UX-2, UX-4, UX-10 the one stopped-service state

    private struct Stopped { let name: String; let connection: CoreClient.Event; let supervisor: CoreSupervisor.State? }

    private static let stoppedStates: [Stopped] = [
        Stopped(name: "refused", connection: .disconnected(reason: "connection refused"), supervisor: nil),
        Stopped(name: "closed", connection: .disconnected(reason: "core closed the socket"), supervisor: nil),
        Stopped(name: "retrying", connection: .connecting(attempt: 4), supervisor: nil),
        Stopped(name: "backing off", connection: .disconnected(reason: "stopped"), supervisor: .backingOff(failures: 2, delay: 5)),
        Stopped(name: "crashed", connection: .disconnected(reason: "stopped"), supervisor: .crashed(failures: 5)),
    ]

    private static func makeCore(_ state: Stopped) -> CoreModel {
        let core = CoreModel()
        core.handle(state.connection)
        core.supervisorState = state.supervisor
        return core
    }

    @Test("every surface says one headline, one cause and one action while the service is stopped",
          arguments: ["refused", "closed", "retrying", "backing off", "crashed"])
    func everySurfaceAgrees(_ name: String) throws {
        let state = try #require(Self.stoppedStates.first { $0.name == name })
        let core = Self.makeCore(state)
        let expected = MonitorWords.offlineNotice(core.connection, supervisor: state.supervisor)
        #expect(expected.title == MonitorWords.headline(core.connection, supervisor: state.supervisor))
        #expect(expected.actionTitle == MonitorWords.restartAction)

        // The panel.
        let panel = PanelStore(core: core, draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                               screenBarShown: false)
        panel.supervisorState = state.supervisor
        #expect(panel.offlineNotice == expected)

        // Settings, which keeps its own reassurance after the cause.
        let settings = SettingsStore(core: core)
        #expect(settings.serviceStopped)
        #expect(settings.offlineNotice.title == expected.title)
        #expect(settings.offlineNotice.actionTitle == expected.actionTitle)
        #expect(settings.offlineNotice.detail.hasPrefix(expected.detail))

        // Usage Center, empty because nothing was ever read.
        let usage = UsageCenterStore(core: core)
        usage.restartService = {}
        let empty = try #require(usage.emptyState)
        #expect(empty.title == expected.title)
        #expect(empty.actionTitle == expected.actionTitle)
        #expect(empty.text.hasPrefix(expected.detail))

        // Setup: the Agents step reads the same notice, not "No providers found".
        var model = SetupModel()
        model.connection = { core.connection }
        model.supervisor = { core.supervisorState }
        let setup = SetupStore(model: model, load: { SetupState() }, persist: { _ in })
        #expect(!setup.monitorLive)
        #expect(setup.offlineNotice == expected)

        // The command palette's one row.
        let commands = AgentPaletteRows.commandItems(
            .init(live: false, connection: panel.connectionDescription, canRestart: true, completed: 0,
                  headline: expected.title),
            verbs: .init(restart: {}, openPanel: {}, clearFinished: {}, undoClear: {}))
        #expect(commands.first?.title == expected.title)
        #expect(commands.first?.actions.first?.title == expected.actionTitle)

        // The status item: the menu line is the headline, the tooltip names the action.
        #expect(StatusMenuLines.monitor(core.connection, hasState: false, supervisor: state.supervisor) == expected.title)
        let hint = MonitorWords.menuHint(core.connection, supervisor: state.supervisor)
        #expect(hint.hasPrefix(expected.title))
        #expect(hint.contains(expected.actionTitle))
    }

    /// Wordings the surfaces used to write for themselves. Nothing reconnects by hand, so no line
    /// asks a person to, and the one headline and action come from `MonitorWords`.
    private static let ownOfflineWords = [
        "Reconnect and try", "Reconnect to check", "Reconnect to manage", "Reconnect the background service",
        "when it connects", "once it connects", "when the background service connects",
        "when the background service reconnects", "Turn on the background service",
        "Waiting for the background service\"", "Restart the background service\"",
    ]

    @Test("no source writes its own offline wording")
    func offlineWordsComeFromOnePlace() throws {
        let files = Self.swiftFiles()
        try #require(files.count > 100)
        for file in files {
            let lines = try String(contentsOf: file, encoding: .utf8).split(separator: "\n")
            let text = lines.filter { !$0.drop(while: \.isWhitespace).hasPrefix("//") }.joined(separator: "\n")
            for words in Self.ownOfflineWords {
                #expect(!text.contains(words), "\(file.lastPathComponent) writes \(words)")
            }
        }
    }

    @Test("a service that is only starting is not called stopped anywhere")
    func startingIsProgress() throws {
        let core = CoreModel()
        core.handle(.connecting(attempt: 1))
        let panel = PanelStore(core: core, draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                               screenBarShown: false)
        #expect(panel.offlineNotice == nil)
        #expect(SettingsStore(core: core).serviceStopped == false)
        var model = SetupModel()
        model.connection = { core.connection }
        let setup = SetupStore(model: model, load: { SetupState() }, persist: { _ in })
        #expect(setup.offlineNotice == nil)
        #expect(StatusMenuLines.monitor(core.connection, hasState: false) == MonitorWords.starting)
    }

    @Test("the Usage Center's empty button is the restart while the service is stopped, the Agents page while it is live")
    func usageCenterEmptyAction() throws {
        let stopped = UsageCenterStore(core: Self.makeCore(Self.stoppedStates[0]))
        var restarted = 0
        stopped.restartService = { restarted += 1 }
        stopped.performEmptyAction()
        #expect(restarted == 1)
        #expect(stopped.emptyState?.actionTitle == "Restart background service")

        let live = WindowsRenderProofTests.liveCore(CoreState(usage: CoreUsage(providers: [])))
        let liveStore = UsageCenterStore(core: live)
        #expect(liveStore.emptyState?.actionTitle == "Choose agents")
        #expect(liveStore.emptyState?.title == "No usage yet")
    }

    @Test("with nothing to restart, no restart is offered and none is announced")
    func noSupervisorNoRestart() throws {
        let usage = UsageCenterStore(core: Self.makeCore(Self.stoppedStates[0]))
        #expect(usage.restartService == nil)
        #expect(usage.emptyState?.actionTitle == nil)
        let store = makePanel()
        store.restartCore()
        #expect(store.toast == nil, "nothing is restarting, so nothing says it is")
    }

    @Test("a first update still pending is not an outage in the Usage Center")
    func usageCenterWaiting() throws {
        let core = CoreModel()
        core.handle(.connected)
        let empty = try #require(UsageCenterStore(core: core).emptyState)
        #expect(empty.title == MonitorWords.waiting)
        #expect(empty.actionTitle == nil)
    }

    @Test("the Overview says starting on the first try and unavailable when it may not connect")
    func overviewServiceWords() {
        var starting = OverviewLinkage.Snapshot()
        starting.connecting = true
        starting.service = MonitorWords.headline(.connecting(attempt: 1))
        #expect(OverviewLinkage.links(starting).first { $0.group == .core }?.subtitle == MonitorWords.starting)
        var refused = OverviewLinkage.Snapshot()
        refused.service = MonitorWords.headline(.disconnected(reason: "permission denied"))
        #expect(OverviewLinkage.links(refused).first { $0.group == .core }?.subtitle == "Background service unavailable")
    }

    @Test("an Integrations row keeps its own status while live and drops the repeated headline when not")
    func integrationRowStatus() {
        let live = IntegrationStatus.subtitle("Connected", live: true, service: MonitorWords.connected)
        #expect(live == "Connected")
        let offline = IntegrationStatus.subtitle(MonitorWords.label, live: false, service: MonitorWords.label)
        #expect(offline == nil)
    }

    @Test("an update that cannot be read has one name on the panel and everywhere else")
    func rejectedUpdateTitle() {
        let core = CoreModel()
        core.handle(.connected)
        core.apply(.state(CoreState()))
        core.handle(.stateRejected("synthetic bad frame"))
        let panel = PanelStore(core: core, draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                               screenBarShown: false)
        #expect(panel.connectionTitle == MonitorWords.unavailable)
        #expect(panel.connectionTitle == core.serviceHeadline)
        #expect(SettingsConnectionWords.line(core) == MonitorWords.unavailable)
    }

    @Test("through start-up every surface says the start-up branch's words, never stopped")
    func startupIsOneStory() async {
        let clock = TestReplyClock()
        let core = CoreModel(socketPath: "/tmp/jrbar-startup-unused.sock", replyClock: clock.clock)
        let panel = PanelStore(core: core, draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                               screenBarShown: false)
        panel.supervisorState = .running(pid: 123)
        core.supervisorState = .running(pid: 123)
        core.handle(.connecting(attempt: 5))
        func words() -> [String] {
            let menu = StatusMenuLines.monitor(core.connection, hasState: false, supervisor: core.supervisorState,
                                               startup: core.supervisedStartup)
            return [panel.connectionTitle, menu, core.serviceHeadline, SettingsConnectionWords.line(core)]
        }
        #expect(words() == Array(repeating: MonitorWords.starting, count: 4))
        #expect(panel.offlineNotice == nil)
        #expect(!SettingsStore(core: core).serviceStopped)
        #expect(UsageCenterStore(core: core).emptyState?.actionTitle == nil)

        clock.advance(by: 10)
        await drainMainQueue()
        #expect(words() == Array(repeating: MonitorWords.startingSlowly, count: 4))
        #expect(panel.offlineNotice == nil)
        #expect(!SettingsStore(core: core).serviceStopped)
    }

    /// Moments where nothing shows the process stopped, so no surface may say it did.
    private static let unproven: [Stopped] = [
        Stopped(name: "first attempt", connection: .connecting(attempt: 1), supervisor: nil),
        Stopped(name: "waiting for the first update", connection: .connected, supervisor: nil),
        Stopped(name: "refused entry", connection: .disconnected(reason: "permission denied"), supervisor: nil),
        Stopped(name: "closed while running", connection: .disconnected(reason: "core closed the socket"),
                supervisor: .running(pid: 42)),
    ]

    @Test("without evidence that it stopped, no surface says stopped",
          arguments: ["first attempt", "waiting for the first update", "refused entry", "closed while running"])
    func noSurfaceSaysStopped(_ name: String) throws {
        let state = try #require(Self.unproven.first { $0.name == name })
        let core = Self.makeCore(state)
        let headline = core.serviceHeadline
        #expect(headline != MonitorWords.label)
        let settings = SettingsStore(core: core)
        let overview = OverviewStore(core: core)
        let utility = AgentUtility.snapshot(of: core)
        let dot = DotRoleReadout.make(chosen: .extend, includeCompletions: false, live: false,
                                      service: headline, dot: nil)
        let bar = ScreenBarSourceLine.describe(live: false, mirrorSetting: false, stripPresent: false, phaseOffsetMs: nil,
                                               why: nil, rejection: nil, motionNote: nil, followingAlcove: false,
                                               service: headline)
        let agent = SetupAgent(id: "claude", name: "Claude", hookStatus: nil)
        var words: [String] = [headline, dot.headline, bar, utility.service,
                               agent.statusWord(monitorLive: false, service: headline),
                               SettingsConnectionWords.line(core),
                               StatusMenuLines.monitor(core.connection, hasState: false, supervisor: state.supervisor)]
        words.append(UsageCenterStore(core: core).emptyState?.title ?? "")
        words.append(overview.links.first { $0.group == .core }?.subtitle ?? "")
        if settings.serviceStopped { words.append(settings.offlineNotice.title) }
        for line in words {
            #expect(!line.localizedCaseInsensitiveContains("service stopped"), "\(name): \(line)")
        }
        #expect(utility.service == headline)
        #expect(UsageCenterStore(core: core).emptyState?.title == headline)
    }

    @Test("surfaces take the headline from one place instead of writing stopped themselves")
    func surfacesAskForTheHeadline() throws {
        var offenders: [String] = []
        for file in Self.swiftFiles() where !file.path.contains("/JRBarCore/") {
            let lines = try String(contentsOf: file, encoding: .utf8).split(separator: "\n")
            for line in lines where line.contains("MonitorWords.label") {
                let code = line.trimmingCharacters(in: .whitespaces)
                // A default value for a view or a closure no live app leaves unset.
                let isDefault = code.contains("= MonitorWords.label") || code.contains("= { MonitorWords.label }")
                    || code.contains("SetupNote(MonitorWords.label") || code.contains("?? MonitorWords.label")
                    || code.hasPrefix("case .fileFeeds") || code.hasPrefix("id: \"agents.offline\"")
                    || code.hasPrefix("//")
                if !isDefault { offenders.append("\(file.lastPathComponent): \(code)") }
            }
        }
        #expect(offenders.isEmpty, "\(offenders.joined(separator: "\n"))")
    }

    @Test("a stopped service never says nothing was found")
    func neverNothingFound() {
        for state in Self.stoppedStates {
            let notice = MonitorWords.offlineNotice(Self.makeCore(state).connection, supervisor: state.supervisor)
            for words in [notice.title, notice.detail, notice.actionTitle] {
                #expect(!words.localizedCaseInsensitiveContains("no providers"), "\(words)")
                #expect(!words.localizedCaseInsensitiveContains("open providers"), "\(words)")
            }
        }
    }

    // MARK: UX-12 a stale row keeps its reset time and says it is stale

    @Test("a stale row names the reading as stale in words and keeps the age and the reset time")
    func staleRow() {
        let now = 1_800_000_000.0
        let window = CoreUsageWindow(name: "5h", usedPct: 42, resetsAt: now + 2520)
        var provider = CoreProviderUsage(id: "claude", windows: [window], state: "ready", readAt: now - 60)
        provider.availability = "source_idle"
        let reading = UsageGaugeReading(window: window, provider: provider, now: now)
        #expect(reading.stale)
        #expect(reading.percentUsed == 42)
        #expect(reading.footnote == "Resets in 42m")
        #expect(reading.captionIsReset, "the reset time stays where the reset time belongs")
        #expect(reading.captionForms(compact: false).first == "Resets in 42m")
        #expect(!reading.captionForms(compact: false).contains { $0.hasPrefix("Read ") })

        #expect(UsageGaugeReading.staleLine(provider: provider, now: now, snapshotReceivedAt: now) == "Stale · read 1m ago")
        #expect(UsageGaugeReading.staleShortLine(provider: provider, now: now, snapshotReceivedAt: now) == "Stale · 1m ago")

        provider.readAt = nil
        provider.lastGoodAgeSeconds = nil
        #expect(UsageGaugeReading.staleLine(provider: provider, now: now, snapshotReceivedAt: now) == "Stale · reading age unknown")
        #expect(UsageGaugeReading.staleShortLine(provider: provider, now: now, snapshotReceivedAt: now) == "Stale")
    }

    // MARK: UX-6 toasts

    private func makePanel() -> PanelStore {
        PanelStore(core: CoreModel(), draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                   screenBarShown: false)
    }

    @Test("a confirmation is brief and a sentence to read stays long enough to read")
    func toastDurations() {
        let store = makePanel()
        store.show(toast: "Copied", kind: .confirmation)
        #expect(store.toastLifeSeconds == ToastLife.floor)
        #expect(!store.toastWaitsForReader)

        let sentence = "More than one ask is open. Move to one with ↑ ↓ first, then answer it with the keyboard."
        store.show(toast: sentence, kind: .refusal)
        #expect(store.toastLifeSeconds == ToastLife.seconds(sentence, kind: .refusal))
        #expect(store.toastLifeSeconds > 5)
        #expect(store.toastWaitsForReader)

        store.show(toast: "Nothing was sent", actionTitle: "Open session") {}
        #expect(store.toastLifeSeconds >= ToastLife.actionFloor)
    }

    @Test("a toast stays while the pointer or focus is on it and a click puts it away")
    func toastHoldAndDismiss() {
        let store = makePanel()
        store.show(toast: "The agent already moved on. Open the session to see what it needs.", kind: .message)
        #expect(store.toast != nil)
        store.toastHold(true)
        #expect(store.toastHeld)
        #expect(store.toast != nil)
        store.toastHold(false)
        #expect(!store.toastHeld)
        #expect(store.toast != nil, "it lingers a moment after the pointer leaves")
        store.dismissToast()
        #expect(store.toast == nil)
    }

    // MARK: UX-3 one ask owns the chord, and only that card shows it

    private func ask(_ id: String, kind: String = "permission") -> SessionRow {
        SessionRow(session: CoreSession(id: id, provider: "claude", mode: "waiting", lifecycle: "active",
                                        ask: CoreAsk(session: id, kind: kind, summary: "Run a command", answerable: true,
                                                     replyable: kind == "input")),
                   pinnedAsk: nil)
    }

    @Test("with two asks open and none selected, no card owns the chord; selecting one makes it the only owner")
    func chordOwnerIsOneCard() {
        let rows = [ask("claude:one"), ask("claude:two")]
        for chord in [PanelStore.AskChord.approve, .deny] {
            #expect(PanelStore.chordOwner(chord, selectedID: nil, askRows: rows) == nil)
            #expect(PanelStore.chordOwner(chord, selectedID: "claude:two", askRows: rows) == "claude:two")
            let owners = rows.filter { PanelStore.chordOwner(chord, selectedID: "claude:two", askRows: rows) == $0.id }
            #expect(owners.map(\.id) == ["claude:two"])
        }
    }

    @Test("a lone ask owns the chord by default and a typed reply is never approved by it")
    func loneAskOwns() {
        let lone = [ask("claude:one")]
        #expect(PanelStore.chordOwner(.approve, selectedID: nil, askRows: lone) == "claude:one")
        let reply = [ask("claude:reply", kind: "input")]
        #expect(PanelStore.chordOwner(.approve, selectedID: nil, askRows: reply) == nil)
    }

    @Test("on the narrowest panel every stopped notice fits its room with the whole button")
    func panelNoticeFits() {
        let column = 320 - 2 * JRBarTokens.Space.md
        let button = NSHostingView(rootView: Button(MonitorWords.restartAction) {}.buttonStyle(.bordered).controlSize(.small))
        // The icon, its gap and the banner's own padding come off the column.
        #expect(button.fittingSize.width <= column - 2 * JRBarTokens.Space.md - 16 - JRBarTokens.Space.sm)
        let reasons = ["core closed the socket", "connection refused", "permission denied", "owned by uid 502",
                       "no hello", "timed out", "frame over the limit", "stopped", "something new"]
        var notices = reasons.map { MonitorWords.offlineNotice(.disconnected(reason: $0)) }
        notices.append(MonitorWords.offlineNotice(.connecting(attempt: 9)))
        notices.append(MonitorWords.offlineNotice(.idle, supervisor: .crashed(failures: 10)))
        notices.append(MonitorWords.offlineNotice(.idle, supervisor: .backingOff(failures: 4, delay: 30)))
        for notice in notices {
            let banner = ServiceStoppedBanner(notice: notice, stacked: true) {}.frame(width: column)
            let height = NSHostingView(rootView: banner).fittingSize.height
            #expect(height <= PanelComposition.offlineBannerHeight, "\(notice.title): \(notice.detail) needs \(height)")
        }
    }

    // MARK: UX-13 the ring says what it is

    @Test("the hold ring has words beside it and the same sentence for VoiceOver")
    func holdRingWords() {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let held = CoreAsk(session: "claude:one", kind: "permission", summary: "Run a command", answerable: true,
                           decision: CoreAskDecision(holdUntil: now.timeIntervalSince1970 + 40, always: false))
        #expect(AskHold.words(held, at: now) == "40s left")
        #expect(AskHold.help(held, at: now) == "JR-Bar is holding this ask for 40 more seconds. Then the agent's own prompt takes over.")
        let last = CoreAsk(session: "claude:one", kind: "permission", summary: "Run a command", answerable: true,
                           decision: CoreAskDecision(holdUntil: now.timeIntervalSince1970 + 0.4, always: false))
        #expect(AskHold.help(last, at: now)?.contains("1 more second.") == true)
        let free = CoreAsk(session: "claude:one", kind: "permission", summary: "Run a command", answerable: true)
        #expect(AskHold.words(free, at: now) == nil)
    }

    @Test("a quiet hold's countdown is redrawn by the panel's one-second clock")
    func holdCountdownTicks() {
        let now = Date(timeIntervalSince1970: 1_800_000_000)
        let held = CoreAsk(session: "claude:one", kind: "permission", summary: "Run a command", answerable: true,
                           decision: CoreAskDecision(holdUntil: now.timeIntervalSince1970 + 40, always: false))
        let store = makePanel()
        store.now = now
        let view = AskHoldReadout(ask: held, store: store, now: now)
        let redraws = Mutex(0)
        withObservationTracking {
            _ = view.body.body
        } onChange: {
            redraws.withLock { $0 += 1 }
        }
        store.now = now.addingTimeInterval(1)
        #expect(redraws.withLock { $0 } == 1)
    }

    // MARK: Which keys a card claims

    private func question(_ id: String) -> SessionRow {
        let choice = CoreAskChoice(question: "Which one?", options: ["Alpha", "Beta"])
        let decision = CoreAskDecision(holdUntil: Date().timeIntervalSince1970 + 600, always: false, choices: [choice])
        return SessionRow(session: CoreSession(id: id, provider: "claude", mode: "waiting", lifecycle: "active",
                                               ask: CoreAsk(session: id, kind: "input", summary: "Which one?",
                                                            answerable: true, decision: decision)),
                          pinnedAsk: nil)
    }

    @Test("a card only names the keys that would answer it, with mixed and several held questions")
    func hintsMatchTheKeys() {
        let mixed = [ask("claude:run"), question("claude:pick")]
        #expect(PanelStore.chordOwner(.approve, selectedID: nil, askRows: mixed) == "claude:run")
        #expect(PanelStore.chordOwner(.option(0), selectedID: nil, askRows: mixed) == "claude:pick")
        #expect(PanelStore.chordOwner(.deny, selectedID: nil, askRows: mixed) == nil)
        #expect(!AskKeyHints.verdict(ownsApprove: true, ownsDeny: false).contains("⌘D"))
        #expect(AskKeyHints.verdict(ownsApprove: true, ownsDeny: false).contains("⌘Return"))
        #expect(AskKeyHints.verdict(ownsApprove: false, ownsDeny: true).contains("⌘D"))

        let two = [question("claude:a"), question("claude:b")]
        #expect(PanelStore.chordOwner(.option(0), selectedID: nil, askRows: two) == nil)
        #expect(!AskKeyHints.option("Alpha", index: 0, owns: false).contains("⌘"))
        #expect(AskKeyHints.option("Alpha", index: 0, owns: true).contains("(⌘1)"))
        #expect(!AskKeyHints.choosing(ownsOption: false, ownsDeny: false).contains("⌘"))
        #expect(AskKeyHints.choosing(ownsOption: false, ownsDeny: true).contains("⌘D"))
    }

    private func panelWithAsks(_ ids: [String]) -> PanelStore {
        let asks = ids.map { CoreAsk(session: $0, kind: "permission", summary: "Run a command", answerable: true) }
        let sessions = zip(ids, asks).map { CoreSession(id: $0, provider: "claude", mode: "waiting", lifecycle: "active", ask: $1) }
        let core = WindowsRenderProofTests.liveCore(CoreState(sessions: sessions, asks: asks))
        let store = PanelStore(core: core, draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.tests"))!,
                               screenBarShown: false)
        store.screenHeight = 700
        return store
    }

    @Test("with several asks the heading says how to choose one")
    func askHeadingCue() {
        #expect(panelWithAsks(["claude:one"]).askKeyCue == nil)
        #expect(panelWithAsks(["claude:one", "claude:two"]).askKeyCue == "↑ ↓ to choose")
    }

    // MARK: A toast in its own row

    @Test("a message to read takes a row of its own and a brief confirmation does not")
    func readerToastHasItsOwnRow() {
        let store = panelWithAsks(["claude:one"])
        let bare = PanelComposition(store: store).totalHeight
        store.show(toast: "Copied", kind: .confirmation)
        #expect(PanelComposition(store: store).totalHeight == bare)
        store.show(toast: PanelStore.chordAmbiguousLine, kind: .refusal)
        #expect(PanelComposition(store: store).totalHeight > bare)
        store.dismissToast()
        #expect(PanelComposition(store: store).totalHeight == bare)
    }

    @Test("the row a message takes holds all of it at every panel width", arguments: [CGFloat(320), 360, 372])
    func toastRowFits(_ width: CGFloat) {
        let messages = [PanelStore.chordAmbiguousLine,
                        "The agent already moved on. Open the session to see what it needs.",
                        "That ask needs Accessibility to answer from here.",
                        "Clear failed: The background service did not answer in time. Try again."]
        for message in messages {
            for actionTitle in [nil, "Open Settings"] {
                let action = actionTitle.map { title in (title: title, run: {}) }
                let toast = ToastView(text: message, action: action, reduced: true, waitsForReader: true, bottomInset: 0)
                let needed = NSHostingView(rootView: toast.frame(width: width)).fittingSize.height
                let room = ToastView.rowHeight(message, actionTitle: actionTitle, width: 320)
                #expect(needed <= room, "\(message) needs \(needed), has \(room)")
            }
        }
    }

    @Test("a toast to read, with or without a button, can be dismissed where it is", arguments: [false, true])
    func toastDismissControl(_ hasAction: Bool) throws {
        var dismissed = 0
        let action: (title: String, run: () -> Void)? = hasAction ? (title: "Open Settings", run: {}) : nil
        let toast = ToastView(text: "That ask needs Accessibility to answer from here.", action: action,
                              reduced: true, waitsForReader: true, onDismiss: { dismissed += 1 })
        let host = NSHostingView(rootView: toast.frame(width: 320))
        host.frame.size = host.fittingSize
        host.layoutSubtreeIfNeeded()
        #expect(PolishRound2Tests.buttonLabels(host).contains("Dismiss message"))
        let button = PolishRound2Tests.element(host, labelled: "Dismiss message")
        _ = button?.perform(NSSelectorFromString("accessibilityPerformPress"))
        #expect(dismissed == 1)
    }
}
