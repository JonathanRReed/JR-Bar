import CoreGraphics
import Foundation

/// The divider's write budget: a hard limit on automatic length writes that
/// holds whatever macOS does and whatever the hider's geometry rules
/// conclude. Every rule this round produced a loop in somebody's model of
/// how macOS packs the bar; this caps all of them, the ones nobody has
/// modelled included.
///
/// At most `perMinute` automatic writes land in any rolling minute. The
/// write that would spend the budget is replaced by a hold: the shortest
/// length seen drawn in that minute (the bare mark if none was), kept for
/// a wait that doubles with each exhausted budget — 1, 2, 4, 8, then 16
/// minutes. Only a fold toward the icon passes a hold: the icon wins. A
/// person's own action (a reveal, a rehide) or a real display change lifts
/// the hold and its backoff, never the count. Pure, so a test drives it
/// with any stream of writes.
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
        /// Write this length (the asked one, or the hold's).
        case write(CGFloat)
        /// Write nothing.
        case blocked
    }

    private(set) var writes: [Date] = []
    private(set) var drawn: [(at: Date, length: CGFloat)] = []
    private(set) var hold: (length: CGFloat, until: Date)?
    private(set) var exhaustions = 0

    /// A length seen drawn on the row.
    mutating func noteDrawn(_ length: CGFloat, at now: Date) {
        prune(now)
        drawn.append((now, length))
    }

    /// Whether a hold stands now.
    func holding(at now: Date) -> Bool { hold.map { now < $0.until } ?? false }

    /// Decide one automatic write. `fold` is a fold toward the icon — the
    /// bare mark, or back to a length that drew — which passes a hold: the
    /// icon wins. `mark` is the bare mark's length.
    mutating func admit(_ length: CGFloat, fold: Bool, mark: CGFloat, at now: Date) -> Decision {
        prune(now)
        if let standing = hold {
            if now < standing.until {
                guard fold else { return .blocked }
                writes.append(now)
                hold = (min(standing.length, length), standing.until)
                return .write(length)
            }
            hold = nil
        }
        if writes.count >= Self.perMinute - 1 {
            exhaustions += 1
            let wait = min(Self.longestWait, Self.firstWait * pow(2, Double(exhaustions - 1)))
            let shortest = drawn.map(\.length).min() ?? mark
            let held = fold ? length : min(shortest, length)
            hold = (held, now.addingTimeInterval(wait))
            writes.append(now)
            return .write(held)
        }
        writes.append(now)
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

    private mutating func prune(_ now: Date) {
        writes.removeAll { now.timeIntervalSince($0) >= Self.window }
        drawn.removeAll { now.timeIntervalSince($0.at) >= Self.window }
    }
}
