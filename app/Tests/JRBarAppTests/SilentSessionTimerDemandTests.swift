import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

@MainActor
struct SilentSessionTimerDemandTests {
    @Test("silence alerts arm one check per minute only while enabled")
    func silenceTimerDemand() throws {
        let core = CoreModel()
        var timers: [Timer] = []
        let events = EventCoordinator(core: core, scheduleSilenceTimer: { timers.append($0) }, hudAnchor: { nil })
        #expect(timers.isEmpty)
        for _ in 0..<3 { events.syncSilenceTimer(enabled: true) }
        let enabled = try #require(timers.first)
        #expect(timers.count == 1)
        #expect(60 / enabled.timeInterval == 1)
        events.syncSilenceTimer(enabled: false)
        #expect(!enabled.isValid)
        #expect(timers.filter(\.isValid).isEmpty)
        events.syncSilenceTimer(enabled: true)
        #expect(timers.filter(\.isValid).count == 1)
    }
}
