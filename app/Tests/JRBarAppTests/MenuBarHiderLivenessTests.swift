import AppKit
import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

/// What the guarantees must never cost: the icon's recovery is never
/// refused, a capture that never answers cannot freeze the bar, and a
/// colour context is read once — never again on the timer. Every clock is
/// cranked by hand on R10's bar model.
@MainActor
@Suite("Menu Bar — the guarantees never freeze the icon or the bar", .serialized, .hangGuard)
struct MenuBarHiderLivenessTests {
    typealias Bar = R10HiderTests.Bar

    /// A bar with room that shrinks 6 pt every two passes until the write
    /// budget is spent and a hold stands (R10's hold fixture).
    private func heldBar() -> Bar {
        let bar = Bar()
        bar.display = 2
        bar.menuRight = 1000
        bar.hider.holdsMenuRoom = { false }
        bar.tick(5)
        for _ in 0..<20 {
            if bar.hider.writeBudget.held != nil { break }
            bar.menuRight -= 6
            bar.tick(2)
        }
        return bar
    }

    @Test("with the budget spent and a hold in force, an icon that is not drawn still folds within the bound")
    func recoveryIsNeverRefused() {
        let bar = heldBar()
        let until = bar.hider.writeBudget.held?.until
        #expect(until != nil, "the fixture spends the budget")
        #expect(bar.length > 17)
        // The bar loses room: the held length no longer draws, the mark does.
        while bar.drawn, bar.menuRight < 1400 { bar.menuRight += 2 }
        #expect(!bar.drawn && bar.drawable, "the icon is missing and the mark would fit")
        var passes = 0
        while !bar.drawn, passes < 20 {
            bar.tick()
            passes += 1
        }
        let stillHeld = bar.hider.writeBudget.held.map { bar.hider.elapsedNow() < $0.until } ?? false
        print("P5 recovery under a hold: passes=\(passes) length=\(bar.length) held=\(stillHeld)")
        #expect(bar.drawn)
        #expect(bar.length == 17, "it folded to the bare mark")
        #expect(passes <= MenuBarHiderGuaranteeTests.iconBound)
        #expect(stillHeld, "the hold was in force the whole time")
    }

    @Test("a capture whose backend never answers is abandoned: the lease lets go, the cover keeps its safe colour")
    func hungCaptureIsAbandoned() async {
        let bar = Bar()
        bar.display = 2
        bar.menuRight = 1000
        bar.hider.holdsMenuRoom = { false }
        var context = "glass"
        var calls = 0
        var pending: [CheckedContinuation<CGImage?, Never>] = []
        bar.hider.settings = { MenuBarSettings(enabled: true, sections: ["Mask": .hidden], coverMaterial: .blend) }
        bar.hider.listItems = { [unowned bar] in bar.items() + [bar.item("Mask", at: bar.right + 80, width: 24)] }
        bar.hider.barAppearanceName = { context }
        bar.hider.settleSleep = { _ in }
        bar.hider.captureBar = { _ in
            calls += 1
            return await withCheckedContinuation { pending.append($0) }
        }
        defer { bar.hider.stop() }
        bar.tick(25)
        for _ in 0..<8 { await Task.yield() }
        bar.hider.shuttersSuppressed = false
        bar.hider.reconcile()
        for _ in 0..<8 { await Task.yield() }
        #expect(calls == 1)
        #expect(bar.hider.captureLeaseHeld())
        let covers = bar.hider.standingCovers
        #expect(!covers.isEmpty)
        // Room comes back while the backend hangs: nothing automatic is
        // written under the lease.
        let before = bar.writes.count
        bar.menuRight -= 40
        bar.tick(Int(MenuBarItemHider.blendLeaseLimit) - 2)
        #expect(bar.writes.count == before, "the lease holds the writer")
        #expect(bar.hider.standingCovers == covers, "and the covers")
        // Past the limit the capture is abandoned and the bar goes on.
        bar.tick(4)
        #expect(!bar.hider.captureLeaseHeld())
        #expect(bar.hider.coverAppearance.blendHex.isEmpty, "the cover keeps the material")
        bar.tick(30)
        #expect(bar.writes.count > before, "automatic widths are written again")
        // No other capture while the abandoned one has not answered.
        context = "opaque"
        bar.hider.reconcile()
        for _ in 0..<8 { await Task.yield() }
        #expect(calls == 1)
        // It answers at last: its colour is discarded, and the backend is free.
        let late = pending
        pending = []
        late.forEach { $0.resume(returning: Self.solid()) }
        for _ in 0..<8 { await Task.yield() }
        #expect(bar.hider.coverAppearance.blendHex.isEmpty, "a late answer colours nothing")
        bar.hider.captureBar = { _ in calls += 1; return Self.solid() }
        context = "glass-again"
        bar.tick(4)
        bar.hider.reconcile()
        if let task = bar.hider.blendProbeTask { await task.value }
        print("P5 hung capture calls=\(calls) hex=\(bar.hider.coverAppearance.blendHex)")
        #expect(calls == 2, "the next context reads once the backend has answered")
    }

    @Test("a colour context is read once: a failed read is never retried on the timer, and nothing reads on a schedule")
    func oneReadPerContext() async {
        let bar = Bar()
        bar.offRow = false
        var context = "first"
        var calls = 0
        bar.hider.settings = { MenuBarSettings(enabled: true, sections: ["Mask": .hidden], coverMaterial: .blend) }
        bar.hider.listItems = { [unowned bar] in bar.items() + [bar.item("Mask", at: bar.right + 80, width: 24)] }
        bar.hider.barAppearanceName = { context }
        bar.hider.settleSleep = { _ in }
        bar.hider.captureBar = { _ in calls += 1; return nil }
        defer { bar.hider.stop() }
        bar.tick(25)
        for _ in 0..<8 { await Task.yield() }
        bar.hider.shuttersSuppressed = false
        bar.hider.reconcile()
        if let task = bar.hider.blendProbeTask { await task.value }
        #expect(calls == 1)
        // An hour of ticks after a failed read: not one more.
        for _ in 0..<3_600 {
            bar.tick()
            if let task = bar.hider.blendProbeTask { await task.value }
        }
        #expect(calls == 1, "a failed read waits for a new context")
        // A new context is read once, on the first pass that finds it.
        context = "second"
        for _ in 0..<600 {
            bar.tick()
            if let task = bar.hider.blendProbeTask { await task.value }
        }
        #expect(calls == 2)
    }

    private static func solid() -> CGImage? {
        let canvas = CGContext(data: nil, width: 4, height: 4, bitsPerComponent: 8, bytesPerRow: 16,
                               space: CGColorSpaceCreateDeviceRGB(),
                               bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        canvas?.setFillColor(red: 0.2, green: 0.3, blue: 0.4, alpha: 1)
        canvas?.fill(CGRect(x: 0, y: 0, width: 4, height: 4))
        return canvas?.makeImage()
    }
}
