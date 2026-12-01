import CoreGraphics
import Foundation
@testable import JRBarApp

/// Wall dates for a budget a test drives by hand. They exist only in the
/// test target: the app's own code cannot hand the budget a wall date.
/// Each date passes through the budget's own `MenuBarElapsedClock`, which
/// believes a step only up to five seconds, so a test can jump the wall
/// clock and watch the budget not move.
extension MenuBarWriteBudget {
    mutating func noteDrawn(_ length: CGFloat, at now: Date) {
        noteDrawn(length, at: wallClock.read(wall: now))
    }

    func holding(at now: Date) -> Bool {
        holding(at: wallClock.peek(wall: now))
    }

    mutating func expireHold(at now: Date) -> Bool {
        expireHold(at: wallClock.read(wall: now))
    }

    mutating func admit(_ length: CGFloat, fold: Bool, mark: CGFloat, at now: Date) -> Decision {
        admit(length, fold: fold, mark: mark, at: wallClock.read(wall: now))
    }

    /// The hold with its end as a date on the same scale as the elapsed
    /// seconds, for tests that compare it with their tick count.
    var hold: (length: CGFloat, until: Date)? {
        held.map { ($0.length, Date(timeIntervalSinceReferenceDate: $0.until.seconds)) }
    }
}
