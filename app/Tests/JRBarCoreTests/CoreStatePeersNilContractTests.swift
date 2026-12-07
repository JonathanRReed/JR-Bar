import Foundation
import Testing
@testable import JRBarCore

struct CoreStatePeersNilContractTests {
    @Test("Absent or null peers decodes as nil, while empty array decodes as empty list")
    func peersDistinguishesAbsentFromEmpty() throws {
        let absent = Data(#"{"generation":1}"#.utf8)
        let stateAbsent = try JSONDecoder().decode(CoreState.self, from: absent)
        #expect(stateAbsent.peers == nil)

        let nullPeers = Data(#"{"generation":2,"peers":null}"#.utf8)
        let stateNull = try JSONDecoder().decode(CoreState.self, from: nullPeers)
        #expect(stateNull.peers == nil)

        let emptyPeers = Data(#"{"generation":3,"peers":[]}"#.utf8)
        let stateEmpty = try JSONDecoder().decode(CoreState.self, from: emptyPeers)
        #expect(stateEmpty.peers == [])
    }
}
