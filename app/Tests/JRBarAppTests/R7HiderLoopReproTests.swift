import AppKit
import Testing
@testable import JRBarApp

/// R7 reproduction (scratch, not in the repo). The divider's resting right
/// edge is recorded while the bar is shifted 36 pt left, the shift ends, and
/// later the bar has 200 pt of real room while the plan asks for 218. With no
/// right-hand neighbour readable while the divider is parked, recovery
/// measures room from the stale resting edge (182), clears its temporary cap,
/// and the plan grows back to 218. Expect a bounded episode; the loop shows
/// as writes alternating 218/182 for as long as the clock runs.
@MainActor
@Suite("R7 hider loop reproduction", .serialized)
struct R7HiderLoopReproTests {
    @Test("a stale resting edge with no neighbour cannot alternate lengths")
    func staleRestDoesNotLoop() {
        let row = CGRect(x: 0, y: 0, width: 1512, height: 33)
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var length: CGFloat = 47
        var shift: CGFloat = 0
        var trueLimit: CGFloat = 0
        var writes: [CGFloat] = []
        func right() -> CGFloat { 1121 - shift }
        func fits() -> Bool { right() - length >= trueLimit }
        hider.rowRect = { row }
        hider.guessedFitEdge = { 902.5 }
        hider.listItems = { [] }
        hider.controlFrames = {
            .init(hidden: CGRect(x: right() - length, y: fits() ? 4.5 : 970, width: length, height: 24),
                  hiddenGlyph: 17)
        }
        hider.setControlLength = { _, next in length = next; writes.append(next) }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.shuttersSuppressed = true
        hider.spacerCeiling = { .infinity }
        hider.listingIsScanned = { false }
        func ticks(_ seconds: Int) { for _ in 0..<seconds { clock += 1; hider.reconcile() } }

        shift = 36          // the resting edge is first seen on a shifted bar
        ticks(25)
        shift = 0           // the shift ends; the seat is drawn further right
        ticks(10)
        trueLimit = 1121 - 200   // only 200 pt of real room; the plan wants 218
        let before = writes.count
        ticks(120)
        let episode = Array(writes[before...])
        print("R7 repro writes after the room shrank: \(episode)")
        #expect(episode.count <= 8, "lengths written in two minutes: \(episode)")
    }
}
