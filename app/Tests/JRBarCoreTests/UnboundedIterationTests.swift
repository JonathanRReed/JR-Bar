import Foundation
import Testing
@testable import JRBarCore

struct UnboundedIterationTests {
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
