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
        let animation = try #require(layer.animation(forKey: "status-mark-breath") as? CAKeyframeAnimation)
        #expect(animation.keyPath == "opacity")
        #expect(animation.duration == 1.6)
        #expect(animation.calculationMode == .discrete)
        #expect(animation.values?.count == 16)
        #expect(animation.keyTimes?.count == 17)
        #expect(animation.preferredFrameRateRange.maximum == 10)
        #expect(animation.repeatCount == .infinity)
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
}
