import AppKit
import JRBarLEDS
import QuartzCore
import Testing
@testable import JRBarApp

@MainActor
struct ScreenBarCadenceTests {
    private func plan(from: UInt8, to: UInt8, duration: Int) -> LEDSKeyframePlan {
        func color(_ value: UInt8) -> [RGB8] { Array(repeating: RGB8(r: value, g: 160, b: 180), count: 8) }
        let loop = LEDSKeyframeTrack(offsetsMs: [0, duration / 2, duration],
                                     frames: [color(from), color(to), color(from)])
        return LEDSKeyframePlan(lead: nil, loop: loop, loopStartMs: 0, finalCodes: color(from))
    }

    @Test("slow gradients choose twenty or thirty held phases per second within two display codes")
    func screenBarCadence() throws {
        for (to, rate) in [(UInt8(120), 20), (UInt8(150), 30)] {
            let plan = plan(from: 100, to: to, duration: 1_000)
            let result = ScreenBarGradientFrames.build(plan: plan, width: 220, reduced: false, allowsSlowerCadence: true)
            let track = try #require(result.loop)
            #expect(track.stepsPerSecond == Float(rate))
            #expect(track.colors.count == rate)
            #expect(track.times.count == rate + 1)
            for tick in 0..<1_000 {
                let index = tick * rate / 1_000
                let color = try #require(track.colors[index][0].components?.first)
                let phase = min(Double(tick), Double(1000 - tick)) / 500
                let expected = (100 + Double(Int(to) - 100) * phase) / 255
                #expect(abs(color - expected) <= 2.0 / 255 + 0.001)
            }
        }
        let quick = plan(from: 100, to: 240, duration: 1_000)
        #expect(ScreenBarGradientFrames.build(plan: quick, width: 220, reduced: false,
                                               allowsSlowerCadence: true).loop?.stepsPerSecond == nil)
        let slow = plan(from: 100, to: 120, duration: 1_000)
        #expect(ScreenBarGradientFrames.build(plan: slow, width: 220, reduced: false).loop?.stepsPerSecond == nil)
    }

    private func animations(_ layer: CALayer) -> [CAKeyframeAnimation] {
        let own = (layer.animationKeys() ?? []).compactMap { layer.animation(forKey: $0) as? CAKeyframeAnimation }
        return own + (layer.sublayers ?? []).flatMap { animations($0) }
    }

    @Test("with Reduce Motion the light is held and nothing animates")
    func reducedMotionInstallsNothing() async throws {
        let view = ScreenBarView(frame: CGRect(x: 0, y: 0, width: 220, height: 24))
        view.lightReduceMotionOverride = true
        view.relayout()
        let root = try #require(view.layer)
        view.play(plan: plan(from: 100, to: 120, duration: 1_000), anchor: CACurrentMediaTime())
        await view.waitForKeyframes()
        #expect(animations(root).isEmpty)
    }

    @Test("a linked band keeps its timing and a solid repeat installs no animation")
    func screenBarInstallation() async throws {
        let view = ScreenBarView(frame: CGRect(x: 0, y: 0, width: 220, height: 24))
        // The host's Reduce Motion setting must not decide this: with it
        // on, the light is held and no animation is installed at all.
        view.lightReduceMotionOverride = false
        view.relayout()
        let root = try #require(view.layer)
        let anchor = CACurrentMediaTime()
        let slow = plan(from: 100, to: 120, duration: 1_000)
        view.play(plan: slow, anchor: anchor)
        await view.waitForKeyframes()
        let held = animations(root)
        #expect(!held.isEmpty)
        #expect(held.allSatisfy { $0.calculationMode == .discrete && $0.values?.count == 20 })

        view.play(plan: slow, anchor: anchor, linked: true)
        await view.waitForKeyframes()
        let linked = animations(root)
        #expect(!linked.isEmpty)
        #expect(linked.allSatisfy { $0.calculationMode == .linear && $0.beginTime == anchor })

        view.play(plan: plan(from: 100, to: 100, duration: 1_000), anchor: anchor)
        await view.waitForKeyframes()
        #expect(view.keyframesInstalled)
        #expect(animations(root).isEmpty)
    }
}
