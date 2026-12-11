import Foundation
import JRBarCore
import JRBarLEDS
import Testing
@testable import JRBarApp

@Suite("Linked Screen Bar emitted light")
struct ScreenBarLightTransferTests {
    @Test("conversion follows PWM sampling instead of interpolating encoded endpoints")
    func midFade() throws {
        let transfer = try #require(CoreStripTransfer(channelGains: [1, 1, 1]))
        let program = try LEDSProgram.parse("#10121F 250ms linear", ledCount: 8)
        let sampler = LEDSSampler(program: program)
        let half = ScreenBarLightTransfer.colors(sampler.rawCodes(atMilliseconds: 125),
                                                brightness: 255, transfer: transfer)[0]
        let end = ScreenBarLightTransfer.colors(sampler.rawCodes(atMilliseconds: 250),
                                               brightness: 255, transfer: transfer)[0]
        #expect(abs(half.r - 0.19435316156242727) < 0.000001)
        #expect(half.r > end.r / 2, "linear PWM's half light is brighter than half an sRGB code")
    }

    @Test("source calibration is removed and the bar's own gain and brightness apply once")
    func independentControls() throws {
        let transfer = try #require(CoreStripTransfer(channelGains: [1, 0.38, 1],
                                                      displayChannelGains: [1, 1, 1]))
        let code = RGB8(r: 16, g: 7, b: 31)
        let full = ScreenBarLightTransfer.colors([code], brightness: 255, transfer: transfer)[0]
        #expect(abs(full.g * 255 - 75.9831667595151) < 0.000001)
        let dim = ScreenBarLightTransfer.colors([code], brightness: 128, transfer: transfer)[0]
        #expect(abs(dim.g - full.g * 128 / 255) < 0.000001)
        #expect(ScreenBarLightTransfer.colors([code], brightness: 0, transfer: transfer)[0] == RGB(r: 0, g: 0, b: 0))
        let own = try #require(CoreStripTransfer(channelGains: [1, 0.38, 1],
                                                displayChannelGains: [1, 0.5, 1]))
        let tuned = ScreenBarLightTransfer.colors([code], brightness: 255, transfer: own)[0]
        #expect(tuned.r == full.r && tuned.b == full.b && tuned.g < full.g)
    }
    @Test func dotMirrorKeepsItsSourceBudgetAndCanvas() throws {
        let paint = "0:#1D050A 1:#02152A 500ms linear"
        let text = Array(repeating: paint, count: 12).joined(separator: "\n") + "\nroll 2s\nrepeat"
        #expect(text.utf8.count <= 512)
        let decision = ScreenBarController.programDecision(text, sourceLedCount: 2, fallback: "off")
        let program = try #require(decision.program)
        #expect(decision.rejection == nil)
        let source = LEDSSampler(program: program, ledCount: 2)
        let bar = LEDSSampler(program: program, ledCount: 2, outputLedCount: 8)
        for ms in stride(from: 0, through: 24000, by: 37) {
            let expected = source.rawCodes(atMilliseconds: ms)
            #expect(bar.rawCodes(atMilliseconds: ms) == (0..<8).map { expected[$0 / 4] })
        }
    }

    @Test func dotMirrorRejectsIgnoredLedTimingPadding() throws {
        let text = "#FF0000 100ms none\noff 100ms none\n2:#000000 5s\nrepeat"
        let decision = ScreenBarController.programDecision(text, sourceLedCount: 2, fallback: "off")
        let program = try #require(decision.program)
        #expect(decision.rejection == nil)
        let bar = LEDSSampler(program: program, ledCount: 2, outputLedCount: 8)
        let cycle = try #require(bar.cycleDuration)
        #expect(cycle >= 1.0)
    }

}
