import AppKit
@testable import JRBarCore
import JRBarUI
import JRBarTestSupport
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Panel names render proofs", .serialized, .renderProofAppearance, .hangGuard)
@MainActor
struct U3PanelNamesRenderProofTests {
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func allRequestedPanelStates() throws {
        typealias Fixture = PanelCompositionTests
        let states = ["idle", "working", "facts", "one-ask", "several-asks", "failure", "near-limit", "at-limit", "forecast",
                      "offline", "no-providers", "ten-sessions", "long-names", "accounts", "unnamed-accounts", "stale", "no-matches"]
        for state in states {
            let count = state == "ten-sessions" ? 10 : state == "idle" || state == "no-providers" ? 0 : 1
            var sessions = (0..<count).map { Fixture.session("claude:sample-\($0)", mode: state == "failure" ? "failed" : "working") }
            if state == "long-names" {
                sessions[0].label = "Review the parser and the migration for a project with a long descriptive name"
            }
            if state == "facts" {
                sessions[0].claudeActivity = CoreClaudeActivity(model: "claude-sonnet-4-6",
                    tasks: .init(completed: 4, observedTotal: 5), idleTeammates: 2, quotaAutoResume: "stale")
            }
            let asks = (0..<(state == "one-ask" ? 1 : state == "several-asks" ? 3 : 0)).map {
                CoreAsk(session: "codex:ask-\($0)", kind: "permission", openedAt: Fixture.time - 60,
                        summary: "Run the sample tests?", answerable: true, request: "request-\($0)", preview: "make test")
            }
            var reading = Fixture.usage()
            if state == "forecast" { reading.forecast = CoreUsageForecast(exhaustsAt: Fixture.time + 600, pace: "fast") }
            if state == "near-limit" { reading.windows[0].usedPct = 99 }
            if state == "at-limit" { reading.windows[0].usedPct = 100 }
            if state == "stale" {
                reading.readAt = Fixture.time - 7 * 3600
                reading.availability = "missing_recent"
                reading.action = "Reconnect Claude"
                reading.actionKind = "resign_in"
            }
            var readings = state == "no-providers" ? [] : [reading, Fixture.usage("codex")]
            if state == "accounts" || state == "unnamed-accounts" {
                readings[0].instanceLabel = "Work"
                var personal = Fixture.usage()
                personal.instance = "sample-personal"
                personal.instanceLabel = state == "accounts" ? "Personal" : nil
                readings.insert(personal, at: 1)
            }
            let store = Fixture.store(sessions, asks: asks, usage: readings)
            if state == "no-providers" {
                store.core.apply(.state(CoreState(generation: 2, health: .object(["hooks": .object(["claude": .string("missing")])]))))
            }
            if state == "offline" { store.core.handle(.disconnected(reason: "fixture")) }
            if state == "no-matches" { store.find("missing") }
            if state == "failure", var facts = store.core.state {
                facts.generation = 2
                facts.aggregate.failed = 1
                store.core.apply(.state(facts))
            }
            if state == "facts", var facts = store.core.state {
                facts.generation = 2
                facts.health = .object(["provider_local": .object(["claude": .object([
                    "reason": .string("server_error"), "sessions": .number(3), "expires_at": .number(Fixture.time + 60),
                ])])])
                store.core.apply(.state(facts))
            }
            let composition = PanelComposition(store: store)
            try WindowsRenderProofTests.write("u3-panel-\(state)",
                size: CGSize(width: PanelView.width, height: composition.totalHeight), plate: .glass) {
                PanelView(store: store)
            }
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func namedWindowFrames() async throws {
        _ = NSApplication.shared
        let defaults = UserDefaults.standard
        let previous = defaults.volatileDomain(forName: UserDefaults.argumentDomain)
        var arguments = previous
        arguments["usageCenter.provider"] = "overview"
        defaults.setVolatileDomain(arguments, forName: UserDefaults.argumentDomain)
        defer { defaults.setVolatileDomain(previous, forName: UserDefaults.argumentDomain) }
        let (core, process) = try await WindowsRenderProofTests.mock(startAt: 12)
        defer { process.terminate(); core.stop() }
        let usage = UsageCenterStore(core: core)
        _ = usage.windowDidOpen()
        defer { usage.windowDidClose() }
        let history = HistoryStore(core: core)
        history.windowDidOpen()
        defer { history.windowDidClose() }
        try await WindowsRenderProofTests.settle {
            WindowsRenderProofTests.historiesLoaded(usage) && !history.rows.isEmpty
        }
        try await WindowsRenderProofTests.settle { usage.overviewGraph != nil || usage.overviewGraphError != nil }
        try #require(usage.overviewGraph != nil)
        let usageController = UsageCenterWindowController(store: usage)
        let historyController = HistoryWindowController(store: history)
        let usageWindow = NSWindow(contentRect: NSRect(x: -20000, y: -20000, width: 1100, height: 1100),
                                   styleMask: [.titled, .closable, .resizable], backing: .buffered, defer: false)
        let historyWindow = NSWindow(contentRect: NSRect(x: -20000, y: -20000, width: 760, height: 580),
                                     styleMask: [.titled, .closable, .resizable, .fullSizeContentView], backing: .buffered, defer: false)
        usageWindow.isReleasedWhenClosed = false
        historyWindow.isReleasedWhenClosed = false
        usageController.attachContent(to: usageWindow)
        historyController.attachContent(to: historyWindow)
        defer {
            WindowContentLifecycle.detach(from: usageWindow)
            WindowContentLifecycle.detach(from: historyWindow)
            usageWindow.close()
            historyWindow.close()
        }
        #expect(usageWindow.title == SurfaceWords.usageCenter)
        #expect(historyWindow.title == SurfaceWords.history)
        for dark in [false, true] {
            try await writeNative(usageWindow, name: "u3-usage-summary", dark: dark)
            try await writeNative(historyWindow, name: "u3-history-sessions", dark: dark)
        }
        let deck = DeckStore(core: core)
        deck.windowDidOpen()
        defer { deck.windowDidClose() }
        for width: CGFloat in [720, 1000] {
            try WindowsRenderProofTests.write("u3-creator-micro-\(Int(width))", size: CGSize(width: width, height: 560)) {
                ControlCenterView(store: deck)
            }
        }
        history.mode = .events
        try await WindowsRenderProofTests.settle { !history.replay.events.isEmpty || history.replay.error != nil }
        #expect(history.replay.error == nil)
        for dark in [false, true] {
            try await writeNative(historyWindow, name: "u3-history-events", dark: dark)
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func quotaHistoryUsesTheSameDirection() throws {
        let panel = PanelCompositionTests.store(usage: [PanelCompositionTests.usage()])
        let store = OverviewStore(core: panel.core)
        var graph = CoreUsageGraph()
        graph.days = 7
        graph.metric = "percent"
        graph.periodLabel = "Last 7 days"
        graph.labels = ["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29"]
        graph.providers = ["claude", "codex"]
        graph.scaleMax = 100
        graph.series = [
            .init(providerId: "claude", values: [100, 90, 80, 58, 20, 0, 90]),
            .init(providerId: "codex", values: [100, 95, 80, -1, 70, 65, 50]),
        ]
        store.graphMetric = "percent"
        store.graphDays = 7
        store.graph = CoreUsageGraphDocument(graph: graph, summary: "Remaining quota for Claude, Codex")
        try WindowsRenderProofTests.write("u3-quota-history", size: CGSize(width: 1000, height: 720)) {
            UsageGraphView(store: store)
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func otherChangedViews() throws {
        try WindowsRenderProofTests.write("u3-whats-new", size: CGSize(width: WhatsNewView.width, height: 780), plate: .glass) {
            WhatsNewView(entries: WhatsNewCatalog.entries, tryIt: { _ in nil }, onDone: {})
        }
        try WindowsRenderProofTests.write("u3-feature-heading", size: CGSize(width: 640, height: 100)) {
            SettingsFeatureHeading(title: "Dock previews", symbol: "dock.rectangle",
                                   purpose: "Preview windows from the Dock.", status: "Off") {
                Toggle("Dock previews", isOn: .constant(false)).labelsHidden().toggleStyle(.switch)
            }.padding(JRBarTokens.Space.lg)
        }
    }

    private func writeNative(_ window: NSWindow, name: String, dark: Bool) async throws {
        let appearance = try #require(NSAppearance(named: dark ? .darkAqua : .aqua))
        window.appearance = appearance
        let frame = try #require(window.contentView?.superview)
        for _ in 0..<6 {
            frame.layoutSubtreeIfNeeded()
            window.displayIfNeeded()
            await drainMainQueue()
        }
        #expect(!window.isVisible)
        let bitmap = try #require(frame.bitmapImageRepForCachingDisplay(in: frame.bounds))
        appearance.performAsCurrentDrawingAppearance { frame.cacheDisplay(in: frame.bounds, to: bitmap) }
        let png = try #require(bitmap.representation(using: .png, properties: [:]))
        try FileManager.default.createDirectory(at: WindowsRenderProofTests.directory, withIntermediateDirectories: true)
        try png.write(to: WindowsRenderProofTests.directory.appendingPathComponent("\(name)-\(dark ? "dark" : "light").png"))
    }

}
