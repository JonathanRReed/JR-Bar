import Foundation
import JRBarCore

/// Lets the Water effect feel the Mac move. The background service says
/// when water is on show (`lights.lid_motion`); only then is the lid angle
/// sensor read, twice a second while the lid lies still and ten times a
/// second while it moves, and each meant move is sent as one push.
@MainActor
final class LidLight {
    private let sensor: LidAngleSensor
    private let send: (Double) -> Void
    private var push = LidPush()

    init(sensor: LidAngleSensor = LidAngleSensor(), send: @escaping (Double) -> Void) {
        self.sensor = sensor
        self.send = send
        sensor.pace = .eased
        sensor.onSample = { [weak self] in self?.note($0) }
    }

    var isReading: Bool { sensor.isPolling }

    /// Whether anybody could see the water move: the band is in view or a
    /// SidePulse is showing it, and power is not short.
    static func wanted(lights: CoreLights?, live: Bool, bandInView: Bool, lowPower: Bool) -> Bool {
        guard live, !lowPower, let lights, lights.lidMotion == true else { return false }
        return bandInView || lights.hardware != nil || lights.dot != nil
    }

    func setReading(_ on: Bool) {
        guard on != sensor.isPolling else { return }
        push = LidPush()
        sensor.setPolling(on)
    }

    private func note(_ sample: LidAngleSensor.Sample) {
        guard let angle = sample.angle, sample.clamshell != true else { return }
        let force = push.note(angle: angle, at: sample.at)
        if let force { send(force) }
        // At rest the flicker of a still lid stays off the main thread.
        let lying = push.rest.map { abs($0 - angle) <= SensorPump.quietBand } ?? false
        sensor.quiet(around: lying ? push.rest : nil)
    }
}
