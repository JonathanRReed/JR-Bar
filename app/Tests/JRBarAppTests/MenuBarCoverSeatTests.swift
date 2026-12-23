import AppKit
import CoreGraphics
import Foundation
import Testing
@testable import JRBarApp
import JRBarCore

/// A cover never stands in JR-Bar's own seat. The seat is the blank
/// stretch the spacer claims plus the icon; nothing else is drawn there,
/// so a cover in it reads as a gray box beside the «. Every trigger that
/// could put one there is pinned here: a stale frame read inside the
/// seat, a length write from any path, a re-created item, and the colour
/// probe whose capture shifts the whole bar. Every clock is cranked by
/// hand; nothing sleeps.
@Suite("Menu Bar — covers stay out of our own seat")
struct MenuBarCoverSeatTests {
    private let row = CGRect(x: 0, y: 0, width: 1512, height: 33)
    private let right: CGFloat = 1123
    private let glyph: CGFloat = 17

    private func item(_ id: String, x: CGFloat, w: CGFloat = 28) -> MenuBarItem {
        var item = MenuBarItem(id: id, ownerPID: 500, ownerName: id,
                               bounds: CGRect(x: x, y: 4, width: w, height: 24), title: nil, windowID: 1)
        item.bundleID = "app.\(id.lowercased())"
        return item
    }

    private func seat(_ length: CGFloat) -> CGRect {
        CGRect(x: right - length, y: 0, width: length, height: 24)
    }

    private func clear(of control: CGRect, _ ranges: [ClosedRange<CGFloat>]) -> Bool {
        ranges.allSatisfy { $0.upperBound <= control.minX + 0.5 || $0.lowerBound >= control.maxX - 0.5 }
    }

    // MARK: The plan

    @Test("no seat length, item place, section or reveal puts a cover inside our own seat",
          arguments: [17, 80, 151, 223] as [CGFloat])
    func noCoverInsideTheSeat(length: CGFloat) {
        let control = seat(length)
        var places: [(String, CGFloat)] = [
            ("straddle", control.minX - 12),
            ("left", control.minX - 60),
            ("right", control.maxX + 8),
            ("ink", control.maxX - glyph + 2),
        ]
        if control.width - glyph >= 38 { places.append(("blank", control.minX + 6)) }
        let sections: [MenuBarItemSection?] = [nil, .hidden, .alwaysHidden]
        let reveals: [Set<MenuBarItemSection>] = [[], [.hidden], [.hidden, .alwaysHidden]]
        for (name, x) in places {
            for section in sections {
                for revealed in reveals {
                    for swap in [false, true] {
                        let candidate = item("App", x: x)
                        let plan = MenuBarItemHider.plan(
                            items: [candidate], sections: section.map { ["App": $0] } ?? [:], row: row,
                            controls: MenuBarControlFrames(hidden: control, hiddenGlyph: glyph),
                            fitEdge: 902, revealed: revealed, caps: MenuBarSpacerCaps(hidden: 50),
                            coverShown: swap)
                        let all = plan.hiddenCovers + plan.alwaysHiddenCovers + plan.shownCovers
                        #expect(clear(of: control, all),
                                "seat \(length), \(name), \(String(describing: section)), \(revealed), swap \(swap): \(all)")
                    }
                }
            }
        }
    }

    @Test("an item straddling the seat's left edge is covered only up to the edge")
    func straddlingItemIsClippedAtTheSeat() {
        let control = seat(80)
        let plan = MenuBarItemHider.plan(
            items: [item("App", x: control.minX - 12)], sections: [:], row: row,
            controls: MenuBarControlFrames(hidden: control, hiddenGlyph: glyph),
            fitEdge: 902, caps: MenuBarSpacerCaps(hidden: 50))
        #expect(plan.hiddenCovers == [(control.minX - 12)...control.minX])
    }

    @Test("a short spacer still covers what it leaves drawn left of the seat")
    func shortSpacerStillCoversLeftOfTheSeat() {
        let control = seat(80)
        let plan = MenuBarItemHider.plan(
            items: [item("App", x: control.minX - 60)], sections: [:], row: row,
            controls: MenuBarControlFrames(hidden: control, hiddenGlyph: glyph),
            fitEdge: 902, caps: MenuBarSpacerCaps(hidden: 50))
        #expect(plan.hidden.map(\.id) == ["App"])
        #expect(plan.hiddenCovers == [(control.minX - 60)...(control.minX - 32)])
    }

    @Test("an override right of the seat is still covered where it stands")
    func overrideRightOfTheSeatIsCovered() {
        let control = seat(151)
        let plan = MenuBarItemHider.plan(
            items: [item("App", x: 1130)], sections: ["App": .hidden], row: row,
            controls: MenuBarControlFrames(hidden: control, hiddenGlyph: glyph), fitEdge: 902)
        #expect(plan.hiddenCovers == [1130...1158])
    }

    @Test("an AX cover includes the badge past the button and stops at the next item")
    func axCoverIncludesBadge() {
        let target = item("App", x: 993, w: 24)
        let neighbor = item("Neighbor", x: 1022)
        let plan = MenuBarItemHider.plan(
            items: [target, neighbor], sections: [target.id: .alwaysHidden], row: row, axCoverBleed: 5)
        #expect(plan.alwaysHiddenCovers == [988...1022])
    }

    @Test("a blocked AX frame leaves no cover in the surrounding margin")
    func blockedAXCoverLeavesNoMargin() {
        let target = item("App", x: 993, w: 24)
        let plan = MenuBarItemHider.plan(
            items: [target], sections: [target.id: .alwaysHidden], row: row,
            protectedFrames: [target.bounds], axCoverBleed: 5)
        #expect(plan.alwaysHiddenCovers.isEmpty)
    }

    @MainActor
    @Test("a fresh AX reading replans the full width after an item grows")
    func growingItemRefreshesCover() {
        let hider = MenuBarItemHider()
        var target = item("App", x: 993, w: 24)
        hider.rowRect = { row }
        hider.listItems = { [target] in [target] }
        hider.listingIsScanned = { true }
        hider.shuttersSuppressed = true
        hider.settings = { MenuBarSettings(sections: ["App": .alwaysHidden]) }
        hider.reconcile()
        #expect(hider.lastPlan.alwaysHiddenCovers == [988...1022])

        target = item("App", x: 990, w: 34)
        hider.listItems = { [target] in [target] }
        hider.reconcile()
        #expect(hider.lastPlan.alwaysHiddenCovers == [985...1029])
    }

    @Test("the card names a live activity that stays visible after its app is hidden")
    func liveActivityRemainsVisible() {
        let target = item("Example", x: 993, w: 24)
        var activity = item("MenuBarAgent", x: 1020, w: 49)
        activity.identifier = "live-activity-pill-app.example"
        let plan = MenuBarItemHider.plan(
            items: [target, activity], sections: [target.id: .alwaysHidden], row: row, axCoverBleed: 5)
        #expect(plan.alwaysHiddenCovers == [988...1020])
        var inputs = MenuBarHidingStatus.Inputs()
        inputs.visibleLiveActivityApps = plan.visibleLiveActivityApps
        #expect(MenuBarHidingStatus.assess(inputs).tone == .warning)
        #expect(MenuBarCardCopy.status(inputs) == "macOS keeps the live activity for Example visible.")

        let divider = MenuBarControlFrames(hidden: CGRect(x: 1080, y: 4, width: 24, height: 24))
        let native = MenuBarItemHider.plan(
            items: [target, activity], sections: [target.id: .alwaysHidden], row: row,
            controls: divider, fitEdge: 960, axCoverBleed: 5)
        #expect(native.alwaysHidden.map(\.id) == [target.id])
        #expect(native.alwaysHiddenCovers.isEmpty)
        #expect(native.visibleLiveActivityApps == ["Example"])
    }

    // MARK: The shutter's clip

    @Test("clipping takes out only the cut, and drops slivers")
    func rangesWithoutACut() {
        let ranges: [ClosedRange<CGFloat>] = [900...960, 990...1019, 1130...1158]
        #expect(MenuBarShutter.ranges(ranges, without: 972...1123) == [900...960, 1130...1158])
        #expect(MenuBarShutter.ranges(ranges, without: 940...1000) == [900...940, 1000...1019, 1130...1158])
        #expect(MenuBarShutter.ranges(ranges, without: 957...1016) == [900...957, 1130...1158],
                "the 3 pt left of 990–1019 is a sliver")
        #expect(MenuBarShutter.ranges(ranges, without: 0...10) == ranges)
        #expect(MenuBarShutter.ranges([], without: 0...2000).isEmpty)
    }

    @Test("a length change keeps the right edge: the seat spans the old frame and the new one",
          arguments: [(151, 80), (80, 151), (17, 223), (223, 17)] as [(CGFloat, CGFloat)])
    func seatAcrossALengthChange(from: CGFloat, to: CGFloat) {
        let before = seat(from)
        let spanned = StatusItemController.seat(from: before, length: to)
        #expect(spanned.maxX == right)
        #expect(spanned.minX == right - max(from, to))
        #expect(spanned.minY == before.minY && spanned.height == before.height)
    }

    // MARK: The colour probe

    private func sample(_ hex: String, at: TimeInterval, context: String = "screen|dark")
        -> MenuBarItemHider.BlendSample {
        MenuBarItemHider.BlendSample(hex: hex, at: Date(timeIntervalSince1970: at), context: context)
    }

    @Test("a sample stands for its whole context; a new context reads once; a failure waits for the next context")
    func blendCachePolicy() {
        let fresh = MenuBarItemHider.blendState(sample: sample("#101010", at: 10_000 - 86_400),
                                                context: "screen|dark", failure: nil)
        #expect(fresh.hex == "#101010" && !fresh.probe, "no capture on a timer, however old the sample")
        let moved = MenuBarItemHider.blendState(sample: sample("#101010", at: 9_999), context: "screen|light",
                                                failure: nil)
        #expect(moved.hex == "#101010" && moved.probe, "the old colour stands in while the new context is read")
        let none = MenuBarItemHider.blendState(sample: nil, context: "screen|dark", failure: nil)
        #expect(none.hex.isEmpty && none.probe)
        let failed = MenuBarItemHider.blendState(sample: nil, context: "screen|dark",
                                                 failure: ("screen|dark", 1))
        #expect(failed.hex.isEmpty && !failed.probe, "a failed capture is not retried every pass")
        let spent = MenuBarItemHider.blendState(
            sample: nil, context: "screen|dark",
            failure: ("screen|dark", 2))
        #expect(!spent.probe, "two failures in a context: the material stands until the context changes")
        let elsewhere = MenuBarItemHider.blendState(
            sample: nil, context: "screen|dark", failure: ("other|dark", 2))
        #expect(elsewhere.probe, "a failure in another context does not count here")
    }

    @Test("the probe reads our own blank stretch first")
    func probePrefersOurBlankStretch() throws {
        let control = seat(151)
        let probe = try #require(MenuBarItemHider.blendProbeRect(
            runs: [900...928], row: row, itemFrames: [control], control: control, glyph: glyph))
        #expect(probe.minX >= control.minX && probe.maxX <= control.maxX - glyph)
        #expect(probe.width == 22)
    }

    @Test("with no blank stretch the probe skips any listed item, pill, run or our seat")
    func probeAvoidsEverythingListed() throws {
        let control = seat(glyph)
        // Left strip 874–896 hits a drawn hidden item; right strip 932–954 is clear.
        let probe = try #require(MenuBarItemHider.blendProbeRect(
            runs: [900...928], row: row,
            itemFrames: [CGRect(x: 880, y: 4, width: 20, height: 24), control],
            control: control, glyph: glyph))
        #expect(probe.minX == 932)
        // Both strips taken: no probe rather than a sample of an icon.
        #expect(MenuBarItemHider.blendProbeRect(
            runs: [900...928], row: row,
            itemFrames: [CGRect(x: 880, y: 4, width: 20, height: 24), CGRect(x: 940, y: 4, width: 49, height: 24)],
            control: control, glyph: glyph) == nil)
        // A stale frame inside our seat blocks nothing.
        let wide = CGRect(x: 1090, y: 0, width: 20, height: 24)
        let beside = try #require(MenuBarItemHider.blendProbeRect(
            runs: [1060...1086], row: row,
            itemFrames: [CGRect(x: 1092, y: 4, width: 10, height: 24)], control: wide, glyph: 20))
        #expect(beside.minX == 1034)
    }

    // MARK: The live hider

    @MainActor
    private final class Host: MenuBarBoundaryHost {
        var frame: CGRect? = CGRect(x: 1084, y: 0, width: 39, height: 24)
        var boundaryFrame: CGRect? { frame }
        var boundaryGlyphLength: CGFloat = 39
        var spacers: [CGFloat] = []
        /// The item follows its spacer from its right edge, as the real
        /// status item does.
        func setBoundarySpacer(_ length: CGFloat) {
            spacers.append(length)
            guard let current = frame else { return }
            let width = boundaryGlyphLength + length
            frame = CGRect(x: current.maxX - width, y: current.minY, width: width, height: current.height)
        }
        var onBoundaryClick: (@MainActor () -> Void)?
        var onBoundarySeatChange: (@MainActor (CGRect?, CGFloat) -> Void)?
        var hiddenItemsMenu: (@MainActor () -> NSMenu?)?
        var hiddenCount = 0
        var barAppearance: NSAppearance? { nil }
    }

    @MainActor
    private final class Rig {
        let utility = MenuBarUtility()
        let host = Host()
        var settings = MenuBarSettings(enabled: true)
        var items: [MenuBarItem] = []
        var captures = 0
        var now = Date(timeIntervalSince1970: 50_000)
        var appearance = "dark"
    }

    @MainActor
    private func makeRig(material: MenuBarSettings.CoverMaterial,
                         capture: (@MainActor (CGRect) async -> CGImage?)? = nil) -> Rig {
        let rig = Rig()
        rig.items = [item("Right", x: 1130)]
        rig.settings.sections = ["Right": .hidden]
        rig.settings.coverMaterial = material
        let utility = rig.utility
        utility.settings = { rig.settings }
        utility.onSettingsChange = { rig.settings = $0 }
        utility.host = rig.host
        utility.engineClock = { 1_000 }
        utility.leftButtonDown = { false }
        utility.dragRows = { [self.row] }
        utility.hider.rowRect = { self.row }
        utility.hider.listingIsComplete = { true }
        // A window-list rig: every pass is a fresh look, no AX refresh.
        utility.hider.listingIsScanned = { false }
        utility.hider.listItems = { rig.items }
        utility.hider.guessedFitEdge = { 902 }
        utility.hider.edgeKey = { "seat" }
        utility.hider.spacerCeiling = { .infinity }
        utility.hider.shuttersSuppressed = false
        utility.hider.now = { rig.now }
        utility.hider.captureBar = { rect in
            rig.captures += 1
            return await capture?(rect)
        }
        utility.hider.onPlan = { [weak utility] plan in utility?.lastPlan = plan }
        utility.hider.wakeSleep = { _ in }
        utility.hider.barAppearanceName = { rig.appearance }
        return rig
    }

    private static func solid(_ red: CGFloat, _ green: CGFloat, _ blue: CGFloat) -> CGImage? {
        let context = CGContext(data: nil, width: 4, height: 4, bitsPerComponent: 8, bytesPerRow: 16,
                                space: CGColorSpaceCreateDeviceRGB(),
                                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)
        context?.setFillColor(red: red, green: green, blue: blue, alpha: 1)
        context?.fill(CGRect(x: 0, y: 0, width: 4, height: 4))
        return context?.makeImage()
    }

    @MainActor
    @Test("every seat change from the host clips the standing covers at once; a re-created item takes them all down")
    func seatChangesClipStandingCovers() {
        let rig = makeRig(material: .menu)
        let hider = rig.utility.hider
        hider.reconcile()
        hider.reconcile()
        #expect(hider.standingCovers == [1130...1158])
        // A length write grows the seat over part of the cover.
        rig.host.onBoundarySeatChange?(CGRect(x: 1084, y: 0, width: 56, height: 24), 56)
        #expect(hider.standingCovers == [1140...1158])
        rig.host.onBoundarySeatChange?(CGRect(x: 1084, y: 0, width: 120, height: 24), 120)
        #expect(hider.standingCovers.isEmpty)
        hider.reconcile()
        #expect(hider.standingCovers.isEmpty, "AppKit does not report the 120 pt written: the span holds")
        // The host writes back the width AppKit reports: that lands.
        let shown = rig.host.frame ?? .zero
        rig.host.onBoundarySeatChange?(shown, shown.width)
        hider.reconcile()
        #expect(hider.standingCovers == [1130...1158], "the next plan paints it again where it belongs")
        // The item is re-created: its place is unknown.
        rig.host.onBoundarySeatChange?(nil, 0)
        #expect(hider.standingCovers.isEmpty)
        #expect(rig.captures == 0, "the material look reads nothing")
    }

    @MainActor
    private func passes(_ count: Int, _ rig: Rig) async {
        for _ in 0..<count {
            rig.now += 1
            rig.utility.hider.reconcile()
            if let task = rig.utility.hider.blendProbeTask { await task.value }
        }
    }

    @MainActor
    @Test("A shutter's first click runs click-to-reveal with hover off")
    func coverClickReveals() throws {
        let rig = makeRig(material: .menu)
        rig.items = [item("Left", x: 1018)]
        rig.settings.sections = [:]
        rig.settings.revealOnHover = false
        rig.settings.revealOnClick = true
        rig.settings.rehideMode = .untilClick
        let hider = rig.utility.hider
        hider.allowsPositionCovers = { true }
        hider.spacerCeiling = { 100 }
        var reveals = 0
        rig.utility.reveal.onReveal = { reveals += 1 }
        hider.prepareBoundary()
        hider.reconcile()
        let panel = try #require(NSApplication.shared.windows.first {
            $0.frame.minX == 1018 && $0.contentView is MenuBarCoverView
        })
        let cover = try #require(panel.contentView as? MenuBarCoverView)
        let click = try #require(NSEvent.mouseEvent(
            with: .leftMouseDown, location: NSPoint(x: 8, y: 8), modifierFlags: [], timestamp: 0,
            windowNumber: panel.windowNumber, context: nil, eventNumber: 0, clickCount: 1, pressure: 1))
        let release = try #require(NSEvent.mouseEvent(
            with: .leftMouseUp, location: NSPoint(x: 8, y: 8), modifierFlags: [], timestamp: 0,
            windowNumber: panel.windowNumber, context: nil, eventNumber: 0, clickCount: 1, pressure: 0))
        #expect(cover.acceptsFirstMouse(for: click))
        cover.mouseDown(with: click)
        #expect(reveals == 0)
        cover.mouseUp(with: release)
        #expect(reveals == 1)
    }

    @MainActor
    @Test("a blend cover goes up at once in the safe fallback, takes its colour when it lands, then no new captures")
    func blendWaitsForItsColour() async {
        let rig = makeRig(material: .blend, capture: { _ in Self.solid(16 / 255, 32 / 255, 48 / 255) })
        let hider = rig.utility.hider
        hider.reconcile()
        // A hidden item is never left exposed while its colour is read.
        #expect(hider.standingCovers == [1130...1158])
        // The capture waits for a settled seat; the cover paints once the
        // colour has landed and the bar has settled after our capture.
        await passes(12, rig)
        #expect(rig.captures == 1)
        #expect(hider.standingCovers == [1130...1158])
        #expect(hider.coverAppearance.blendHex == "#102030")
        // Ten minutes of passes, one a second: no capture on a timer.
        await passes(600, rig)
        #expect(rig.captures == 1, "each capture lights the recording indicator")
        #expect(hider.coverAppearance.blendHex == "#102030")
        // A new colour context (the bar's appearance changed) reads it once
        // more; the old colour stands while it is read.
        rig.appearance = "light"
        for _ in 0..<12 {
            await passes(1, rig)
            #expect(hider.standingCovers == [1130...1158])
        }
        #expect(rig.captures == 2)
        #expect(hider.coverAppearance.blendHex == "#102030")
    }

    @MainActor
    @Test("a failed probe falls back to the material once and never captures again on a timer")
    func failedProbeFallsBackQuietly() async {
        let rig = makeRig(material: .blend, capture: { _ in nil })
        let hider = rig.utility.hider
        await passes(12, rig)
        #expect(rig.captures == 1)
        #expect(hider.standingCovers == [1130...1158])
        #expect(hider.coverAppearance.blendHex.isEmpty, "the material stands in")
        await passes(600, rig)
        #expect(rig.captures == 1, "no retry on a timer")
        // The next context (the bar's appearance changed) reads once more.
        rig.appearance = "light"
        await passes(12, rig)
        #expect(rig.captures == 2)
        #expect(hider.standingCovers == [1130...1158], "a failed read never takes the cover down")
    }

    @MainActor
    @Test("the probe reads our own blank stretch when the seat has one")
    func liveProbeReadsOurBlankStretch() async {
        var asked: [CGRect] = []
        let rig = makeRig(material: .blend, capture: { rect in
            asked.append(rect)
            return Self.solid(0, 0, 0)
        })
        rig.host.frame = CGRect(x: 972, y: 0, width: 151, height: 24)
        rig.host.boundaryGlyphLength = 17
        await passes(12, rig)
        #expect(asked.count == 1)
        // The seat has its own length by now: the probe is inside its blank part.
        let seat = rig.host.frame ?? .zero
        #expect(asked.first.map { $0.minX >= seat.minX && $0.maxX <= seat.maxX - 17 } == true)
    }
}
