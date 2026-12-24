import AppKit
import Foundation
import JRBarTestSupport
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// Render proofs for the screens a person sees every day: the Agents window
/// and the panel, with no agents, one, five and twenty, long names, one ask
/// and two. Off by default, like the other proofs (`JRBAR_RENDER_PROOF=1`).
@Suite("Everyday render proof", .serialized, .renderProofAppearance, .hangGuard)
@MainActor
struct EverydayRenderProofTests {
    typealias Proof = WindowsRenderProofTests
    /// The Agents window reads the real clock for holds and links, so its
    /// scenes run on it; the panel's keep the proofs' fixed one.
    @TaskLocal static var realTime: Date?
    static var clock: Date { realTime ?? Proof.now }
    static var t: Double { clock.timeIntervalSince1970 }

    // MARK: Fixtures

    static let names = [
        "Parser tests", "Weather dashboard", "Move the billing screens to the new design system and keep the old links working",
        "Docs refresh", "Flaky CI", "Release notes", "Search index", "Map tiles", "Login copy", "Image cache",
        "Garden planner", "Unit prices", "Export to CSV", "Keyboard shortcuts", "Dark mode fixes", "Upload retries",
        "Calendar sync", "Onboarding email", "Invoice PDF", "Accessibility pass",
    ]
    static let tools = ["Bash", "Edit", "Read", "Grep"]
    static let providers = ["claude", "codex", "claude", "cursor", "devin"]

    static func commandAsk(_ id: String) -> CoreAsk {
        CoreAsk(session: id, kind: "permission", openedAt: t - 74, summary: "Run a command", answerable: true,
                request: "request-\(id)", decision: CoreAskDecision(holdUntil: t + 400, always: true),
                preview: "rm -rf build && swift build --build-tests -c release --product Parser …", risk: "destructive",
                detail: CoreAskDetail(command: "rm -rf build && swift build --build-tests -c release --product ParserTests"
                    + " && ./scripts/publish-report.sh --target staging --keep-logs"))
    }

    static func questionAsk(_ id: String) -> CoreAsk {
        CoreAsk(session: id, kind: "question", openedAt: t - 21, summary: "Which branch should this start from?",
                answerable: true, request: "request-\(id)",
                decision: CoreAskDecision(holdUntil: t + 400, choices: [
                    CoreAskChoice(question: "Which branch?", options: ["main", "release/2.1"]),
                ]))
    }

    /// `count` agents: the first `asks` wait for an answer, then one failed,
    /// one finished and one silent when there is room, and the rest work.
    static func sessions(_ count: Int, asks: Int) -> [CoreSession] {
        (0..<count).map { index in
            let id = "\(providers[index % providers.count]):s\(index)"
            let ask = index < asks ? (index == 0 ? commandAsk(id) : questionAsk(id)) : nil
            var mode = ask == nil ? "working" : "waiting"
            if count >= 5, index == count - 1 { mode = "done" }
            if count >= 5, index == count - 2 { mode = "failed" }
            let silent = count >= 5 && index == count - 3
            return CoreSession(id: id, provider: providers[index % providers.count], label: names[index % names.count],
                               cwd: "/Users/me/src/\(["parser", "weather", "billing", "docs"][index % 4])", mode: mode,
                               since: ask?.openedAt ?? t - (silent ? 1500 : Double(40 + index * 47)),
                               origin: CoreOrigin(label: "Terminal"), ask: ask,
                               event: mode == "working" ? "PreToolUse" : nil,
                               tool: mode == "working" && !silent ? tools[index % tools.count] : nil, quiet: silent)
        }
    }

    static func state(_ sessions: [CoreSession], usage: CoreUsage? = nil, groups: [CoreAgentGroup] = [],
                      devices: [CoreDevice] = Proof.devices) -> CoreState {
        let asks = sessions.compactMap(\.ask)
        let words = sessions.map(SessionActivity.reduce)
        func count(_ activity: SessionActivity) -> Int { words.filter { $0 == activity }.count }
        let aggregate = CoreAggregate(mode: asks.isEmpty ? (count(.working) > 0 ? "working" : "idle") : "waiting",
                                      needsYou: asks.count, active: count(.working), ready: count(.done), failed: count(.failed))
        return CoreState(now: t, aggregate: aggregate, sessions: sessions, asks: asks, devices: devices,
                         usage: usage ?? Proof.usage(heavy: false), agentGroups: groups)
    }

    static func usageReadings(_ sessions: [CoreSession]) -> [String: SessionUsage] {
        Dictionary(uniqueKeysWithValues: sessions.enumerated().map { index, session in
            (session.id, SessionUsage(provider: session.provider,
                                      model: session.provider == "claude" ? "claude-opus-4-5" : "gpt-5.6-sol",
                                      tokens: SessionUsageTokens(input: 210_000 + index * 9_000,
                                                                 cachedInput: 1_540_000, output: 41_000),
                                      turns: 42, estimatedCostUSD: 2.87 + Double(index) / 3,
                                      contextTokens: 132_000, contextWindow: 258_000, contextWindowSource: "reported"))
        })
    }

    // MARK: The Agents window

    /// The whole window, frame and toolbar included, off every screen.
    static func writeWindow(_ name: String, sessions: [CoreSession], width: CGFloat = 960, height: CGFloat = 540,
                            preset: OverviewPreset = .all, usage: CoreUsage? = nil, devices: [CoreDevice] = Proof.devices,
                            then: (OverviewStore) -> Void = { _ in }) async throws {
        try FileManager.default.createDirectory(at: Proof.directory, withIntermediateDirectories: true)
        for dark in [false, true] {
            let core = Proof.liveCore(state(sessions, usage: usage, devices: devices))
            core.apply(.hello(CoreHello(coreVersion: "1.0.0")))
            let store = OverviewStore(core: core, localName: "Studio Mac")
            store.sessionUsage.apply(SessionUsageDocument(sessions: usageReadings(sessions)), asked: sessions.map(\.id))
            store.gitResolver = { _ in nil }
            let rows = sessions.map { session in
                let activity = SessionActivity.reduce(session)
                let outcome = activity == .failed ? "failed" : (activity == .done ? "succeeded" : nil)
                return CoreRosterEntry(session: session, pinned: session.ask != nil, visibility: "live",
                                       axes: CoreSessionAxes(outcome: outcome, review: "unreviewed", freshness: "live"))
            }
            let encoded = try JSONEncoder().encode(rows.map(\.session))
            var objects = try #require(JSONSerialization.jsonObject(with: encoded) as? [[String: Any]])
            for index in objects.indices {
                objects[index]["pinned"] = rows[index].pinned
                objects[index]["visibility"] = "live"
                objects[index]["axes"] = ["outcome": rows[index].axes?.outcome as Any? ?? NSNull(),
                                          "review": "unreviewed", "freshness": "live"]
            }
            let body: [String: Any] = ["sessions": objects, "counts": ["total": rows.count, "listed": rows.count]]
            let roster = try JSONDecoder().decode(CoreRoster.self, from: JSONSerialization.data(withJSONObject: body))
            store.fetchRoster = { roster }
            store.fetchTimeline = { _, _, _, _, _ in throw CoreClientError.notConnected }
            store.filter = OverviewFilter(preset: preset)
            store.windowDidOpen()
            await store.load()
            store.now = clock
            then(store)
            let controller = OverviewWindowController(store: store)
            let window = controller.makeWindow()
            window.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
            window.setFrame(NSRect(x: -20000, y: -20000, width: width, height: height + 52), display: false)
            let frame = try #require(window.contentView?.superview)
            U5Proof.settle(frame, window: window)
            store.now = clock
            U5Proof.settle(frame, window: window)
            let rep = try #require(frame.bitmapImageRepForCachingDisplay(in: frame.bounds))
            frame.cacheDisplay(in: frame.bounds, to: rep)
            let png = try #require(rep.representation(using: .png, properties: [:]))
            try png.write(to: Proof.directory.appendingPathComponent("\(name)-\(dark ? "dark" : "light").png"))
            store.windowDidClose()
            window.contentView = nil
            window.close()
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func agentsWindow() async throws {
        try await Self.$realTime.withValue(Date()) { try await Self.drawAgentsWindow() }
    }

    static func drawAgentsWindow() async throws {
        try await Self.writeWindow("agents-0", sessions: [])
        try await Self.writeWindow("agents-1", sessions: Self.sessions(1, asks: 0))
        try await Self.writeWindow("agents-5-one-ask", sessions: Self.sessions(5, asks: 1))
        try await Self.writeWindow("agents-20-two-asks", sessions: Self.sessions(20, asks: 2))
        try await Self.writeWindow("agents-20-wide", sessions: Self.sessions(20, asks: 2), width: 1280, height: 760)
        try await Self.writeWindow("agents-20-question", sessions: Self.sessions(20, asks: 2), width: 1180, height: 700) {
            $0.selectionChanged(to: ["codex:s1"])
        }
        try await Self.writeWindow("agents-nobody-waiting", sessions: Self.sessions(5, asks: 0), preset: .needsMe)
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func agentsWindowDisconnected() async throws {
        let devices = [
            CoreDevice(id: "pro", kind: "pro", name: "SidePulse Pro", leds: 60, connected: true, brightness: 0.62),
            CoreDevice(id: "dot", kind: "dot", name: "PulseDot", leds: 8, connected: false),
            CoreDevice(id: "bar", kind: "screen_bar", name: "Screen Bar", connected: true, brightness: 0.62),
        ]
        try await Self.$realTime.withValue(Date()) {
            try await Self.writeWindow("agents-5-disconnected", sessions: Self.sessions(5, asks: 0),
                                       usage: CoreUsage(providers: Self.unevenUsage), devices: devices)
        }
    }

    // MARK: The panel

    static func writePanel(_ name: String, _ state: CoreState, screenHeight: Double = 900,
                           then: (PanelStore) -> Void = { _ in }) throws {
        let store = Proof.panelStore(state)
        store.screenHeight = screenHeight
        store.sessionUsage.apply(SessionUsageDocument(sessions: usageReadings(state.sessions)),
                                 asked: state.sessions.map(\.id))
        store.panelDidOpen()
        store.now = Proof.now
        then(store)
        try Proof.write("panel-\(name)", size: Proof.panelSize(store), plate: .glass) { Proof.panel(store) }
        store.panelDidClose()
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func panel() throws {
        try Self.writePanel("0", Self.state([]))
        try Self.writePanel("1", Self.state(Self.sessions(1, asks: 0)))
        try Self.writePanel("5-one-ask", Self.state(Self.sessions(5, asks: 1)))
        try Self.writePanel("20", Self.state(Self.sessions(20, asks: 0)))
        try Self.writePanel("20-grown", Self.state(Self.sessions(20, asks: 0))) { $0.agentsGrown = true }
        try Self.writePanel("20-two-asks", Self.state(Self.sessions(20, asks: 2)))
        try Self.writePanel("question", Self.state([Self.sessions(2, asks: 2)[1]]))
        let failed = CoreSession(id: "codex:failed", provider: "codex", label: "Flaky CI", cwd: "/Users/me/src/api",
                                 mode: "failed", since: Self.t - 900)
        try Self.writePanel("failed", Self.state([failed]))
        let silent = CoreSession(id: "claude:silent", provider: "claude", label: "Garden planner", cwd: "/Users/me/src/garden",
                                 mode: "working", since: Self.t - 1500, quiet: true)
        let idle = CoreSession(id: "codex:idle", provider: "codex", label: "Release notes", cwd: "/Users/me/src/notes",
                               mode: "idle", since: Self.t - 600)
        try Self.writePanel("silent", Self.state([silent, idle]))
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func panelSubAgents() throws {
        let root = CoreSession(id: "claude:lead", provider: "claude",
                               label: "Move the billing screens to the new design system and keep the old links working",
                               cwd: "/Users/me/src/billing", mode: "working", since: Self.t - 640, workers: 2, tool: "Edit",
                               groupId: "g")
        func worker(_ index: Int, _ provider: String, _ label: String, _ mode: String) -> CoreSession {
            CoreSession(id: "\(provider):w\(index)", provider: provider, kind: "worker", parent: root.id, label: label,
                        cwd: "/Users/me/src/billing", mode: mode, lifecycle: mode == "done" ? "completed" : nil,
                        since: Self.t - Double(60 + index * 90), tool: mode == "working" && index == 0 ? "Grep" : nil, groupId: "g")
        }
        let workers = [worker(0, "claude", "Find every old link", "working"), worker(1, "codex", "Check the contrast", "working"),
                       worker(2, "claude", "Write the redirects", "done")]
        let group = CoreAgentGroup(id: "g", rootWorkKey: root.id, rootProvider: "claude",
                                   members: [root.id] + workers.map(\.id), lineageEvidence: [])
        let plain = CoreSession(id: "codex:plain", provider: "codex", label: "Docs refresh", cwd: "/Users/me/src/docs",
                                mode: "working", since: Self.t - 1520, tool: "Bash")
        let state = Self.state([root] + workers + [plain], groups: [group])
        try Self.writePanel("sub-agents", state)
        try Self.writePanel("sub-agents-open", state) { $0.expandedAgentGroups = [root.id] }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func panelStopped() throws {
        for (name, reason) in [("stopped", "connect: Connection refused")] {
            let core = Proof.liveCore(Self.state(Self.sessions(3, asks: 1)))
            let store = PanelStore(core: core, draftsDefaults: ScratchDefaults.open(ScratchDefaults.suiteName("everyday")),
                                   screenBarShown: true)
            store.screenHeight = 900
            store.onRestartCore = {}
            core.handle(.disconnected(reason: reason))
            store.supervisorState = .stopped
            store.panelDidOpen()
            store.now = Proof.now
            try Proof.write("panel-\(name)", size: Proof.panelSize(store), plate: .glass) { Proof.panel(store) }
            store.panelDidClose()
        }
    }

    /// Every shape a usage row takes, one under the other.
    static var unevenUsage: [CoreProviderUsage] {
        var signedOut = CoreProviderUsage(id: "claude", windows: [
            CoreUsageWindow(key: "5h", name: "5h", usedPct: 19, resetsAt: t - 37 * 60),
            CoreUsageWindow(key: "7d", name: "7d", usedPct: 19, resetsAt: t + 3 * 86400 + 4 * 3600),
        ], fidelity: "official", state: "stale", action: "Reconnect Claude", reason: "authentication_required", observedAt: t - 4000)
        signedOut.actionKind = "resign_in"
        var grok = CoreProviderUsage(id: "grok", windows: [], state: "needs_sign_in", action: "Run grok login")
        grok.actionKind = "sign_in"
        return [
            CoreProviderUsage(id: "codex", windows: [
                CoreUsageWindow(key: "5h", name: "5h", usedPct: 23, resetsAt: t + 40 * 60),
                CoreUsageWindow(key: "7d", name: "7d", usedPct: 75, resetsAt: t + 5 * 86400 + 6 * 3600),
            ], fidelity: "official", state: "ready", observedAt: t - 60),
            CoreProviderUsage(id: "devin", windows: [
                CoreUsageWindow(key: "5h", name: "5h", usedPct: 100, resetsAt: t + 4 * 3600),
                CoreUsageWindow(key: "7d", name: "7d", usedPct: 12, resetsAt: t - 37 * 60),
            ], state: "ready", observedAt: t - 60),
            signedOut, grok,
        ]
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func panelUsageRows() throws {
        try Self.writePanel("usage-rows", Self.state([], usage: CoreUsage(refreshedAt: Self.t - 45, providers: Self.unevenUsage)),
                            screenHeight: 1200)
    }
}
