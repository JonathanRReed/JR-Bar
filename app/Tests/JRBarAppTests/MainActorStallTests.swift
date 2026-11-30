import Foundation
import JRBarTestSupport
import Testing

@Suite("Main actor stall regression", .temporaryDirectory)
struct MainActorStallTests {
    @Test(.enabled(if: ProcessInfo.processInfo.environment["JRBAR_MAIN_ACTOR_STALL"] == "1"),
          .timeLimit(.minutes(3)))
    func fileReadersAndBarChecksSurviveNinetySeconds() async throws {
        let entered = TestSignal()
        let independentChecksFinished = TestLocked(false)
        let blocker = Task { @MainActor in
            guard !Task.isCancelled else { return Duration.zero }
            let started = ContinuousClock.now
            Self.holdMainActor(entered: entered)
            #expect(independentChecksFinished.withLock { $0 }, "the worker checks must finish during the stall")
            return started.duration(to: .now)
        }
        guard await entered.wait(for: .seconds(15)) else {
            blocker.cancel()
            _ = await blocker.value
            Issue.record("The main-actor blocker did not enter")
            return
        }
        let afterStall = Task { @MainActor in
            try await ExternalFileActionTests().deletedShelfAction()
            try await MenuBarWakeTests().scheduledCheck(incomplete: false)
            try await MenuBarWakeTests().scheduledCheck(incomplete: true)
        }
        let workerStarted = ContinuousClock.now
        let background = Task {
            try await BackgroundFileLookupTests.checkBlockedLookup()
            KeepAwakeDisplayFactsTests.displayFactsMustBelongToThisConnectionAndUseTheNewestGeneration()
            independentChecksFinished.withLock { $0 = true }
        }
        let workerResult = await background.result
        let workerTime = workerStarted.duration(to: .now)
        #expect(workerTime < .seconds(90), "readers and display facts must finish during the stall")
        let held = await blocker.value
        try await afterStall.value
        try workerResult.get()
        try await BackgroundFileLookupTests().blockedDockLookup()
        print("Main actor held for \(held), independent checks took \(workerTime)")
    }

    @MainActor
    private static func holdMainActor(entered: TestSignal) {
        // This opt-in fixture deliberately blocks the real actor. A worker
        // owns the release so it does not require a main-queue callback.
        let gate = TestGate()
        DispatchQueue.global(qos: .userInitiated).asyncAfter(deadline: .now() + .seconds(90)) {
            gate.signal()
        }
        entered.signal()
        gate.wait()
    }
}
