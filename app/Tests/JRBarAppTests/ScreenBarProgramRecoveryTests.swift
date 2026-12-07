import Foundation
import Testing
@testable import JRBarApp

@Suite
@MainActor
struct ScreenBarProgramRecoveryTests {
    @Test(arguments: [false, true])
    func correctingOnlyTheSourceCountAppliesTheFrame(sameProgram: Bool) throws {
        let bar = ScreenBarController(reduceMotionOverride: true, nativeNoticesEnabled: false)
        defer { bar.hide() }
        let current = "#202020 100ms none"
        let corrected = sameProgram ? current : "#303030 100ms none"
        let epoch = Date().timeIntervalSince1970 - 20
        bar.apply(programText: current, anchorEpoch: epoch + 10)
        bar.apply(programText: corrected, anchorEpoch: epoch, sourceLedCount: 3)
        try #require(bar.lastRejection == "unsupported source LED count")

        bar.apply(programText: corrected, anchorEpoch: epoch)
        #expect(bar.lastRejection == nil)
        #expect(bar.programAnchorEpoch == epoch)
        #expect(bar.programText.contains(sameProgram ? "#202020" : "#303030"))
    }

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
