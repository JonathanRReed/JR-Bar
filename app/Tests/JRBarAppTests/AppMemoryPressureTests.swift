import Testing
@testable import JRBarApp

@MainActor
@Suite
struct AppMemoryPressureTests {
    @Test(.timeLimit(.minutes(1)))
    func cacheTrimmersRunBeforeAllocatorRelief() async {
        let (events, reportRelief) = AsyncStream<Void>.makeStream()
        let pressure = AppMemoryPressure(relieve: { reportRelief.yield(()) })
        var trimmed: [Int] = []
        pressure.registerCacheTrimmer { trimmed.append(1) }
        pressure.registerCacheTrimmer { trimmed.append(2) }
        pressure.requestRelief()
        pressure.handlePressure()
        #expect(trimmed == [1, 2])
        var event = events.makeAsyncIterator()
        let result = await event.next()
        #expect(result != nil)
        reportRelief.finish()
    }
}
