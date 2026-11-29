import AppKit
import Foundation
import Testing
import JRBarCore
@testable import JRBarApp

/// A notched ear fits its own mark and clearance.
@Suite("Screen Bar ear claim")
@MainActor
struct ScreenBarEarTests {

    @Test func unchangedQuotaDoesNotRelayoutOnEveryLightingUpdate() async throws {
        let core = CoreModel()
        // Mid-bucket: a starved runner reads the wings seconds later, and
        // the "resets in" hour must not have rolled over when it does —
        // two days lands mid-bucket in the day-scaled wording.
        var state = CoreState(usage: CoreUsage(providers: [CoreProviderUsage(
            id: "codex", windows: [CoreUsageWindow(key: "5h", name: "5h", usedPct: 42,
                resetsAt: Date().timeIntervalSince1970 + 174_600)])]))
        core.apply(.state(state))
        let store = PanelStore(core: core, screenBarShown: false)
        let first = store.screenBarWings
        #expect(first.right?.meter == 0.42)
        #expect(first.right?.text.contains("resets in") == true)
        store.now = store.now.addingTimeInterval(0.01)
        #expect(store.screenBarWings == first,
                "subsecond clock changes must not invalidate an unchanged ring")
        state.usage?.providers[0].windows[0].usedPct = 50
        core.apply(.state(state))
        #expect(store.screenBarWings != first, "real usage changes must still update the ring")
    }

    /// A window-sized view with a measured right claim — the geometry a
    /// notched screen answers when the right flank has room.
    private func makeView() -> ScreenBarView {
        let view = ScreenBarView(frame: NSRect(x: 0, y: 0, width: 500, height: 64))
        view.wingGeometry = ScreenBarWingGeometry(
            notchWidth: 185, notchDepth: 32, bandSpan: 500,
            leftExtent: 132, rightExtent: 132)
        return view
    }

    /// The strip's end-cap tuck under a grown card's full corner.
    private static let grownInset = ScreenBarGeometry.stripEndInset(
        cornerRadius: NotchSilhouetteGeometry.maximumExpandedRadius)

    @Test(arguments: [true, false])
    func restingLightStaysUnderTheCutout(islandVisible: Bool) throws {
        let view = makeView()
        view.wings.right = ScreenBarWingSlot(text: "Working", provider: "codex")
        if islandVisible { view.islandFrame = CGRect(x: 157.5, y: 32, width: 185, height: 32) }
        view.relayout()
        let tray = try #require(view.trayRect)
        let backing = try #require(view.housingRect)
        #expect(view.bandRect.maxY == tray.minY)
        #expect(view.bandRect.height == ScreenBarGeometry.restingBandHeight)
        #expect(backing.minX >= 157.5 && backing.maxX <= 342.5)
        #expect(backing.minY == tray.minY - ScreenBarGeometry.restingLipDepth)
        #expect(view.bandRect.maxX < tray.maxX)
    }

    @Test func aGrownCardKeepsTheLightAtItsFoot() {
        let view = makeView()
        view.frame.size.height = 320
        view.wings = ScreenBarWings(
            left: nil, right: ScreenBarWingSlot(text: "Working", provider: "codex"))
        view.islandFrame = CGRect(x: 60, y: 20, width: 380, height: 300)
        view.relayout()
        #expect(view.bandRect.maxY == 20)
        // The footlight sits inside the card's round foot, not past it:
        // under the card's body, which stands in from its frame by the
        // shoulder's width.
        let body = NotchSilhouetteGeometry.body(of: view.islandFrame!, notchWidth: view.wingGeometry.notchWidth,
                                                notchDepth: view.wingGeometry.notchDepth)
        #expect(body.width < 380, "the body is narrower than the frame")
        #expect(view.bandRect.minX == body.minX + Self.grownInset)
        #expect(view.bandRect.width == body.width - 2 * Self.grownInset)
        #expect(view.bandRect.minY >= 0)
    }

    @Test func wideNotchWingsDoNotWidenAGrownCardFootlight() {
        let view = makeView()
        view.frame.size.height = 320
        view.wingGeometry = ScreenBarWingGeometry(
            notchWidth: 300, notchDepth: 32, bandSpan: 328,
            leftExtent: 100, rightExtent: 100)
        view.wings = ScreenBarWings(
            left: ScreenBarWingSlot(text: "Working", provider: "claude"),
            right: ScreenBarWingSlot(text: "Working", provider: "codex"))
        view.islandFrame = CGRect(x: 90, y: 20, width: 320, height: 300)
        view.relayout()
        let body = NotchSilhouetteGeometry.body(of: view.islandFrame!, notchWidth: 300, notchDepth: 32)
        #expect(view.bandRect.minX == body.minX + Self.grownInset)
        #expect(view.bandRect.width == body.width - 2 * Self.grownInset)
    }

    @Test func theEarCollapsesWithNoSlot() {
        let view = makeView()
        #expect(view.rightWingRect == nil, "no slot means no ear — the claim is honest")
    }

    @Test func theEarCentersItsFullMarkInsideTheNativeMenuRow() throws {
        let view = makeView()
        view.wings = ScreenBarWings(
            left: nil, right: ScreenBarWingSlot(text: "Working", provider: "codex"))
        view.relayout()
        let ear = try #require(view.rightWingRect)
        let tray = try #require(view.trayRect)
        #expect(ear.height == ScreenBarGeometry.wingSeatHeight)
        #expect(ear.midY == view.bounds.height - 16)
        #expect(view.bounds.height - ear.midY == 16)
        #expect(tray.minY == view.bounds.height - 32)
    }

    @Test func eachEarUsesItsOwnClearance() throws {
        let view = makeView()
        let work = ScreenBarWingSlot(text: "Working", provider: "claude")
        view.wings = ScreenBarWings(left: work, right: work)
        let left = try #require(view.leftWingRect)
        let right = try #require(view.rightWingRect)
        #expect(left.width == 17 && right.width == 17)
        view.leftEarLimit = left.maxX - 14.2
        #expect(view.leftWingRect?.width == 14)
        #expect(view.rightWingRect == right)
        view.rightEarLimit = right.minX + 11
        #expect(view.rightWingRect == nil)
        #expect(view.leftWingRect?.width == 14)
        view.leftEarLimit = left.maxX
        #expect(view.leftWingRect == nil && view.trayRect == nil)
        view.configureWingLayout(geometry: view.wingGeometry, leftLimit: nil, rightLimit: nil)
        #expect(view.leftWingRect == left && view.rightWingRect == right)
    }

    @Test func anUnoccupiedFlankClaimsNothing() throws {
        let view = makeView()
        view.wings = ScreenBarWings(right: ScreenBarWingSlot(text: "Track", visualizer: true))
        #expect(view.rightWingRect?.width == 19)
        #expect(view.leftWingRect == nil)
        #expect(view.trayRect?.width == CGFloat(185 + 19))
        view.wingGeometry.leftExtent = 0
        #expect(view.rightWingRect?.width == 19)
        view.wings = .empty
        #expect(view.leftWingRect == nil && view.rightWingRect == nil)
        #expect(view.trayRect == nil)
    }

    @Test func notchlessSlotsDoNotReserveAnEmptyPeer() {
        let view = makeView()
        view.wingGeometry = ScreenBarWingGeometry(notchWidth: 185, notchDepth: 0, bandSpan: 213,
                                                  leftExtent: 120, rightExtent: 120)
        view.wings = ScreenBarWings(left: nil, right: ScreenBarWingSlot(text: "Working", provider: "codex"))
        #expect(view.leftWingRect == nil)
        #expect(view.rightWingRect != nil)
        #expect(view.trayRect == nil)
    }

}
