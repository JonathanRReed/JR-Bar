import AppKit
import Foundation
import JRBarTestSupport
import SwiftUI
import Testing
import JRBarUI
@testable import JRBarApp
@testable import JRBarCore

@Suite("Windows render proof", .serialized, .renderProofAppearance, .hangGuard)
@MainActor
struct WindowsRenderProofTests {
    nonisolated static var enabled: Bool { ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1" }

    static var directory: URL {
        URL(fileURLWithPath: ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF_DIR"] ?? "/tmp/windows-proof",
            isDirectory: true)
    }

    /// Writes `view` at the requested width and at least the requested
    /// height, once per appearance, over the window's material plate.
    static func write<V: View>(_ name: String, size: CGSize, plate: Plate = .window,
                               requiresKey: Bool = false, @ViewBuilder _ view: () -> V) throws {
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let content = view()
        for dark in [false, true] {
            let framed = ZStack {
                plate.color(dark: dark)
                content
            }
            .frame(width: size.width)
            .frame(minHeight: size.height)
            .environment(\.colorScheme, dark ? .dark : .light)
            .environment(\.renderSnapshot, true)
            let rep = try SettingsRenderProofTests.snapshot(framed, size: size, dark: dark, growToFit: true,
                                                             requiresKey: requiresKey)
            let png = try #require(rep.representation(using: .png, properties: [:]))
            try png.write(to: directory.appendingPathComponent("\(name)-\(dark ? "dark" : "light").png"))
        }
    }

    /// What sits behind a surface: a titled window's background, or the
    /// glass the panel and the floating cards are made of.
    enum Plate {
        case window
        case glass

        func color(dark: Bool) -> Color {
            switch self {
            case .window: return Color(nsColor: .windowBackgroundColor)
            case .glass: return Color(white: dark ? 0.13 : 0.93)
            }
        }
    }

    // MARK: Fixtures

    static let now = Date()
    static var t: Double { now.timeIntervalSince1970 }

    static func liveCore(_ state: CoreState) -> CoreModel {
        let core = CoreModel()
        core.handle(.connected)
        core.apply(.state(state))
        return core
    }

    static let devices = [
        CoreDevice(id: "pro", kind: "pro", name: "SidePulse Pro", leds: 60, connected: true, brightness: 0.62),
        CoreDevice(id: "dot", kind: "dot", name: "PulseDot", leds: 8, connected: true, brightness: 0.62),
        CoreDevice(id: "bar", kind: "screen_bar", name: "Screen Bar", connected: true, brightness: 0.62),
    ]

    static func usage(heavy: Bool) -> CoreUsage {
        var providers = [
            CoreProviderUsage(id: "claude", windows: [
                CoreUsageWindow(key: "5h", name: "5h", usedPct: 42, resetsAt: t + 3720),
                CoreUsageWindow(key: "7d", name: "7d", usedPct: 18, resetsAt: t + 3 * 86400 + 5 * 3600),
            ], fidelity: "official", state: "ready",
               tokens: CoreUsageTokens(input: 1_240_000, cachedInput: 8_400_000, output: 310_000),
               estimatedCostUSD: 14.2, observedAt: t - 60),
            CoreProviderUsage(id: "codex", windows: [
                CoreUsageWindow(key: "5h", name: "5h", usedPct: heavy ? 86 : 23, resetsAt: t + 7400),
                CoreUsageWindow(key: "7d", name: "7d", usedPct: heavy ? 61 : 12, resetsAt: t + 5 * 86400),
            ], fidelity: "official", state: "ready", observedAt: t - 90),
        ]
        if heavy {
            providers += [
                CoreProviderUsage(id: "gemini", windows: [
                    CoreUsageWindow(key: "daily", name: "Daily", usedPct: 97, resetsAt: t + 5 * 3600),
                ], fidelity: "derived", state: "warning", observedAt: t - 200),
                CoreProviderUsage(id: "cursor", windows: [
                    CoreUsageWindow(key: "monthly", name: "Monthly", usedPct: 33, resetsAt: t + 12 * 86400),
                ], state: "ready"),
                CoreProviderUsage(id: "grok", windows: [], state: "source_not_found", action: "Run grok login"),
                CoreProviderUsage(id: "opencode", windows: [
                    CoreUsageWindow(key: "5h", name: "5h", usedPct: 0, resetsAt: t + 2 * 3600),
                ], state: "ready"),
            ]
        }
        return CoreUsage(refreshedAt: t - 45, providers: providers)
    }

    static func sessions(asking: Bool) -> (sessions: [CoreSession], asks: [CoreAsk]) {
        var sessions = [
            CoreSession(id: "claude:jr-bar", provider: "claude", label: "quality pass", cwd: "/Users/me/src/jr-bar",
                        mode: "working", since: t - 640, workers: 3, tool: "Edit"),
            CoreSession(id: "codex:site", provider: "codex", label: "docs refresh", cwd: "/Users/me/src/site",
                        mode: "working", since: t - 1520, tool: "Bash"),
            CoreSession(id: "gemini:notes", provider: "gemini", label: "release notes", cwd: "/Users/me/src/notes",
                        mode: "done", since: t - 380),
            CoreSession(id: "opencode:ci", provider: "opencode", label: "flaky ci", cwd: "/Users/me/src/api",
                        mode: "failed", since: t - 2200),
        ]
        var asks: [CoreAsk] = []
        if asking {
            let permission = CoreAsk(session: "claude:fix", kind: "permission", openedAt: t - 74,
                                     summary: "Run the test suite before the merge",
                                     answerable: true, request: "r1",
                                     decision: CoreAskDecision(holdUntil: t + 40, always: true),
                                     preview: "npm test -- --runInBand")
            let question = CoreAsk(session: "codex:branch", kind: "question", openedAt: t - 21,
                                   summary: "Which branch should the release notes cover?",
                                   answerable: true, request: "r2",
                                   decision: CoreAskDecision(holdUntil: t + 50, choices: [
                                       CoreAskChoice(question: "Which branch?", options: ["main", "release/0.9"]),
                                   ]))
            asks = [permission, question]
            sessions.insert(CoreSession(id: "claude:fix", provider: "claude", label: "fix-ci",
                                        cwd: "/Users/me/src/jr-bar", mode: "waiting", since: t - 74,
                                        ask: permission), at: 0)
            sessions.insert(CoreSession(id: "codex:branch", provider: "codex", label: "release notes",
                                        cwd: "/Users/me/src/jr-bar", mode: "waiting", since: t - 21,
                                        ask: question), at: 1)
        }
        return (sessions, asks)
    }

    static func panelStore(_ state: CoreState) -> PanelStore {
        let store = PanelStore(core: liveCore(state),
                               draftsDefaults: UserDefaults(suiteName: ScratchDefaults.suiteName("jrbar.proof"))!,
                               screenBarShown: true)
        store.now = now
        store.isOpen = true
        store.animationsArmed = false
        store.screenHeight = 1200
        return store
    }

    /// A week of tokens with a busy midweek, for the usage sparklines.
    static func week(_ scale: Double) -> UsageHistory {
        let calendar = Calendar(identifier: .gregorian)
        let shape: [Double] = [0.3, 0.55, 0.9, 0.7, 1.0, 0.2, 0.62]
        let formatter = DateFormatter()
        formatter.dateFormat = "yyyy-MM-dd"
        let days = shape.enumerated().map { index, value in
            let date = calendar.date(byAdding: .day, value: index - 6, to: now)!
            return UsageHistoryDay(date: formatter.string(from: date), tokensIn: Int(value * scale),
                                   tokensOut: Int(value * scale * 0.3), cacheRead: Int(value * scale * 2))
        }
        return UsageHistory(provider: "", range: "7d", days: days, records: 100)
    }

    static func panel(_ store: PanelStore) -> some View {
        PanelView(store: store)
            .clipShape(RoundedRectangle(cornerRadius: PanelController.cornerRadius, style: .continuous))
    }

    static func panelSize(_ store: PanelStore) -> CGSize {
        CGSize(width: PanelView.width, height: CGFloat(store.layout.totalHeight))
    }

    // MARK: The mock daemon

    /// `app/scripts/mock-core.py` on a socket of its own under the temp
    /// directory — never the installed daemon's — paused at timeline step
    /// `startAt`, with history answered whole. It watches this test
    /// process and stops by itself if the run is killed before `terminate`.
    static func mock(startAt: Int, deck: String = "approved", extra: [String] = []) async throws -> (CoreModel, Process) {
        let socket = (NSTemporaryDirectory() as NSString)
            .appendingPathComponent("jrbar-proof-\(UUID().uuidString.prefix(8)).sock")
        let script = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("scripts/mock-core.py")
        let process = Process()
        let python = MockCorePython.command(appDirectory: script.deletingLastPathComponent().deletingLastPathComponent())
        process.executableURL = python.executable
        process.arguments = python.leading + [script.path, "--socket", socket, "--step", "600", "--hot-history",
                             "--start-at", "\(startAt)", "--deck", deck,
                             "--parent-pid", "\(ProcessInfo.processInfo.processIdentifier)"] + extra
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
        while !FileManager.default.fileExists(atPath: socket), !Task.isCancelled { await Task.yield() }
        let core = CoreModel(socketPath: socket)
        core.start()
        try await settle { core.isLive && core.settings != nil }
        return (core, process)
    }

    /// Waits for `condition`, letting queued main-queue work run between
    /// checks. No clock bounds it: the suite's `.hangGuard` does, and a
    /// cancelled wait fails the proof instead of passing it.
    static func settle(_ condition: () -> Bool, sourceLocation: SourceLocation = #_sourceLocation) async throws {
        while !condition() {
            guard !Task.isCancelled else {
                Issue.record("The condition did not hold before the test was cancelled", sourceLocation: sourceLocation)
                throw CancellationError()
            }
            await drainMainQueue()
        }
    }
}
