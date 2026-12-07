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
        let hider: MenuBarItemHider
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

        init(hider: MenuBarItemHider = MenuBarItemHider()) {
            self.hider = hider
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

    @Test func secondaryCoverSeatUpdatesTheGlobalClickAndScrollRow() async throws {
        let utility = MenuBarUtility()
        let bar = Bar(hider: utility.hider)
        bar.hider.onPlan = nil
        bar.hider.onInventoryUpdate = nil
        bar.hider.protectedFrames = { [] }
        bar.hider.obscuredFrames = { [] }
        let reveal = utility.reveal
        reveal.settings = {
            var settings = MenuBarSettings()
            settings.revealOnClick = true
            settings.revealOnScroll = true
            settings.rehideMode = .untilClick
            return settings
        }
        reveal.itemFrames = { [] }
        reveal.revealZone = { nil }
        reveal.clickHandledFrames = { [] }
        reveal.gestureOwnedElsewhere = { _ in false }
        reveal.suppressed = { false }
        reveal.onReveal = {}
        reveal.onHide = {}
        reveal.refreshRowCache()
        bar.row.origin = CGPoint(x: 1440, y: 208)
        bar.settle()
        try #require(bar.hider.usesPositionCovers)

        func checkRow() async throws {
            let row = try #require(reveal.row())
            for event in [NSEvent.EventType.leftMouseDown, .scrollWheel] {
                reveal.cancelReveal()
                reveal.noteGlobalEvent(event, at: CGPoint(x: row.midX, y: row.midY), flags: [])
                #expect(await yieldUntil { reveal.revealed }, "\(event) must reach the secondary row")
            }
        }
        try await checkRow()
        bar.row.origin.y += 180
        bar.step()
        try await checkRow()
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

    @Test("A display change keeps listing until cleared covers can return")
    func displayChangeRetriesUntilCoversReturn() async throws {
        let bar = Bar()
        defer { bar.hider.stop() }
        bar.edge = 374
        bar.hider.shuttersSuppressed = false
        bar.hider.captureBar = { _ in nil }
        bar.hider.listingIsScanned = { true }
        bar.hider.settleSleep = { _ in }
        let wakeGate = TestSignal()
        bar.hider.wakeSleep = { _ in _ = await wakeGate.wait() }
        bar.hider.refreshListingAfterReflow = { [unowned bar] in
            bar.generation += 1
            return true
        }
        bar.listing = bar.items()
        bar.settle()
        try #require(await yieldUntil { bar.hider.hasFreshControlListing })
        bar.step()
        try #require(bar.hider.standingCovers == [4775...4809])

        var displayWork: DispatchWorkItem?
        bar.hider.scheduleDisplayChange = { _, work in displayWork = work }
        bar.hider.readDisplayLayout = { [unowned bar] in
            .init(main: 1, displays: [1: .init(frame: bar.row, scale: 1, notchRight: nil)])
        }
        var attemptedGeneration: Int?
        var refreshCanFinish = false
        bar.hider.refreshListingAfterReflow = { [unowned bar] in
            attemptedGeneration = bar.generation
            guard refreshCanFinish else { return false }
            bar.generation += 1
            return true
        }
        bar.row.origin.y = 480
        bar.right -= 56
        bar.hider.displaysChanged()
        try #require(displayWork).perform()
        bar.step(MenuBarWakeRecovery.quiet + 0.1)
        try #require(await yieldUntil { attemptedGeneration != nil })
        #expect(bar.hider.standingCovers.isEmpty)

        var waits: [TimeInterval] = []
        let loop = MenuBarListingLoop(
            visible: { true }, trusted: { true },
            scan: {
                let items = bar.items()
                bar.listing = items
                bar.generation += 1
                return items
            },
            activity: { 0 }, afterScan: { bar.hider.inventoryDidRefresh() },
            sleep: { seconds in
                waits.append(seconds)
                guard seconds.isFinite else { return }
                refreshCanFinish = waits.count == 3
                let generation = bar.generation
                _ = await yieldUntil { attemptedGeneration == generation }
            },
            needsFallbackScan: { bar.hider.inventoryNeeded },
            keepGoing: { waits.count < 3 })
        await loop.run()
        #expect(waits == [2, 2, 300])
        #expect(bar.hider.hasFreshControlListing)
        #expect(bar.hider.standingCovers == [4719...4753])
    }

    @Test("Native re-hide writes a capped spacer while recording holds the mode")
    func nativeRehideDuringRecording() {
        let bar = Bar()
        bar.right -= 56
        bar.settle()
        #expect(bar.writes == [2500])
        bar.hider.reveal([.hidden])
        bar.indicator = true
        bar.right += 56
        bar.hider.hide()
        #expect(bar.writes == [2500, 24, 2536])
        bar.step()
        #expect(!bar.hider.usesPositionCovers)
        #expect(!bar.hider.lastPlan.positionHidingUnavailable)
    }

    @Test("A refused native spacer leaves the covers and divider in place")
    func exhaustedBudgetKeepsCoverMode() {
        let bar = Bar()
        bar.settle()
        for _ in 0..<5 {
            bar.right -= 56
            bar.step()
            bar.step()
            bar.right += 56
            bar.step()
            bar.step()
        }
        #expect(bar.writes.count == 11)
        #expect(bar.hider.usesPositionCovers)
        bar.right -= 56
        bar.step()
        bar.step()
        #expect(bar.hider.writeBudget.held?.length == 24)
        #expect(bar.hider.usesPositionCovers)
        #expect(bar.writes.count == 11)
        #expect(bar.hider.lastPlan.hiddenCovers == [4724...4748])
    }

    @Test("Startup waits for a complete listing and counts live activity room",
          arguments: [false, true])
    func startupUsesCompleteInventory(complete: Bool) {
        let bar = Bar()
        bar.complete = complete
        if complete { bar.pillWidth = 49 }
        bar.hider.prepareBoundary()
        #expect(!bar.hider.usesPositionCovers)
        if complete {
            bar.settle()
            #expect(bar.writes == [2493])
        } else {
            bar.complete = true
            bar.hider.prepareBoundary()
            #expect(bar.hider.usesPositionCovers)
        }
    }
}
