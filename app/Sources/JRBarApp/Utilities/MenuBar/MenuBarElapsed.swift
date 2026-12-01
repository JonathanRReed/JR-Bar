import Foundation

/// A moment on the divider's one clock: elapsed time, monotonic, with no
/// relation to the wall clock. Only `MenuBarElapsedClock` makes one, so a
/// wall date can never be compared with it or subtracted from it — the
/// compiler refuses the mix that twice let a wall date and uptime meet
/// (the write budget's minute ran fast; capture admission refused for good).
struct MenuBarElapsed: Comparable, Sendable {
    /// Seconds since the clock's own origin; for logs and diagnostics.
    let seconds: TimeInterval

    fileprivate init(_ seconds: TimeInterval) {
        self.seconds = seconds
    }

    static func < (lhs: MenuBarElapsed, rhs: MenuBarElapsed) -> Bool { lhs.seconds < rhs.seconds }

    static func + (lhs: MenuBarElapsed, rhs: TimeInterval) -> MenuBarElapsed { MenuBarElapsed(lhs.seconds + rhs) }

    static func - (lhs: MenuBarElapsed, rhs: TimeInterval) -> MenuBarElapsed { MenuBarElapsed(lhs.seconds - rhs) }

    /// The time between two moments on the same clock.
    static func - (lhs: MenuBarElapsed, rhs: MenuBarElapsed) -> TimeInterval { lhs.seconds - rhs.seconds }
}

/// The divider's one time source. In production it reads a monotonic
/// clock (the system's uptime). Without one — a test that cranks a wall
/// date — it derives elapsed time from the wall readings it is handed,
/// believing each step only up to `maxStep`: a clock set back counts as no
/// time, and one jumped forward counts as the last step it believed. It
/// never goes backwards.
struct MenuBarElapsedClock {
    /// The longest step a wall reading may take and still be believed: the
    /// hider reads its clock every second, so a step past ten minutes is
    /// the clock being set, not time passing.
    nonisolated static let maxStep: TimeInterval = 600

    private var lastWall: Date?
    private var lastStep: TimeInterval = 1
    private var latest: MenuBarElapsed?
    /// What the monotonic source's readings are shifted by, so a source
    /// that takes over continues the timeline instead of starting its own.
    private var offset: TimeInterval?

    /// The moment a monotonic source reads now.
    mutating func read(monotonic seconds: TimeInterval) -> MenuBarElapsed {
        let shift = offset ?? latest.map { $0.seconds - seconds } ?? 0
        offset = shift
        let next = MenuBarElapsed(max(latest?.seconds ?? -.infinity, seconds + shift))
        lastWall = nil
        latest = next
        return next
    }

    /// The source changed: its next reading continues from the latest
    /// moment rather than from its own origin.
    mutating func rebase() {
        offset = nil
        lastWall = nil
    }

    /// The moment a wall reading stands for, the clock advanced to it.
    mutating func read(wall: Date) -> MenuBarElapsed {
        let next = peek(wall: wall)
        if let last = lastWall {
            let step = Self.believed(wall.timeIntervalSince(last), last: lastStep)
            if step > 0 { lastStep = step }
        }
        lastWall = wall
        latest = next
        return next
    }

    /// The moment a wall reading stands for, without advancing the clock.
    func peek(wall: Date) -> MenuBarElapsed {
        guard let last = lastWall, let latest else {
            return MenuBarElapsed(max(latest?.seconds ?? -.infinity, wall.timeIntervalSinceReferenceDate))
        }
        return latest + Self.believed(wall.timeIntervalSince(last), last: lastStep)
    }

    /// How much elapsed time an untrusted step accounts for: none when the
    /// clock went back, the step itself up to `maxStep`, and the last
    /// believed step for a jump past it.
    nonisolated static func believed(_ step: TimeInterval, last: TimeInterval) -> TimeInterval {
        if step <= 0 { return 0 }
        return step <= maxStep ? step : last
    }
}
