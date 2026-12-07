import Foundation
import Testing
@testable import JRBarCore

/// The card's content clock as pure numbers: it starts with the shape and
/// leaves ahead of it, it is the same curve at 60 Hz and 120 Hz, and a
/// change of aim at any moment bends it without a step. Time is only ever
/// an argument.
@Suite("Notch content clock")
struct NotchContentClockTests {
    private let idle = CGRect(x: 663.5, y: 950, width: 185, height: 32)
    private let card = CGRect(x: 596, y: 560, width: 320, height: 422)
    private var morph: NotchMorph {
        NotchMorph(rest: idle.height, open: card.height, restWidth: idle.width, openWidth: card.width)
    }

    /// Plays a grow (or a fold) of the shape and the clock together, one
    /// `dt` at a time, and hands each moment to `body`.
    private func play(opening: Bool, seconds: Double = 0.6, dt: Double = 1.0 / 240,
                      _ body: (_ t: Double, _ openness: CGFloat, _ level: CGFloat) -> Void) {
        var spring = NotchFrameSpring(at: opening ? idle : card)
        let to = opening ? card : idle
        spring.retarget(to, motion: NotchMotion.frameMotion(from: spring.frame, to: to))
        var clock = NotchContentClock(level: opening ? 0 : 1)
        clock.aim(open: opening)
        var t = 0.0
        while t < seconds {
            spring.integrate(dt: dt)
            clock.advance(dt: dt)
            t += dt
            body(t, morph.openness(size: spring.frame.size), clock.level)
        }
    }

    // MARK: Arriving with the shape

    @Test("on a grow the content is already coming in while the shape has barely moved")
    func contentStartsWithTheShape() throws {
        var firstSeen: Double?
        var opennessAtFirst: CGFloat = 1
        play(opening: true) { t, openness, level in
            if firstSeen == nil, level > 0.05 { firstSeen = t; opennessAtFirst = openness }
        }
        #expect(opennessAtFirst < 0.1, "while the shape is still under a tenth open (\(opennessAtFirst))")
    }

    // MARK: Leaving first

    @Test("fold content stays through the early frames and leaves before the shape lands")
    func contentLeavesFirst() throws {
        var gone: (t: Double, openness: CGFloat)?
        var tenth: (t: Double, openness: CGFloat)?
        play(opening: false) { t, openness, level in
            if tenth == nil, level <= 0.1 { tenth = (t, openness) }
            if gone == nil, level < 0.01 { gone = (t, openness) }
        }
        let nine = try #require(tenth)
        #expect(nine.openness > 0.25 && nine.openness < 0.5,
                "the shape has already folded substantially before the content goes dark")
        let out = try #require(gone)
        #expect(out.openness > 0 && out.openness < 0.15,
                "the last content clears while a small part of the fold remains")
    }

    // MARK: One curve at any tick length

    @Test("60 Hz and 120 Hz draw the same curve")
    func tickLengthDoesNotMatter() {
        for open in [true, false] {
            var slow = NotchContentClock(level: open ? 0 : 1)
            var fast = slow
            slow.aim(open: open)
            fast.aim(open: open)
            for _ in 0..<12 { slow.advance(dt: 1.0 / 60) }
            for _ in 0..<24 { fast.advance(dt: 1.0 / 120) }
            #expect(abs(slow.level - fast.level) < 1e-5, "\(open ? "in" : "out"): \(slow.level) vs \(fast.level)")
        }
    }

    @Test("a late tick cannot wind the clock up, and a zero tick does nothing")
    func lateTicks() {
        var clock = NotchContentClock(level: 0)
        clock.aim(open: true)
        clock.advance(dt: 0)
        #expect(clock.level == 0)
        clock.advance(dt: 30)
        #expect(clock.level == 1 && clock.settled, "a slept display link lands it, never explodes it")
    }

    // MARK: Interrupting

    @Test("turning around at any moment keeps the level and the speed it had: no pop")
    func reversalIsContinuous() {
        for opening in [true, false] {
            for k in 1...120 {
                var clock = NotchContentClock(level: opening ? 0 : 1)
                clock.aim(open: opening)
                clock.advance(dt: Double(k) * 0.002)
                let level = clock.level
                let speed = clock.velocity
                clock.aim(open: !opening)
                #expect(clock.level == level, "level jumped at \(k * 2) ms")
                #expect(clock.velocity == speed, "speed jumped at \(k * 2) ms")
            }
        }
    }

    @Test("a half-resolved sheet turned around leaves from where it was, not from the top")
    func leavesFromWhereItWas() {
        var clock = NotchContentClock(level: 0)
        clock.aim(open: true)
        clock.advance(dt: 0.05)
        let mid = clock.level
        #expect(mid > 0.2 && mid < 0.9)
        clock.aim(open: false)
        clock.advance(dt: 1.0 / 240)
        #expect(clock.level < mid + 0.05, "it does not carry on up for more than the momentum it had")
        for _ in 0..<60 { clock.advance(dt: 1.0 / 240) }
        #expect(clock.level == 0 && clock.settled)
    }

    // MARK: What it draws

    @Test("the sheet stands as wide as the shape, grows with it, and is whole at the card's width")
    func fitFollowsTheWidth() {
        #expect(NotchReveal.fit(shapeWidth: 320, cardWidth: 320) == 1)
        #expect(NotchReveal.fit(shapeWidth: 345, cardWidth: 320) == 1, "overshoot never enlarges it")
        #expect(NotchReveal.fit(shapeWidth: 185, cardWidth: 320) < 0.6)
        #expect(NotchReveal.fit(shapeWidth: 0, cardWidth: 320) == NotchReveal.fitFloor)
        #expect(NotchReveal.fit(shapeWidth: 100, cardWidth: 10) == 1, "a degenerate card is left alone")
    }
}
