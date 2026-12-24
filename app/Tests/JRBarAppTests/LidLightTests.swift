import Foundation
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// The lid rocks the Water effect: one push for one meant move, and no
/// sensor read while nobody could see it. Angles and clocks are by hand.
@MainActor
@Suite("Lid light")
struct LidLightTests {
    private final class Pump: LidSensorPump, @unchecked Sendable {
        var publish: (@MainActor @Sendable (LidAngleSensor.Sample) -> Void)?
        var publishAvailability: (@MainActor @Sendable (Bool) -> Void)?
        let reads = SensorReadMeter()
        var pace = SensorPace.normal
        var quiet: Double?
        var closed = false
        func setPolling(_ on: Bool) {}
        func setArmingAngle(_ value: Double) {}
        func setPace(_ pace: SensorPace) { self.pace = pace }
        func setQuiet(_ center: Double?) { quiet = center }
        func close() { closed = true }
    }

    /// Pushes from (seconds, degrees) readings.
    private func pushes(_ readings: [(TimeInterval, Double)]) -> [Double] {
        var push = LidPush()
        return readings.compactMap { push.note(angle: $0.1, at: $0.0) }
    }

    @Test("a still lid's flicker and a slow settle push nothing")
    func flicker() {
        let still = (0..<60).map { (Double($0) * 0.5, $0.isMultiple(of: 3) ? 111.0 : 110.0) }
        #expect(pushes(still).isEmpty)
    }

    @Test("one move is one push, signed by its direction and sized by its speed")
    func oneMove() {
        let closing = pushes([(0, 110), (1, 110), (2, 110), (2.5, 95), (2.6, 88), (2.7, 80), (2.8, 80)])
        #expect(closing.count == 1)
        #expect(closing.first == -0.5)
        let opening = pushes([(0, 80), (1, 80), (2, 80), (2.1, 90)])
        #expect(opening == [1])
    }

    @Test("the next move counts once the lid has lain still")
    func restBetween() {
        let twice = pushes([(0, 100), (1, 100), (1.5, 110), (2, 120), (3, 120), (4, 120), (4.5, 105)])
        #expect(twice.count == 2)
        #expect(twice.first.map { $0 > 0 } == true)
        #expect(twice.last.map { $0 < 0 } == true)
    }

    @Test("the sensor is wanted only while water is in view and power is not short")
    func wanted() {
        var lights = CoreLights()
        func reads(_ live: Bool = true, band: Bool = true, low: Bool = false) -> Bool {
            LidLight.wanted(lights: lights, live: live, bandInView: band, lowPower: low)
        }
        #expect(!reads())
        lights.lidMotion = true
        #expect(reads())
        #expect(!reads(false))
        #expect(!reads(low: true))
        #expect(!reads(band: false))
        lights.surfaces["dot"] = CoreLightSurface(program: "off")
        #expect(reads(band: false))
    }

    @Test("reading starts and stops the transport, at the slow pace, and rests quietly")
    func transport() {
        let pump = Pump()
        var sent: [Double] = []
        let light = LidLight(sensor: LidAngleSensor(makePump: { pump })) { sent.append($0) }
        #expect(!light.isReading)
        light.setReading(true)
        #expect(light.isReading)
        #expect(pump.pace == .eased)
        for second in 0..<3 {
            pump.publish?(.init(angle: 110, at: Double(second), clamshell: false))
        }
        #expect(pump.quiet == 110)
        pump.publish?(.init(angle: 90, at: 3, clamshell: false))
        #expect(sent == [-0.3333333333333333])
        #expect(pump.quiet == nil)
        light.setReading(false)
        #expect(pump.closed)
        #expect(!light.isReading)
    }

    @Test("the lights document's lid_motion is optional")
    func decoding() throws {
        let on = try JSONDecoder().decode(CoreLights.self, from: Data(#"{"surfaces":{},"lid_motion":true}"#.utf8))
        let absent = try JSONDecoder().decode(CoreLights.self, from: Data(#"{"surfaces":{}}"#.utf8))
        #expect(on.lidMotion == true)
        #expect(absent.lidMotion == nil)
    }
}
