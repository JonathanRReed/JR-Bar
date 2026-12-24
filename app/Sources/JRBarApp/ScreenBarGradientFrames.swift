import CoreGraphics
import Foundation
import JRBarLEDS

/// Immutable layer values, made on the planning worker. CGColor is immutable.
struct ScreenBarGradientFrames: @unchecked Sendable {
    struct Track {
        let colors: [[CGColor]]
        let times: [NSNumber]
        let opacities: [NSNumber]
        let opacityTimes: [NSNumber]
        let stepsPerSecond: Float?
    }
    static let colorSpace = CGColorSpace(name: CGColorSpace.extendedSRGB)!
    let rest: [CGColor]
    let restingOpacity: Float
    let lead: Track?
    let loop: Track?
    let locations: [NSNumber]

    /// The same colours, written in `space`. Core Animation converts every
    /// colour of every keyframe to the window's colour space on the main
    /// thread when an animation is added, some 14,000 of them for one
    /// program. Colours already in that space are copied as they are.
    func converted(to space: CGColorSpace) -> Self {
        var made: [ObjectIdentifier: CGColor] = [:]
        func convert(_ color: CGColor) -> CGColor {
            if let known = made[ObjectIdentifier(color)] { return known }
            let value = color.converted(to: space, intent: .defaultIntent, options: nil) ?? color
            made[ObjectIdentifier(color)] = value
            return value
        }
        func convert(_ track: Track?) -> Track? {
            track.map {
                Track(colors: $0.colors.map { $0.map(convert) }, times: $0.times, opacities: $0.opacities,
                      opacityTimes: $0.opacityTimes, stepsPerSecond: $0.stepsPerSecond)
            }
        }
        return Self(rest: rest.map(convert), restingOpacity: restingOpacity, lead: convert(lead),
                    loop: convert(loop), locations: locations)
    }

    static func build(plan: LEDSKeyframePlan, width: CGFloat, reduced: Bool,
                      displayFloor: Double = LEDSTransfer.linearToSRGB(Double(ScreenBarDesign.minGlow)),
                      allowsSlowerCadence: Bool = false) -> Self {
        func samples(_ colors: [RGB]) -> [ScreenBarBlend.Sample] {
            ScreenBarBlend.columnSamples(colors: colors, bandWidth: width,
                                         alphaScale: ScreenBarBlend.coreAlpha, displayFloor: displayFloor)
        }
        var colors: [UInt64: CGColor] = [:]
        func color(_ sample: ScreenBarBlend.Sample) -> CGColor {
            let red = UInt64(sample.r * 1024) << 33
            let green = UInt64(sample.g * 1024) << 22
            let blue = UInt64(sample.b * 1024) << 11
            let alpha = UInt64(sample.a * 1024)
            let key = red | green | blue | alpha
            if let cached = colors[key] { return cached }
            let value = CGColor(colorSpace: colorSpace, components: [sample.r, sample.g, sample.b, sample.a])!
            if colors.count < 4_096 { colors[key] = value }
            return value
        }
        func opacity(_ peak: Double) -> Float {
            Float(ScreenBarBlend.restingVisibility(peak: peak))
        }
        var pinnedLoopOpacity: Float?
        func track(_ source: LEDSKeyframeTrack?, repeats: Bool) -> Track? {
            guard !reduced, let source else { return nil }
            var values: [[ScreenBarBlend.Sample]] = []
            var times: [Double] = []
            var opacities: [NSNumber] = []
            func append(_ colors: [RGB], at time: Double, peak: Double) {
                values.append(samples(colors))
                times.append(time)
                opacities.append(NSNumber(value: opacity(peak)))
            }
            var previous: (colors: [RGB], time: Double, peak: Double)?
            let knee = ScreenBarBlend.fullVisibilityPeak
            for (codes, time) in zip(source.frames, source.keyTimes) {
                let colors = codes.map(\.rgb)
                let peak = ScreenBarBlend.framePeak(colors)
                // Keep full opacity until the interpolated light crosses
                // the knee, even when the next sample is dim and still lit.
                if let previous, (previous.peak < knee) != (peak < knee),
                   previous.peak != knee, peak != knee {
                    let rising = previous.peak < knee
                    let low = rising ? previous.colors : colors
                    let high = rising ? colors : previous.colors
                    var crossing = 1.0
                    for (a, b) in zip(low, high) {
                        for (start, end) in [(a.r, b.r), (a.g, b.g), (a.b, b.b)] where end > knee {
                            crossing = min(crossing, (knee - start) / (end - start))
                        }
                    }
                    let phase = rising ? crossing : 1 - crossing
                    let intermediate = zip(low, high).map { a, b in
                        RGB(r: a.r + (b.r - a.r) * crossing,
                            g: a.g + (b.g - a.g) * crossing,
                            b: a.b + (b.b - a.b) * crossing)
                    }
                    append(intermediate, at: previous.time + (time - previous.time) * phase, peak: knee)
                }
                append(colors, at: time, peak: peak)
                previous = (colors, time, peak)
            }
            if Self.opacityExceedsSafeCadence(opacities: opacities, durationMs: source.durationMs, repeats: repeats) {
                let peakOpacity = opacities.map(\.floatValue).max() ?? 0
                opacities = Array(repeating: NSNumber(value: peakOpacity), count: times.count)
                if repeats { pinnedLoopOpacity = peakOpacity }
            }
            let fades = ScreenBarBlend.keyframes(values, keyTimes: times)
            if allowsSlowerCadence,
               opacities.allSatisfy({ $0 == opacities.first }),
               let stepped = steppedColors(fades.frames, times: fades.keyTimes,
                                            seconds: Double(source.durationMs) / 1000) {
                return Track(colors: stepped.frames.map { $0.map(color) }, times: stepped.times,
                             opacities: opacities, opacityTimes: times.map { NSNumber(value: $0) },
                             stepsPerSecond: stepped.rate)
            }
            return Track(colors: fades.frames.map { $0.map(color) },
                         times: fades.keyTimes.map { NSNumber(value: $0) },
                         opacities: opacities, opacityTimes: times.map { NSNumber(value: $0) }, stepsPerSecond: nil)
        }
        let codes: [RGB8]
        if reduced {
            let frames = (plan.lead?.frames ?? []) + (plan.loop?.frames ?? []) + [plan.finalCodes]
            func level(_ codes: [RGB8]) -> Int {
                codes.reduce(0) { $0 + Int(max($1.r, max($1.g, $1.b))) }
            }
            codes = frames.max { level($0) < level($1) } ?? plan.finalCodes
        } else {
            codes = plan.loop?.frames.first ?? plan.finalCodes
        }
        let rest = codes.map(\.rgb)
        let leadTrack = track(plan.lead, repeats: false)
        let loopTrack = track(plan.loop, repeats: true)
        let baseOpacity = opacity(ScreenBarBlend.framePeak(rest))
        let resolvedRestingOpacity = pinnedLoopOpacity.map { max(baseOpacity, $0) } ?? baseOpacity
        return Self(rest: ScreenBarBlend.spatiallyFilled(samples(rest)).map(color),
                    restingOpacity: resolvedRestingOpacity, lead: leadTrack, loop: loopTrack,
                    locations: ScreenBarBlend.columnLocations(bandWidth: width).map { NSNumber(value: Double($0)) })
    }

    /// True when animating global resting backing opacity would modulate the
    /// full-width housing faster than the 2 Hz presentation limit.
    static func opacityExceedsSafeCadence(opacities: [NSNumber], durationMs: Int, repeats: Bool) -> Bool {
        guard repeats, durationMs > 0, opacities.count >= 2 else { return false }
        var series = opacities.map(\.doubleValue)
        if let first = series.first { series.append(first) }
        guard series.count >= 3 else { return false }
        let frames = series.map { [$0] }
        let result = LEDSFlashAnalysis.measureLuminance(frames: frames, spanMs: durationMs, repeats: false)
        return result.hertz > LEDSPresentationCompiler.maxPresentationHz
    }

    /// A held midpoint is at most two display codes from the continuous
    /// track at any time. Preserve hard edges, black fades and long tracks.
    private static func steppedColors(_ frames: [[ScreenBarBlend.Sample]], times: [Double], seconds: Double)
        -> (frames: [[ScreenBarBlend.Sample]], times: [NSNumber], rate: Float)? {
        guard seconds >= 0.5, frames.count > 1,
              frames.dropFirst().contains(where: { $0 != frames[0] }) else { return nil }
        func isClose(_ a: [ScreenBarBlend.Sample], _ b: [ScreenBarBlend.Sample]) -> Bool {
            let limit = 2.0 / 255
            return zip(a, b).allSatisfy { a, b in
                max(abs(a.r - b.r), abs(a.g - b.g), abs(a.b - b.b), abs(a.a - b.a)) <= limit
            }
        }
        for target in [20.0, 30.0] {
            let steps = Int((seconds * target).rounded(.down))
            guard steps <= min(LEDSKeyframePlan.defaultMaxKeyframes, frames.count + 60) else { continue }
            let bounds = (0...steps).map { Double($0) / Double(steps) }
            var upper = 1
            func frame(at time: Double) -> [ScreenBarBlend.Sample] {
                while upper < times.count - 1 && times[upper] < time { upper += 1 }
                let lower = upper - 1
                let interval = times[upper] - times[lower]
                guard interval > 0 else { return frames[lower] }
                let fraction = CGFloat((time - times[lower]) / interval)
                func mix(_ a: CGFloat, _ b: CGFloat) -> CGFloat { a + (b - a) * fraction }
                return zip(frames[lower], frames[upper]).map { a, b in
                    ScreenBarBlend.Sample(r: mix(a.r, b.r), g: mix(a.g, b.g),
                                          b: mix(a.b, b.b), a: mix(a.a, b.a))
                }
            }
            var held: [[ScreenBarBlend.Sample]] = []
            var start = frame(at: 0)
            var key = 0
            for step in 0..<steps {
                let endTime = bounds[step + 1]
                let middle = frame(at: (bounds[step] + endTime) / 2)
                let end = frame(at: endTime)
                // All extrema of the interpolation are at its knots or the
                // ends of this hold. Check both sides of a duplicated knot.
                let first = key
                while key < times.count && times[key] <= endTime { key += 1 }
                guard isClose(middle, start), isClose(middle, end),
                      frames[first..<key].allSatisfy({ isClose(middle, $0) }) else { break }
                held.append(middle)
                start = end
            }
            if held.count == steps {
                return (held, bounds.map { NSNumber(value: $0) }, Float(Double(steps) / seconds))
            }
        }
        return nil
    }
}
