import AppKit
import QuartzCore
import SwiftUI
import Testing
@testable import JRBarApp

@MainActor
struct RestingAnimationCadenceTests {
    @Test("notch and media use bounded tracks and install nothing while detached")
    func notchAndMedia() throws {
        let notch = NotchBreathLayer(frame: .zero)
        notch.update(content: AnyView(EmptyView()), interval: 1.0 / 15)
        #expect(notch.layer?.animationKeys()?.isEmpty != false)
        let notchTrack = NotchBreathLayer.track(interval: 1.0 / 15, phase: 0, on: CALayer())
        #expect(notchTrack.values?.count == 39)
        #expect(notchTrack.keyTimes?.count == 40)
        #expect(notchTrack.calculationMode == .discrete)

        let media = DecorativeBarLayers(frame: .zero)
        let config = DecorativeBarLayers.Config(count: 6, color: .white, width: 2.4, spacing: 1.5,
                                                  height: 10, interval: 1.0 / 12)
        media.configure(config)
        #expect(media.layer?.sublayers?.allSatisfy { $0.animationKeys()?.isEmpty != false } == true)
        let track = DecorativeBarLayers.track(index: 0, config: config, phase: 0, on: CALayer())
        #expect(track.values?.count == 11)
        #expect(track.keyTimes?.count == 12)
        #expect(track.calculationMode == .discrete)
    }
}
