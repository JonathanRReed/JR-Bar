import AppKit
import CoreAudio
import Foundation
import JRBarLEDS
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// What the app does in a simulated minute with nobody touching the Mac:
/// lid reads, capture arms, listener calls on the main thread and strip
/// installs. Clocks are cranked by hand and no hardware is read.
@MainActor
@Suite("Running cost", .serialized)
struct RunningCostTests {
    private final class Pump: LidSensorPump, @unchecked Sendable {
        var publish: (@MainActor @Sendable (LidAngleSensor.Sample) -> Void)?
        var publishAvailability: (@MainActor @Sendable (Bool) -> Void)?
        let reads = SensorReadMeter()
        var pace = SensorPace.normal
        /// Times movement mode asked for 120 Hz, which is when capture starts.
        var arms = 0
        func setPolling(_ on: Bool) {}
        func setArmingAngle(_ value: Double) { if value == .infinity { arms += 1 } }
        func setPace(_ pace: SensorPace) { self.pace = pace }
        func setQuiet(_ center: Double?) {}
        func close() {}
    }

    /// Lid reads in a minute with the lid open, still and flickering by its
    /// usual degree, in movement mode (no fixed activation angle).
    private func readsPerMinute(_ pace: SensorPace) -> Int {
        var cadence = SensorMotionCadence()
        cadence.note(115, at: -2)
        var time = 0.0
        var reads = 0
        while time < 60 {
            let angle = reads.isMultiple(of: 3) ? 114.0 : 115.0
            cadence.note(angle, at: time)
            reads += 1
            time += SensorPump.rateClassFor(rawAngle: angle, armingAngle: -.infinity, clamshell: false,
                                            isStill: cadence.isStill(at: time), pace: pace).interval
        }
        return reads
    }

    @Test("a still lid is read less when power is short, and barely when no fold can show")
    func lidReads() {
        #expect(readsPerMinute(.normal) == 429)
        #expect(readsPerMinute(.eased) == 120)
        #expect(readsPerMinute(.parked) == 30)
    }

    @Test("easing never slows a moving or armed lid, and a parked beat stays inside the silence limit")
    func paceKeepsTheResponse() {
        func rate(_ pace: SensorPace, armed: Bool, still: Bool) -> SensorPump.Rate {
            SensorPump.rateClassFor(rawAngle: 100, armingAngle: armed ? .infinity : -.infinity,
                                    clamshell: false, isStill: still, pace: pace)
        }
        for pace in [SensorPace.normal, .eased] {
            #expect(rate(pace, armed: true, still: true) == .armed)
            #expect(rate(pace, armed: false, still: false) == .moving)
        }
        #expect(SensorPump.Rate.parked.latestInterval < FoldSensorSilence.limit)
    }

    private func withFold(asleep: Bool = false, locked: Bool = false, otherUser: Bool = false,
                          builtIn: Bool = true, mirrored: Bool = false, eases: Bool = false,
                          _ body: @MainActor (Pump) -> Void) {
        let core = CoreModel(socketPath: "/nonexistent-running-cost.sock")
        let toys = ToysStore(core: core, settings: SettingsStore(core: core), state: ToysState(),
                             cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        defer { toys.shutdown() }
        toys.fold?.shutdown()
        toys.state.fold.anchor = .movement
        let pump = Pump()
        var runtime = FoldToy.Runtime()
        runtime.screen = { nil }
        runtime.displayFacts = { (builtIn, mirrored) }
        runtime.displaysAreAsleep = { asleep }
        runtime.initialSessionState = { (locked, !otherUser) }
        runtime.receivesSystemNotifications = false
        runtime.hasCapturePermission = { true }
        runtime.easesPower = { eases }
        let fold = FoldToy(core: core, store: toys, makeTickLink: { _ in nil },
                           sensor: LidAngleSensor(makePump: { pump }), runtime: runtime)
        defer { fold.shutdown() }
        fold.isOn = true
        body(pump)
    }

    @Test("Fold parks the sensor whenever the screen cannot show a fold")
    func foldPace() {
        withFold { #expect($0.pace == .normal) }
        withFold(eases: true) { #expect($0.pace == .eased) }
        withFold(asleep: true) { #expect($0.pace == .parked) }
        withFold(locked: true, eases: true) { #expect($0.pace == .parked) }
        withFold(otherUser: true) { #expect($0.pace == .parked) }
        withFold(builtIn: false) { #expect($0.pace == .parked) }
        withFold(mirrored: true) { #expect($0.pace == .parked) }
    }

    @Test("a resting lid never starts a capture; a real dip starts one")
    func captureStarts() {
        withFold { pump in
            let start = CACurrentMediaTime()
            @MainActor func sample(_ angle: Double, at offset: TimeInterval) {
                pump.publish?(.init(angle: angle, at: start + offset, clamshell: false))
            }
            for beat in 0..<429 { sample(beat.isMultiple(of: 3) ? 114 : 115, at: Double(beat) * 0.14) }
            #expect(pump.arms == 0)
            sample(111, at: 60.2)
            #expect(pump.arms == 1)
        }
    }

    private final class ListenerCalls: @unchecked Sendable {
        private let lock = NSLock()
        private var onMain = 0
        private var total = 0
        func note() { lock.withLock { total += 1; if Thread.isMainThread { onMain += 1 } } }
        var counts: (total: Int, onMain: Int) { lock.withLock { (total, onMain) } }
    }

    @Test("mic and camera listeners are armed and removed off the main thread")
    func listenersOffMain() {
        let calls = ListenerCalls()
        let monitor = NotchSensorMonitor(listenerAPI: .init(
            add: { _, _, _, _ in calls.note(); return noErr },
            remove: { _, _, _, _ in calls.note(); return noErr }))
        monitor.start()
        #expect(monitor.armedListenerCount >= 2)
        monitor.stop()
        #expect(monitor.armedListenerCount == 0)
        #expect(calls.counts.total >= 4)
        #expect(calls.counts.onMain == 0)
    }

    @Test("a program republished on every refresh installs its animation once")
    func stripInstalls() async {
        let controller = ScreenBarController(reduceMotionOverride: false)
        controller.show()
        defer { controller.hide() }
        let program = "#10121F 250ms linear\n#000000 250ms linear\nrepeat"
        let anchor = Date().timeIntervalSince1970
        controller.apply(programText: program, anchorEpoch: anchor)
        await controller.waitForPlanBuilds()
        #expect(controller.keyframesInstalled)
        // A minute of daemon refreshes, each re-stating the anchor within
        // its few milliseconds of clock noise.
        for refresh in 0..<40 {
            controller.apply(programText: program, anchorEpoch: anchor + Double(refresh % 5) * 0.002)
            // Playing it again would take the animation off first.
            #expect(controller.keyframesInstalled)
        }
    }
}
