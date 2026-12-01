import CoreGraphics
import Foundation

/// The divider's write budget: a hard limit on how often automatic length
/// writes can grow the item, whatever macOS does and whatever the hider's
/// geometry rules conclude. Every rule this round produced a loop in
/// somebody's model of how macOS packs the bar; this caps all of them, the
/// ones nobody has modelled included.
///
/// What the budget limits is growth. At most `perMinute` automatic writes
/// land in any rolling minute of elapsed time. The write that would spend
/// the budget is replaced by a hold: the shortest length seen drawn in that
/// minute (the bare mark if none was), kept for a wait of one minute — two,
/// four, eight, then sixteen when the budget is spent again by writes that
/// take turns between two lengths. While the budget is spent or a hold
/// stands, the one write that passes is a fold to the bare mark, and that
/// fold is never refused: the icon wins, unconditionally. It can only
/// shorten the item, and a second fold needs a write that grew the item
/// first, which the spent budget refuses — so no rolling minute holds more
/// than `perMinute` writes plus one fold to the mark.
///
/// A person's own action or a real display change lifts the hold and its
/// backoff, never the count of writes.
///
/// Time is `MenuBarElapsed`, the hider's one clock: a wall date cannot be
/// handed in. Pure, so a test drives it with any stream of writes.
struct MenuBarWriteBudget {
    /// An honest recovery — a park, a fold to the mark, a climb of four or
    /// five drawn steps, one failed step and its fallback — writes about
    /// ten times; a loop writes as often as it is allowed.
    nonisolated static let perMinute = 12
    nonisolated static let window: TimeInterval = 60
    nonisolated static let firstWait: TimeInterval = 60
    nonisolated static let longestWait: TimeInterval = 960

    /// What `admit` decided.
    enum Decision: Equatable {
        /// Write this length (the asked one, the hold's, or the bare mark).
        case write(CGFloat)
        /// Write nothing.
        case blocked
    }

    /// Each admitted write that changed the length.
    private(set) var writes: [MenuBarElapsed] = []
    private(set) var drawn: [(at: MenuBarElapsed, length: CGFloat)] = []
    /// The hold: its length and the moment it ends.
    private(set) var held: (length: CGFloat, until: MenuBarElapsed)?
    private(set) var exhaustions = 0
    /// When the last hold ended, and the lengths written lately. A budget
    /// spent again within one window of a hold, by writes that take turns
    /// between two lengths, is a loop and waits twice as long; anything
    /// else is a burst of real changes, and the wait starts at `firstWait`.
    private var lastHoldEnded: MenuBarElapsed?
    private var recentLengths: [CGFloat] = []
    /// The last length admitted, so a repeated fold to the mark is not
    /// counted twice.
    private var lastAdmitted: CGFloat?
    /// The latest moment handed in.
    private(set) var latest: MenuBarElapsed?
    /// For a budget driven by wall dates — a test's — the clock that turns
    /// them into elapsed time. The hider hands in its own elapsed time and
    /// never uses this.
    var wallClock = MenuBarElapsedClock()

    private mutating func advance(_ now: MenuBarElapsed) -> MenuBarElapsed {
        let time = max(latest ?? now, now)
        latest = time
        return time
    }

    /// A length seen drawn on the row.
    mutating func noteDrawn(_ length: CGFloat, at now: MenuBarElapsed) {
        let time = advance(now)
        prune(time)
        drawn.append((time, length))
    }

    /// Whether a hold stands now.
    func holding(at now: MenuBarElapsed) -> Bool {
        held.map { max(latest ?? now, now) < $0.until } ?? false
    }

    /// A hold that has run out ends here, once: the caller clears the
    /// state that rode on it in the same step.
    mutating func expireHold(at now: MenuBarElapsed) -> Bool {
        let time = advance(now)
        guard let standing = held, time >= standing.until else { return false }
        held = nil
        lastHoldEnded = time
        return true
    }

    /// Decide one automatic write. `fold` is a write toward the icon — the
    /// bare mark, or back to a length that drew. `mark` is the bare mark's
    /// length.
    mutating func admit(_ length: CGFloat, fold: Bool, mark: CGFloat, at now: MenuBarElapsed) -> Decision {
        let time = advance(now)
        prune(time)
        if let standing = held, time >= standing.until {
            held = nil
            lastHoldEnded = time
        }
        // The icon wins: a fold to the bare mark is always written.
        if fold, length <= mark + 0.5 { return foldToMark(length, at: time) }
        if held != nil {
            // Under a hold the one write is a fold, and it goes to the mark.
            return fold ? foldToMark(mark, at: time) : .blocked
        }
        if writes.count >= Self.perMinute - 1 {
            let soon = lastHoldEnded.map { time - $0 <= Self.window } ?? false
            let looping = soon && MenuBarItemHider.alternatingPair(recentLengths + [length]) != nil
            exhaustions = looping ? exhaustions + 1 : 1
            let wait = min(Self.longestWait, Self.firstWait * pow(2, Double(exhaustions - 1)))
            let shortest = drawn.map(\.length).min() ?? mark
            let holdLength = fold ? length : min(shortest, length)
            held = (holdLength, time + wait)
            // The hold's own write must fit the minute too: a hold lifted by
            // a reset never buys another write.
            guard writes.count < Self.perMinute else { return fold ? foldToMark(mark, at: time) : .blocked }
            record(holdLength, at: time)
            return .write(holdLength)
        }
        record(length, at: time)
        return .write(length)
    }

    /// A person acted, or the display changed: the hold and its backoff
    /// start afresh, and lengths drawn on the old screen mean nothing. The
    /// record of writes stays, so no rolling minute ever holds more than
    /// the budget, resets or not.
    mutating func reset() {
        drawn = []
        held = nil
        exhaustions = 0
        lastAdmitted = nil
    }

    private mutating func foldToMark(_ length: CGFloat, at time: MenuBarElapsed) -> Decision {
        if let standing = held { held = (min(standing.length, length), standing.until) }
        if let last = lastAdmitted, abs(last - length) < 0.5 { return .write(length) }
        record(length, at: time)
        return .write(length)
    }

    private mutating func record(_ length: CGFloat, at time: MenuBarElapsed) {
        writes.append(time)
        lastAdmitted = length
        recentLengths.append(length)
        if recentLengths.count > 6 { recentLengths.removeFirst(recentLengths.count - 6) }
    }

    private mutating func prune(_ time: MenuBarElapsed) {
        writes.removeAll { time - $0 >= Self.window }
        drawn.removeAll { time - $0.at >= Self.window }
    }
}
