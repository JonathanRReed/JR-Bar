import Foundation
import Testing
@testable import JRBarCore

/// The card's page turn as pure numbers: which side a page arrives from,
/// how readable it is at each moment of the spring, how far it travels,
/// what Reduce Motion keeps, and when the island taps a trackpad. Time is
/// only ever an argument.
@Suite("Notch page turn")
struct NotchPageTurnTests {
    private typealias Turn = NotchPageTurn

    @Test("the arriving page starts a short way off, on its own side, and lands home")
    func offsetEnds() {
        #expect(Turn.offset(level: 0, direction: .fromRight) == Turn.travel)
        #expect(Turn.offset(level: 0, direction: .fromLeft) == -Turn.travel)
        #expect(Turn.offset(level: 1, direction: .fromRight) == 0)
        #expect(Turn.offset(level: 1, direction: .fromLeft) == 0)
        #expect(Turn.travel <= 24, "a frequent gesture must not move the whole 320 pt card")
        // Past the ends the spring's overshoot never moves the page the other way.
        #expect(Turn.offset(level: 1.004, direction: .fromRight) == 0)
        #expect(Turn.offset(level: -0.1, direction: .fromRight) == Turn.travel)
    }

    @Test("Reduce Motion keeps the fade and drops the slide and the blur")
    func reducedKeepsOnlyTheFade() {
        for i in 0...100 {
            let level = CGFloat(i) / 100
            let fade = Turn.reducedOpacity(level: level)
            #expect(fade == level)
        }
        #expect(Turn.reducedOpacity(level: 1.004) == 1)
        #expect(Turn.reducedOpacity(level: -0.2) == 0)
    }

    @Test("the edge nudge is a small push, quick out and slower back, under half a second")
    func edgeNudge() {
        #expect(Turn.edgePeak > 0 && Turn.edgePeak <= 8)
        #expect(Turn.edgeOut < Turn.edgeBack, "friction: out quickly, back slowly")
        #expect(Turn.edgePeak < Turn.travel, "less than a turn's own slide")
    }
}
