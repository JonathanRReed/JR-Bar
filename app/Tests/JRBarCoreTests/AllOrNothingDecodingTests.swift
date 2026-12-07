import Foundation
import Testing
@testable import JRBarCore

struct AllOrNothingDecodingTests {

    @MainActor @Test func malformedProviderCounterShouldKeepTheLastGoodReading() throws {
        let model = CoreModel()
        model.apply(try CoreCodec.decode(line: #"{"t":"state","v":1,"generation":1,"now":100,"usage":{"providers":[{"id":"claude","state":"ready","fidelity":"official","windows":[{"name":"Weekly","used_pct":30}],"tokens":{"input":9,"cached_input":1,"output":2}}]}}"#))
        model.apply(try CoreCodec.decode(line: #"{"t":"state","v":1,"generation":2,"now":200,"usage":{"providers":[{"id":"claude","state":"ready","fidelity":"official","windows":[{"name":"Weekly","used_pct":90}],"tokens":{"input":false,"cached_input":1,"output":2}}]}}"#))
        let provider = try #require(model.usage.first)
        #expect(provider.isStale)
        #expect(provider.tokens?.input == 9)
        #expect(provider.windows.first?.usedPct == 30)
        #expect(model.usageSamples.samples(provider: "claude", window: "Weekly").map(\.usedPct) == [30])
    }


    @MainActor
    @Test(arguments: [
        #""fidelity":false,"windows":[{"name":"Weekly","used_pct":90}]"#,
        #""windows":"broken""#,
        #""windows":[{"name":"Weekly","used_pct":"broken"}]"#,
        #""windows":[{"name":"Weekly","used_pct":90,"elapsed":"bad"}]"#,
    ])
    func malformedQuotaKeepsOnlyTheLastGoodProviderReading(fields: String) throws {
        let core = CoreModel()
        let broken = try CoreCodec.decode(line: """
        {"t":"state","v":1,"generation":2,"now":200,"usage":{"providers":[
          {"id":"claude","state":"ready",\(fields)},
          {"id":"codex","state":"ready","windows":[{"name":"Weekly","used_pct":40}]}]}}
        """)
        let cold = CoreModel()
        cold.apply(broken)
        #expect(cold.usage.first?.isStale == true)
        #expect(cold.usage.first?.windows.compactMap(\.usedPct).isEmpty == true)
        core.apply(try CoreCodec.decode(line: """
        {"t":"state","v":1,"generation":1,"now":100,"usage":{"providers":[
          {"id":"claude","state":"ready","windows":[{"name":"Weekly","used_pct":30}]}]}}
        """))
        core.apply(broken)
        #expect(core.usage.first?.isStale == true)
        #expect(core.usage.first?.windows.first?.usedPct == 30)
        #expect(core.usageSamples.samples(provider: "claude", window: "Weekly").map(\.usedPct) == [30])
        #expect(core.usageSamples.samples(provider: "codex", window: "Weekly").map(\.usedPct) == [40])
        core.apply(try CoreCodec.decode(line: """
        {"t":"state","v":1,"generation":3,"now":300,"usage":{"providers":[
          {"id":"claude","state":"ready","windows":[{"name":"Weekly","used_pct":50}]}]}}
        """))
        #expect(core.usage.first?.isStale == false)
        #expect(core.usageSamples.samples(provider: "claude", window: "Weekly").map(\.usedPct) == [30, 50])
    }
    @Test("A float battery percent does not drop the entire CoreState frame")
    func malformedPowerSliceDoesNotDropState() throws {
        let json = Data("""
        {
          "generation": 42,
          "sessions": [
            { "id": "claude:session:abc", "provider": "claude", "state": "working" }
          ],
          "power": {
            "battery": { "percent": 85.5,
              "charging": true }
          }
        }
        """.utf8)
        let state = try JSONDecoder().decode(CoreState.self, from: json)
        #expect(state.generation == 42)
        #expect(state.sessions.count == 1)
        #expect(state.power?.battery?.charging == true)
        #expect(state.power?.battery?.percent == nil)
    }

    @Test("One malformed row in UsageHistory does not discard valid days")
    func malformedHistoryRowIsolated() throws {
        let json = Data("""
        {
          "provider": "claude",
          "range": "week",
          "days": [
            { "date": "2026-12-05", "tokens_in": 100, "tokens_out": 50 },
            { "date": 12345, "tokens_in": "corrupt" }
          ]
        }
        """.utf8)
        let history = try JSONDecoder().decode(UsageHistory.self, from: json)
        #expect(history.days.count == 1)
        #expect(history.days.first?.date == "2026-12-05")
    }

    @Test("One malformed effect does not blank the entire EffectCatalog")
    func malformedEffectIsolated() throws {
        let json = Data("""
        {
          "effects": [
            { "id": "good", "name": "Good Effect" },
            "not-an-object"
          ]
        }
        """.utf8)
        let catalog = try JSONDecoder().decode(EffectCatalog.self, from: json)
        #expect(catalog.effects.count == 1)
        #expect(catalog.effects.first?.id == "good")
    }

    @Test @MainActor func malformedUsageKeepsTheLastReadingAsStale() throws {
        let core = CoreModel()
        let first = try CoreCodec.decode(line: """
        {"t":"state","v":1,"generation":1,"usage":{"providers":[
          {"id":"claude","windows":[{"id":"weekly","used_pct":30}]}
        ]}}
        """)
        core.apply(first)
        let second = try CoreCodec.decode(line: """
        {"t":"state","v":1,"generation":2,"usage":"unreadable",
         "sessions":[{"id":"new","provider":"claude","state":"working"}]}
        """)
        core.apply(second)
        #expect(core.state?.sessions.map(\.id) == ["new"])
        #expect(core.state?.usage?.providers.first?.windows.first?.usedPct == 30)
        #expect(core.state?.usage?.providers.first?.isStale == true)
        core.apply(try CoreCodec.decode(line: #"{"t":"state","v":1,"generation":3,"usage":null}"#))
        #expect(core.state?.usage == nil)
    }

    @Test func oneMalformedMapEntryDoesNotEraseSessionUsage() throws {
        let payload = Data(#"{"sessions":{"good":{"model":"demo"},"bad":"unknown"}}"#.utf8)
        let usage = try JSONDecoder().decode(SessionUsageDocument.self, from: payload)
        #expect(usage.sessions["good"]?.model == "demo")
        #expect(usage.sessions["bad"] == nil)
    }

    @Test func aBadDayKeepsTheOtherDaysAtTheirOriginalPositions() throws {
        let data = Data("""
        {"graph":{"days":3,"series":[{"provider_id":"claude","values":[10,"bad",20]}]},"summary":17}
        """.utf8)
        let reply = try JSONDecoder().decode(CoreUsageGraphDocument.self, from: data)
        #expect(reply.summary.isEmpty)
        #expect(reply.graph.series.first?.values == [10, -1, 20])
    }

    @Test func malformedOptionalSessionLabelKeepsTheSession() throws {
        let line = #"{"t":"state","v":1,"generation":1,"sessions":[{"id":"good","label":42,"pid":5432}]}"#
        let frame = try CoreCodec.decode(line: line)
        guard case .state(let state) = frame else { Issue.record("Expected state"); return }
        #expect(state.sessions.first?.id == "good")
        #expect(state.sessions.first?.pid == 5432)
        #expect(state.sessions.first?.label == nil)
    }

    /// Lenient fields never turn an unreadable staleness flag into "fresh".
    @Test func anUnreadableSessionStaleFlagIsNeverFresh() throws {
        let line = #"{"t":"state","v":1,"generation":1,"sessions":[{"id":"odd","stale":"yes"},{"id":"old","stale":true}]}"#
        guard case .state(let state) = try CoreCodec.decode(line: line) else { Issue.record("Expected state"); return }
        #expect(state.sessions.map(\.id) == ["old"])
        #expect(state.sessions.first?.stale == true)
    }

    /// A slice of the wrong shape used to reject the frame and blank every
    /// surface; now the frame stands and that slice keeps its last value.
    @Test @MainActor func aMalformedSessionsSliceKeepsTheLastSessions() throws {
        let core = CoreModel()
        core.apply(try CoreCodec.decode(line: #"{"t":"state","v":1,"generation":1,"sessions":[{"id":"kept","provider":"claude"}]}"#))
        let frame = try CoreCodec.decode(line: #"{"t":"state","v":1,"generation":2,"sessions":"nope","hidden_count":3}"#)
        guard case .state(let state) = frame else { Issue.record("Expected state"); return }
        #expect(state.malformedSlices == [.sessions])
        core.apply(frame)
        #expect(core.stateRejected == nil)
        #expect(core.state?.sessions.map(\.id) == ["kept"])
        #expect(core.state?.hiddenCount == 3)
        #expect(core.sessions.first?.stale == true)
    }

    @Test func oneRowPerSessionIDAndProviderInstance() throws {
        let line = #"{"t":"state","v":1,"generation":1,"sessions":[{"id":"s1","label":"first"},{"id":"s1","label":"second"},{"id":"s2"}],"usage":{"providers":[{"id":"claude","windows":[]},{"id":"claude","windows":[]}]}}"#
        guard case .state(let state) = try CoreCodec.decode(line: line) else { Issue.record("Expected state"); return }
        #expect(state.sessions.map(\.id) == ["s1", "s2"])
        #expect(state.sessions.first?.label == "first")
        #expect(state.usage?.providers.count == 1)
    }

    @Test func historyAndProviderRowsDecodeOneByOne() throws {
        let rows: JSONValue = .array([.object(["at": .number(10), "kind": .string("completed")]), .string("bad"),
                                      .object(["at": .string("bad")])])
        #expect(try ReplyDecoding.decode(LenientRows<CoreHistoryRow>.self, from: rows).values.count == 1)
        let providers: JSONValue = .array([.object(["id": .string("claude"), "enabled": .string("yes")]), .number(1)])
        let decoded = try ReplyDecoding.decode(LenientRows<ProviderRow>.self, from: providers).values
        #expect(decoded.map(\.id) == ["claude"])
        #expect(decoded.first?.enabled == false)
    }
}
