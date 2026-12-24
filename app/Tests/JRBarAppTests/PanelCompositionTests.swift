import AppKit
import Carbon
import Foundation
import JRBarUI
import JRBarTestSupport
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

@Suite("Panel composition", .serialized, .renderProofAppearance, .hangGuard)
@MainActor
struct PanelCompositionTests {
    static let time: Double = 1_790_000_000

    @Test func usageRowsKeepTheirVerticalInsets() {
        let readings = [Self.usage(), Self.usage("codex", availability: "failing", action: "Sign in…"),
                        Self.usage("cursor", availability: "missing_recent")]
        for reading in readings {
            for width: CGFloat in [320, 372] {
                let row = UsageGaugeRow(provider: reading, name: ProviderPalette.displayName(for: reading.id),
                                        now: Self.time, style: .panel, windowNames: ["5h", "7d"],
                                        snapshotReceivedAt: Self.time, onAction: {},
                                        onRetry: reading.availability == "failing" ? {} : nil)
                let host = NSHostingView(rootView: row.frame(width: width).fixedSize(horizontal: false, vertical: true))
                #expect(host.fittingSize.height <= PanelComposition.usageHeight(reading))
            }
        }
    }

    /// With the monitor down every row is stale and adds its "Read … ago"
    /// line; the row's room must hold it at both widths, a sign-in row too.
    @Test func disconnectedUsageRowsStayInsideTheirRoom() {
        var signIn = Self.usage("kiro")
        signIn.state = "needs_sign_in"
        signIn.statusText = "Run kiro-cli login in Terminal, then Retry."
        signIn.action = "Retry"
        let readings = [Self.usage(), Self.usage("codex"), signIn,
                        Self.usage("pi", availability: "failing", action: "Sign in…")]
        for reading in readings {
            #expect(PanelComposition.usageHeight(reading, connected: false) == PanelComposition.usageHeight(reading))
            for width: CGFloat in [320, 372] {
                let row = UsageGaugeRow(provider: reading, name: ProviderPalette.displayName(for: reading.id),
                                        now: Self.time + 2460, connected: false, style: .panel, windowNames: ["5h", "7d"],
                                        snapshotReceivedAt: Self.time, suppressDisconnectedStatus: true,
                                        onAction: reading.action == nil ? nil : {})
                let host = NSHostingView(rootView: row.frame(width: width).fixedSize(horizontal: false, vertical: true))
                #expect(host.fittingSize.height <= PanelComposition.usageHeight(reading, connected: false),
                        "\(reading.id) at \(width) pt is \(host.fittingSize.height) pt tall")
            }
        }
        let store = Self.store(usage: [Self.usage()])
        store.core.handle(.disconnected(reason: "fixture"))
        let composition = PanelComposition(store: store)
        #expect(composition.totalHeight >= PanelComposition.usageHeight(Self.usage(), connected: false))
    }

    /// A long recovery sentence stays inside the row's room: the status
    /// keeps two lines and the rest lives in its tooltip.
    @Test func longRecoveryMessagesStayInsideTheirRoom() {
        let sentence = "The usage source is not available right now. Open the provider's app, sign in again, "
            + "check that usage is turned on for this account, then come back and try once more."
        var failing = Self.usage("factory", availability: "failing", action: "Add Factory API key")
        failing.statusText = sentence
        var signIn = Self.usage("kiro")
        signIn.state = "needs_sign_in"
        signIn.statusText = sentence
        signIn.action = "Sign in to Kiro CLI"
        for reading in [failing, signIn] {
            for connected in [true, false] {
                for width: CGFloat in [320, 372] {
                    let row = UsageGaugeRow(provider: reading, name: ProviderPalette.displayName(for: reading.id),
                                            now: Self.time + 2460, connected: connected, style: .panel,
                                            windowNames: ["5h", "7d"], snapshotReceivedAt: Self.time,
                                            suppressDisconnectedStatus: !connected, onAction: {})
                    let host = NSHostingView(rootView: row.frame(width: width).fixedSize(horizontal: false, vertical: true))
                    let room = PanelComposition.usageHeight(reading, connected: connected)
                    #expect(host.fittingSize.height <= room,
                            "\(reading.id) connected=\(connected) at \(width) pt is \(host.fittingSize.height) pt, room \(room)")
                }
            }
        }
    }

    @Test func theDisconnectedBannerUsesTheSharedMonitorWords() {
        let store = Self.store()
        store.core.handle(.disconnected(reason: "core closed the socket"))
        #expect(store.connectionTitle == MonitorWords.notConnected)
        #expect(store.connectionDescription == "The background service closed the connection.")
        store.core.handle(.disconnected(reason: "connect: Connection refused"))
        #expect(store.connectionDescription == "The background service is not running.")
        store.supervisorState = .backingOff(failures: 2, delay: 2.4)
        #expect(store.connectionTitle == MonitorWords.reconnecting)
        #expect(store.connectionDescription == "The background service stopped. A restart is scheduled.")
        store.supervisorState = .crashed(failures: 10)
        #expect(store.coreCrashDetail == "The background service crashed 10 times.")
        #expect(ConnectionDot.spokenLabel(.fileFeeds) == MonitorWords.unavailable)
    }

    @Test func supervisedStartupKeepsLastKnownCounts() {
        let store = Self.store()
        let latest = Data(#"{"agents":{"lifecycle_counts":{"waiting":1,"active":2}}}"#.utf8)
        let fallback = AgentMonitorFeed.reduce(latest, now: store.now, fileModifiedAt: store.now)
        store.fallbackState = fallback.state
        store.fallbackDetail = fallback.detail
        store.core.handle(.disconnected(reason: "connect: Connection refused"))
        store.supervisorState = .running(pid: 123)

        #expect(store.connectionTitle == MonitorWords.starting)
        #expect(store.connectionDescription == "Waiting for the first update.")
        #expect(store.headerWord == "Needs you")
        #expect(store.titleDetail == "1 needs you · 2 working")
        #expect(store.screenBarFocus.word == "Needs you")

        store.core.handle(.connected)
        store.core.apply(.state(CoreState()))
        #expect(store.isLive)
        #expect(store.connectionTitle == MonitorWords.connected)
    }

    static func session(_ id: String, provider: String = "claude", mode: String = "working",
                        since: Double = time - 120, group: String? = nil, worker: Bool = false,
                        unlinked: Bool = false, workers: Int = 0, ask: CoreAsk? = nil) -> CoreSession {
        CoreSession(id: id, provider: provider, kind: worker ? "worker" : "session",
                    label: worker ? "Review tests" : "Sample project", cwd: "/tmp/sample/project",
                    mode: mode, lifecycle: mode == "done" ? "completed" : nil, since: since, ask: ask, workers: workers, groupId: group, unlinkedWorker: unlinked)
    }

    static func store(_ sessions: [CoreSession] = [], groups: [CoreAgentGroup] = [],
                      asks: [CoreAsk] = [], usage: [CoreProviderUsage] = []) -> PanelStore {
        let core = CoreModel(socketPath: "/tmp/jrbar-u2-unused.sock")
        core.handle(.connected)
        let aggregate = CoreAggregate(mode: "working", needsYou: asks.count,
                                      active: sessions.filter { $0.mode == "working" }.count,
                                      ready: sessions.filter { $0.mode == "done" }.count)
        core.apply(.state(CoreState(now: time, aggregate: aggregate, sessions: sessions, asks: asks,
                                   usage: CoreUsage(providers: usage), agentGroups: groups)))
        let store = PanelStore(core: core, draftsDefaults: ScratchDefaults.open(ScratchDefaults.suiteName("u2")), screenBarShown: false)
        store.now = Date(timeIntervalSince1970: time)
        store.isOpen = true
        store.reduceMotion = true
        store.screenHeight = 1000
        return store
    }

    static func group(_ members: [String], root: String = "claude:root") -> CoreAgentGroup {
        CoreAgentGroup(id: "group", rootWorkKey: root, rootProvider: "claude", members: members, lineageEvidence: [])
    }

    static func usage(_ id: String = "claude", availability: String = "available", action: String? = nil,
                      actionKind: String? = nil, elapsed: Bool = false) -> CoreProviderUsage {
        var usage = CoreProviderUsage(id: id, windows: [
            CoreUsageWindow(name: "5h", usedPct: 42, resetsAt: time + (elapsed ? -60 : 2400)),
            CoreUsageWindow(name: "7d", usedPct: 18, resetsAt: time + 86_400),
        ], state: "ready", action: action)
        usage.availability = availability
        usage.lastGoodAgeSeconds = 2460
        usage.actionKind = actionKind
        switch availability {
        case "failing": usage.statusText = "Sign-in rejected"
        case "source_idle": usage.statusText = "Quota service is not running"
        case "not_found", "missing_recent": usage.statusText = "Not found on this Mac"
        default: break
        }
        return usage
    }

    @Test func publishedMembershipGroupsAcrossProvidersAndAsksStayIndividual() {
        let ask = CoreAsk(session: "codex:child", summary: "Run the sample tests?", answerable: true)
        let sessions = [Self.session("claude:root", group: "group", workers: 2),
                        Self.session("pi:child", provider: "pi", group: "group", worker: true),
                        Self.session("codex:child", provider: "codex", mode: "waiting", group: "group", worker: true, ask: ask),
                        Self.session("factory:unlinked", provider: "factory", worker: true, unlinked: true)]
        let store = Self.store(sessions, groups: [Self.group(Array(sessions.prefix(3)).map(\.id))], asks: [ask])
        #expect(store.panelAgents.count == 2)
        #expect(store.panelAgents.first { $0.id == "claude:root" }?.members.map(\.id) == ["pi:child"])
        #expect(store.panelAgents.first { $0.id == "claude:root" }?.subAgentLine == "2 sub-agents · 1 needs you · 1 working")
        #expect(store.visibleAskRows.map(\.id) == ["codex:child"])
        #expect(store.panelAgents.first { $0.id == "factory:unlinked" }?.unlinked == true)
        #expect(store.panelSelectableRows.map(\.id) == ["codex:child", "claude:root", "factory:unlinked"])
        store.expandedAgentGroups.insert("claude:root")
        #expect(store.panelSelectableRows.map(\.id).contains("pi:child"))
    }

    @Test func aSharedFolderDoesNotCreateAGroup() {
        let store = Self.store([Self.session("claude:a"), Self.session("codex:b", provider: "codex")])
        #expect(store.panelAgents.count == 2)
        #expect(store.panelAgents.allSatisfy { $0.members.isEmpty })
    }

    @Test func completionsFoldAtTenMinutesAndKeepWorkingMembersVisible() {
        let root = Self.session("claude:root", mode: "done", since: Self.time - 599)
        let store = Self.store([root])
        #expect(store.currentPanelAgents.count == 1)
        store.now = store.now.addingTimeInterval(1)
        #expect(store.currentPanelAgents.isEmpty)
        #expect(store.earlierPanelAgents.count == 1)
        #expect(store.panelSelectableRows.isEmpty)
        store.earlierExpanded = true
        #expect(store.panelSelectableRows.map(\.id) == [root.id])
        let grouped = Self.store([Self.session("claude:root", mode: "done", since: Self.time - 700, group: "group"),
                                  Self.session("codex:child", provider: "codex", group: "group", worker: true)],
                                 groups: [Self.group(["claude:root", "codex:child"])])
        #expect(grouped.currentPanelAgents.count == 1)
        #expect(grouped.panelHasRunningAgents)
    }

    @Test func quotaStatesStayVisibleAndExpiredWindowsHaveNoCurrentPercent() {
        let readings = [Self.usage(), Self.usage("antigravity", availability: "source_idle", action: "Open", actionKind: "open_app"),
                        Self.usage("codex", availability: "failing", action: "Sign In…"),
                        Self.usage("pi", elapsed: true), Self.usage("cursor", availability: "missing_recent"),
                        Self.usage("kiro", availability: "not_found", action: "Hide", actionKind: "hide"),
                        Self.usage("grok", availability: "absent")]
        let store = Self.store(usage: readings)
        #expect(store.panelUsage.count == 6)
        #expect(store.panelWindowNames == ["5h", "7d"])
        let reading = UsageGaugeReading(window: readings[3].windows[0], provider: readings[3], now: Self.time)
        #expect(reading.elapsed && reading.percentUsed == nil)
        #expect(!store.panelHasRunningAgents)
        let composition = PanelComposition(store: store)
        #expect(composition.usageLimit >= 1 && composition.usageLimit <= 4)
        #expect(store.panelUsage.count > composition.usageLimit)
    }

    @Test func aShortScreenKeepsWholeUsageRowsAndTheFooter() {
        let asks = (0..<6).map { CoreAsk(session: "claude:ask:\($0)", summary: "Sample request", answerable: true, request: "request-\($0)") }
        let sessions = (0..<8).map { Self.session("codex:session:\($0)", provider: "codex") }
        let readings = ["claude", "codex", "pi", "cursor", "antigravity", "grok"].map { Self.usage($0) }
        let store = Self.store(sessions, asks: asks, usage: readings)
        store.screenHeight = 600
        let composition = PanelComposition(store: store)
        #expect(composition.totalHeight <= 588)
        #expect(composition.usageLimit >= 1)
        #expect(composition.asksHeight >= CGFloat(PanelLayout.askRowHeight))
        #expect(composition.agentsHeight >= PanelComposition.rowHeight)
        #expect(composition.asksHeight.truncatingRemainder(dividingBy: CGFloat(PanelLayout.askRowHeight)) == 0)
    }

    @Test func anExpandedFirstAskKeepsItsWholeCardAndTheFooterOnAShortScreen() {
        let ask = CoreAsk(session: "claude:expanded-short", summary: "Sample request", answerable: true,
                          request: "expanded-short-test", detail: CoreAskDetail(command: "make test"))
        let store = Self.store(asks: [ask], usage: [Self.usage(), Self.usage("codex")])
        store.screenHeight = 600
        AskExpansion.shared.toggle(ask)
        defer { AskExpansion.shared.collapse(ask) }
        let composition = PanelComposition(store: store)
        #expect(composition.totalHeight <= 588)
        #expect(composition.askDetailHeight >= 24)
        #expect(composition.asksHeight > CGFloat(PanelLayout.askRowHeight))
        #expect(composition.asksHeight <= CGFloat(PanelLayout.askRowHeight) + composition.askDetailHeight)
    }

    @Test func editsSaveTheSharedOrderAndPanelVisibilityLeavesTrackOn() async throws {
        let store = Self.store(usage: [Self.usage(), Self.usage("codex")])
        let fixtures = ProviderListStoreTests()
        store.providerList.readRows = { try [fixtures.row(), fixtures.row("codex")] }
        await store.providerList.refresh()
        store.providerList.writePresentation = { fixtures.reply($0) }
        store.providerList.writePanel = { row, visible in
            var saved = row
            saved.options["panel_hidden"] = visible ? "false" : "true"
            return saved
        }
        await store.movePanelProvider("codex", before: "claude")
        #expect(store.panelUsage.map(\.id) == ["codex", "claude"])
        #expect(store.providerList.preferences.order == ["codex", "claude"])
        let row = try #require(store.providerList.providers.first { $0.id == "codex" })
        try await store.providerList.setPanelVisible(row, false)
        #expect(store.panelUsage.map(\.id) == ["claude"])
        #expect(store.providerList.isTracked("codex"))
        #expect(store.providerList.showsInMenuBar("codex"))
    }

    @Test func hideSnapshotWinsOverAnOlderProviderListRow() async throws {
        var reading = Self.usage("kiro", availability: "not_found", action: "Hide", actionKind: "hide")
        let store = Self.store(usage: [reading])
        let fixtures = ProviderListStoreTests()
        store.providerList.readRows = { try [fixtures.row("kiro")] }
        await store.providerList.refresh()
        #expect(store.panelUsage.map(\.id) == ["kiro"])
        reading.panelVisible = false
        store.core.apply(.state(CoreState(generation: 2, usage: CoreUsage(providers: [reading]))))
        #expect(store.providerList.showsInPanel(store.providerList.providers[0]))
        #expect(store.panelUsage.isEmpty)
        #expect(store.providerList.isTracked("kiro"))
    }

    @Test func retryUsesTheProviderScopeAcceptedByTheDaemon() async throws {
        let store = Self.store()
        let requests = TestEvents<[String]>()
        store.requestUsageRefresh = { providers in
            requests.send(providers)
            return CoreReply(id: "retry", ok: true)
        }
        var reading = Self.usage("codex", availability: "failing", action: "Retry")
        reading.instance = "sample-account"
        store.panelUsageAction(reading)
        let requested = try await requests.next()
        #expect(requested == ["codex"])
    }

    @Test func disconnectedPanelKeepsItsLastGoodUsage() {
        let store = Self.store(usage: [Self.usage()])
        store.core.handle(.disconnected(reason: "fixture"))
        #expect(store.panelUsage.map(\.id) == ["claude"])
        #expect(!store.isLive)
        let usage = store.panelUsage[0]
        let reading = UsageGaugeReading(window: usage.windows[0], provider: usage, now: Self.time, connected: false)
        #expect(reading.stale && reading.percentUsed == 42)
    }

    @Test func footerFitsTheNarrowPanel() {
        let store = Self.store()
        let width = NSHostingView(rootView: PanelActionsFooter(store: store)).fittingSize.width
        #expect(width <= 320)
    }

    @Test func shortcutsUseTheExistingRegistryAndReportConflicts() async throws {
        #expect(PanelHotkey.panelDefault.displayString == "⌥⌘J")
        #expect(PanelHotkey.studioDefault.displayString == "⌥⌘L")
        #expect(PanelHotkey.panelDefault.problem == nil && PanelHotkey.studioDefault.problem == nil)
        let recorder = HotkeyCenterTests.Recorder()
        let center = HotkeyCenter(registrar: recorder)
        let hotkey = PanelHotkey(id: PanelHotkey.studioID, title: "Open Studio", defaultChord: PanelHotkey.studioDefault, center: center)
        hotkey.chordSource = { PanelHotkey.studioDefault }
        var opens = 0
        hotkey.onPress = { opens += 1 }
        hotkey.setEnabled(true)
        let registration = try #require(recorder.registered.first)
        recorder.onHotKey?(registration.id)
        await drainMainQueue()
        #expect(opens == 1)
        hotkey.unregister()
        center.register("occupied", title: "Other action", chord: PanelHotkey.studioDefault) {}
        hotkey.setEnabled(true)
        #expect(hotkey.registrationFailed)
        #expect(center.owner(of: PanelHotkey.studioDefault)?.id == "occupied")
    }

    @Test func keyboardExpandsGroupsAndReachesEarlierWithMotionAllowed() {
        let root = Self.session("claude:root", group: "group", workers: 1)
        let child = Self.session("codex:child", provider: "codex", group: "group", worker: true)
        let earlier = Self.session("claude:old", mode: "done", since: Self.time - 700)
        let store = Self.store([root, child, earlier], groups: [Self.group([root.id, child.id])])
        store.reduceMotion = false
        store.moveSelection(by: 1)
        #expect(store.selectedID == root.id)
        #expect(store.handleDisclosureKey(124))
        #expect(store.expandedAgentGroups.contains(root.id))
        store.moveSelection(by: 1)
        #expect(store.selectedID == child.id)
        store.moveSelection(by: 1)
        #expect(store.selectedID == PanelStore.earlierSelectionID)
        #expect(store.handleDisclosureKey(124))
        store.moveSelection(by: 1)
        #expect(store.selectedID == earlier.id)
        store.moveSelection(by: -1)
        #expect(store.handleDisclosureKey(123))
        #expect(!store.earlierExpanded)
        store.selectedID = root.id
        #expect(store.handleDisclosureKey(123))
        #expect(!store.expandedAgentGroups.contains(root.id))
    }

    @Test func aMissingRootAndAnUnpublishedGroupKeepWorkersClickable() {
        let child = Self.session("codex:child", provider: "codex", group: "group", worker: true)
        let plain = Self.session("claude:plain", worker: true)
        let store = Self.store([child, plain], groups: [Self.group(["claude:missing", child.id])])
        #expect(Set(store.panelAgents.map(\.id)) == Set([child.id, plain.id]))
        #expect(store.panelAgents.allSatisfy { $0.members.isEmpty })
        #expect(store.panelSelectableRows.count == 2)
    }

    @Test func groupsUseThePublishedLiveWorkerCount() throws {
        let root = Self.session("claude:root", group: "group", workers: 1)
        let child = Self.session("codex:done", provider: "codex", mode: "done", group: "group", worker: true)
        let store = Self.store([root, child], groups: [Self.group([root.id, child.id, "codex:gone"])])
        let group = try #require(store.panelAgents.first)
        #expect(group.workerCount == 1)
        #expect(group.members.map(\.id) == [child.id], "the parent is the row above, not a child of itself")
    }

    @Test func aFinishedGroupCountsTheWorkersItLists() throws {
        let root = Self.session("claude:root", group: "group", workers: 0)
        let done = (0..<3).map { Self.session("codex:done-\($0)", provider: "codex", mode: "done", group: "group", worker: true) }
        let store = Self.store([root] + done, groups: [Self.group([root.id] + done.map(\.id))])
        let group = try #require(store.panelAgents.first)
        #expect(group.subAgentLine == "3 sub-agents", "never a zero above three listed ones")
        #expect(group.otherProviders == ["codex"])
        let live = Self.session("codex:live", provider: "codex", group: "group", worker: true)
        let failed = Self.session("codex:failed", provider: "codex", mode: "failed", group: "group", worker: true)
        let mixedRoot = Self.session("claude:root", group: "group", workers: 1)
        let mixed = Self.store([mixedRoot, live, failed] + done,
                               groups: [Self.group([mixedRoot.id, live.id, failed.id] + done.map(\.id))])
        let summary = try #require(mixed.panelAgents.first)
        #expect(summary.subAgentLine == "5 sub-agents · 1 working · 1 failed")
        let same = Self.session("claude:child", group: "group", worker: true)
        let one = Self.store([mixedRoot, same], groups: [Self.group([mixedRoot.id, same.id])])
        #expect(one.panelAgents.first?.subAgentLine == "1 sub-agent · 1 working")
        #expect(one.panelAgents.first?.otherProviders == [], "no second copy of the parent's logo")
    }

    @Test func theAgentsViewportEndsAfterAWholeRow() {
        let root = Self.session("claude:root", group: "group", workers: 7)
        let members = (0..<7).map { Self.session("codex:member-\($0)", provider: "codex", group: "group", worker: true) }
        let others = (0..<2).map { Self.session("pi:other-\($0)", provider: "pi") }
        let store = Self.store([root] + members + others, groups: [Self.group([root.id] + members.map(\.id))])
        store.expandedAgentGroups.insert(root.id)
        let composition = PanelComposition(store: store)
        let rows = PanelComposition.agentRowHeights(store: store, earlier: 0)
        var sums: Set<CGFloat> = [0]
        var running: CGFloat = 0
        for row in rows { running += row; sums.insert(running) }
        #expect(sums.contains(composition.agentsHeight), "\(composition.agentsHeight) cuts a row")
        #expect(composition.agentsHeight <= PanelComposition.rowHeight * 5)
    }

    @Test func anOpenCommandAndManyAgentsLeaveBothUsageRowsInView() {
        let command = "swift build --build-tests -c release --product Sample && ./scripts/sample-report.sh --keep-logs"
        let ask = CoreAsk(session: "claude:s0", summary: "Run a command", answerable: true, request: "both-usage-rows",
                          detail: CoreAskDetail(command: command))
        let sessions = (0..<20).map { Self.session("codex:s\($0)", provider: "codex") }
        let store = Self.store(sessions, asks: [ask], usage: [Self.usage(), Self.usage("codex")])
        store.screenHeight = 800
        AskExpansion.shared.toggle(ask)
        defer { AskExpansion.shared.collapse(ask) }
        let composition = PanelComposition(store: store)
        #expect(composition.usageLimit == 2)
        #expect(composition.agentsHeight >= PanelComposition.rowHeight)
        #expect(composition.agentsMoreHeight > 0)
        #expect(composition.totalHeight <= CGFloat(store.screenHeight) * 0.85)
    }

    @Test func aLongListSaysHowManyAgentsAreOutOfView() {
        let sessions = (0..<20).map { Self.session("codex:s\($0)", provider: "codex", mode: $0 < 12 ? "working" : "idle") }
        let store = Self.store(sessions, usage: [Self.usage(), Self.usage("codex")])
        let composition = PanelComposition(store: store)
        #expect(composition.agentsHeight == PanelComposition.rowHeight * 5)
        #expect(PanelComposition.moreText(composition.agentsBelow) == "15 more · 7 working")

        store.agentsGrown = true
        let grown = PanelComposition(store: store)
        #expect(grown.agentsHeight > composition.agentsHeight)
        #expect(grown.agentsMoreHeight > 0, "the way back stays")
        #expect(grown.usageLimit == composition.usageLimit, "no usage row makes room for it")
        #expect(grown.totalHeight <= CGFloat(store.screenHeight))
        #expect(CGFloat(20 - grown.agentsBelow.count) * PanelComposition.rowHeight == grown.agentsHeight)

        for _ in 0..<20 { store.moveSelection(by: 1) }
        #expect(store.selectedID == store.panelAgents.last?.id, "the arrow keys reach the last one")
        store.panelDidClose()
        #expect(!store.agentsGrown)
    }

    @Test func aListThatFitsHasNothingMoreToSay() {
        for count in [0, 1, 5] {
            let store = Self.store((0..<count).map { Self.session("codex:s\($0)", provider: "codex") }, usage: [Self.usage()])
            let composition = PanelComposition(store: store)
            #expect(composition.agentsMoreHeight == 0)
            #expect(composition.agentsBelow.isEmpty)
            store.agentsGrown = true
            #expect(PanelComposition(store: store).totalHeight == composition.totalHeight)
        }
    }

    @Test func anEmptyPanelWithNoHooksPointsAtProviders() {
        let store = Self.store()
        #expect(store.hooksConnected)
        store.core.apply(.state(CoreState(generation: 2, health: .object(["hooks": .object(["claude": .string("missing"), "codex": .string("missing")])]))))
        #expect(!store.hooksConnected)
        store.core.apply(.state(CoreState(generation: 3, health: .object(["hooks": .object(["claude": .string("ok"), "codex": .string("missing")])]))))
        #expect(store.hooksConnected)
    }

    @Test func theUsageHeaderSaysWhenItLastReadAndRefreshesEveryone() async throws {
        let store = Self.store()
        #expect(store.usageUpdatedText == nil)
        store.core.apply(.state(CoreState(generation: 2, usage: CoreUsage(refreshedAt: Self.time - 150, providers: [Self.usage()]))))
        #expect(store.usageUpdatedText == nil)
        store.core.apply(.state(CoreState(generation: 3, usage: CoreUsage(refreshedAt: Self.time - 10, providers: [Self.usage()]))))
        #expect(store.usageUpdatedText == nil)
        let requests = TestEvents<[String]>()
        store.requestUsageRefresh = { providers in
            requests.send(providers)
            return CoreReply(id: "refresh", ok: true)
        }
        store.refreshAllUsage()
        let requested = try await requests.next()
        #expect(requested.isEmpty)
        store.core.handle(.disconnected(reason: "fixture"))
        #expect(store.usageUpdatedText == nil)
    }

    @Test func findTrimsTheSameQueryForAgentsAndAsks() {
        let ask = CoreAsk(session: "codex:ask", summary: "Sample request", answerable: true)
        let store = Self.store([Self.session("claude:root")], asks: [ask])
        store.find("  sample  ")
        #expect(store.visibleAskRows.count == 1)
        #expect(store.panelAgents.count == 1)
        #expect(store.findSummary == "“sample” · 2 of 2")
    }

    @Test func anAskingLeadCountsOnceInFindResults() {
        let ask = CoreAsk(session: "claude:root", summary: "Sample request", answerable: true)
        let root = Self.session("claude:root", mode: "waiting", group: "group", workers: 1, ask: ask)
        let child = Self.session("codex:child", provider: "codex", group: "group", worker: true)
        let store = Self.store([root, child], groups: [Self.group([root.id, child.id])], asks: [ask])
        store.find(" sample ")
        #expect(store.findSummary == "“sample” · 2 of 2")
        #expect(Set(store.panelSelectionIDs).count == store.panelSelectionIDs.count)
        store.find("request")
        #expect(store.findSummary == "“request” · 1 of 2")
    }

    @Test func movingInBothDirectionsKeepsProvidersOutsideThePanelOrder() async throws {
        let store = Self.store(usage: [Self.usage(), Self.usage("codex"), Self.usage("kiro", availability: "absent")])
        let fixtures = ProviderListStoreTests()
        store.providerList.readRows = { try [fixtures.row(), fixtures.row("codex"), fixtures.row("kiro")] }
        store.providerList.writePresentation = { fixtures.reply($0) }
        await store.providerList.refresh()
        let row = try #require(store.panelEditProviders.first { $0.id == "claude" })
        await store.shiftPanelProvider(row, by: 1)
        #expect(store.providerList.preferences.order == ["codex", "claude", "kiro"])
        await store.shiftPanelProvider(row, by: -1)
        #expect(store.providerList.preferences.order == ["claude", "codex", "kiro"])
    }

    @Test func editCapacityUsesWholeFortyFourPointRows() async throws {
        let store = Self.store()
        let fixtures = ProviderListStoreTests()
        store.providerList.readRows = { try [fixtures.row(), fixtures.row("codex"), fixtures.row("pi"), fixtures.row("kiro")] }
        await store.providerList.refresh()
        store.editingProviders = true
        store.screenHeight = 600
        let composition = PanelComposition(store: store)
        #expect(composition.usageLimit == 4)
        #expect(composition.totalHeight <= 588)
    }

    @Test func headerNamesEveryStateBesideTheAgentsTitle() {
        let store = Self.store()
        store.core.apply(.state(CoreState(generation: 2, aggregate: CoreAggregate(needsYou: 1, active: 2, ready: 1))))
        #expect(store.headerCounts == "2 working · 1 needs you · 1 done")
    }

    @Test func sectionOrderIsFixedForEveryEmptySectionCombination() {
        for hasAsk in [false, true] {
            for hasAgent in [false, true] {
                for hasUsage in [false, true] {
                    let asks = hasAsk ? [CoreAsk(session: "claude:ask", summary: "Sample request", answerable: true)] : []
                    let store = Self.store(hasAgent ? [Self.session("claude:root")] : [],
                                           asks: asks, usage: hasUsage ? [Self.usage()] : [])
                    #expect(PanelComposition.sectionOrder == ["Needs you", "Agents", "Usage"])
                    let composition = PanelComposition(store: store)
                    #expect((composition.asksHeight > 0) == hasAsk)
                    #expect((composition.agentsHeight > 0) == hasAgent)
                    #expect(composition.totalHeight <= CGFloat(store.screenHeight))
                }
            }
        }
    }

    @Test func anEmptyPanelIsItsTitleUsageAndFooter() {
        let store = Self.store()
        let composition = PanelComposition(store: store)
        #expect(store.titleDetail == "No agents running")
        #expect(!composition.showsAgentHeading)
        #expect(composition.totalHeight == PanelComposition.rowHeight + PanelComposition.footerHeight + PanelComposition.sectionHeight + 3)
    }

    @Test func aStoppedServiceIsOneCardOverTheLastUsage() {
        let store = Self.store([Self.session("claude:root")])
        store.core.handle(.disconnected(reason: "connect: Connection refused"))
        let notice = store.offlineNotice
        #expect(notice?.title == "JR-Bar has stopped watching")
        #expect(notice?.detail == "Your agents are still running.")
        #expect(notice?.actionTitle == "Start again")
        #expect(store.titleDetail == nil)
        #expect(PanelComposition(store: store).totalHeight == PanelComposition.rowHeight + PanelComposition.offlineBannerHeight
            + PanelComposition.footerHeight + PanelComposition.sectionHeight + 3)
        store.supervisorState = .externalDaemon
        #expect(store.offlineNotice?.detail == MonitorWords.externalDaemon, "starting again cannot fix this one")
    }

    @Test func aSearchWithNoMatchStillSaysSo() {
        let store = Self.store([Self.session("claude:root")])
        store.find("no such agent")
        #expect(store.showsEmptyAgentsLine)
        #expect(PanelComposition(store: store).agentsHeight == PanelComposition.sectionHeight)
    }

    @Test func quietUntilTomorrowDoesNotEndThisMorning() {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(secondsFromGMT: 0)!
        let now = calendar.date(from: DateComponents(year: 2026, month: 11, day: 29, hour: 6))!
        #expect(PanelStore.secondsUntilTomorrowMorning(from: now, calendar: calendar) == 26 * 3600)
    }

    @Test func motionUsesApprovedDurations() {
        #expect(PanelMotion.unfoldDuration == 0.14)
        #expect(PanelMotion.reducedDuration == 0.08)
        #expect(PanelMotion.contents(reduced: true) == nil)
    }
}
