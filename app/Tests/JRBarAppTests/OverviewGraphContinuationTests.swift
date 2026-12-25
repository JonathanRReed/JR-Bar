import Foundation
import Testing
@testable import JRBarCore
@testable import JRBarApp

@MainActor
@Suite(.hangGuard) struct OverviewGraphContinuationTests {
    private func store() -> UsageTrendsStore {
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "jrbar-graph-progress-fixture.sock")
        core.handle(.connected)
        core.apply(.state(CoreState()))
        let store = UsageTrendsStore(core: core)
        store.isShown = true
        store.graphClock = { Date(timeIntervalSince1970: 1_790_000_000) }
        store.fetchGraphProviderIDs = { ["codex"] }
        return store
    }

    private func document(reading: Int, summary: String = "fixture") -> CoreUsageGraphDocument {
        var graph = CoreUsageGraph()
        graph.readingFiles = reading
        return CoreUsageGraphDocument(graph: graph, summary: summary)
    }

    @Test func pendingScanContinuesOnceAndBecomesFreshOnlyWhenComplete() async throws {
        let store = store()
        var count = 0
        store.fetchGraph = { _, _, _ in
            count += 1
            return self.document(reading: count == 1 ? 3 : 0)
        }
        await store.loadGraph()
        #expect(store.graph?.graph.readingFiles == 3)
        #expect(store.graphLoadedAt == nil)
        let deadline = try #require(store.graphNextScanAt)
        #expect(store.continueGraphScanIfDue(at: deadline.addingTimeInterval(-1)) == nil)
        let continuation = try #require(store.continueGraphScanIfDue(at: deadline))
        #expect(store.continueGraphScanIfDue(at: deadline.addingTimeInterval(100)) == nil)
        await continuation.value
        #expect(count == 2)
        #expect(store.graph?.graph.readingFiles == 0)
        #expect(store.graphLoadedAt != nil)
        #expect(store.graphNextScanAt == nil)
    }

    @Test func stablePartialSourcesDoNotScheduleAnotherScan() async {
        let store = store()
        store.fetchGraph = { _, _, _ in
            var graph = CoreUsageGraph()
            graph.partialProviderIds = ["codex"]
            graph.sourceStatistics = [.init(sourceId: "t3code", label: "T3 Code", dataStatus: "partial")]
            return CoreUsageGraphDocument(graph: graph)
        }
        await store.loadGraph()
        #expect(store.graphLoadedAt != nil)
        #expect(store.graphNextScanAt == nil)
    }

    @Test func hiddenOrOfflineCannotContinue() async throws {
        let store = store()
        store.fetchGraph = { _, _, _ in self.document(reading: 1) }
        await store.loadGraph()
        let deadline = try #require(store.graphNextScanAt)
        store.core.handle(.disconnected(reason: "fixture"))
        #expect(store.continueGraphScanIfDue(at: deadline) == nil)
        store.isShown = false
        #expect(store.graphNextScanAt == nil)
        #expect(store.continueGraphScanIfDue(at: deadline) == nil)
    }

    @Test func leavingBeforeDispatchDoesNotSendTheQueuedRequest() async throws {
        let store = store()
        var count = 0
        store.fetchGraph = { _, _, _ in count += 1; return self.document(reading: 1) }
        await store.loadGraph()
        let deadline = try #require(store.graphNextScanAt)
        let continuation = try #require(store.continueGraphScanIfDue(at: deadline))
        store.isShown = false
        store.isShown = true
        await continuation.value
        #expect(count == 1)
        #expect(store.graphNextScanAt == nil)
    }

    @Test func failureKeepsTheDocumentAndStopsAutomaticRetry() async throws {
        let store = store()
        var count = 0
        store.fetchGraph = { _, _, _ in
            count += 1
            if count == 1 { return self.document(reading: 2, summary: "retained") }
            throw CoreReplyError(code: "unavailable", message: "Fixture error")
        }
        await store.loadGraph()
        let deadline = try #require(store.graphNextScanAt)
        let continuation = try #require(store.continueGraphScanIfDue(at: deadline))
        await continuation.value
        #expect(store.graph?.summary == "retained")
        #expect(store.graphError == "Could not load local usage. Try again.")
        #expect(store.graphNextScanAt == nil)
        #expect(store.continueGraphScanIfDue(at: deadline.addingTimeInterval(100)) == nil)
    }

    @Test func closeThenLatePartialThenReopenResumesCurrentUsage() async throws {
        let store = store()
        store.graph = document(reading: 0, summary: "Previous graph")
        store.graphLoadedAt = store.graphClock()
        let gate = OverviewUsageTests.GraphGate()
        store.fetchGraph = { try await gate.fetch($0, $1, $2) }
        let first = Task { await store.loadGraph() }
        await gate.settle(until: 1)
        store.isShown = false
        gate.answer(.success(document(reading: 2)))
        await first.value
        #expect(store.graphNextScanAt == nil)
        #expect(store.graph?.summary == "Previous graph")
        store.show(days: store.graphDays, metric: store.graphMetric)
        await gate.settle(until: 1)
        try #require(gate.asks.count == 2 && gate.waiting.count == 1)
        gate.answer(.success(document(reading: 0)))
        #expect(await yieldUntil { !store.graphInFlight })
        #expect(store.graphLoadedAt != nil)
    }

    @Test(arguments: [false, true])
    func manualOutcomeBeforeQueuedDispatchStopsTheOldContinuation(failed: Bool) async throws {
        let store = store()
        var count = 0
        store.fetchGraph = { _, _, _ in
            count += 1
            if count == 1 { return self.document(reading: 2) }
            if failed { throw CoreReplyError(code: "fixture", message: "Manual refresh failed") }
            return self.document(reading: 0)
        }
        await store.loadGraph()
        let deadline = try #require(store.graphNextScanAt)
        let queued = try #require(store.continueGraphScanIfDue(at: deadline))
        await store.loadGraph()
        await queued.value
        #expect(count == 2)
        #expect((store.graphError != nil) == failed)
        #expect(store.graphNextScanAt == nil)
    }

    @Test func manualPartialReplyReplacesTheQueuedContinuationDeadline() async throws {
        let store = store()
        var count = 0
        store.fetchGraph = { _, _, _ in
            count += 1
            return self.document(reading: 2)
        }
        await store.loadGraph()
        let deadline = try #require(store.graphNextScanAt)
        let queued = try #require(store.continueGraphScanIfDue(at: deadline))
        let manualTime = deadline.addingTimeInterval(5)
        store.graphClock = { manualTime }
        await store.loadGraph()
        await queued.value
        #expect(count == 2)
        #expect(store.graphNextScanAt == manualTime.addingTimeInterval(UsageTrendsStore.graphScanRetryInterval))
    }

    @Test("Trends asks for the window's own range and metric, once each")
    func followsTheWindow() async throws {
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "jrbar-trends-picks-fixture.sock")
        core.handle(.connected)
        core.apply(.state(CoreState()))
        let usage = UsageCenterStore(core: core)
        let trends = usage.trends
        var asks: [String] = []
        trends.fetchGraphProviderIDs = { [] }
        trends.fetchGraph = { days, metric, _ in
            asks.append("\(days) \(metric)")
            return self.document(reading: 0)
        }
        for (days, metric) in [(365, "sessions"), (365, "sessions"), (365, "cost"), (7, "percent")] {
            trends.show(days: days, metric: metric)
            #expect(await yieldUntil { !trends.graphInFlight && trends.graphRequestKey == trends.graphPickKey })
        }
        #expect(asks == ["365 sessions", "365 cost", "7 percent"])
        usage.windowDidClose()
        #expect(!trends.isShown, "a closed window reads nothing")
    }

    @Test("a provider's own page shows tokens when the chosen metric is only in Trends")
    func providerPagesKeepTheirTwoCharts() {
        #expect(UsageCenterStore.Metric.allCases.map(\.onProviderPage) == [.tokens, .cost, .tokens, .tokens])
    }

    @Test("a kept previous chart shows its banner, skips scan loops, and rereads on reopen")
    func previousChartShowsBannerAndRereadsOnReopen() async throws {
        let store = store()
        var reads = 0
        store.fetchGraph = { _, _, _ in
            reads += 1
            var chart = CoreUsageGraph()
            chart.periodLabel = reads == 1 ? "Previous chart" : "Fresh chart"
            chart.previous = reads == 1
            return CoreUsageGraphDocument(graph: chart, summary: chart.periodLabel)
        }

        await store.loadGraph()
        #expect(reads == 1)
        #expect(store.graph?.graph.periodLabel == "Previous chart")
        #expect(store.graphError != nil)
        try #require(store.graphLoadedAt == nil)
        #expect(store.graphNextScanAt == nil)
        let now = store.graphClock()
        #expect(store.continueGraphScanIfDue(at: now.addingTimeInterval(60)) == nil)

        // Leaving and reopening immediately rereads instead of waiting out the staleness horizon.
        store.isShown = false
        store.show(days: store.graphDays, metric: store.graphMetric)
        #expect(await yieldUntil { reads == 2 && !store.graphInFlight })
        #expect(store.graph?.graph.periodLabel == "Fresh chart")
        #expect(store.graphError == nil)
        #expect(store.graphLoadedAt != nil)
    }
}
