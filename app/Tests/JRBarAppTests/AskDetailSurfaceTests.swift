import JRBarTestSupport
import AppKit
import Foundation
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// An ask the person can expand: the command, an edit's size or a plan.
/// It is shut until a click, the window grows by one fixed well when it
/// opens, and opening it never answers anything.
@Suite("Ask detail surfaces", .serialized, .renderProofAppearance)
@MainActor
struct AskDetailSurfaceTests {
    static let t = WindowsRenderProofTests.t

    static let command = CoreAsk(
        session: "claude:fix", kind: "permission", openedAt: t - 40,
        summary: "Run the cleanup script", answerable: true, request: "r-command",
        decision: CoreAskDecision(holdUntil: t + 30, always: true),
        preview: "set -e cd packages/web rm -rf build dist npm ci",
        risk: "destructive",
        detail: CoreAskDetail(command: "set -e\ncd packages/web\nrm -rf build dist\nnpm ci && npm run build"))

    static let plan = CoreAsk(
        session: "claude:plan", kind: "approval", openedAt: t - 90,
        summary: "Ready to start coding?", answerable: false, request: "r-plan",
        detail: CoreAskDetail(plan: "1. Read the parser\n2. Add the failing test\n3. Fix the off-by-one\n4. Run the suite"))

    static func state(_ asks: [CoreAsk]) -> CoreState {
        let sessions = asks.map { ask in
            CoreSession(id: ask.session ?? "", provider: (ask.session ?? "").split(separator: ":").first.map(String.init) ?? "claude",
                        label: "demo \(ask.request ?? "")", cwd: "/demo/project", mode: "waiting",
                        since: ask.openedAt, ask: ask)
        }
        return CoreState(now: t, aggregate: CoreAggregate(mode: "waiting", needsYou: asks.count),
                         sessions: sessions, asks: asks)
    }

    @Test("the keys are bounded, so a long day does not grow them without end")
    func boundedKeys() {
        let expansion = AskExpansion()
        for index in 0..<(AskExpansion.keyLimit + 5) {
            var ask = Self.command
            ask.request = "r-\(index)"
            expansion.toggle(ask)
        }
        #expect(expansion.expanded.count <= AskExpansion.keyLimit)
    }

    @Test("the panel gets taller by one well for each ask the person opened")
    func panelGrows() {
        defer {
            AskExpansion.shared.collapse(Self.command)
            AskExpansion.shared.collapse(Self.plan)
        }
        let store = WindowsRenderProofTests.panelStore(Self.state([Self.command, Self.plan]))
        let shut = store.layout
        #expect(store.layoutContent.expandedAsks == 0)
        AskExpansion.shared.toggle(Self.plan)
        #expect(store.layoutContent.expandedAsks == 1)
        #expect(store.layout.totalHeight == shut.totalHeight + PanelLayout.askDetailHeight)
        AskExpansion.shared.toggle(Self.command)
        #expect(store.layoutContent.expandedAsks == 2)
        AskExpansion.shared.toggle(Self.command)
        AskExpansion.shared.toggle(Self.plan)
        #expect(store.layout.totalHeight == shut.totalHeight)
    }

    @Test("expanding and reading never send a word to the daemon")
    func readingAnswersNothing() async {
        let log = DecidedAskFixture.SentLog()
        let desk = DecidedAskFixture.loggingDesk(log)
        let expansion = AskExpansion()
        expansion.toggle(Self.plan)
        expansion.toggle(Self.command)
        expansion.toggle(Self.command)
        #expect(log.answers.isEmpty)
        #expect(desk.pending.isEmpty)
    }
}
