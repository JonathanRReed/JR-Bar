import AppKit
import Foundation
import Testing
@testable import JRBarApp

@MainActor
struct HoldGestureTest {
    @Test("a user's rehide is not constrained by an active automatic hold")
    func activeHoldGesture() {
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var length: CGFloat = 47
        var edge: CGFloat = 1054
        var writes: [CGFloat] = []
        hider.now = { clock }
        hider.rowRect = { CGRect(x: 0, y: 0, width: 1440, height: 24) }
        hider.controlFrames = { .init(hidden: CGRect(x: 1121 - length, y: 2, width: length, height: 20), hiddenGlyph: 17) }
        hider.setControlLength = { _, next in length = next; writes.append(next) }
        hider.guessedFitEdge = { edge }
        hider.holdsMenuRoom = { false }
        hider.spacerCeiling = { .infinity }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.listingIsScanned = { false }
        hider.listItems = { [] }
        hider.shuttersSuppressed = true
        defer { hider.stop() }

        for _ in 0..<5 { clock += 1; hider.reconcile() }
        for _ in 0..<20 {
            if hider.writeBudget.holding(at: clock) { break }
            edge -= 6
            for _ in 0..<2 { clock += 1; hider.reconcile() }
        }
        let active = hider.writeBudget.holding(at: clock)
        let held = length
        let target = 1121 - edge
        let before = writes.count
        hider.reveal([.hidden])
        let open = length
        hider.hide()
        let close = length
        let gestureWrites = Array(writes.dropFirst(before))
        print("G1 active gesture held=\(held) target=\(target) activeBefore=\(active) open=\(open) close=\(close) widths=\(gestureWrites) activeAfter=\(hider.writeBudget.holding(at: clock))")
        #expect(active)
        #expect(open == 17)
        #expect(close == target)
    }
}
