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

    @Test("all sixteen status mark stops match the continuous breath at their phases")
    func markPixels() throws {
        let animation = StatusBreathTrack.markAnimation()
        let values = try #require(animation.values as? [Double])
        let image = try #require(StatusBreathTrack.raster(StatusIconRenderer.markBar(ink: .white), scale: 2))
        let width = image.width
        let height = image.height
        func canvas(width: Int, height: Int) throws -> CGContext {
            try #require(CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: width * 4,
                                    space: CGColorSpaceCreateDeviceRGB(),
                                    bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue))
        }
        func render(alpha: Double) throws -> Data {
            let context = try canvas(width: width, height: height)
            context.setAlpha(alpha)
            context.draw(image, in: CGRect(x: 0, y: 0, width: width, height: height))
            return Data(bytes: try #require(context.data), count: height * width * 4)
        }
        let proof = try canvas(width: width * values.count, height: height * 2)
        for (step, value) in values.enumerated() {
            let time = Double(step) * 0.1
            let continuous = 1 - 0.5 * min(time, 1.6 - time)
            #expect(try render(alpha: value) == render(alpha: continuous))
            for (row, alpha) in [continuous, value].enumerated() {
                proof.setAlpha(alpha)
                proof.draw(image, in: CGRect(x: step * width, y: row * height, width: width, height: height))
            }
        }
        #expect(values.min() == 0.6 && values.max() == 1)
        if ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1" {
            let output = NSBitmapImageRep(cgImage: try #require(proof.makeImage()))
            let png = try #require(output.representation(using: .png, properties: [:]))
            try FileManager.default.createDirectory(at: ProofRender.directory, withIntermediateDirectories: true)
            try png.write(to: ProofRender.directory.appendingPathComponent("status-mark-breath-steps.png"))
        }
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
