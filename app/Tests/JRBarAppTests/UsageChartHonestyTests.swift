import Testing
@testable import JRBarCore
@testable import JRBarApp

struct UsageChartHonestyTests {
    @Test func allGapLegendHasNoReading() {
        let series = CoreUsageGraph.Series(providerId: "claude", values: [-1, -1, -1])
        #expect(UsageGraphView.legendValueLabel(series, metric: "percent") == "No reading")
    }

    @Test func nonFinitePointsAreGaps() {
        var graph = CoreUsageGraph()
        graph.days = 4
        graph.series = [.init(providerId: "claude", values: [10, .nan, .infinity, 20])]
        let points = UsageGraphView.splitPoints(graph)
        #expect(points.map(\.value) == [10, 20])
        #expect(points.map(\.run) == [0, 1])
    }

    @Test func largeAxisStaysFinite() {
        let axis = UsageChartAxis(maximum: 1.7e308, minimumStep: 0.01)
        #expect(axis.maximum.isFinite)
        #expect(axis.step.isFinite)
    }

    @Test func overflowedComparisonIsUnknown() throws {
        var graph = CoreUsageGraph()
        graph.days = 2
        graph.series = [
            .init(providerId: "claude", values: [1e308, 1e308]),
            .init(providerId: "codex", values: [1e308, 1e308]),
        ]
        let comparison = try #require(UsageComparison.make(graph))
        #expect(comparison.total == nil)
        #expect(comparison.providers.allSatisfy { $0.share == nil })
    }
}
