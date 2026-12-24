import Foundation
import JRBarLEDS

/// How a garland keeps time with the Screen Bar: for each thing on the
/// string, how brightly it burns and how far it swings, worked out from the
/// very programme the bar is playing.
///
/// A lamp takes a moment to warm and longer to cool, so a light that runs
/// along the bar leaves a glow behind it. A piece hangs like a pendulum, and
/// the light pushes it: toward one side as it arrives, back as it leaves.
struct SeasonalRhythm: Equatable, Sendable {
    /// One stretch, sampled evenly from its start to its end.
    struct Passage: Equatable, Sendable {
        /// Seconds after the programme began.
        var start: Double
        var duration: Double
        var repeats: Bool
        /// One row a sample, one value a place: 0 out, 1 full.
        var levels: [[Double]]
        /// The same, in radians.
        var swings: [[Double]]
        /// The strip's own eight colours at each sample.
        var colors: [[RGB]]

        var count: Int { levels.count }
        var keyTimes: [Double] { (0..<count).map { Double($0) / Double(max(1, count - 1)) } }
    }

    var lead: Passage?
    var loop: Passage?
    /// What it holds once nothing moves.
    var restLevels: [Double]
    var restColors: [RGB]

    /// The most a piece leans, about ten degrees.
    static let maximumSwing = 0.18
    /// A lamp nobody lights still shows its colour.
    static let floor = 0.16
    /// How bright the garland burns while the bar is dark.
    static let idleLevel = 0.8
    static let samplesPerSecond = 12.0
    static let maximumSamples = 240

    /// A steady light. A dark strip leaves the garland lit on its own.
    static func steady(_ colors: [RGB], places: [Double]) -> SeasonalRhythm {
        let peak = colors.map(\.maxChannel).max() ?? 0
        let levels = places.map { place in
            peak < 0.02 ? idleLevel : burn(color(colors, at: place).maxChannel / peak)
        }
        return SeasonalRhythm(lead: nil, loop: nil, restLevels: levels, restColors: colors)
    }

    /// `places` are positions along the strip, 0 at its left end and 1 at
    /// its right; `leans` is which way each piece goes first.
    static func render(_ plan: LEDSKeyframePlan, places: [Double], leans: [Double]) -> SeasonalRhythm {
        let final = plan.finalCodes.map(\.rgb)
        guard !plan.isStatic, !places.isEmpty else { return steady(final, places: places) }
        let frames = (plan.lead?.frames ?? []) + (plan.loop?.frames ?? [])
        let peak = frames.lazy.flatMap { $0 }.map { max($0.r, $0.g, $0.b) }.max() ?? 0
        guard peak > 4 else { return steady([], places: places) }
        let top = Double(peak) / 255
        var hang = Hang(places: places, leans: leans, peak: top)
        var loop: Passage?
        if let track = plan.loop {
            // Twice through: the second time everything already sways the way
            // it will for good, so the seam does not show.
            _ = hang.play(track, start: 0, repeats: true)
            loop = hang.play(track, start: Double(plan.loopStartMs) / 1000, repeats: true)
        }
        var lead: Passage?
        if let track = plan.lead {
            var fresh = Hang(places: places, leans: leans, peak: top)
            lead = fresh.play(track, start: 0, repeats: false)
            let goal = loop.map { ($0.levels[0], $0.swings[0]) }
                ?? (steady(final, places: places).restLevels, places.map { _ in 0 })
            lead?.settle(on: goal.0, goal.1)
        }
        let rest = loop.map(\.levels[0]) ?? steady(final, places: places).restLevels
        return SeasonalRhythm(lead: lead, loop: loop, restLevels: rest, restColors: final)
    }

    /// The strip's colour at `place`, between the two lights nearest it.
    static func color(_ colors: [RGB], at place: Double) -> RGB {
        guard let last = colors.indices.last else { return .black }
        let at = min(Double(last), max(0, place * Double(colors.count) - 0.5))
        let low = Int(at), high = min(last, low + 1), f = at - Double(low)
        let a = colors[low], b = colors[high]
        return RGB(r: a.r + (b.r - a.r) * f, g: a.g + (b.g - a.g) * f, b: a.b + (b.b - a.b) * f)
    }

    private static func burn(_ level: Double) -> Double { floor + (1 - floor) * min(1, max(0, level)) }

    /// The pieces themselves, carried through a track.
    private struct Hang {
        let places: [Double], leans: [Double], peak: Double
        var levels: [Double], angles: [Double], speeds: [Double], before: [Double]?

        init(places: [Double], leans: [Double], peak: Double) {
            (self.places, self.leans, self.peak) = (places, leans, peak)
            levels = places.map { _ in 0 }
            angles = levels
            speeds = levels
        }

        mutating func play(_ track: LEDSKeyframeTrack, start: Double, repeats: Bool) -> Passage {
            let duration = max(0.001, Double(track.durationMs) / 1000)
            let samples = min(maximumSamples, max(8, Int((duration * samplesPerSecond).rounded(.up))))
            // The pendulum wants steps finer than a sample.
            let steps = max(1, Int((duration / Double(samples) * 60).rounded(.up)))
            let dt = duration / Double(samples * steps)
            var passage = Passage(start: start, duration: duration, repeats: repeats, levels: [], swings: [], colors: [])
            passage.levels.reserveCapacity(samples + 1)
            func note(_ colors: [RGB]) {
                passage.levels.append(levels.map(burn))
                passage.swings.append(angles)
                passage.colors.append(colors)
            }
            note(track.frames[0].map(\.rgb))
            for sample in 0..<samples {
                var colors: [RGB] = []
                for step in 1...steps {
                    let time = (Double(sample * steps + step)) * dt
                    colors = track.codes(atMilliseconds: Int((time * 1000).rounded())).map(\.rgb)
                    advance(colors, dt: dt)
                }
                note(colors)
            }
            return passage
        }

        private mutating func advance(_ colors: [RGB], dt: Double) {
            let light = places.map { SeasonalRhythm.color(colors, at: $0).maxChannel / peak }
            let last = before ?? light
            for i in places.indices {
                let gap = light[i] - levels[i]
                levels[i] += gap * (1 - exp(-dt / (gap > 0 ? 0.07 : 0.3)))
                let left = SeasonalRhythm.color(colors, at: places[i] - 0.07).maxChannel
                let right = SeasonalRhythm.color(colors, at: places[i] + 0.07).maxChannel
                let slope = (right - left) / peak
                let change = (light[i] - last[i]) / dt
                let push = 3.2 * slope + 0.55 * max(-4, min(4, change)) * leans[i]
                // A pendulum of a little over a second, settling in three or four swings.
                speeds[i] += (push - 30 * angles[i] - 2.2 * speeds[i]) * dt
                angles[i] = max(-maximumSwing, min(maximumSwing, angles[i] + speeds[i] * dt))
            }
            before = light
        }
    }
}

extension SeasonalRhythm.Passage {
    /// Ease the last fifth onto `levels` and `swings`, so what follows starts
    /// where this ends.
    mutating func settle(on goalLevels: [Double], _ goalSwings: [Double]) {
        let last = count - 1
        for row in 0...last {
            let t = max(0, (Double(row) / Double(last) - 0.8) / 0.2)
            let mix = t * t * (3 - 2 * t)
            guard mix > 0 else { continue }
            for i in goalLevels.indices {
                levels[row][i] += (goalLevels[i] - levels[row][i]) * mix
                swings[row][i] += (goalSwings[i] - swings[row][i]) * mix
            }
        }
    }
}
