import AppKit
import JRBarUI
import QuartzCore
import Testing
@testable import JRBarApp

@MainActor
struct StatusBreathTrackTests {
    @Test("four compositor frames carry the old two-per-second status pixels")
    func stagedFrames() throws {
        let renderer = StatusIconRenderer()
        var spec = StatusIconSpec(style: .meters, dot: .working)
        let images = try StatusBreathTrack.phases.map { phase in
            spec.phase = phase
            return try #require(StatusBreathTrack.raster(renderer.image(for: spec), scale: 2))
        }
        let animation = StatusBreathTrack.animation(frames: images, start: 0, on: CALayer())
        #expect(animation.values?.count == 4)
        #expect(animation.keyTimes?.map(\.doubleValue) == [0, 0.25, 0.5, 0.75, 1])
        #expect(animation.calculationMode == .discrete)
        #expect(animation.duration == 2)
        var oldPhase = 0.5
        var same = 0
        for tick in 0..<12 {
            spec.phase = oldPhase
            let expected = try #require(StatusBreathTrack.raster(renderer.image(for: spec), scale: 2))
            let contents = try #require(images[tick % images.count].dataProvider?.data)
            #expect(expected.width == images[tick % images.count].width)
            if expected.dataProvider?.data == contents { same += 1 }
            oldPhase = (oldPhase + 0.25).truncatingRemainder(dividingBy: 1)
        }
        #expect(same == 12)
    }
}
