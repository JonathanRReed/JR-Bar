import Foundation
import JRBarTestSupport
import Testing
@testable import JRBarApp

@Suite("Dock tick startup", .temporaryDirectory)
@MainActor
struct DockTickStartupTests {
    private final class PointerWatch: PointerWatching {
        var subscriptions = 0

        func subscribe(_ onMove: @escaping @MainActor () -> Void,
                       onLost: @escaping @MainActor () -> Void) -> Int? {
            subscriptions += 1
            return subscriptions
        }

        func unsubscribe(_ token: Int) {}
    }

    @Test(arguments: [DockTickPark.Event.locked, .displaysSlept, .sessionLeft])
    func startDoesNotArmWhilePresenceIsParked(_ parkedBy: DockTickPark.Event) throws {
        let domain = ScratchDefaults.suiteName("DockTickStartup")
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let hold = DockAutohideHold(driver: nil, persistence: defaults,
                                   fallbackWrite: { _ in Issue.record("Unexpected Dock write") })
        let controller = DockEnhanceController(autohideHold: hold)
        controller.trustProbe = { false }
        controller.captureProbe = { _ in false }
        controller.readPresence = { DesktopPresence() }
        let pointer = PointerWatch()
        controller.pointerWatch = pointer
        controller.notePresence(parkedBy)

        controller.start()
        defer { controller.stop() }
        #expect(!controller.isTicking)
        #expect(pointer.subscriptions == 0)
    }

    @Test(arguments: [
        (DesktopPresence(displaysAsleep: true), DockTickPark.Event.displaysWoke),
        (DesktopPresence(locked: true), DockTickPark.Event.unlocked),
        (DesktopPresence(sessionInactive: true), DockTickPark.Event.sessionReturned),
    ])
    func startupSamplesPresenceBeforeWatchingTheDock(_ initial: DesktopPresence,
                                                     _ returned: DockTickPark.Event) throws {
        let domain = ScratchDefaults.suiteName("DockTickPresence")
        let defaults = try #require(UserDefaults(suiteName: domain))
        defer { defaults.removePersistentDomain(forName: domain) }
        let hold = DockAutohideHold(driver: nil, persistence: defaults,
                                   fallbackWrite: { _ in Issue.record("Unexpected Dock write") })
        let controller = DockEnhanceController(autohideHold: hold)
        controller.trustProbe = { false }
        controller.captureProbe = { _ in false }
        controller.readPresence = { initial }
        let pointer = PointerWatch()
        controller.pointerWatch = pointer

        controller.start()
        defer { controller.stop() }
        #expect(!controller.isTicking)
        #expect(pointer.subscriptions == 0)
        controller.notePresence(returned)
        #expect(controller.isTicking)
        #expect(pointer.subscriptions == 1)
    }

    @Test(arguments: [
        (DesktopPresence(displaysAsleep: true), MenuBarReveal.ParkReason.displaysAsleep),
        (DesktopPresence(locked: true), MenuBarReveal.ParkReason.locked),
        (DesktopPresence(sessionInactive: true), MenuBarReveal.ParkReason.sessionInactive),
    ])
    func menuBarHoverStartsParked(_ initial: DesktopPresence, _ reason: MenuBarReveal.ParkReason) {
        let reveal = MenuBarReveal()
        let pointer = PointerWatch()
        reveal.pointerWatch = pointer
        reveal.startHoverPoll(initialPresence: initial)
        defer { reveal.stop() }
        #expect(reveal.parkReasons == [reason])
        #expect(pointer.subscriptions == 0)
        reveal.unpark(reason)
        #expect(pointer.subscriptions == 1)
    }
}
