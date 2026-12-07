import AppKit
import Foundation
import Testing
@testable import JRBarApp

/// The buddy's eyes follow the pointer: a little, inside the eye, eased,
/// and only while the shared pointer watch has something to say.
@Suite("Buddy gaze")
@MainActor
struct BuddyGazeTests {
    /// A pointer watch that counts and lets the test deliver moves.
    private final class GazeWatch: PointerWatching {
        var moves: [Int: @MainActor () -> Void] = [:]
        var losses: [Int: @MainActor () -> Void] = [:]
        var refuses = false
        private var next = 0

        func subscribe(_ onMove: @escaping @MainActor () -> Void,
                       onLost: @escaping @MainActor () -> Void) -> Int? {
            guard !refuses else { return nil }
            next += 1
            moves[next] = onMove
            losses[next] = onLost
            return next
        }

        func unsubscribe(_ token: Int) {
            moves[token] = nil
            losses[token] = nil
        }

        func deliver() { for move in moves.values { move() } }
        func die() {
            let lost = losses.values
            moves.removeAll()
            losses.removeAll()
            for onLost in lost { onLost() }
        }
    }

    private struct Rig {
        let gaze: BuddyGaze
        let watch: GazeWatch
        let now: Box
        let pointer: PointBox
    }

    private final class Box { var value: TimeInterval = 1_000 }
    private final class PointBox { var value = CGPoint(x: 900, y: 500) }

    private func rig(eyes: CGPoint = CGPoint(x: 500, y: 500)) -> Rig {
        let gaze = BuddyGaze()
        let watch = GazeWatch()
        let now = Box()
        let pointer = PointBox()
        gaze.watch = watch
        gaze.clock = { now.value }
        gaze.pointer = { pointer.value }
        gaze.eyes = { eyes }
        return Rig(gaze: gaze, watch: watch, now: now, pointer: pointer)
    }

    @Test("a move that changes nothing writes nothing")
    func stillMovesWriteNothing() {
        let r = rig()
        r.gaze.setActive(true)
        r.pointer.value = CGPoint(x: 560, y: 500)
        r.watch.deliver()
        let since = r.gaze.since
        r.now.value += 5
        r.pointer.value = CGPoint(x: 560.4, y: 500.2)
        r.watch.deliver()
        #expect(r.gaze.since == since)
        r.pointer.value = CGPoint(x: 2_000, y: 500)
        r.watch.deliver()
        #expect(r.gaze.since == r.now.value, "leaving the reach eases back")
        #expect(r.gaze.to == .rest)
    }

    @Test("it lets the watch go with its last reason, and the eyes ease home")
    func releases() {
        let r = rig()
        r.gaze.setActive(true)
        r.gaze.setActive(true)
        #expect(r.watch.moves.count == 1, "one subscription, however often it is asked")
        r.pointer.value = CGPoint(x: 560, y: 500)
        r.watch.deliver()
        r.now.value += 1
        r.gaze.setActive(false)
        #expect(r.watch.moves.isEmpty)
        #expect(!r.gaze.isWatching)
        #expect(r.gaze.to == .rest)
        #expect(r.gaze.look(at: r.now.value + BuddyGaze.ease) == .rest)
    }

    @Test("a refused or dead watch leaves the eyes at rest and runs nothing")
    func refusedAndLost() {
        let r = rig()
        r.watch.refuses = true
        r.gaze.setActive(true)
        #expect(!r.gaze.isWatching)
        r.watch.refuses = false
        r.gaze.setActive(true)
        r.pointer.value = CGPoint(x: 560, y: 500)
        r.watch.deliver()
        r.watch.die()
        #expect(!r.gaze.isWatching)
        #expect(r.gaze.to == .rest)
    }

    @Test("only on screen, awake, moving and with eyes: Reduce Motion keeps them centred")
    func wanted() {
        #expect(BuddyGaze.wanted(visible: true, awake: true, still: false, mini: false))
        #expect(!BuddyGaze.wanted(visible: false, awake: true, still: false, mini: false))
        #expect(!BuddyGaze.wanted(visible: true, awake: false, still: false, mini: false))
        #expect(!BuddyGaze.wanted(visible: true, awake: true, still: true, mini: false))
        #expect(!BuddyGaze.wanted(visible: true, awake: true, still: false, mini: true))
    }
}
