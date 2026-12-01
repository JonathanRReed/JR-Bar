import Foundation
import JRBarCore
import JRBarTestSupport
import Testing
@testable import JRBarApp

@MainActor
@Suite("Usage requests and the main actor", .serialized, .hangGuard)
struct CoreUsageResponsivenessTests {
    private struct DecodeThread: Decodable, Sendable {
        let wasMainThread: Bool

        init(from decoder: any Decoder) throws {
            wasMainThread = Thread.isMainThread
        }
    }

    @Test("typed reply decoding leaves the main actor")
    func decodeLeavesMain() async throws {
        let fixture = try CoreCommandReplyFixture()
        try await withFixture(fixture) {
            let call = Task { try await fixture.core.request("fixture_decode", as: DecodeThread.self) }
            defer { call.cancel() }
            try await fixture.pending(1)
            try await fixture.release(result: [:])
            let receipt = try await call.value
            #expect(!receipt.wasMainThread)
        }
    }

    @Test("the usage store stays responsive during a silent scan and state flood")
    func historyTraffic() async throws {
        let fixture = try CoreCommandReplyFixture()
        try await withFixture(fixture) {
            try await fixture.usageTraffic("seed")
            try #require(await yieldUntil { fixture.core.state?.generation == 2 && fixture.core.settings != nil })
            let provider = try #require(fixture.core.usage.first)
            let store = UsageCenterStore(core: fixture.core)
            let call = try #require(store.load(provider: provider, range: .month))
            defer { call.cancel() }
            try await fixture.pending(1)
            for burst in 1...4 {
                fixture.replyClock.advance(by: 7)
                async let heartbeat = Self.heartbeat(now: { ContinuousClock.now })
                try await fixture.usageTraffic("flood")
                try #require(await yieldUntil { fixture.core.state?.generation == 2 + burst * 256 })
                // The heartbeat returning while the read is still out is the
                // proof: a blocked main actor would never answer it, and the
                // hang guard would end the test. Its wall time is not judged,
                // because thousands of other tests share this main actor.
                _ = await heartbeat
                #expect(store.isLoading(provider))
            }
            #expect(store.history(for: provider) == nil)
            try await fixture.usageTraffic("finish")
            await call.value
            #expect(store.history(for: provider)?.days.count == 30)
            #expect(store.history(for: provider)?.records == 30000)
            #expect(!store.isLoading(provider))
            #expect(fixture.core.lastDecodeFailure?.contains("1048576") == true)
        }
    }

    @Test("closing usage stops the store's pending history read")
    func closingUsageCancelsHistory() async throws {
        let fixture = try CoreCommandReplyFixture()
        try await withFixture(fixture) {
            try await fixture.usageTraffic("seed")
            try #require(await yieldUntil { fixture.core.state?.generation == 2 && fixture.core.settings != nil })
            let provider = try #require(fixture.core.usage.first)
            let store = UsageCenterStore(core: fixture.core)
            let call = try #require(store.load(provider: provider, range: .month))
            try await fixture.pending(1)
            store.windowDidClose()
            #expect(call.isCancelled)
            if call.isCancelled { await call.value }
            #expect(!store.isLoading(provider))
            #expect(store.error(for: provider) == nil)
            try await fixture.release(result: ["provider": .string("claude"), "records": .number(10)])
            #expect(store.history(for: provider) == nil)
        }
    }

    @Test("leaving the overview usage pane cancels its wait without an error")
    func leavingOverviewCancelsGraph() async throws {
        let fixture = try CoreCommandReplyFixture()
        try await withFixture(fixture) {
            let store = OverviewStore(core: fixture.core)
            store.pane = .usage
            let call = Task { await store.loadGraph() }
            defer { call.cancel() }
            try await fixture.pending(1)
            store.pane = .roster
            await call.value
            #expect(!store.graphLoading)
            #expect(store.graphError == nil)
            try await fixture.release(result: ["graph": .object([:]), "summary": .string("Late")])
            #expect(store.graph == nil)
        }
    }

    @Test("the overview accepts a large graph after rejecting an oversized frame")
    func graphTraffic() async throws {
        let fixture = try CoreCommandReplyFixture()
        try await withFixture(fixture) {
            let store = OverviewStore(core: fixture.core)
            let call = Task { await store.loadGraph() }
            defer { call.cancel() }
            try await fixture.pending(1)
            fixture.replyClock.advance(by: 30)
            #expect(store.graphLoading)
            async let heartbeat = Self.heartbeat(now: { ContinuousClock.now })
            try await fixture.usageTraffic("finish")
            await call.value
            // As above: the heartbeat answering is the proof; its wall time is not judged.
            _ = await heartbeat
            #expect(store.graph?.graph.series.first?.values.count == 30)
            #expect(!store.graphLoading)
            #expect(fixture.core.lastDecodeFailure?.contains("1048576") == true)
        }
    }

    @concurrent
    nonisolated private static func heartbeat(now: @Sendable () -> ContinuousClock.Instant) async -> Duration {
        let queued = now()
        return await MainActor.run { queued.duration(to: now()) }
    }

    private func withFixture(_ fixture: CoreCommandReplyFixture, _ body: () async throws -> Void) async throws {
        do {
            try await fixture.start()
            try await body()
        } catch {
            await fixture.stop()
            throw error
        }
        await fixture.stop()
    }
}
