import Foundation
import Testing
@testable import JRBarApp

@MainActor
struct StatusIconWatchdogCadenceTests {
    @Test("proof reduces scheduled icon checks from 20 to two per minute")
    func proofSlowsWatchdog() throws {
        var visible = true
        var scheduled: [Timer] = []
        var checks = 0
        let watchdog = StatusIconWatchdog(schedule: { scheduled.append($0) }, proof: {
            checks += 1
            return StatusIconProof(itemOnRow: visible)
        }, act: { _ in })
        watchdog.start()
        let first = try #require(scheduled.last)
        #expect(60 / first.timeInterval == 20)
        watchdog.tick()
        let proven = try #require(scheduled.last)
        #expect(!first.isValid)
        #expect(60 / proven.timeInterval == 2)
        watchdog.tick()
        #expect(scheduled.count == 2)
        visible = false
        watchdog.tick()
        #expect(!proven.isValid)
        #expect(scheduled.last?.timeInterval == first.timeInterval)
        #expect(checks == 3)
        watchdog.stop()
        #expect(scheduled.last?.isValid == false)
    }
}
