import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

/// The lid-angle pump's rate rule (LidAngleSensor.swift): which readings
/// earn the 120 Hz armed class, stay nearby at 10 Hz or rest at 2 Hz.
/// Pure — no HID device, no queue, no timer.
@Suite("Fold sensor pump")
struct FoldSensorTests {
    /// The band defaults to 82°: a 70° activation plus the toy's 12°
    /// margin.
    private func rate(_ angle: Double?, band: Double = 82, clamshell: Bool? = false,
                      wasArmed: Bool = false) -> SensorPump.Rate {
        SensorPump.rateClassFor(rawAngle: angle, armingAngle: band, clamshell: clamshell,
                                isStill: true, wasArmed: wasArmed)
    }

    @Test("an open lid arms at the band and stays armed through one degree of jitter")
    func armedBand() {
        #expect(rate(82) == .armed)
        #expect(rate(60) == .armed)
        #expect(rate(6) == .armed)
        #expect(rate(82.5) == .moving)
        #expect(rate(83, wasArmed: true) == .armed)
        #expect(rate(83.5, wasArmed: true) == .moving)
    }

    @Test("distant reads slow down without changing nearby or armed timing")
    func distantCadence() {
        #expect(rate(180).interval == 0.5)
        #expect(rate(115).interval == 0.1)
        #expect(rate(102).interval == 0.1)
        #expect(rate(120).interval == 0.14)
        #expect(rate(82).interval == 1.0 / 120)
        #expect(rate(nil).interval == 0.1)
    }

    @Test("whole-degree flicker keeps the quiet interval but accumulated motion cancels it")
    func motionCadence() {
        var cadence = SensorMotionCadence()
        cadence.note(115, at: 10)
        cadence.note(114, at: 10.5)
        #expect(!cadence.isStill(at: 10.5))
        cadence.note(115, at: 11)
        #expect(cadence.isStill(at: 11))
        cadence.note(114, at: 11.1)
        cadence.note(113, at: 11.2)
        #expect(!cadence.isStill(at: 11.2))
        cadence.note(nil, at: 12)
        #expect(!cadence.isStill(at: 13))
    }

    @Test("a minute of parked movement-mode polls costs about 429 reads")
    func pollCounts() {
        func countPolls(angle: Double, band: Double) -> Int {
            var cadence = SensorMotionCadence()
            cadence.note(angle, at: -2)
            var now = 0.0
            var count = 0
            while now < 60 - 0.000_001 {
                count += 1
                cadence.note(angle, at: now)
                let rate = SensorPump.rateClassFor(rawAngle: angle, armingAngle: band, clamshell: false,
                                                   isStill: cadence.isStill(at: now))
                now += rate.interval
            }
            return count
        }
        #expect(countPolls(angle: 115, band: -.infinity) == 429)
        #expect(countPolls(angle: 115, band: .infinity) == 7_200)
    }

    @Test("fast closes arm before the closed angle from every idle sampling phase")
    func fastCloses() {
        for speed in [150.0, 300.0] {
            for start in [115.0, 120.0, 180.0] {
                for phase in stride(from: 0.0, through: 0.549, by: 0.003) {
                    var cadence = SensorMotionCadence()
                    cadence.note(start, at: -2)
                    var time = 0.0
                    var angle = start
                    var armed = false
                    while angle > FoldPause.closedAngle {
                        let rate = SensorPump.rateClassFor(rawAngle: angle, armingAngle: 82,
                                                           clamshell: false, isStill: cadence.isStill(at: time))
                        if rate == .armed { armed = true; break }
                        time += rate.latestInterval
                        angle = max(0, start - speed * max(0, time - phase))
                        cadence.note(angle, at: time)
                    }
                    #expect(armed, "speed=\(speed), start=\(start), phase=\(phase)")
                }
            }
        }
    }

    @Test("a shut lid stays parked however low it reads")
    func shutLid() {
        #expect(rate(FoldPause.closedAngle) == .distant)
        #expect(rate(3) == .distant)
        #expect(rate(0) == .distant)
        #expect(rate(60, clamshell: true) == .distant)
        #expect(rate(60, clamshell: nil) == .armed)
    }

    @Test("unknown readings poll normally and movement mode slows only at rest")
    func noBand() {
        #expect(rate(nil) == .moving)
        #expect(rate(60, band: -.infinity) == .openRest)
        let moving = SensorPump.rateClassFor(rawAngle: 115, armingAngle: -.infinity,
                                              clamshell: false, isStill: false)
        #expect(moving == .moving)
    }

    @Test("movement mode polls at 120 Hz while armed and parks a shut lid")
    func armedMovementBand() {
        #expect(rate(60, band: .infinity) == .armed)
        #expect(rate(180, band: .infinity) == .armed)
        #expect(rate(FoldPause.closedAngle, band: .infinity) == .distant)
        #expect(rate(60, band: .infinity, clamshell: true) == .distant)
    }
}

/// A Mac with no lid sensor must not poll at 10 Hz forever: after a run
/// of failed reads the pump rests, and looks again rarely.
@Suite("Fold sensor probe policy")
struct FoldSensorProbeTests {
    @Test("a run of failed reads ends the poll; a good one starts the count over")
    func restsAfterBoundedFailures() {
        var policy = SensorProbePolicy()
        for _ in 0..<(SensorProbePolicy.failureLimit - 1) {
            #expect(policy.note(read: false) == .keepPolling)
        }
        #expect(policy.note(read: true) == .keepPolling)
        for _ in 0..<(SensorProbePolicy.failureLimit - 1) {
            #expect(policy.note(read: false) == .keepPolling, "the good read reset the run")
        }
        #expect(policy.note(read: false) == .rest)
    }

    @Test("resting is rare, and a re-probe that finds nothing rests again at once")
    func probesRarely() {
        #expect(SensorProbePolicy.probeInterval >= 30)
        var policy = SensorProbePolicy()
        for _ in 0..<SensorProbePolicy.failureLimit { _ = policy.note(read: false) }
        policy.resumeProbing()
        // One failed read after a probe is enough: the run was not reset.
        #expect(policy.note(read: false) == .rest)
        policy.resumeProbing()
        #expect(policy.note(read: true) == .keepPolling)
        #expect(policy.note(read: false) == .keepPolling, "a working sensor earns its full run back")
    }

    @Test("the limit is a few seconds at the parked rate, never a blink")
    func limitIsBounded() {
        let seconds = Double(SensorProbePolicy.failureLimit) * 0.1
        #expect(seconds >= 3 && seconds <= 30)
    }
}

/// A sensor that stops talking must not leave the fold standing on its
/// last reading.
@Suite("Fold sensor silence")
struct FoldSensorSilenceTests {
    @Test("a sensor is silent only after the limit, and only once it has spoken")
    func silence() {
        #expect(!FoldSensorSilence.isSilent(lastSampleAt: nil, now: 100), "never spoke: nothing to forget")
        #expect(!FoldSensorSilence.isSilent(lastSampleAt: 100, now: 100 + FoldSensorSilence.limit))
        #expect(FoldSensorSilence.isSilent(lastSampleAt: 100, now: 100 + FoldSensorSilence.limit + 0.1))
    }

    @Test("the limit outlasts the pump's once-a-second beat")
    func limitOutlastsTheBeat() {
        #expect(FoldSensorSilence.limit >= 2)
    }
}

@Suite("Fold clamshell cadence")
struct FoldClamshellCadenceTests {
    @Test("poll rate changes preserve the one-second clamshell deadline")
    func changingRate() {
        var cadence = SensorClamshellCadence()
        let initialRead = cadence.shouldRead(at: 10)
        #expect(initialRead)
        // Parked samples followed by armed samples still share one deadline.
        for time in [10.1, 10.2, 10.3, 10.31, 10.32, 10.9, 10.99] {
            let readBeforeFirstDeadline = cadence.shouldRead(at: time)
            #expect(!readBeforeFirstDeadline)
        }
        let readAtFirstDeadline = cadence.shouldRead(at: 11)
        #expect(readAtFirstDeadline)
        // Returning to the parked rate does not turn old fast beats into seconds.
        for time in [11.008, 11.016, 11.1, 11.2, 11.9] {
            let readBeforeSecondDeadline = cadence.shouldRead(at: time)
            #expect(!readBeforeSecondDeadline)
        }
        let readAtSecondDeadline = cadence.shouldRead(at: 12)
        #expect(readAtSecondDeadline)
    }

    @Test("clock resets recover and invalid times leave the deadline alone")
    func clockReset() {
        var cadence = SensorClamshellCadence()
        let invalidInitialRead = cadence.shouldRead(at: .nan)
        #expect(!invalidInitialRead)
        let initialRead = cadence.shouldRead(at: 10)
        #expect(initialRead)
        let infiniteTimeRead = cadence.shouldRead(at: .infinity)
        #expect(!infiniteTimeRead)
        let readBeforeReset = cadence.shouldRead(at: 10.5)
        #expect(!readBeforeReset)
        let resetRead = cadence.shouldRead(at: 2)
        #expect(resetRead)
        let readBeforeDeadline = cadence.shouldRead(at: 2.5)
        #expect(!readBeforeDeadline)
        let readAtDeadline = cadence.shouldRead(at: 3)
        #expect(readAtDeadline)
    }
}
