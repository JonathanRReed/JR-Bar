#if canImport(AppIntents)
import Testing
@testable import JRBarApp

@MainActor
@Suite struct AppCommandShortcutTests {
    @Test func opensAnAskThroughTheRevealRoute() async throws {
        let router = AppCommandRouter()
        var revealed = 0
        router.revealAsk = { revealed += 1; return nil }
        try await JRBarShortcut.run(.revealAsk, on: router)
        #expect(revealed == 1)
    }

    @Test func durationsUseTheCommandLimit() throws {
        #expect(try JRBarShortcut.seconds(for: 1) == 60)
        #expect(try JRBarShortcut.seconds(for: 1440) == AppCommand.maximumSeconds)
        #expect(throws: (any Error).self) { try JRBarShortcut.seconds(for: 0) }
        #expect(throws: (any Error).self) { try JRBarShortcut.seconds(for: Int.max) }
    }

    @Test func theWaitReportHasTheCountAndNames() {
        #expect(JRBarShortcut.waitingSummary([]) == "No agents need you.")
        #expect(JRBarShortcut.waitingSummary(["Fixture"]).contains("1 agent needs you"))
        let summary = JRBarShortcut.waitingSummary(["Alpha", "Beta"])
        #expect(summary.contains("2 agents need you") && summary.contains("Alpha") && summary.contains("Beta"))
    }
}
#endif
