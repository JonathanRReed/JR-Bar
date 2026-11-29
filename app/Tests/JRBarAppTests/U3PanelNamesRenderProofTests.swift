import AppKit
@testable import JRBarCore
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Panel names render proofs", .serialized, .renderProofAppearance)
@MainActor
struct U3PanelNamesRenderProofTests {
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func allRequestedPanelStates() throws {
        typealias Fixture = PanelCompositionTests
        let states = ["idle", "working", "one-ask", "several-asks", "failure", "near-limit", "at-limit",
                      "offline", "no-providers", "ten-sessions", "long-names", "accounts", "unnamed-accounts", "stale"]
        for state in states {
            let count = state == "ten-sessions" ? 10 : state == "idle" || state == "no-providers" ? 0 : 1
            var sessions = (0..<count).map { Fixture.session("claude:sample-\($0)", mode: state == "failure" ? "failed" : "working") }
            if state == "long-names" {
                sessions[0].label = "Review the parser and the migration for a project with a long descriptive name"
            }
            let asks = (0..<(state == "one-ask" ? 1 : state == "several-asks" ? 3 : 0)).map {
                CoreAsk(session: "codex:ask-\($0)", kind: "permission", openedAt: Fixture.time - 60,
                        summary: "Run the sample tests?", answerable: true, request: "request-\($0)", preview: "make test")
            }
            var reading = Fixture.usage()
            if state == "near-limit" { reading.windows[0].usedPct = 99 }
            if state == "at-limit" { reading.windows[0].usedPct = 100 }
            if state == "stale" { reading.readAt = Fixture.time - 7 * 3600; reading.availability = "missing_recent" }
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
            if state == "failure", var facts = store.core.state {
                facts.generation = 2
                facts.aggregate.failed = 1
                store.core.apply(.state(facts))
            }
            let composition = PanelComposition(store: store)
            try WindowsRenderProofTests.write("u3-panel-\(state)",
                size: CGSize(width: PanelView.width, height: composition.totalHeight), plate: .glass) {
                PanelView(store: store)
            }
        }
    }
}
