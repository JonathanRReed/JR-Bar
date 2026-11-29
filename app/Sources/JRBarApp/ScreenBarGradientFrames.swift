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
    }
    static let colorSpace = CGColorSpace(name: CGColorSpace.extendedSRGB)!
    let rest: [CGColor]
    let restingOpacity: Float
    let lead: Track?
    let loop: Track?
    let locations: [NSNumber]

    static func build(plan: LEDSKeyframePlan, width: CGFloat, reduced: Bool,
                      displayFloor: Double = LEDSTransfer.linearToSRGB(Double(ScreenBarDesign.minGlow))) -> Self {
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
        func track(_ source: LEDSKeyframeTrack?) -> Track? {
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
            let fades = ScreenBarBlend.keyframes(values, keyTimes: times)
            return Track(colors: fades.frames.map { $0.map(color) },
                         times: fades.keyTimes.map { NSNumber(value: $0) },
                         opacities: opacities, opacityTimes: times.map { NSNumber(value: $0) })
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
        return Self(rest: ScreenBarBlend.spatiallyFilled(samples(rest)).map(color),
                    restingOpacity: opacity(ScreenBarBlend.framePeak(rest)), lead: track(plan.lead), loop: track(plan.loop),
                    locations: ScreenBarBlend.columnLocations(bandWidth: width).map { NSNumber(value: Double($0)) })
    }
}
