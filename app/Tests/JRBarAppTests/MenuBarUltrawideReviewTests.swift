import AppKit
import JRBarCore
import JRBarTestSupport
import Testing
@testable import JRBarApp

@MainActor
@Suite("Ultrawide divider transitions", .serialized, .hangGuard)
struct MenuBarUltrawideReviewTests {
    @MainActor
    private final class Bar {
        let hider = MenuBarItemHider()
        var row = CGRect(x: 0, y: 0, width: 5120, height: 24)
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var right: CGFloat = 4930
        var edge: CGFloat = 2374
        var length: CGFloat = 24
        var indicator = false
        var pillWidth: CGFloat = 0
        var writes: [CGFloat] = []
        var listing: [MenuBarItem]?
        var generation = 0
        var complete = true
        var pointerHeld = false

        init() {
            hider.now = { [unowned self] in self.clock }
            hider.rowRect = { [unowned self] in self.row }
            hider.controlFrames = { [unowned self] in
                .init(hidden: CGRect(x: self.right - self.length, y: self.row.minY,
                                     width: self.length, height: self.row.height))
            }
            hider.allowsPositionCovers = { true }
            hider.guessedFitEdge = { [unowned self] in self.edge }
            hider.spacerCeiling = { 2536 }
            hider.edgeKey = { "wide" }
            hider.listingIsScanned = { false }
            hider.listingIsComplete = { [unowned self] in self.complete }
            hider.listingGeneration = { [unowned self] in self.generation }
            hider.listItems = { [unowned self] in self.listing ?? self.items() }
            hider.setControlLength = { [unowned self] _, length in
                self.length = length
                self.writes.append(length)
            }
            hider.barShowing = { true }
            hider.barIsVisible = { true }
            hider.recordingIndicatorShown = { [unowned self] in self.indicator }
            hider.pointerHolds = { [unowned self] in self.pointerHeld }
            hider.shuttersSuppressed = true
        }

        func items() -> [MenuBarItem] {
            let x = right - 150 - (length - 24)
            let y = x >= edge + pillWidth ? row.minY : -100_000
            var items = [Self.item("Left", x: x, y: y),
                         Self.item("Right", x: right + 8, y: row.minY)]
            if pillWidth > 0 {
                items.append(Self.item("Pill", x: edge, y: row.minY, width: pillWidth,
                                       subrole: "AXLiveActivity"))
            }
            return items
        }

        static func item(_ id: String, x: CGFloat, y: CGFloat = 0, width: CGFloat = 24,
                         subrole: String? = nil) -> MenuBarItem {
            .init(id: id, ownerPID: 501, ownerName: "Synthetic",
                  bounds: CGRect(x: x, y: y, width: width, height: 24),
                  title: nil, windowID: 0, subrole: subrole)
        }

        func step(_ seconds: TimeInterval = 1.1) {
            clock += seconds
            hider.reconcile()
        }

        func settle() {
            for _ in 0..<5 { step() }
        }
    }

    @Test("A recording shift never changes the divider mode, even on re-hide")
    func holdsModeDuringRecording() {
        let bar = Bar()
        bar.settle()
        #expect(bar.hider.lastPlan.hiddenCovers == [4780...4804])
        bar.indicator = true
        bar.right -= 56
        bar.step()
        #expect(bar.hider.usesPositionCovers)
        #expect(bar.hider.lastPlan.hiddenCovers == [4724...4748])
        bar.step()
        bar.hider.reveal([.hidden])
        bar.hider.hide()
        #expect(bar.writes == [24])
        #expect(bar.hider.usesPositionCovers)
        bar.right += 56
        bar.indicator = false
        bar.step()
        #expect(bar.hider.lastPlan.hiddenCovers == [4780...4804])
    }

    @Test("A mode change waits for two passes and the last write's cooldown",
          arguments: [false, true])
    func agreesBeforeChangingMode(pill: Bool) {
        let bar = Bar()
        bar.settle()
        if pill { bar.pillWidth = 49 } else { bar.right -= 32 }
        bar.step()
        #expect(bar.writes == [24])
        #expect(bar.hider.usesPositionCovers)
        #expect(!bar.hider.lastPlan.hiddenCovers.isEmpty)
        bar.step()
        let nativeLength: CGFloat = pill ? 2493 : 2524
        #expect(bar.writes == [24, nativeLength])
        #expect(!bar.hider.usesPositionCovers)
        bar.pillWidth = 0
        bar.right = 4930
        bar.step(0.1)
        #expect(!bar.hider.usesPositionCovers)
        bar.step(0.1)
        #expect(bar.writes == [24, nativeLength])
        bar.step(1)
        #expect(bar.writes == [24, nativeLength, 24])
        #expect(bar.hider.usesPositionCovers)
    }

    @Test("A moved divider clears covers until Accessibility reads that seat")
    func oldListingCannotCoverMovedBar() async throws {
        let bar = Bar()
        bar.edge = 374
        bar.hider.shuttersSuppressed = false
        bar.hider.captureBar = { _ in nil }
        bar.hider.listingIsScanned = { true }
        bar.hider.settleSleep = { _ in }
        bar.hider.refreshListingAfterReflow = { [unowned bar] in
            bar.generation += 1
            return true
        }
        bar.listing = bar.items()
        bar.step()
        #expect(bar.hider.blendProbeTask == nil)
        bar.settle()
        try #require(await yieldUntil { bar.hider.hasFreshControlListing })
        bar.step()
        try #require(bar.hider.usesPositionCovers)
        #expect(bar.hider.standingCovers == [4775...4809])

        bar.right -= 56
        bar.hider.refreshListingAfterReflow = { false }
        bar.step()
        #expect(bar.hider.standingCovers.isEmpty)
        bar.step()
        #expect(bar.hider.standingCovers.isEmpty)
        bar.hider.refreshListingAfterReflow = { [unowned bar] in
            bar.listing = bar.items() + [Bar.item("Pill", x: 4782, width: 30, subrole: "AXLiveActivity")]
            bar.generation += 1
            return true
        }
        bar.hider.scheduleSettle(refreshListing: true)
        try #require(await yieldUntil { bar.hider.hasFreshControlListing })
        bar.step()
        #expect(bar.hider.standingCovers == [4719...4753])
    }

    @Test("A display change lifts covers even while the pointer is held")
    func clearsCoversBeforeDisplayDebounce() {
        let bar = Bar()
        bar.edge = 374
        bar.hider.shuttersSuppressed = false
        bar.hider.captureBar = { _ in nil }
        bar.hider.scheduleDisplayChange = { _, _ in }
        bar.settle()
        #expect(bar.hider.usesPositionCovers)
        #expect(bar.hider.standingCovers == [4780...4804])
        bar.pointerHeld = true
        bar.row.origin.y = 480
        bar.hider.displaysChanged()
        #expect(bar.hider.standingCovers.isEmpty)
    }
}
