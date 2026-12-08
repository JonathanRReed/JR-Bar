import Foundation
import Testing
@testable import JRBarCore

struct SingularPluralizationTests {
    @Test func oneIdleSessionUsesSingular() {
        let data = Data(#"{"agents":{"lifecycle_counts":{"idle":1}}}"#.utf8)
        #expect(AgentMonitorFeed.reduce(data).detail == "1 session, nothing live")
    }

    @Test func countsAgreeWithTheirNouns() {
        #expect(UsageFormat.count(1, "day") == "1 day")
        #expect(UsageFormat.count(0, "session") == "0 sessions")
        #expect(UsageFormat.count(2, "section") == "2 sections")
    }
}
