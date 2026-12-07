import CoreGraphics

/// The facts that can keep a user-facing timer parked before its first notice.
struct DesktopPresence: Equatable, Sendable {
    var displaysAsleep = false
    var locked = false
    var sessionInactive = false

    var parked: Bool { displaysAsleep || locked || sessionInactive }

    static func current() -> Self {
        let session = FoldSessionState.current()
        return Self(displaysAsleep: displaysAreAsleep(), locked: session.locked,
                    sessionInactive: !session.onConsole)
    }

    static func displaysAreAsleep() -> Bool {
        CGDisplayIsAsleep(CGMainDisplayID()) != 0
    }
}
