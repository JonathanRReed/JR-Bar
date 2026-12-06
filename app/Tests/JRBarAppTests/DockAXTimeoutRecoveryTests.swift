import ApplicationServices
import Testing
@testable import JRBarApp

@Suite struct DockAXTimeoutRecoveryTests {
    @Test func ambiguousTimeoutDoesNotBlockTargetForItsLifetime() {
        #expect(!AppleDockReader.targetDenied(.cannotComplete))
        #expect(AppleDockReader.targetDenied(.apiDisabled))
    }

    @Test(arguments: [AXError.cannotComplete, .apiDisabled])
    func targetCanBeReadAgainAfterBackoff(_ failure: AXError) {
        var backoff = AppleDockReader.TargetBackoff()
        let startedAt = 100.0
        let retryAt = startedAt + DockAXBackoff.backoff
        backoff.record(failure, for: 17, now: startedAt)
        #expect(backoff.error(for: 17, now: retryAt - 1) == failure)
        #expect(backoff.error(for: 18, now: retryAt - 1) == nil)
        #expect(backoff.error(for: 17, now: retryAt) == nil)
        backoff.record(.success, for: 17, now: retryAt)
        #expect(backoff.error(for: 17, now: retryAt + 1) == nil)
    }
}
