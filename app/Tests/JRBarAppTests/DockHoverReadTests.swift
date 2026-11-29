import Testing
@testable import JRBarApp

@MainActor
struct DockHoverReadTests {
    private final class Lane: DockPreviewLane {
        var pending: [() -> Void] = []
        func run<Answer: Sendable>(_ work: @escaping @Sendable () -> Answer,
                                   then: @escaping @MainActor @Sendable (Answer) -> Void) {
            pending.append { then(work()) }
        }
    }

    @Test("twenty hover ticks admit one worker read and discard a retired answer")
    func boundedWhileBusy() {
        let lane = Lane()
        let hover = DockHoverRead()
        var results = 0
        for _ in 0..<20 {
            hover.request(on: lane, read: { nil }) { _ in results += 1 }
        }
        #expect(lane.pending.count == 1)
        #expect(results == 0)
        hover.invalidate()
        lane.pending.removeFirst()()
        #expect(results == 0)
        hover.request(on: lane, read: { nil }) { _ in results += 1 }
        lane.pending.removeFirst()()
        #expect(results == 1)
    }
}
