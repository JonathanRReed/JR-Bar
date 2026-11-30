import Testing

/// The one time limit the Swift suites use. It exists to end a hung test
/// in bounded time, never to judge speed: a busy Mac stretches every test,
/// and a limit sized for a quiet one fails good tests under load. Speed
/// budgets belong in explicit cost tests that say what they measure.
///
/// It is sized well above the slowest test seen in a whole run under heavy
/// CPU load. On 2026-11-30 the longest span of any test (a parameterized
/// test, first case to last) was 64 to 82 seconds at load averages of 60
/// to 100, and 265 seconds at about 200. Ten minutes leaves room above
/// that, so the guard only fires on a real hang.
/// `TestTimingContractTests` keeps every suite on it and keeps wall-clock
/// deadlines out of test bodies.
public enum HangGuard {
    public static let minutes = 10
}

extension Trait where Self == TimeLimitTrait {
    /// Ends a hung test in bounded time. Put it on any suite or test that
    /// awaits work it does not own (a mock daemon, a callback, a signal).
    public static var hangGuard: Self { .timeLimit(.minutes(HangGuard.minutes)) }
}

/// Yields until `condition` holds, for state a test cannot observe through
/// `waitForObservedState` or a `TestSignal`. No clock bounds it: the suite's
/// `.hangGuard` does, and the guard's cancellation ends the loop. It runs on
/// the caller's actor, so a main-actor condition is read on the main actor.
public func yieldUntil(isolation: isolated (any Actor)? = #isolation,
                       _ condition: () -> Bool) async -> Bool {
    while !condition() {
        if Task.isCancelled { return false }
        await Task.yield()
    }
    return true
}
