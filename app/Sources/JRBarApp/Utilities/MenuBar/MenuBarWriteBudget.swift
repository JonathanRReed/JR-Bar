import CoreGraphics
import Foundation

/// The divider's write budget: a hard limit on automatic length writes that
/// holds whatever macOS does and whatever the hider's geometry rules
/// conclude. Every rule this round produced a loop in somebody's model of
/// how macOS packs the bar; this caps all of them, the ones nobody has
/// modelled included.
///
/// At most `perMinute` automatic writes land in any rolling minute of
/// elapsed time, plus one emergency fold toward the icon. The write that
/// would spend the budget is replaced by a hold: the shortest length seen
/// drawn in that minute (the bare mark if none was), kept for a wait that
/// doubles with each exhausted budget — 1, 2, 4, 8, then 16 minutes. While
/// a hold stands, one fold toward the icon a minute passes it: the icon
/// wins, and it is bounded. A person's own action or a real display change
/// lifts the hold and its backoff, never the count of writes.
///
/// Time is elapsed time. The dates handed in are trusted only as far as
/// `maxStep` per call, so a wall clock jumped forward cannot refill the
/// budget and one jumped back cannot stretch a hold; the hider hands in a
/// monotonic clock in production, where `trustsClock` lifts the clamp.
/// Pure, so a test drives it with any stream of writes and clocks.
struct MenuBarWriteBudget {
    /// An honest recovery — a park, a fold to the mark, a climb of four or
    /// five drawn steps, one failed step and its fallback — writes about
    /// ten times; a loop writes as often as it is allowed.
    nonisolated static let perMinute = 12
    nonisolated static let window: TimeInterval = 60
    nonisolated static let firstWait: TimeInterval = 60
    nonisolated static let longestWait: TimeInterval = 960
    /// The longest step an untrusted clock may take and still be believed;
    /// a longer one (a wall clock set forward) counts as the last step that
    /// was believed.
    nonisolated static let maxStep: TimeInterval = 5

    /// What `admit` decided.
    enum Decision: Equatable {
        /// Write this length (the asked one, or the hold's).
        case write(CGFloat)
        /// Write nothing.
        case blocked
    }

    /// Whether the dates handed in come from a monotonic clock.
    var trustsClock = false
    /// Elapsed seconds at each admitted write.
    private(set) var writes: [TimeInterval] = []
    private(set) var drawn: [(at: TimeInterval, length: CGFloat)] = []
    /// The hold: its length and the moment it ends, on the elapsed clock
    /// (which starts at the first date handed in).
    private(set) var hold: (length: CGFloat, until: Date)?
    private(set) var exhaustions = 0
    /// When the last hold ended, and the lengths written lately. A budget
    /// spent again within one window of a hold, by writes that take turns
    /// between two lengths, is a loop and waits twice as long; anything
    /// else is a burst of real changes, and the wait starts at `firstWait`.
    private var lastHoldEnded: TimeInterval?
    private var recentLengths: [CGFloat] = []
    /// Elapsed seconds of the emergency folds a hold let through.
    private(set) var emergencyFolds: [TimeInterval] = []
    private var lastWall: Date?
    private var lastStep: TimeInterval = 1
    private(set) var elapsed: TimeInterval = 0

    init(trustsClock: Bool = false) {
        self.trustsClock = trustsClock
    }

    /// Advance the elapsed clock to `now`.
    private mutating func advance(_ now: Date) -> TimeInterval {
        if trustsClock {
            elapsed = max(elapsed, now.timeIntervalSinceReferenceDate)
        } else if let last = lastWall {
            let step = Self.believed(now.timeIntervalSince(last), last: lastStep)
            if step > 0 { lastStep = step }
            elapsed += step
        } else {
            elapsed = now.timeIntervalSinceReferenceDate
        }
        lastWall = now
        return elapsed
    }

    /// The elapsed clock at `now`, without moving it.
    private func peek(_ now: Date) -> TimeInterval {
        if trustsClock { return max(elapsed, now.timeIntervalSinceReferenceDate) }
        guard let last = lastWall else { return now.timeIntervalSinceReferenceDate }
        return elapsed + Self.believed(now.timeIntervalSince(last), last: lastStep)
    }

    /// How much elapsed time an untrusted step accounts for: none when the
    /// clock went back, the step itself up to `maxStep`, and the last
    /// believed step for a jump past it.
    nonisolated static func believed(_ step: TimeInterval, last: TimeInterval) -> TimeInterval {
        if step <= 0 { return 0 }
        return step <= maxStep ? step : last
    }

    /// A length seen drawn on the row.
    mutating func noteDrawn(_ length: CGFloat, at now: Date) {
        let time = advance(now)
        prune(time)
        drawn.append((time, length))
    }

    /// Whether a hold stands now.
    func holding(at now: Date) -> Bool {
        hold.map { peek(now) < $0.until.timeIntervalSinceReferenceDate } ?? false
    }

    /// A hold that has run out ends here, once: the caller clears the
    /// state that rode on it in the same step.
    mutating func expireHold(at now: Date) -> Bool {
        let time = advance(now)
        guard let standing = hold, time >= standing.until.timeIntervalSinceReferenceDate else { return false }
        hold = nil
        lastHoldEnded = time
        return true
    }

    /// Decide one automatic write. `fold` is a fold toward the icon — the
    /// bare mark, or back to a length that drew. `mark` is the bare mark's
    /// length.
    mutating func admit(_ length: CGFloat, fold: Bool, mark: CGFloat, at now: Date) -> Decision {
        let time = advance(now)
        prune(time)
        if let standing = hold {
            if time < standing.until.timeIntervalSinceReferenceDate {
                // One emergency fold a minute passes a hold.
                guard fold, emergencyFolds.isEmpty else { return .blocked }
                emergencyFolds.append(time)
                writes.append(time)
                remember(length)
                hold = (min(standing.length, length), standing.until)
                return .write(length)
            }
            hold = nil
            lastHoldEnded = time
        }
        if writes.count >= Self.perMinute - 1 {
            let soon = lastHoldEnded.map { time - $0 <= Self.window } ?? false
            let looping = soon && MenuBarItemHider.alternatingPair(recentLengths + [length]) != nil
            exhaustions = looping ? exhaustions + 1 : 1
            let wait = min(Self.longestWait, Self.firstWait * pow(2, Double(exhaustions - 1)))
            let shortest = drawn.map(\.length).min() ?? mark
            let held = fold ? length : min(shortest, length)
            hold = (held, Date(timeIntervalSinceReferenceDate: time + wait))
            // The hold's own write must fit the minute too: a hold lifted by
            // a reset never buys another write.
            guard writes.count < Self.perMinute else {
                guard fold, emergencyFolds.isEmpty else { return .blocked }
                emergencyFolds.append(time)
                writes.append(time)
                remember(held)
                return .write(held)
            }
            writes.append(time)
            remember(held)
            return .write(held)
        }
        writes.append(time)
        remember(length)
        return .write(length)
    }

    /// A person acted, or the display changed: the hold and its backoff
    /// start afresh, and lengths drawn on the old screen mean nothing. The
    /// record of writes stays, so no rolling minute ever holds more than
    /// the budget, resets or not.
    mutating func reset() {
        drawn = []
        hold = nil
        exhaustions = 0
    }

    private mutating func remember(_ length: CGFloat) {
        recentLengths.append(length)
        if recentLengths.count > 6 { recentLengths.removeFirst(recentLengths.count - 6) }
    }

    private mutating func prune(_ time: TimeInterval) {
        writes.removeAll { time - $0 >= Self.window }
        drawn.removeAll { time - $0.at >= Self.window }
        emergencyFolds.removeAll { time - $0 >= Self.window }
    }
}
