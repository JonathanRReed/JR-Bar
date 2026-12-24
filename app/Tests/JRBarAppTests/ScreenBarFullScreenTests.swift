import AppKit
import Foundation
import Testing
@testable import JRBarApp

/// "In full screen": hidden, shown except over a video, or always — and
/// the guard's own test of whether the app in front fills the screen.
@Suite("Screen Bar in full screen")
@MainActor
struct ScreenBarFullScreenTests {
    /// The bar's window lies over the whole open notch card. Fully solid,
    /// macOS counted the card as covered and stopped drawing it.
    @Test func theBarsWindowNeverCountsAsCoveringTheCard() {
        let alpha = ScreenBarPanel(frame: .zero).alphaValue
        #expect(alpha < 1)
        #expect((1 - alpha) * 255 < 0.5, "and nobody can see the difference: under half a step of 8-bit colour")
    }

    @Test func theChoiceIsTheDaemonsSwitchPlusTheAppsGuard() {
        #expect(ScreenBarFullScreen(shows: false, hideOverVideo: true) == .hidden)
        #expect(ScreenBarFullScreen(shows: false, hideOverVideo: false) == .hidden)
        #expect(ScreenBarFullScreen(shows: true, hideOverVideo: true) == .notOverVideo)
        #expect(ScreenBarFullScreen(shows: true, hideOverVideo: false) == .always)
    }

    /// A 1512 × 982 built-in as the primary display, AppKit coordinates.
    private static let builtIn = CGRect(x: 0, y: 0, width: 1512, height: 982)

    @Test func aFullScreenWindowCoversTheWholeScreen() {
        // Quartz puts the origin top-left; a full-screen window starts at 0.
        let full = CGRect(x: 0, y: 0, width: 1512, height: 982)
        #expect(ScreenBarController.coversScreen(windowBounds: [full], screenFrame: Self.builtIn, primaryHeight: 982))
    }

    @Test func aZoomedWindowStopsUnderTheMenuBar() {
        let zoomed = CGRect(x: 0, y: 38, width: 1512, height: 944)
        #expect(!ScreenBarController.coversScreen(windowBounds: [zoomed], screenFrame: Self.builtIn, primaryHeight: 982))
        #expect(!ScreenBarController.coversScreen(windowBounds: [], screenFrame: Self.builtIn, primaryHeight: 982))
    }

    @Test func aNotchedScreenPutsFullScreenUnderTheHousing() {
        // Full-screen content starts under the 32 pt housing; a zoomed
        // window under the 33 pt menu bar (a 14-inch MacBook Pro, measured).
        let underHousing = CGRect(x: 0, y: 32, width: 1512, height: 950)
        let zoomed = CGRect(x: 0, y: 33, width: 1512, height: 949)
        #expect(ScreenBarController.coversScreen(windowBounds: [underHousing], screenFrame: Self.builtIn,
                                                 primaryHeight: 982, topInset: 32))
        #expect(!ScreenBarController.coversScreen(windowBounds: [zoomed], screenFrame: Self.builtIn,
                                                  primaryHeight: 982, topInset: 32))
        #expect(!ScreenBarController.coversScreen(windowBounds: [underHousing], screenFrame: Self.builtIn,
                                                  primaryHeight: 982, topInset: 0), "a screen without a housing needs the top too")
    }

    @Test func aHalfPointOfRoundingStillCounts() {
        let rounded = CGRect(x: 0.5, y: 0.25, width: 1511.5, height: 981.75)
        #expect(ScreenBarController.coversScreen(windowBounds: [rounded], screenFrame: Self.builtIn, primaryHeight: 982))
    }

    @Test func aSecondaryScreenIsMeasuredInItsOwnPlace() {
        // An external above the built-in: AppKit y 982…2422, Quartz y −1440…0.
        let external = CGRect(x: -400, y: 982, width: 2560, height: 1440)
        let fullOnExternal = CGRect(x: -400, y: -1440, width: 2560, height: 1440)
        #expect(ScreenBarController.coversScreen(windowBounds: [fullOnExternal], screenFrame: external, primaryHeight: 982))
        #expect(!ScreenBarController.coversScreen(windowBounds: [fullOnExternal], screenFrame: Self.builtIn, primaryHeight: 982))
    }

    @Test func changingDisplaysRechecksTheVideoGuard() {
        var videoFillsSelectedScreen = false
        let controller = ScreenBarController(
            reduceMotionOverride: true,
            videoGuardOverride: { videoFillsSelectedScreen })
        controller.notchWingsEnabled = false
        var liveEdges: [Bool] = []
        controller.onLiveChange = { liveEdges.append($0) }
        controller.show()
        defer { controller.hide() }
        #expect(!controller.steppedAsideForVideo)

        videoFillsSelectedScreen = true
        NotificationCenter.default.post(name: ScreenBarGeometry.preferredScreenDidChange, object: nil)
        #expect(!controller.steppedAsideForVideo, "another test's screen event must not reach this fixture")
        controller.notificationCenter.post(name: ScreenBarGeometry.preferredScreenDidChange, object: nil)
        #expect(controller.steppedAsideForVideo)
        #expect(liveEdges == [true, false])

        videoFillsSelectedScreen = false
        controller.notificationCenter.post(name: NSApplication.didChangeScreenParametersNotification, object: nil)
        #expect(!controller.steppedAsideForVideo)
        #expect(liveEdges == [true, false, true])
    }

    @Test func theRightNowLineSaysWhenItSteppedAside() {
        let line = ScreenBarSourceLine.describe(live: true, mirrorSetting: false, stripPresent: false, phaseOffsetMs: nil,
                                                why: nil, rejection: nil, motionNote: nil, followingAlcove: false,
                                                steppedAsideForVideo: true)
        #expect(line == "Its own display · stepped aside for a full-screen video")
    }

    // MARK: lane utilities

    @Test func aListedAppInFrontStepsTheBandAside() {
        let hidden = ["com.apple.Keynote", "us.zoom.xos"]
        #expect(ScreenBarController.stepsAside(forFrontmost: "com.apple.Keynote", hiddenApps: hidden))
        #expect(!ScreenBarController.stepsAside(forFrontmost: "com.mitchellh.ghostty", hiddenApps: hidden))
        #expect(!ScreenBarController.stepsAside(forFrontmost: nil, hiddenApps: hidden))
        #expect(!ScreenBarController.stepsAside(forFrontmost: "com.apple.Keynote", hiddenApps: []))
    }
}
