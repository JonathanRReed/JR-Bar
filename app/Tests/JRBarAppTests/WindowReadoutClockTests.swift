import Foundation
import JRBarCore
import Observation
import SwiftUI
import Synchronization
import Testing
@testable import JRBarApp

@MainActor
struct WindowReadoutClockTests {
    @Test("one tick evaluates each clocked label and no containing body")
    func tickInvalidations() {
        let core = CoreModel()
        let panel = PanelStore(core: core)
        let overview = OverviewStore(core: core)
        let usage = UsageCenterStore(core: core)
        let start = Date(timeIntervalSince1970: 1_800_000_000)
        panel.now = start
        overview.now = start
        usage.now = start

        let old = WindowReadoutClock()
        old.now = start
        let oldEdits = Mutex(0)
        for _ in 0..<3 {
            withObservationTracking {
                _ = old.now
            } onChange: {
                oldEdits.withLock { $0 += 1 }
            }
        }

        let rootEdits = Mutex(0)
        var rootBodies = 0
        let roots: [() -> Void] = [
            { _ = PanelTitleBar(store: panel).body },
            { _ = OverviewView(store: overview).body },
            { _ = UsageOverviewTable(store: usage, showCost: false, select: { _ in }).body },
        ]
        for root in roots {
            withObservationTracking {
                rootBodies += 1
                root()
            } onChange: {
                rootEdits.withLock { $0 += 1 }
            }
        }

        var labelBodies = 0
        let labels = [panel.readoutClock, overview.readoutClock, usage.readoutClock].map { clock in
            ClockedReadout(clock: clock) { now in
                labelBodies += 1
                return Text(now.description)
            }
        }
        let labelEdits = Mutex(0)
        for label in labels {
            withObservationTracking {
                _ = label.body
            } onChange: {
                labelEdits.withLock { $0 += 1 }
            }
        }
        old.now = start.addingTimeInterval(1)
        panel.now = old.now
        overview.now = old.now
        usage.now = old.now
        #expect(oldEdits.withLock { $0 } == 3)
        #expect(rootEdits.withLock { $0 } == 0)
        #expect(rootBodies == 3)
        #expect(labelEdits.withLock { $0 } == 3)
        for label in labels { _ = label.body }
        #expect(labelBodies == 6)
    }
}
