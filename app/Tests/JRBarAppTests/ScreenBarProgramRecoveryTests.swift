import Foundation
import Testing
@testable import JRBarApp

@Suite
@MainActor
struct ScreenBarProgramRecoveryTests {
    @Test(arguments: [false, true], [false, true])
    func restoringTheLastGoodProgramClearsTheRejection(hasDaemonAnchor: Bool,
                                                      changesSourceCount: Bool) throws {
        let bar = ScreenBarController(reduceMotionOverride: true, nativeNoticesEnabled: false)
        defer { bar.hide() }
        let accepted = "3:#202020 100ms none"
        let anchor = hasDaemonAnchor ? Date().timeIntervalSince1970 : nil
        bar.apply(programText: accepted, anchorEpoch: anchor)
        try #require(bar.lastRejection == nil)

        if changesSourceCount {
            bar.apply(programText: accepted, anchorEpoch: anchor, sourceLedCount: 3)
        } else {
            bar.apply(programText: "#202020 bad-duration")
        }
        try #require(bar.lastRejection != nil)
        #expect(ScreenBarLiveStatus.shared.rejection != nil)

        // The same program is a valid recovery even if it is already playing.
        bar.apply(programText: accepted, anchorEpoch: anchor)
        #expect(bar.lastRejection == nil)
        #expect(ScreenBarLiveStatus.shared.rejection == nil)
    }
}
