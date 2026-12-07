import Foundation
import Testing
@testable import JRBarCore

struct UnboundedIterationTests {
    @Test("UsagePunchCard.cells returns cleanly for extreme and non-finite endpoints")
    func punchCardRejectsNonFiniteEndpoints() {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!

        let extreme = UsagePunchCard.cells(from: 0, to: 1e20, calendar: calendar)
        #expect(extreme.count <= 168)

        let infinite = UsagePunchCard.cells(from: 0, to: .infinity, calendar: calendar)
        #expect(infinite.isEmpty)

        let nan = UsagePunchCard.cells(from: .nan, to: 1_700_000_000, calendar: calendar)
        #expect(nan.isEmpty)
    }

    @Test("CoreUsageGraph bounds days to a sane maximum so UsageComparison cannot OOM")
    func usageGraphDaysBounded() throws {
        let json = Data("""
        {
          "days": 100000000,
          "metric": "tokens",
          "providers": ["claude"],
          "series": [{ "provider_id": "claude", "values": [10, 20] }]
        }
        """.utf8)
        let graph = try JSONDecoder().decode(CoreUsageGraph.self, from: json)
        #expect(graph.days <= 3660)
    }

    @Test("DeckBanks clamps extreme bank counts from the wire")
    func deckBanksCountBounded() throws {
        let json = Data(#"{"active":0,"count":50000000}"#.utf8)
        let banks = try JSONDecoder().decode(DeckBanks.self, from: json)
        #expect(banks.count <= 64)
    }
}
