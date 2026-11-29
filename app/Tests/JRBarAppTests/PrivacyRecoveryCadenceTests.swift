import Foundation
import Testing
@testable import JRBarApp

@MainActor
struct PrivacyRecoveryCadenceTests {
    @Test("native privacy listeners keep one recovery deadline per minute")
    func recoveryCadence() throws {
        let monitor = NotchSensorMonitor()
        monitor.reader = { .init() }
        var timers: [Timer] = []
        monitor.scheduleRecovery = { timers.append($0) }
        monitor.start()
        defer { monitor.stop() }
        monitor.start()
        let timer = try #require(timers.first)
        #expect(timers.count == 1)
        #expect(60 / timer.timeInterval == 1)
        #expect(monitor.armedListenerCount >= 2)
        monitor.stop()
        #expect(!timer.isValid)
        #expect(monitor.armedListenerCount == 0)
    }
}
