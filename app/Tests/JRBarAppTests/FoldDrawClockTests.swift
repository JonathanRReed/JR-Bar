import Foundation
import Testing
@testable import JRBarApp

/// The fold's single draw clock: the display-link driver that exists only
/// while something moves, the policy that says when that is, and the gate
/// that never silently drops a wanted frame. No screen, no GPU, no timer:
/// the link is a counter and the clock is the loop.
@Suite("Fold draw clock")
@MainActor
struct FoldDrawClockTests {
    final class FakeLink: FoldTickLink {
        var invalidated = false
        func invalidate() { invalidated = true }
    }

    /// A factory that counts the links it makes.
    @MainActor
    final class Links {
        private(set) var made: [FakeLink] = []
        var live: Int { made.filter { !$0.invalidated }.count }
        func make() -> FoldTickLink {
            let link = FakeLink()
            made.append(link)
            return link
        }
    }

    @Test("no link is made, kept or ticked while nothing is wanted")
    func idleMakesNoLink() {
        let links = Links()
        let driver = FoldTickDriver { _ in links.make() }
        for _ in 0..<1000 {
            #expect(driver.update(wanted: false) == .unchanged)
        }
        #expect(links.made.isEmpty)
        #expect(!driver.isRunning)
        #expect(!driver.stop())
    }

    @Test("a wanted tick makes one link, keeps it, and tears it down when it is not wanted")
    func lifecycle() {
        let links = Links()
        let driver = FoldTickDriver { _ in links.make() }
        #expect(driver.update(wanted: true) == .started)
        for _ in 0..<100 { #expect(driver.update(wanted: true) == .unchanged) }
        #expect(links.made.count == 1 && driver.isRunning)
        #expect(driver.update(wanted: false) == .stopped)
        #expect(links.made[0].invalidated && !driver.isRunning)
        #expect(driver.update(wanted: false) == .unchanged)
        #expect(driver.update(wanted: true) == .started)
        #expect(links.made.count == 2, "a new gesture is a new link")
        #expect(driver.stop())
        #expect(links.live == 0)
    }

    @Test("releasing the driver invalidates its active display link")
    func teardown() {
        let links = Links()
        var driver: FoldTickDriver? = FoldTickDriver { _ in links.make() }
        #expect(driver?.update(wanted: true) == .started)
        #expect(links.live == 1)
        driver = nil
        #expect(links.live == 0)
    }

    @Test("with no screen to tick on, nothing starts")
    func noScreen() {
        let driver = FoldTickDriver { _ in nil }
        #expect(driver.update(wanted: true) == .unchanged)
        #expect(!driver.isRunning)
    }

    @Test("a tick reaches the toy with the frame time the link gave it")
    func tickDelivery() {
        var captured: (@MainActor (TimeInterval) -> Void)?
        let driver = FoldTickDriver { onTick in
            captured = onTick
            return FakeLink()
        }
        var seen: [TimeInterval] = []
        driver.onTick = { seen.append($0) }
        _ = driver.update(wanted: true)
        captured?(10.5)
        captured?(10.508)
        #expect(seen == [10.5, 10.508])
    }

    @Test("the policy wants a tick only while something moves or shows")
    func policy() {
        func wants(armed: Bool = true, target: Double = 0, shown: Double = 0, motion: Bool = true,
                   ease: Bool = true, blackout: Bool = false, fading: Bool = false) -> Bool {
            FoldTickPolicy.wantsTick(armed: armed, targetDelta: target, displayedDelta: shown,
                                     motionAtRest: motion, easeAtRest: ease,
                                     blackout: blackout, entryFading: fading)
        }
        #expect(!wants(), "everything at rest: no clock")
        #expect(!wants(armed: false, target: 1, shown: 1, motion: false, blackout: true),
                "not armed: never")
        #expect(wants(target: 0.1))
        #expect(wants(shown: 0.1))
        #expect(!wants(shown: 0.001), "a hair of delta shows nothing")
        #expect(wants(motion: false))
        #expect(wants(ease: false))
        #expect(wants(blackout: true))
        #expect(wants(fading: true))
    }

    // MARK: Draw gate

    @Test("two frames may be in flight; a third is owed, not dropped")
    func gateCoalesces() {
        var gate = FoldDrawGate()
        let first = gate.request()
        let second = gate.request()
        let third = gate.request()
        #expect(first && second)
        #expect(!third, "the GPU is full")
        #expect(gate.owed)
        // Asking again while full still owes just one frame.
        let fourth = gate.request()
        let fifth = gate.request()
        #expect(!fourth && !fifth)
        let handedBack = gate.finished()
        #expect(handedBack, "the first to land hands the owed frame back")
        #expect(!gate.owed)
        let room = gate.request()
        #expect(room, "and there is room for it")
        let nothingOwed = gate.finished()
        let drained = gate.finished()
        #expect(!nothingOwed && !drained, "nothing owed: nothing to redraw")
        #expect(gate.inFlight == 0)
        let stray = gate.finished()
        #expect(!stray)
        #expect(gate.inFlight == 0, "a stray finish cannot go negative")
    }
}
