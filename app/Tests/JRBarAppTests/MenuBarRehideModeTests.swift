import AppKit
import JRBarCore
import Testing
@testable import JRBarApp

@Suite
@MainActor
struct MenuBarRehideModeRegressionTests {
    @MainActor
    private final class Fixture {
        let reveal = MenuBarReveal()
        var settings: MenuBarSettings
        var clocks: [(seconds: TimeInterval, fire: @MainActor () -> Void)] = []
        var cancellations = 0
        var hides = 0

        init(_ mode: MenuBarSettings.RehideMode) {
            settings = MenuBarSettings(rehideMode: mode)
            reveal.settings = { [unowned self] in self.settings }
            reveal.row = { NSRect(x: 0, y: 900, width: 1200, height: 30) }
            reveal.mouseLocation = { NSPoint(x: 300, y: 400) }
            reveal.scheduleRehide = { [unowned self] seconds, fire in
                self.clocks.append((seconds, fire))
                return { [unowned self] in self.cancellations += 1 }
            }
            reveal.onHide = { [unowned self] in self.hides += 1 }
        }
    }

    @Test(arguments: [MenuBarSettings.RehideMode.untilClick, .focusChange], [false, true])
    func timedGestureDoesNotHideAfterChangingMode(_ replacement: MenuBarSettings.RehideMode,
                                                  applyImmediately: Bool) throws {
        let fixture = Fixture(.timed)
        defer { fixture.reveal.stop() }
        fixture.reveal.triggerReveal()
        let oldClock = try #require(fixture.clocks.first)
        fixture.settings.rehideMode = replacement
        if applyImmediately {
            fixture.reveal.noteRehideSettings()
            #expect(fixture.cancellations == 1)
        }
        oldClock.fire()
        #expect(fixture.reveal.revealed)
        #expect(fixture.hides == 0)
    }

    @Test(arguments: [MenuBarSettings.RehideMode.untilClick, .focusChange])
    func switchingToTimedArmsAnExistingReveal(_ original: MenuBarSettings.RehideMode) throws {
        let fixture = Fixture(original)
        defer { fixture.reveal.stop() }
        fixture.reveal.triggerReveal()
        #expect(fixture.clocks.isEmpty)
        fixture.settings.rehideMode = .timed
        fixture.reveal.noteRehideSettings()
        let newClock = try #require(fixture.clocks.first)
        #expect(newClock.seconds == fixture.settings.rehideSeconds)
        #expect(fixture.reveal.revealed)
        newClock.fire()
        #expect(!fixture.reveal.revealed)
        #expect(fixture.hides == 1)
    }

    @Test(arguments: [MenuBarSettings.RehideMode.untilClick, .focusChange])
    func switchingModePreservesExplicitRuleClock(_ replacement: MenuBarSettings.RehideMode) throws {
        let fixture = Fixture(.timed)
        defer { fixture.reveal.stop() }
        fixture.reveal.rearm(for: 3)
        let ruleClock = try #require(fixture.clocks.first)
        fixture.settings.rehideMode = replacement
        fixture.reveal.noteRehideSettings()
        #expect(fixture.cancellations == 0)
        #expect(fixture.clocks.count == 1)
        #expect(ruleClock.seconds == 3)
        ruleClock.fire()
        #expect(!fixture.reveal.revealed)
        #expect(fixture.hides == 1)
    }

    enum TimedReveal: CaseIterable { case gesture, hover, rule }

    @Test(arguments: TimedReveal.allCases)
    func changingTimedDurationUpdatesOnlyTheGestureClock(_ source: TimedReveal) throws {
        let fixture = Fixture(.timed)
        defer { fixture.reveal.stop() }
        fixture.settings.rehideSeconds = 3
        switch source {
        case .gesture: fixture.reveal.triggerReveal()
        case .hover: fixture.reveal.triggerReveal(fromHover: true)
        case .rule: fixture.reveal.rearm(for: 3)
        }
        let oldClock = try #require(fixture.clocks.first)
        fixture.settings.rehideSeconds = 10
        fixture.reveal.noteRehideSettings()
        if source == .gesture {
            oldClock.fire()
            #expect(fixture.reveal.revealed)
            #expect(fixture.cancellations == 1)
            #expect(fixture.clocks.count == 2)
            let current = try #require(fixture.clocks.last)
            #expect(current.seconds == 10)
            current.fire()
        } else {
            #expect(fixture.clocks.count == 1)
            #expect(fixture.cancellations == 0)
            oldClock.fire()
        }
        #expect(fixture.hides == 1)
    }

    @Test func changingTimedDurationKeepsTheItemBarCloseClock() throws {
        let fixture = Fixture(.timed)
        defer { fixture.reveal.stop() }
        fixture.settings.rehideSeconds = 3
        fixture.reveal.rearm()
        fixture.reveal.noteBarClosed()
        let closeClock = try #require(fixture.clocks.last)
        #expect(closeClock.seconds == 0.6)
        let clockCount = fixture.clocks.count
        let cancellationCount = fixture.cancellations

        fixture.settings.rehideSeconds = 10
        fixture.reveal.noteRehideSettings()
        #expect(fixture.clocks.count == clockCount)
        #expect(fixture.cancellations == cancellationCount)
        closeClock.fire()
        #expect(!fixture.reveal.revealed)
        #expect(fixture.hides == 1)
    }
}
