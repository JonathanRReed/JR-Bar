import AppKit
import Testing
@testable import JRBarApp

@MainActor
struct ScreenBarRevealTests {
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
