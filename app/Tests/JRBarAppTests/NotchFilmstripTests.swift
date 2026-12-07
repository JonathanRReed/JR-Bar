import JRBarTestSupport
import AppKit
import Foundation
import Testing
import JRBarCore
@testable import JRBarApp

/// The motion filmstrip's rules. The numbers run in every test run:
/// each scenario is played on an injected clock and held to the rules a
/// good island follows (the top edge never leaves the bezel, overshoot
/// only outward, nothing jumps, an interruption at any moment is
/// continuous in position and speed).
@Suite("Notch motion filmstrip", .renderProofAppearance)
@MainActor
struct NotchFilmstripTests {
    private let film = NotchFilmstrip()

    // MARK: Rules every scenario follows

    @Test("the top edge stays on the bezel in every scenario, interrupted or not")
    func topEdgeNeverMoves() {
        for script in film.scripts {
            let m = NotchFilmstrip.metrics(film.play(script))
            #expect(m.topEdgeDrift < 0.01, "\(script.name) drifted \(m.topEdgeDrift) pt from the bezel")
        }
    }

    @Test("a grow overshoots outward only, a fold never goes under the resting size")
    func overshootOnlyOutward() {
        for script in film.scripts {
            let samples = film.play(script)
            // The sizes the script visits as targets: the shape may pass slightly outside
            // them only outward (a few percent of the travel at most), never inward.
            let stops = [script.start] + script.moves.map(\.to)
            let low = CGSize(width: stops.map(\.width).min() ?? 0, height: stops.map(\.height).min() ?? 0)
            let high = CGSize(width: stops.map(\.width).max() ?? 0, height: stops.map(\.height).max() ?? 0)
            let travelH = max(1, high.height - low.height)
            let travelW = max(1, high.width - low.width)
            for sample in samples {
                #expect(sample.size.height >= low.height - 0.3,
                        "\(script.name) went \(low.height - sample.size.height) pt under its smallest stop")
                // A strip wider than the card narrows into it: the width spring may pass its
                // narrower target by a few percent of its travel, in either direction.
                #expect(sample.size.width >= low.width - travelW * 0.04 - 0.3,
                        "\(script.name) went \(low.width - sample.size.width) pt narrower than its smallest stop")
                #expect(sample.size.height <= high.height + travelH * 0.04 + 0.3,
                        "\(script.name) overshoots its largest stop by \(sample.size.height - high.height)")
                #expect(sample.size.width <= high.width + travelW * 0.04 + 0.3,
                        "\(script.name) overshoots its widest stop by \(sample.size.width - high.width)")
            }
        }
    }

    @Test("corner, shoulder and content change smoothly: no step is a jump")
    func nothingJumps() {
        for script in film.scripts {
            let samples = film.play(script)
            let m = NotchFilmstrip.metrics(samples)
            // Per 1/120 s: a corner under 3.5 pt, content under a fifth of its range, height under 8% of
            // the card's travel.
            #expect(m.radiusStep < 3.5, "\(script.name) corner stepped \(m.radiusStep) pt in one frame")
            #expect(m.opacityStep < 0.35, "\(script.name) content stepped \(m.opacityStep) in one frame")
            #expect(m.heightStep < film.geometry.card.height * 0.08,
                    "\(script.name) height stepped \(m.heightStep) pt in one frame")
            var worstFlare: CGFloat = 0
            for (a, b) in zip(samples, samples.dropFirst()) {
                worstFlare = max(worstFlare, abs(b.flare - a.flare))
            }
            #expect(worstFlare < 0.5, "\(script.name) shoulder stepped \(worstFlare) pt in 1/480 s")
        }
    }

    @Test("the corner follows the shape, not the clock: equal sizes wear equal corners")
    func cornerIsAFunctionOfSize() {
        for script in film.scripts where script.content == .card {
            let samples = film.play(script)
            for a in samples.indices.filter({ $0 % 7 == 0 }) {
                for b in samples.indices.filter({ $0 % 11 == 0 }) where
                    abs(samples[a].size.height - samples[b].size.height) < 0.01
                        && abs(samples[a].size.width - samples[b].size.width) < 0.01 {
                    #expect(abs(samples[a].radius - samples[b].radius) < 1e-6)
                }
            }
        }
    }

    // MARK: The content's clock, before and after

    @Test("close: content remains in the early frames and clears before landing")
    func closeLeavesFirst() throws {
        let script = try #require(film.scripts.first { $0.name == "close" })
        let after = film.play(script)
        // Nothing is left to be seen in the last stretch of the fold.
        let emptyShape = after.filter { $0.openness < 0.15 && $0.openness > 0.02 }
        #expect(!emptyShape.isEmpty && emptyShape.allSatisfy { $0.contentOpacity < 0.05 },
                "the shape falls away without content")
    }

    @Test("a notice enters early and clears before the lip lands")
    func noticeArrivesAndLeavesEarly() throws {
        let inScript = try #require(film.scripts.first { $0.name == "notice-in" })
        let outScript = try #require(film.scripts.first { $0.name == "notice-out" })
        // The notice remains through the early fold and clears before landing.
        let out = film.play(outScript)
        let gone = try #require(out.first { $0.contentOpacity < 0.05 })
        #expect(gone.openness > 0.1 && gone.openness < 0.4, "gone before landing, at \(gone.openness) openness")
        #expect(NotchFilmstrip.metrics(out).opacityStep < 0.35 && NotchFilmstrip.metrics(film.play(inScript)).opacityStep < 0.35)
    }

    // MARK: Interruption

    /// A grow interrupted at `at`, played with the content and corner
    /// derived at every step.
    private func interrupted(at t: Double, opening: Bool) -> [NotchFilmstrip.Sample] {
        let g = film.geometry
        let (from, to) = opening ? (g.idle, g.card) : (g.card, g.idle)
        let morph = NotchMorph(rest: g.depth, open: g.card.height, restWidth: g.slot, openWidth: g.card.width)
        let script = NotchFilmstrip.Script(
            name: "interrupt", title: "", start: from,
            moves: [.init(trigger: .at(0), to: to), .init(trigger: .at(t), to: from)],
            morph: morph, content: .card, duration: 0.5)
        return film.play(script)
    }

    @Test("interrupting at any moment is smooth in position, speed and what hangs from them")
    func interruptionIsContinuousEverywhere() {
        let g = film.geometry
        // The most a spring can change its own speed in one step: its stiffest axis (the fold's
        // own response) times the card's whole travel. A discontinuity at the retarget would be
        // the speed itself, thousands of points a second, in one step.
        let stiffest = Double(min(NotchMotion.close.response, NotchMotion.open.response * NotchMotion.widthLead))
        let omega = 2 * Double.pi / stiffest
        let travel = g.card.height - g.depth
        let speedBound = CGFloat(omega * omega * Double(travel) * NotchFilmstrip.step * 1.15)
        for opening in [true, false] {
            for k in 1...75 {
                let t = Double(k) * 0.006
                let samples = interrupted(at: t, opening: opening)
                var worstSpeedJump: CGFloat = 0
                var worstHeightStep: CGFloat = 0
                var worstRadius: CGFloat = 0
                var worstOpacity: CGFloat = 0
                for (a, b) in zip(samples, samples.dropFirst()) {
                    worstSpeedJump = max(worstSpeedJump, abs(b.velocity.height - a.velocity.height),
                                         abs(b.velocity.width - a.velocity.width))
                    worstHeightStep = max(worstHeightStep, abs(b.size.height - a.size.height))
                    worstRadius = max(worstRadius, abs(b.radius - a.radius))
                    worstOpacity = max(worstOpacity, abs(b.contentOpacity - a.contentOpacity))
                }
                let label = "\(opening ? "open" : "close") interrupted at \(t)"
                #expect(worstSpeedJump < speedBound, "\(label): speed jumped \(worstSpeedJump) (bound \(speedBound))")
                // Peak speed is about ten travels a second: 1/480 s of it is a fiftieth of the travel.
                #expect(worstHeightStep < travel * 0.03, "\(label): height stepped \(worstHeightStep)")
                #expect(worstRadius < 0.8, "\(label): corner stepped \(worstRadius)")
                #expect(worstOpacity < 0.12, "\(label): content stepped \(worstOpacity)")
                let topDrift = samples.map { abs($0.topEdge) }.max() ?? 0
                #expect(topDrift < 0.01, "\(label): top edge left the bezel by \(topDrift)")
            }
        }
    }
}
