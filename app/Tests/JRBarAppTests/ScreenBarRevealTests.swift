import AppKit
import Testing
@testable import JRBarApp

@MainActor
struct ScreenBarRevealTests {
    enum Recovery: String, CaseIterable {
        case wake, displayChange, spaceChange, show
    }

    @MainActor private final class WindowFacts {
        weak var window: NSWindow?
        var covered = false
        var asleep: Bool?
        var video = false
        var coverReads = 0

        func controller() -> ScreenBarController {
            let controller = ScreenBarController(reduceMotionOverride: true, videoGuardOverride: { [weak self] in
                self?.video == true
            }, nativeNoticesEnabled: false)
            controller.occlusionReading = { [weak self] window in
                guard let self else { return nil }
                self.window = window
                self.coverReads += 1
                return self.covered
            }
            controller.displaySleepReading = { [weak self] in self?.asleep }
            return controller
        }

        func reportOcclusion(to bar: ScreenBarController) {
            guard let window else { return }
            bar.notificationCenter.post(name: NSWindow.didChangeOcclusionStateNotification, object: window)
        }
    }

    @Test(arguments: Recovery.allCases, [false, true])
    func environmentRecoversAfterCovered(recovery: Recovery, hasUncoveredNotice: Bool) {
        let facts = WindowFacts()
        let bar = facts.controller()
        bar.show()
        defer { bar.hide() }
        facts.covered = true
        facts.reportOcclusion(to: bar)
        #expect(bar.contentOpacity == 0)
        if recovery == .wake { bar.workspaceCenter.post(name: NSWorkspace.screensDidSleepNotification, object: nil) }

        facts.covered = false
        if hasUncoveredNotice { facts.reportOcclusion(to: bar) }
        let priorReads = facts.coverReads
        switch recovery {
        case .wake: bar.workspaceCenter.post(name: NSWorkspace.screensDidWakeNotification, object: nil)
        case .displayChange: bar.notificationCenter.post(name: NSApplication.didChangeScreenParametersNotification, object: nil)
        case .spaceChange: bar.workspaceCenter.post(name: NSWorkspace.activeSpaceDidChangeNotification, object: nil)
        case .show: bar.show()
        }
        #expect(facts.coverReads > priorReads)
        #expect(bar.isLiveOnScreen && bar.contentOpacity == 1)
    }

    @Test func anUnchangedCoveredReadingCannotStrandTheLight() {
        let facts = WindowFacts()
        let bar = facts.controller()
        bar.show()
        defer { bar.hide() }
        facts.covered = true
        facts.reportOcclusion(to: bar)
        #expect(!bar.isLiveOnScreen && bar.contentOpacity == 0)
        #expect(bar.lifecycleResources["timers"] == 1, "the parked bar keeps a recovery check")
        bar.recheckVisibility()
        bar.recheckVisibility()
        #expect(bar.isLiveOnScreen && bar.contentOpacity == 1)

        facts.reportOcclusion(to: bar)
        bar.workspaceCenter.post(name: NSWorkspace.screensDidSleepNotification, object: nil)
        bar.workspaceCenter.post(name: NSWorkspace.screensDidWakeNotification, object: nil)
        #expect(bar.isLiveOnScreen && bar.contentOpacity == 1, "awake, with only unconfirmed old cover")
    }

    @Test func switchingAwayParksUntilTheSessionReturns() {
        let facts = WindowFacts()
        let bar = facts.controller()
        bar.show()
        defer { bar.hide() }
        #expect(bar.isLiveOnScreen)
        bar.workspaceCenter.post(name: NSWorkspace.sessionDidResignActiveNotification, object: nil)
        #expect(!bar.isLiveOnScreen && bar.contentOpacity == 0)
        bar.workspaceCenter.post(name: NSWorkspace.screensDidWakeNotification, object: nil)
        #expect(!bar.isLiveOnScreen)
        bar.workspaceCenter.post(name: NSWorkspace.sessionDidBecomeActiveNotification, object: nil)
        #expect(bar.isLiveOnScreen && bar.contentOpacity == 1)
    }

    @Test func aRepeatedLightProgramStillChecksCovered() {
        let facts = WindowFacts()
        let bar = facts.controller()
        bar.show()
        defer { bar.hide() }
        bar.apply(programText: "#336699")
        facts.covered = true
        facts.reportOcclusion(to: bar)
        #expect(bar.contentOpacity == 0)
        facts.covered = false
        bar.apply(programText: "#336699")
        #expect(bar.contentOpacity == 1)
    }

    @Test func recoveryCanReadAnAwakeDisplayAndAnEndedStepAsideWithoutNotifications() {
        let facts = WindowFacts()
        let bar = facts.controller()
        bar.show()
        defer { bar.hide() }
        facts.asleep = true
        bar.workspaceCenter.post(name: NSWorkspace.screensDidSleepNotification, object: nil)
        bar.recheckVisibility()
        #expect(bar.contentOpacity == 0)
        facts.asleep = false
        bar.recheckVisibility()
        #expect(bar.contentOpacity == 1)

        facts.video = true
        bar.notificationCenter.post(name: NSApplication.didChangeScreenParametersNotification, object: nil)
        bar.recheckVisibility()
        #expect(bar.contentOpacity == 0)
        facts.video = false
        bar.recheckVisibility()
        #expect(bar.contentOpacity == 1)
    }

    @Test func theWatchRetriesOrderingUntilTheSettingIsOff() {
        var orderRequests = 0
        let presenter = WindowPresenter { _, _ in orderRequests += 1 }
        let bar = ScreenBarController(reduceMotionOverride: true, videoGuardOverride: { false },
                                      nativeNoticesEnabled: false, windowPresenter: presenter)
        bar.show()
        #expect(orderRequests == 1)
        bar.recheckVisibility()
        #expect(orderRequests == 2, "the offscreen test window remains ordered out")
        bar.hide()
        bar.recheckVisibility()
        #expect(orderRequests == 2)
    }

    @Test func visibilityNoticesNameFactsOncePerEdge() {
        let facts = WindowFacts()
        let bar = facts.controller()
        var notices: [String] = []
        bar.visibilityNotice = { notices.append($0) }
        bar.show()
        bar.show()
        bar.apply(programText: "off")
        bar.apply(programText: "off")
        bar.apply(programText: "#336699")
        facts.covered = true
        facts.reportOcclusion(to: bar)
        facts.reportOcclusion(to: bar)
        facts.covered = false
        bar.recheckVisibility()
        bar.recheckVisibility()
        bar.workspaceCenter.post(name: NSWorkspace.screensDidSleepNotification, object: nil)
        bar.workspaceCenter.post(name: NSWorkspace.screensDidSleepNotification, object: nil)
        bar.workspaceCenter.post(name: NSWorkspace.screensDidWakeNotification, object: nil)
        facts.video = true
        bar.notificationCenter.post(name: NSApplication.didChangeScreenParametersNotification, object: nil)
        bar.recheckVisibility()
        facts.video = false
        bar.recheckVisibility()
        bar.hide()
        bar.hide()
        #expect(notices == [
            "shown, waiting for a valid light program", "light off by program", "light program active",
            "covered", "cover no longer confirmed", "display asleep", "display awake",
            "stepped aside for video or hidden app", "step-aside cleared", "hidden by setting"
        ])
        #expect(bar.lifecycleResources["timers"] == 0)
    }

    @Test func wingsRefreshBeforeAnyPreviouslyParkedPixelsCanShow() {
        var video = false
        let bar = ScreenBarController(reduceMotionOverride: true, videoGuardOverride: { video },
                                      nativeNoticesEnabled: false)
        var next = "Initial"
        var revealed: [String] = []
        bar.onWillReveal = { [weak bar] in
            guard let bar else { return }
            #expect(bar.contentOpacity == 0)
            bar.wings = ScreenBarWings(left: ScreenBarWingSlot(text: next), right: nil)
            revealed.append(next)
        }
        bar.show()
        defer { bar.hide() }
        #expect(bar.contentOpacity == 1)

        bar.setOccluded(true)
        #expect(bar.contentOpacity == 0)
        next = "Changed on another Space"
        #expect(bar.wings.left?.text == "Initial")
        bar.setOccluded(false)
        #expect(bar.contentOpacity == 1)
        #expect(bar.wings.left?.text == next)

        bar.workspaceCenter.post(name: NSWorkspace.screensDidSleepNotification, object: nil)
        #expect(bar.contentOpacity == 0)
        next = "Changed while asleep"
        bar.workspaceCenter.post(name: NSWorkspace.screensDidWakeNotification, object: nil)
        #expect(bar.contentOpacity == 1)
        #expect(bar.wings.left?.text == next)

        video = true
        bar.notificationCenter.post(name: ScreenBarGeometry.preferredScreenDidChange, object: nil)
        #expect(bar.contentOpacity == 0)
        next = "Changed during video"
        video = false
        bar.notificationCenter.post(name: ScreenBarGeometry.preferredScreenDidChange, object: nil)
        #expect(bar.contentOpacity == 1)
        #expect(bar.wings.left?.text == next)
        #expect(revealed == ["Initial", "Changed on another Space", "Changed while asleep", "Changed during video"])
    }
}
