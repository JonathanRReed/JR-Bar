import AppKit
import Foundation
import SwiftUI
import Testing
import JRBarCore
@testable import JRBarApp

/// What the island does with a pointer, on a hand-cranked clock: the
/// swell answers in the first frame, a short dwell opens the card, a
/// pointer that leaves first cancels it, a click on the swollen notch
/// opens at once, and a card is not folded under a hand that strays a
/// few points off its edge. Nothing here moves a real pointer: the
/// pointer's place is a seam.
@Suite("Notch hover intent")
@MainActor
struct NotchHoverIntentTests {
    /// A pointer's place a closure can read and a test can move.
    private final class Pointer: @unchecked Sendable {
        var value: CGPoint
        init(_ value: CGPoint) { self.value = value }
    }

    private func makeToy(reduceMotion: Bool = false) -> (toy: NotchToy, store: ToysStore, timers: ManualTimers) {
        var state = ToysState()
        state.notch = NotchSettings(enabled: true, provider: .jrbar, islandEnabled: true)
        let core = CoreModel()
        let store = ToysStore(core: core, settings: SettingsStore(core: core), state: state,
                              cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        let toy: NotchToy = store.notch
        toy.islandVisible = true
        toy.menuBarHidden = { false }
        toy.reduceMotion = { reduceMotion }
        let timers = ManualTimers()
        toy.hoverTimer = { delay, work in timers.arm(delay, work) }
        return (toy, store, timers)
    }

    @Test("repeated leave events keep the original collapse deadline")
    func repeatedLeavesDoNotPostponeCollapse() {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        toy.pointerLocation = { CGPoint(x: -10000, y: -10000) }
        toy.expand(held: false)
        toy.setHovered(false)
        timers.advance(by: NotchMotion.collapseDelay * 0.6)
        toy.setHovered(false)
        timers.advance(by: NotchMotion.collapseDelay * 0.5)
        #expect(!toy.islandExpanded)
        #expect(timers.live == 0)
    }

    @Test("native stage hover cannot rearm a card while the band owns menu hover")
    func bandIsSoleHoverOwner() {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        toy.bandHandlesHover = true
        toy.setHovered(true)
        timers.advance(by: 1)
        #expect(!toy.hoverHeld)
        #expect(!toy.islandExpanded)
        toy.bandHover(true)
        toy.setHovered(false)
        #expect(toy.hoverHeld)
        toy.bandHover(false)
        toy.setHovered(true)
        timers.advance(by: 1)
        #expect(!toy.hoverHeld)
        #expect(!toy.islandExpanded)
        #expect(timers.live == 0)
    }

    @Test("native hover resumes when the band is hidden")
    func standaloneHoverStillWorks() {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        toy.bandHandlesHover = true
        toy.setHovered(true)
        #expect(!toy.hoverHeld)
        toy.bandHandlesHover = false
        toy.setHovered(true)
        timers.advance(by: 1)
        #expect(toy.islandExpanded)
    }

    @Test("band appearance cancels a native dwell before a stationary menu reveal")
    func bandAppearanceRetiresNativeDwell() {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        toy.setHovered(true)
        #expect(toy.hoverHeld)
        toy.bandHandlesHover = true
        #expect(!toy.hoverHeld)
        timers.advance(by: 1)
        #expect(!toy.islandExpanded)
        #expect(timers.live == 0)
    }

    @Test("live content holds height until a page turn or the next open")
    func expandedHeightStaysPut() {
        let (toy, store, _) = makeToy()
        defer { withExtendedLifetime(store) {} }
        toy.expand(held: false)
        var measured: CGFloat = 240
        let measure = { measured }
        let first = toy.expandedContentHeight(width: 321, measure: measure)
        measured = 440
        #expect(toy.expandedContentHeight(width: 321, measure: measure) == first)
        toy.cardModel.show(.shelf)
        #expect(toy.expandedContentHeight(width: 321, measure: measure) == 440)
        measured = 180
        #expect(toy.expandedContentHeight(width: 321, measure: measure) == 440)
        toy.collapseIsland()
        toy.expand(held: false)
        #expect(toy.expandedContentHeight(width: 321, measure: measure) == 180)
    }

    @Test("the open card closes up under rows that left, and reopens no further than it began")
    func openCardFollowsItsContent() {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        toy.cardProbe = { 440 }
        toy.expand(held: true)
        func height() -> CGFloat { toy.expandedContentHeight(width: toy.expandedCardWidth) { 440 } }
        #expect(height() == 440)
        // An ask is answered; a row that blinks on the way never shows.
        toy.cardContentChanged(to: 300)
        #expect(height() == 440)
        toy.cardContentChanged(to: 305)
        timers.advance(by: 1)
        #expect(height() == 305)
        #expect(toy.desiredFrame?.height == toy.cardTopPad + 305, "the card itself closed up")
        toy.cardContentChanged(to: 500)
        timers.advance(by: 1)
        #expect(height() == 440, "more rows scroll inside")
        toy.cardProbe = { 420 }
        toy.cardModel.show(.shelf)
        #expect(toy.desiredFrame?.height == toy.cardTopPad + 420, "a page turn sizes the card at once")
        toy.cardContentChanged(to: 500)
        timers.advance(by: 1)
        #expect(height() == 500, "the Shelf holds what the person put there")
        toy.cardContentChanged(to: 200)
        toy.collapseIsland()
        timers.advance(by: 1)
        toy.expand(held: true)
        #expect(height() == 420, "the next open starts fresh")
    }

    @Test("the card on screen says how tall its rows are, and loses the empty space under them")
    func drawnCardClosesUp() throws {
        let (toy, store, timers) = makeToy(reduceMotion: true)
        defer { withExtendedLifetime(store) {} }
        // Taller than the rows, and short enough for a 768 point screen.
        toy.cardProbe = { 600 }
        toy.expand(held: true)
        #expect(toy.desiredFrame?.height == toy.cardTopPad + 600)
        let host = NSHostingView(rootView: NotchIslandView(toy: toy))
        host.frame = CGRect(x: 0, y: 0, width: 400, height: 960)
        host.layoutSubtreeIfNeeded()
        timers.advance(by: 1)
        let content = try #require(toy.desiredFrame).height - toy.cardTopPad
        #expect(content > 60 && content < 500, "\(content)")
    }

    @Test("an open card is measured again when the calendar or reminders first appear", arguments: [true, false])
    func lateRowGrowsTheOpenCard(calendar: Bool) {
        let (toy, store, _) = makeToy()
        defer { withExtendedLifetime(store) {} }
        let appear = { calendar ? toy.cardModel.calendar.onRowAppeared?() : toy.cardModel.reminders.onRowAppeared?() }
        toy.expand(held: false)
        #expect(toy.expandedContentHeight(width: 321) { 180 } == 180)
        _ = appear()
        #expect(toy.expandedContentHeight(width: 321) { 290 } == 290)
        toy.collapseIsland()
        _ = appear()
        #expect(!toy.islandExpanded)
    }

    @Test("hover-to-open has one shape transition instead of a preliminary size bump")
    func dwellKeepsRestingShape() throws {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        let resting = try #require(toy.islandFrame(face: .idle))
        toy.setHovered(true)
        #expect(toy.islandHoverPeek)
        #expect(toy.islandFrame(face: .idle) == resting)
        timers.advance(by: 0.05)
        #expect(!toy.islandExpanded)
        #expect(toy.islandFrame(face: .idle) == resting)
        timers.advance(by: 0.2)
        #expect(toy.islandExpanded)
    }

    @Test("a short dwell opens the card, and a pointer that leaves first cancels it")
    func dwellOpensAndLeavingCancels() {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        toy.setHovered(true)
        timers.advance(by: 0.05)
        toy.setHovered(false)
        timers.advance(by: 1)
        #expect(!toy.islandExpanded, "a graze on the notch is not an open")
        #expect(!toy.islandHoverPeek, "and the swell has settled")
        #expect(timers.live == 0)
        toy.setHovered(true)
        timers.advance(by: NotchSettings.defaultHoverOpenDelay + 0.001)
        #expect(toy.islandExpanded, "resting past the dwell opens it")
    }

    @Test("a click on the swollen notch opens at once, with nothing left armed")
    func clickOpensImmediately() {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        toy.setHovered(true)
        #expect(toy.islandHoverPeek)
        toy.islandTapped()
        #expect(toy.islandExpanded, "no waiting out the dwell")
        #expect(toy.expandHeld, "a click is a deliberate open")
        timers.advance(by: 1)
        #expect(toy.islandExpanded, "the dwell that was armed does nothing more")
        #expect(timers.live == 0)
    }

    @Test("a pointer riding the notch's edge does not shiver the swell")
    func edgeJitterKeepsTheSwell() {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        store.state.notch.expandOnHover = false
        toy.setHovered(true)
        let frame = toy.desiredFrame
        for _ in 0..<6 {
            toy.setHovered(false)
            timers.advance(by: NotchMotion.swellGrace * 0.4)
            #expect(toy.islandHoverPeek, "off the edge for less than the grace is not a leave")
            toy.setHovered(true)
            timers.advance(by: NotchMotion.swellGrace * 0.4)
        }
        #expect(toy.islandHoverPeek)
        #expect(toy.desiredFrame == frame, "the frame never moved")
        toy.setHovered(false)
        timers.advance(by: NotchMotion.swellGrace + 0.001)
        #expect(!toy.islandHoverPeek, "a real leave lets it settle after the grace")
        #expect(timers.live == 0)
    }

    @Test("a hand that strays a few points off the card does not fold it; one that leaves does")
    func leaveSlopHoldsTheCard() {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        toy.setHovered(true)
        timers.advance(by: 0.2)
        #expect(toy.islandExpanded)
        let card = CGRect(x: 600, y: 560, width: 320, height: 422)
        toy.desiredFrame = card
        let pointer = Pointer(CGPoint(x: card.midX, y: card.minY - NotchMotion.leaveSlop * 0.5))
        toy.pointerLocation = { pointer.value }
        toy.setHovered(false)
        timers.advance(by: NotchMotion.collapseDelay + 0.001)
        #expect(toy.islandExpanded, "a few points under the foot is still on the card")
        timers.advance(by: NotchMotion.collapseDelay + 0.001)
        #expect(toy.islandExpanded, "and it keeps looking, rather than giving up")
        pointer.value = CGPoint(x: card.midX, y: card.minY - NotchMotion.leaveSlop * 3)
        timers.advance(by: NotchMotion.collapseDelay + 0.001)
        #expect(!toy.islandExpanded, "well clear of it, the card folds")
        #expect(timers.live == 0)
    }

    @Test("coming back onto a card inside the slop cancels the fold")
    func comingBackCancelsTheFold() {
        let (toy, store, timers) = makeToy()
        defer { withExtendedLifetime(store) {} }
        toy.setHovered(true)
        timers.advance(by: 0.2)
        toy.desiredFrame = CGRect(x: 600, y: 560, width: 320, height: 422)
        toy.pointerLocation = { CGPoint(x: 100, y: 100) }
        toy.setHovered(false)
        timers.advance(by: NotchMotion.collapseDelay * 0.5)
        toy.setHovered(true)
        timers.advance(by: 1)
        #expect(toy.islandExpanded)
    }

    @Test("Reduce Motion: no swell, but a click still opens at once")
    func reduceMotionKeepsStill() {
        let (toy, store, timers) = makeToy(reduceMotion: true)
        defer { withExtendedLifetime(store) {} }
        toy.setHovered(true)
        #expect(!toy.islandHoverPeek)
        timers.advance(by: 0.01)
        toy.islandTapped()
        #expect(toy.islandExpanded)
        #expect(toy.stage.openness == 1, "no travel: the card is simply there")
    }

    @Test("the hover band: arriving is exact, staying is a few points generous")
    func hoverBand() {
        let card = CGRect(x: 600, y: 560, width: 320, height: 422)
        #expect(NotchHoverBand.holds(pointer: CGPoint(x: card.midX, y: card.midY), card: card))
        #expect(NotchHoverBand.holds(pointer: CGPoint(x: card.minX - 7, y: card.midY), card: card))
        #expect(NotchHoverBand.holds(pointer: CGPoint(x: card.midX, y: card.minY - 7), card: card))
        #expect(!NotchHoverBand.holds(pointer: CGPoint(x: card.minX - 9, y: card.midY), card: card))
        #expect(!NotchHoverBand.holds(pointer: CGPoint(x: card.midX, y: card.minY - 9), card: card))
    }

    @Test("the swell never paints sideways over the bare housing, so no menu-bar click lands on it")
    func bareSwellStaysUnderTheNotch() {
        let idle = CGSize(width: 185, height: 32)
        let bare = NotchIslandLayout.peekAdjusted(idle, bare: true)
        #expect(bare.width == idle.width, "the bare housing leans straight down")
    }

    @Test("the stage a swell runs on holds it, hangs from the top and reaches only a few points past the notch")
    func swellStageStaysSmall() {
        let screen = CGRect(x: 0, y: 0, width: 1512, height: 982)
        let idle = CGRect(x: 663.5, y: screen.maxY - 32, width: 185, height: 32)
        let size = NotchIslandLayout.peekAdjusted(idle.size, bare: true)
        let swell = CGRect(x: idle.minX, y: screen.maxY - size.height, width: size.width, height: size.height)
        let motion = NotchMotion.frameMotion(from: idle, to: swell)
        #expect(motion == NotchMotion.hover)
        let stage = NotchStage.frame(presented: idle, target: swell, motion: motion, within: screen, scale: 2)
        #expect(NotchStage.holds(stage, idle) && NotchStage.holds(stage, swell))
        #expect(stage.maxY == screen.maxY, "hung from the screen's top edge")
        let air = NotchStage.margin(travel: 4, motion: motion)
        #expect(air <= 6, "a swell's stage is a few points of air, not a panel")
        #expect(stage.width <= idle.width + 2 * (air + 1))
        #expect(stage.height <= swell.height + air + 1)
    }
}
