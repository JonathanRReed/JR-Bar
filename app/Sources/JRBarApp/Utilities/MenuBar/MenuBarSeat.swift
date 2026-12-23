import CoreGraphics
import Foundation

/// How long JR-Bar's own item should be.
///
/// Every length write is a movement on the bar, so there is one rule: read
/// the room, wait until the bar has held still, work out one length, write
/// it once. Nothing is tried out on the bar to see what fits.
///
/// The room the bar rested in over the last ten minutes is remembered, and
/// the spacer fits the least of it. A pill that comes back therefore finds
/// its place free, and the item grows again only after a calm spell. A
/// hidden item left drawn meanwhile is covered in place.
///
/// Pure over an injected clock.
struct MenuBarSeat {
    /// How long the bar must hold still before anything is written.
    nonisolated static let settle: TimeInterval = 1.5
    /// How long before an icon that is still drawn is shortened. Nothing is
    /// wrong yet, and macOS's recording indicator shifts the bar for less.
    nonisolated static let drawnHold: TimeInterval = 5
    /// How long a tight moment keeps the item short.
    nonisolated static let memory: TimeInterval = 600
    /// How long the icon may be off the bar before it gives up the spacer,
    /// and then the full face, without waiting for the bar to hold still.
    nonisolated static let missingLimit: TimeInterval = 2.5
    /// Kept free beside the spacer. No item is narrow enough to be drawn in
    /// it, and a neighbour that grows a little does not park the icon.
    nonisolated static let margin: CGFloat = 8
    /// Differences smaller than this are the same place.
    nonisolated static let slack: CGFloat = 2

    /// Everything a length follows from, read in one look at the bar.
    struct Reading {
        /// Where the icon ends, and the leftmost place a drawn item may start.
        var right: CGFloat
        var edge: CGFloat
        /// A system item (the battery, Wi-Fi) stands left of the icon, where
        /// a spacer would push it off the bar.
        var systemLeft = false
        var face: CGFloat = 0
        var revealed = false
        var covers = false

        var room: CGFloat { right - edge }

        func matches(_ other: Reading) -> Bool {
            abs(right - other.right) <= MenuBarSeat.slack && abs(edge - other.edge) <= MenuBarSeat.slack
                && systemLeft == other.systemLeft && face == other.face
                && revealed == other.revealed && covers == other.covers
        }
    }

    private(set) var current: Reading?
    private var since: MenuBarElapsed?
    private(set) var still = false
    /// Rooms the bar rested in and has left since, and when it left them.
    private var left: [(room: CGFloat, at: MenuBarElapsed)] = []
    private var spacerOffUntil: MenuBarElapsed?
    private var narrowUntil: MenuBarElapsed?
    private var growAfter: MenuBarElapsed?
    private var unexplainedLosses = 0

    /// One look. `still` says afterwards whether the bar has settled in it.
    mutating func read(_ reading: Reading, at now: MenuBarElapsed) {
        if let current, current.matches(reading) {
            still = still || since.map { now - $0 >= Self.settle } ?? false
            return
        }
        if still, let current {
            left.append((current.room, now))
            if current.systemLeft { spacerOffUntil = now + Self.memory }
        }
        left.removeAll { now - $0.at >= Self.memory }
        current = reading
        since = now
        still = false
    }

    /// The bar re-formed: the next look starts the wait again.
    mutating func unsettle(at now: MenuBarElapsed) {
        since = now
        still = false
    }

    /// The icon stayed off the bar: give up the spacer, then the full face.
    /// A length that should have fitted is `unexplained`; each one doubles
    /// the wait before a spacer comes back, so nothing is tried on a clock.
    mutating func iconLost(faceToo: Bool, unexplained: Bool, at now: MenuBarElapsed) {
        if unexplained { unexplainedLosses += 1 }
        let doublings = unexplained ? min(unexplainedLosses, 8) : 0
        spacerOffUntil = now + Self.memory * TimeInterval(1 << doublings)
        if faceToo { narrowUntil = now + Self.memory }
    }

    /// Another display, or the person moved an item: nothing remembered
    /// speaks for this bar.
    mutating func forget() { self = MenuBarSeat() }

    /// The least room of the last ten minutes, now included.
    func leastRoom(at now: MenuBarElapsed) -> CGFloat? {
        let rooms = left.filter { now - $0.at < Self.memory }.map(\.room) + [current?.room].compactMap { $0 }
        return rooms.min()
    }

    /// The one length for the bar as it is: the spacer first gives way, then
    /// the full face. `spacer` is false while the hidden run is revealed.
    func length(spacer: Bool, face: CGFloat, narrow: CGFloat, ceiling: CGFloat, at now: MenuBarElapsed) -> CGFloat {
        let room = leastRoom(at: now)
        if narrowUntil.map({ now < $0 }) == true || room.map({ $0 < face }) == true { return narrow }
        guard spacer, let room, current?.systemLeft != true,
              spacerOffUntil.map({ now >= $0 }) ?? true else { return face }
        return max(face, min(room - Self.margin, ceiling).rounded(.down))
    }

    /// Whether going from `written` to `target` is worth a movement. An
    /// icon that is off the bar only gets shorter.
    func worthWriting(_ target: CGFloat, over written: CGFloat, face: CGFloat, missing: Bool,
                      at now: MenuBarElapsed) -> Bool {
        if abs(target - written) <= Self.slack { return false }
        if missing { return target < written }
        if target > written {
            guard written >= face else { return true }
            return target - written >= 2 * Self.margin && growAfter.map { now >= $0 } ?? true
        }
        // While it fits the room there is now, what the room was before is
        // no reason to move.
        guard written > (current?.room ?? 0) || target <= face else { return false }
        return since.map { now - $0 >= Self.drawnHold } ?? false
    }

    /// A length went out to follow the bar: it does not grow again for a while.
    mutating func wrote(at now: MenuBarElapsed) { growAfter = now + Self.memory }
}
