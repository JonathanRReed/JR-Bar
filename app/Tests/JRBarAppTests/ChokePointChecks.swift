import AppKit
import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

@MainActor
@Test("blend admission is invariant to the origin of the elapsed clock")
func captureClockOrigin() async {
    for distinctOrigin in [false, true] {
        let bar = R10HiderTests.Bar()
        let hider = bar.hider
        var captures = 0
        hider.now = { [unowned bar] in Date(timeIntervalSinceReferenceDate: 800_000_000 + Double(bar.second)) }
        hider.elapsedSource = { [unowned bar] in
            Double(bar.second) + (distinctOrigin ? 0 : 800_000_000)
        }
        hider.settleSleep = { _ in }
        hider.barAppearanceName = { "fixed" }
        hider.settings = { MenuBarSettings(enabled: true, sections: ["Mask": .hidden], coverMaterial: .blend) }
        hider.listItems = { [unowned bar] in bar.items() + [bar.item("Mask", at: bar.right + 80, width: 24)] }
        hider.captureBar = { _ in captures += 1; return nil }
        bar.tick(25)
        for _ in 0..<8 { await Task.yield() }
        hider.shuttersSuppressed = false
        hider.reconcile()
        await hider.blendProbeTask?.value
        bar.tick(90)
        await hider.blendProbeTask?.value
        print("P4 capture clocks distinct=\(distinctOrigin) width=\(bar.length) writes=\(bar.writes.count) covers=\(hider.standingCovers) calls=\(captures)")
        #expect(captures == 1)
        hider.stop()
    }
}

@MainActor
@Test("an unchanged user reveal cannot exempt a subsequent automatic rehide")
func noOpGestureToken() {
    let bar = R10HiderTests.Bar()
    let hider = bar.hider
    bar.tick(25)
    hider.reveal([.hidden], by: .person)
    let initialWrites = bar.writes.count
    let initialBudget = hider.writeBudget.writes.count
    hider.reveal([.hidden], by: .person)
    #expect(bar.writes.count == initialWrites)
    hider.hide(by: .automatic)
    let writes = Array(bar.writes.dropFirst(initialWrites)).map(\.1)
    let charged = hider.writeBudget.writes.count - initialBudget
    print("P4 token automatic writes=\(writes) charged=\(charged)")
    #expect(writes == [218])
    #expect(charged == writes.count)
}

@Test("translation of an old width does not confirm a host expansion")
func translatedFrameIsNotWidthConfirmation() {
    let oldFrame = CGRect(x: 1043, y: 4, width: 80, height: 24)
    let translated = oldFrame.offsetBy(dx: -56, dy: 0)
    let host = MenuBarItemHider.spanLanded(frame: translated, startFrame: oldFrame, width: nil)
    let internalWrite = MenuBarItemHider.spanLanded(frame: translated, startFrame: oldFrame, width: 140)
    print("P4 span hostReleased=\(host) hiderReleased=\(internalWrite) observed=\(translated.width) written=140")
    #expect(!host)
    #expect(!internalWrite)
}
