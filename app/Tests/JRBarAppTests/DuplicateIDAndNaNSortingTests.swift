import Testing
@testable import JRBarCore
@testable import JRBarApp

struct DuplicateIDAndNaNSortingTests {
    @Test func legendRowsKeepOneIdentityPerProviderOrInstance() {
        var graph = CoreUsageGraph()
        graph.providers = ["alpha", "alpha", "beta"]
        graph.series = [
            .init(providerId: "alpha", sourceInstanceId: "one", values: [10]),
            .init(providerId: "alpha", sourceInstanceId: "one", values: [20]),
            .init(providerId: "alpha", sourceInstanceId: "two", values: [30]),
        ]
        #expect(UsageGraphView.legendRows(graph).map(\.key) == ["alpha·one", "alpha·two", "beta"])
    }

    @Test func undatedRowsDoNotBreakTheNewestRun() throws {
        let rows = [
            CoreHistoryRow(at: 100, kind: "completed", session: "old", unseen: true),
            CoreHistoryRow(at: .nan, kind: "started", session: "unknown"),
            CoreHistoryRow(at: 200, kind: "completed", session: "new", unseen: true),
        ]
        let summary = try #require(AwaySummary.make(from: rows))
        #expect(summary.rows.map(\.at) == [200, 100])
    }
}
