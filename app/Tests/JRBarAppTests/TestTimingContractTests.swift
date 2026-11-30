import Foundation
import JRBarTestSupport
import Testing

@Suite("Swift test timing contract")
struct TestTimingContractTests {
    @Test("tests release owned work instead of sleeping or expiring semaphore holds")
    func noWallClockHolds() throws {
        let offenders = try Self.offenders(matching:
            #"\bDispatchSemaphore\b|\b(?:Task|Thread)\.sleep\s*\(|\bContinuousClock\s*\(\s*\)\.sleep\s*\(|\b(?:usleep|nanosleep)\s*\(|\.wait\s*\(\s*(?:timeout|until):"#)
        #expect(offenders.isEmpty, "Use TestEvents, owned tasks or manual clocks: \(offenders)")
    }

    /// A time limit is a hang guard, not a speed check. Limits of one or two
    /// minutes failed good tests whenever the Mac was busy, so every suite
    /// uses the one shared `.hangGuard`.
    @Test("every time limit is the shared hang guard")
    func timeLimitsAreTheHangGuard() throws {
        let offenders = try Self.offenders(matching: #"\.timeLimit\s*\("#, except: ["HangGuard.swift"])
        #expect(offenders.isEmpty, "Use .hangGuard instead of a time limit of your own: \(offenders)")
    }

    /// A wait with its own wall-clock deadline fails when the Mac is busy, not
    /// when the code is wrong. Waits run until their condition holds, and the
    /// hang guard's cancellation ends them.
    @Test("waits have no wall-clock deadline of their own")
    func waitsHaveNoDeadline() throws {
        // A live proof and a profiling loop that run for a fixed window: the clock is what they measure.
        let measuredWindows = ["ConfettiLiveAnimationTests.swift", "UsageChartRenderCostTests.swift"]
        let offenders = try Self.offenders(matching: #"\bclock\.now\s*<\s*\w+|\.wait\s*\(\s*for:"#,
                                           except: measuredWindows)
        #expect(offenders.isEmpty, "Use yieldUntil, waitForObservedState or a TestSignal with .hangGuard: \(offenders)")
    }

    /// Swift Testing has no default time limit, so a test that awaits work it
    /// does not own would hang the whole run if that work never came back.
    @Test("every test that awaits unowned work has the hang guard")
    func waitingTestsHaveTheHangGuard() throws {
        let tests = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let walker = FileManager.default.enumerator(at: tests, includingPropertiesForKeys: nil)
        let waits = try NSRegularExpression(pattern:
            #"\byieldUntil\b|\bwaitForObservedState\b|\.settle\s*[({]|\bTestSignal\(\)|\bTestEvents<|\bwithChecked(?:Throwing)?Continuation\b"#)
        let declaresTests = try NSRegularExpression(pattern: #"@Test\b"#)
        var offenders: [String] = []
        while let file = walker?.nextObject() as? URL {
            guard file.pathExtension == "swift", file.lastPathComponent != "HangGuard.swift" else { continue }
            let code = try presentationCode(String(contentsOf: file, encoding: .utf8))
            let range = NSRange(code.startIndex..., in: code)
            guard declaresTests.firstMatch(in: code, range: range) != nil,
                  waits.firstMatch(in: code, range: range) != nil,
                  !code.contains(".hangGuard") else { continue }
            offenders.append(file.lastPathComponent)
        }
        #expect(offenders.isEmpty, "Add .hangGuard to the suites in: \(offenders.sorted())")
    }

    /// Bounded width keeps main-actor tests from queueing by the thousand
    /// behind one main thread (Tests/JRBarTestPacing/pacing.c).
    @Test("the test process starts a bounded number of tests at a time")
    func parallelizationIsBounded() {
        #expect(TestPacing.width > 0)
    }

    private static func offenders(matching pattern: String, except allowed: [String] = []) throws -> [String] {
        let tests = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let walker = FileManager.default.enumerator(at: tests, includingPropertiesForKeys: nil)
        let forbidden = try NSRegularExpression(pattern: pattern)
        var offenders: [String] = []
        while let file = walker?.nextObject() as? URL {
            guard file.pathExtension == "swift", !allowed.contains(file.lastPathComponent) else { continue }
            let code = try presentationCode(String(contentsOf: file, encoding: .utf8))
            if forbidden.firstMatch(in: code, range: NSRange(code.startIndex..., in: code)) != nil {
                offenders.append(file.lastPathComponent)
            }
        }
        return offenders.sorted()
    }
}
