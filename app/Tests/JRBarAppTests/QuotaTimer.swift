import AppKit
import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

@MainActor
struct QuotaTimer {
    @Test("G3 a quota-limited context cannot start a capture from the timer alone")
    func deferredFirstCapture() async {
        let hider = MenuBarItemHider()
        let row = CGRect(x: 0, y: 0, width: 1512, height: 33)
        let item = MenuBarItem(id: "Mask", ownerPID: 1234, ownerName: "Example",
                               bounds: CGRect(x: 1201, y: 4, width: 24, height: 24),
                               title: nil, windowID: 0)
        var now = Date(timeIntervalSinceReferenceDate: 1_000)
        var width: CGFloat = 47
        var context = "fixed"
        var calls = 0
        hider.now = { now }
        hider.settings = { .init(enabled: true, sections: ["Mask": .hidden], coverMaterial: .blend) }
        hider.rowRect = { row }
        hider.guessedFitEdge = { 902.5 }
        hider.listItems = { [item] }
        hider.barAppearanceName = { context }
        hider.controlFrames = { .init(hidden: CGRect(x: 1121 - width, y: 4, width: width, height: 24), hiddenGlyph: 17) }
        hider.setControlLength = { _, next in width = next }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.listingIsScanned = { false }
        hider.settleSleep = { _ in }
        hider.captureBar = { _ in calls += 1; return nil }
        hider.shuttersSuppressed = true
        defer { hider.stop() }
        for _ in 0..<25 { now += 1; hider.timerTick() }
        for _ in 0..<8 { await Task.yield() }
        hider.shuttersSuppressed = false
        for index in 1...5 {
            context = "context-\(index)"
            now += 5
            hider.reconcile()
            await hider.blendProbeTask?.value
        }
        let blocked = calls
        now += 3601
        hider.timerTick()
        await hider.blendProbeTask?.value
        let afterTick = calls
        print("G3 deferred context=\(context) before=\(blocked) afterTimer=\(afterTick)")
        #expect(blocked == 4)
        #expect(afterTick == blocked)
    }
}
