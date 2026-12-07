import AppKit
import Foundation
import JRBarTestSupport
import JRBarCore
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

/// States the other proofs do not draw: a crowded panel, Setup offline, and
/// the ink sheets with and without Increase Contrast. Off unless
/// JRBAR_RENDER_PROOF=1; PNGs go to JRBAR_RENDER_PROOF_DIR.
@MainActor
@Suite("UX audit render proof", .serialized, .renderProofAppearance)
struct UXAuditRenderProofTests {
    static let t = WindowsRenderProofTests.t

    /// Fourteen sessions, long names, three asks, eight providers.
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func crowdedPanel() async throws {
        let long = "Refactor the entire authentication middleware and migrate every legacy session token to the new rotating scheme"
        let ask1 = CoreAsk(session: "claude:long", kind: "permission", openedAt: Self.t - 74,
                           summary: "Run the full integration test suite against the production-like staging database before merging this very long running branch",
                           answerable: true, request: "r1",
                           decision: CoreAskDecision(holdUntil: Self.t + 40, always: true),
                           preview: "npm run test:integration -- --runInBand --coverage --reporters=default --reporters=jest-junit")
        let ask2 = CoreAsk(session: "codex:stale", kind: "question", openedAt: Self.t - 3 * 3600,
                           summary: "Which branch should the release notes cover?",
                           answerable: true, request: "r2")
        var sessions: [CoreSession] = [
            CoreSession(id: "claude:long", provider: "claude", label: long, cwd: "/Users/me/src/jr-bar",
                        mode: "waiting", since: Self.t - 74, ask: ask1),
            CoreSession(id: "codex:stale", provider: "codex", label: "release-notes-very-long-name-without-spaces-that-keeps-going",
                        cwd: "/Users/me/src/jr-bar", mode: "waiting", since: Self.t - 3 * 3600, ask: ask2),
        ]
        let providers = ["claude", "codex", "gemini", "cursor", "grok", "opencode", "devin", "factory"]
        for i in 0..<12 {
            let p = providers[i % providers.count]
            sessions.append(CoreSession(id: "\(p):s\(i)", provider: p,
                                        label: i % 3 == 0 ? long : "task \(i)", cwd: "/Users/me/src/p\(i)",
                                        mode: i % 5 == 0 ? "failed" : (i % 4 == 0 ? "done" : "working"),
                                        since: Self.t - Double(60 * (i + 1)), workers: i % 3))
        }
        let usage = CoreUsage(refreshedAt: Self.t - 45, providers: providers.enumerated().map { index, p in
            CoreProviderUsage(id: p, windows: index == 4 ? [] : [
                CoreUsageWindow(key: "5h", name: "5h", usedPct: Double(index * 13 % 100), resetsAt: Self.t + 3600 * Double(index + 1)),
                CoreUsageWindow(key: "7d", name: "7d", usedPct: Double(index * 7 % 100), resetsAt: Self.t + 86400 * Double(index + 1)),
            ], fidelity: "official", state: index == 4 ? "source_not_found" : (index == 2 ? "stale" : "ready"),
               action: index == 4 ? "Run grok login" : nil, observedAt: Self.t - 90)
        })
        let state = CoreState(now: Self.t, aggregate: CoreAggregate(mode: "waiting", needsYou: 2, active: 8, failed: 3),
                              sessions: sessions, asks: [ask1, ask2], devices: WindowsRenderProofTests.devices, usage: usage)
        let store = WindowsRenderProofTests.panelStore(state)
        store.screenHeight = 1000
        await drainMainQueue()
        try WindowsRenderProofTests.write("ux-crowded-panel", size: WindowsRenderProofTests.panelSize(store), plate: .glass) {
            WindowsRenderProofTests.panel(store)
        }
        store.screenHeight = 700
        await drainMainQueue()
        try WindowsRenderProofTests.write("ux-crowded-panel-short-screen", size: WindowsRenderProofTests.panelSize(store), plate: .glass) {
            WindowsRenderProofTests.panel(store)
        }
    }

    /// Every ink level, normal and Increase Contrast, over the content plate.
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func inkSwatches() throws {
        func sheet(increased: Bool) -> some View {
            VStack(alignment: .leading, spacing: 6) {
                Text(increased ? "Increase Contrast" : "Default").font(.headline)
                Group {
                    Text("label: Claude session in jr-bar").foregroundStyle(JRBarTokens.Ink.label)
                    Text("secondary: 42% used, resets at 12:26 PM").foregroundStyle(JRBarTokens.Ink.secondary)
                    Text("tertiary: CLI not found, snoozed until 9:00 AM").foregroundStyle(JRBarTokens.Ink.tertiary)
                    Text("SwiftUI .tertiary: Quiet 12m, Off. Settings turns it on").foregroundStyle(.tertiary)
                    Text("done 28A745: Connected, hooks installed").foregroundStyle(JRBarTokens.Ink.done)
                    Text("attention FF9500: Runs out in 40m").foregroundStyle(JRBarTokens.Ink.attention)
                    Text("live 30B0C7: Listening").foregroundStyle(JRBarTokens.Ink.live)
                    Text("working 007AFF: Working 3m").foregroundStyle(JRBarTokens.Ink.working)
                    Text("failure E5352B: Failed 2m ago").foregroundStyle(JRBarTokens.Ink.failure)
                }
                .font(.system(size: 13)) // jrbar-token-exception: proof
            }
            .padding(16)
            .frame(width: 420, alignment: .leading)
            .jrbarAccessibility(increaseContrast: increased)
        }
        try WindowsRenderProofTests.write("ux-ink-swatches", size: CGSize(width: 880, height: 260)) {
            HStack(alignment: .top, spacing: 0) { sheet(increased: false); sheet(increased: true) }
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func setupOfflineAndMissingCLI() async throws {
        var model = SetupModel()
        model.monitorLive = { false }
        model.agents = {
            [SetupAgent(id: "claude", name: "Claude Code", detected: false, hookStatus: "missing"),
             SetupAgent(id: "codex", name: "Codex", detected: false, hookStatus: "missing")]
        }
        model.refreshPermissions = { _ in [.notifications: .denied] }
        let store = SetupStore(model: model, load: { SetupState() }, persist: { _ in })
        await store.refreshPermissions()
        for step in SetupStore.Step.allCases {
            store.jump(to: step)
            try WindowsRenderProofTests.write("ux-setup-offline-\(step.rawValue)", size: SetupWindowController.contentSize, plate: .glass) {
                SetupView(store: store)
            }
        }
    }

    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func usageCenterEmptyLive() async throws {
        let core = WindowsRenderProofTests.liveCore(CoreState(now: Self.t, usage: CoreUsage(refreshedAt: Self.t, providers: [])))
        let store = UsageCenterStore(core: core)
        try WindowsRenderProofTests.write("ux-usage-center-empty-live", size: CGSize(width: 800, height: 480)) {
            UsageCenterView(store: store)
        }
    }

    // MARK: Legibility round (after the fix): the same sheets under the look macOS draws

    /// The ink sheet with the statics forced into Increase Contrast, and the
    /// status colours as words on every plate they sit on.
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func legibilityInkSheets() throws {
        func sheet(_ title: String) -> some View {
            VStack(alignment: .leading, spacing: 6) {
                Text(title).font(.headline)
                Group {
                    Text("label: Claude session in jr-bar").foregroundStyle(JRBarTokens.Ink.label)
                    Text("secondary: 42% used, resets at 12:26 PM").foregroundStyle(JRBarTokens.Ink.secondary)
                    Text("tertiary: CLI not found, snoozed until 9:00 AM").foregroundStyle(JRBarTokens.Ink.tertiary)
                    Text("stale: 26% used, last read 1m ago").foregroundStyle(JRBarTokens.Ink.stale)
                    Text("done: Connected, hooks installed").foregroundStyle(JRBarTokens.Ink.doneText)
                    Text("attention: Runs out in 40m").foregroundStyle(JRBarTokens.Ink.attentionText)
                    Text("live: Listening").foregroundStyle(JRBarTokens.Ink.liveText)
                    Text("working: Working 3m").foregroundStyle(JRBarTokens.Ink.workingText)
                    Text("failure: Failed 2m ago").foregroundStyle(JRBarTokens.Ink.failureText)
                    Text("reset: Window reset").foregroundStyle(JRBarTokens.Ink.resetText)
                    HStack(spacing: 6) {
                        StatusBadge("Connected", tone: .done)
                        StatusBadge("Runs out in 40m", tone: .warning)
                        StatusBadge("Listening", tone: .live)
                        StatusBadge("Working", tone: .working)
                        StatusBadge("Failed", tone: .failure)
                    }
                }
                .font(.system(size: 13)) // jrbar-token-exception: proof
            }
            .padding(16)
            .frame(width: 440, alignment: .leading)
        }
        for increased in [false, true] {
            try JRBarTokens.Ink.withIncreasedContrast(increased) {
                try WindowsRenderProofTests.write("legibility-ink-\(increased ? "increased" : "default")",
                                                  size: CGSize(width: 440, height: 340)) {
                    sheet(increased ? "Increase Contrast" : "Default").jrbarAccessibility(increaseContrast: increased)
                }
                try WindowsRenderProofTests.write("legibility-ink-glass-\(increased ? "increased" : "default")",
                                                  size: CGSize(width: 440, height: 340), plate: .glass) {
                    sheet(increased ? "Increase Contrast" : "Default").jrbarAccessibility(increaseContrast: increased)
                }
            }
        }
    }

    /// Crowded panel and the Settings Agents page, drawn as macOS draws them
    /// with Increase Contrast on and with Reduce Transparency on.
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func legibilitySurfacesIncreasedContrast() async throws {
        let ask = CoreAsk(session: "claude:long", kind: "permission", openedAt: Self.t - 74,
                          summary: "Run the full integration test suite against the staging database",
                          answerable: true, request: "r1",
                          decision: CoreAskDecision(holdUntil: Self.t + 40, always: true),
                          preview: "npm run test:integration -- --runInBand --coverage --reporters=default --reporters=jest-junit")
        let sessions = [
            CoreSession(id: "claude:long", provider: "claude", label: "Refactor the authentication middleware",
                        cwd: "/Users/me/src/jr-bar", mode: "waiting", since: Self.t - 74, ask: ask),
            CoreSession(id: "codex:site", provider: "codex", label: "docs refresh", cwd: "/Users/me/src/site",
                        mode: "working", since: Self.t - 1520),
            CoreSession(id: "opencode:ci", provider: "opencode", label: "flaky ci", cwd: "/Users/me/src/api",
                        mode: "failed", since: Self.t - 2200),
        ]
        let state = CoreState(now: Self.t, aggregate: CoreAggregate(mode: "waiting", needsYou: 1, active: 2, failed: 1),
                              sessions: sessions, asks: [ask], devices: WindowsRenderProofTests.devices,
                              usage: WindowsRenderProofTests.usage(heavy: true))
        let store = WindowsRenderProofTests.panelStore(state)
        await drainMainQueue()
        for increased in [false, true] {
            try JRBarTokens.Ink.withIncreasedContrast(increased) {
                try WindowsRenderProofTests.write("legibility-panel-\(increased ? "increased" : "default")",
                                                  size: WindowsRenderProofTests.panelSize(store), plate: .glass) {
                    WindowsRenderProofTests.panel(store).jrbarAccessibility(increaseContrast: increased)
                }
            }
        }
    }
}
