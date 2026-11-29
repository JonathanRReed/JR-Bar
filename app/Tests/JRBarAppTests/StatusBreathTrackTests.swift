import AppKit
import JRBarUI
import QuartzCore
import Testing
@testable import JRBarApp

@MainActor
struct StatusBreathTrackTests {
    private final class CountingLayer: CALayer {
        var animationWrites = 0
        var drawingCallbacks = 0

        override func display() {
            drawingCallbacks += 1
            super.display()
        }


        override func add(_ animation: CAAnimation, forKey key: String?) {
            animationWrites += 1
            super.add(animation, forKey: key)
        }
    }

    @Test("mark breathing advances on the compositor without setup calls per frame")
    func markBreathHasNoAppTicks() throws {
        let layer = CountingLayer()
        layer.speed = 0
        StatusBreathTrack.setMarkBreathing(true, on: layer)
        let animation = try #require(layer.animation(forKey: "status-mark-breath") as? CABasicAnimation)
        #expect(animation.keyPath == "opacity")
        #expect(animation.duration * 2 == 1.6)
        #expect(animation.fromValue as? Double == 1)
        #expect(animation.toValue as? Double == 0.6)
        #expect(animation.autoreverses && animation.repeatCount == .infinity)
        #expect(animation.delegate == nil)
        for frame in 0..<600 {
            layer.timeOffset = Double(frame) / 60
            StatusBreathTrack.setMarkBreathing(true, on: layer)
        }
        #expect(layer.animationWrites == 1)
        #expect(layer.drawingCallbacks == 0)
        StatusBreathTrack.setMarkBreathing(false, on: layer)
        #expect(layer.animationKeys()?.isEmpty != false)
    }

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
