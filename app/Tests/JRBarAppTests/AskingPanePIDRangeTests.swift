import Testing
@testable import JRBarApp

struct AskingPanePIDRangeTests {
    @Test func oversizedPIDDoesNotProveAncestry() {
        let bundle = "com.example.Terminal"
        let oversized = 3_000_000_000
        #expect(!AskingPane.isFrontmost(expectedBundleIDs: [bundle], sessionPID: oversized,
                                       frontmostBundleID: bundle, frontmostPID: 4242,
                                       parentPID: { _ in nil }))
        #expect(!AskingPane.frontmostElsewhere(sessionPID: oversized, frontmostPID: 4242,
                                              parentPID: { _ in nil }))
    }
}
