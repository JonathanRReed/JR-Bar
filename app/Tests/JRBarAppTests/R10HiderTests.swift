import AppKit
import Foundation
import JRBarCore
import JRBarUI
import Testing
@testable import JRBarApp

@MainActor
@Suite(.serialized)
struct R10HiderTests {
    struct Generator {
        var state: UInt64

        mutating func next(_ count: Int) -> Int {
            state = state &* 6364136223846793005 &+ 1442695040888963407
            return Int((state >> 32) % UInt64(count))
        }
    }

    @MainActor
    final class Bar {
        let utility = MenuBarUtility()
        var hider: MenuBarItemHider { utility.hider }
        var second = 1_000
        var length: CGFloat = 47
        var display = 0
        var menuRight: CGFloat = 700
        var unmeasuredInset: CGFloat = 0
        var pills: [CGFloat] = []
        var appWidths: [CGFloat] = [24, 24]
        var rightApp = false
        var responsiveRightChrome = false
        var recording = false
        var visible = true
        var offRow = true
        var overflowFirst = true
        var face: CGFloat = 17
        var label: CGFloat = 0
        var labelShowing = false
        var settings = MenuBarSettings(enabled: true)
        var savedWritesWhileMissing = 0
        var writes: [(Int, CGFloat)] = []
        var events: [String] = []
        var fitCorrectionChangesDuringRecording = 0
        var reflowWork: DispatchWorkItem?

        var row: CGRect {
            switch display {
            case 0: CGRect(x: 0, y: 0, width: 1512, height: 33)
            case 1: CGRect(x: 0, y: 0, width: 1920, height: 24)
            default: CGRect(x: 0, y: 0, width: 1440, height: 24)
            }
        }
        var notch: CGFloat? { display == 0 ? 848.5 : nil }
        var right: CGFloat {
            let unshifted = row.minX + (display == 1 ? 1515 : 1121)
            let recordingShift: CGFloat = recording ? 56 : 0
            let appShift: CGFloat = rightApp ? 38 : 0
            let repackShift: CGFloat = responsiveRightChrome && length > 180 ? 56 : 0
            return unshifted - recordingShift - appShift - repackShift
        }
        var floorX: CGFloat { let menuEnd = max(notch ?? 0, menuRight)
            return row.minX + menuEnd + 14 + unmeasuredInset }
        var base: CGFloat {
            MenuBarItemHider.baseFitEdge(screen: row, notchRight: notch.map { row.minX + $0 },
                                          menuRight: row.minX + menuRight)
        }
        var ceiling: CGFloat { MenuBarItemHider.spacerCeiling(screenWidth: row.width) }
        var wornFace: CGFloat { StatusItemController.wearsChosenFace(seat: length, faceWidth: face) ? face : 17 }
        var glyph: CGFloat { wornFace + (labelShowing ? label : 0) }
        var drawable: Bool { packed(length: 17).kept >= 0 }
        var drawn: Bool { visible && packed(length: length).kept >= 0 }
        var frame: CGRect {
            CGRect(x: right - length, y: row.minY + ((drawn || (!offRow && visible)) ? 2 : 760),
                   width: length, height: 20)
        }

        init() {
            settings.concealedApps = ["net.example.saved": .hidden]
            utility.settings = { [unowned self] in self.settings }
            utility.onSettingsChange = { [unowned self] in
                if self.settings.concealedApps != $0.concealedApps && !self.drawn {
                    self.savedWritesWhileMissing += 1
                }
                self.settings = $0
            }
            utility.engineClock = { [unowned self] in Double(self.second) }
            hider.now = { [unowned self] in Date(timeIntervalSinceReferenceDate: Double(self.second)) }
            hider.rowRect = { [unowned self] in self.row }
            hider.guessedFitEdge = { [unowned self] in self.base }
            hider.edgeKey = { [unowned self] in "display-\(self.display)" }
            hider.spacerCeiling = { [unowned self] in self.ceiling }
            hider.holdsMenuRoom = { [unowned self] in self.notch == nil }
            hider.listItems = { [unowned self] in self.items() }
            hider.controlFrames = { [unowned self] in
                MenuBarControlFrames(hidden: self.frame, hiddenGlyph: self.glyph, minimumGlyph: 17)
            }
            hider.setControlLength = { [unowned self] _, length in
                self.length = length
                self.fitLabel()
                self.writes.append((self.second, length))
            }
            hider.barShowing = { [unowned self] in self.visible }
            hider.barIsVisible = { [unowned self] in self.visible }
            hider.listingIsComplete = { true }
            hider.listingIsScanned = { false }
            hider.shuttersSuppressed = true
            hider.onPlan = { [unowned self] plan in self.utility.notePositions(in: plan) }
            hider.readDisplayLayout = { [unowned self] in
                let key = CGDirectDisplayID(self.display + 1)
                return MenuBarDisplayLayout(main: key, displays: [
                    key: .init(frame: self.row, scale: self.display == 1 ? 1 : 2, notchRight: self.notch)
                ])
            }
            hider.scheduleDisplayChange = { [unowned self] _, work in self.reflowWork = work }
        }

        func item(_ id: String, at x: CGFloat, width: CGFloat, parked: Bool = false,
                  pill: Bool = false, overflow: Bool = false) -> MenuBarItem {
            var result = MenuBarItem(id: id, ownerPID: 1234, ownerName: id,
                                     bounds: CGRect(x: x, y: row.minY + (parked ? 760 : 2),
                                                    width: width, height: 20),
                                     title: nil, windowID: 0, isNativeOverflowControl: overflow,
                                     subrole: pill ? "AXLiveActivity" : nil)
            result.bundleID = "net.example.\(id)"
            return result
        }

        // Same right-anchored packing and gap budgets as MenuBarFitEdgeRecoveryTests.pack.
        // A shorter physical menu edge deliberately differs from the planner's guess.
        func packed(length: CGFloat) -> (kept: Int, items: [MenuBarItem]) {
            if length > ceiling { return (-1, []) }
            for keep in stride(from: appWidths.count, through: 0, by: -1) {
                var x = right - length
                var result: [MenuBarItem] = []
                func append(_ id: String, width: CGFloat, pill: Bool = false, overflow: Bool = false) {
                    x -= 14 + width
                    result.append(item(id, at: x, width: width, pill: pill, overflow: overflow))
                }
                for index in 0..<keep { append("Left\(index)", width: appWidths[index]) }
                if keep < appWidths.count, !overflowFirst { append("Overflow", width: 26, overflow: true) }
                for (index, width) in pills.enumerated() { append("Pill\(index)", width: width, pill: true) }
                if keep < appWidths.count, overflowFirst { append("Overflow", width: 26, overflow: true) }
                if x >= floorX { return (keep, result) }
            }
            return (-1, [])
        }

        func items() -> [MenuBarItem] {
            let packed = packed(length: length)
            var result = packed.items
            if packed.kept < 0 {
                var x = floorX
                for (index, width) in pills.enumerated() {
                    result.append(item("Pill\(index)", at: x, width: width, pill: true))
                    x += width + 14
                }
                if !offRow { result.append(item("Overflow", at: right - glyph, width: 18, overflow: true)) }
            }
            for index in 0..<appWidths.count where index >= packed.kept {
                result.append(item("Left\(index)", at: right - length, width: appWidths[index], parked: true))
            }
            if rightApp { result.append(item("RightApp", at: right + 14, width: 24)) }
            let clockX = right + (rightApp ? 52 : 14)
            if packed.kept >= 0 || !offRow { result.append(item("Clock", at: clockX, width: 31)) }
            return result
        }

        func fitLabel() {
            labelShowing = StatusItemController.fittedBoundaryLabel(
                wanted: label, mark: wornFace, seat: length, wasVisible: labelShowing) > 0
        }

        func correction() -> CGFloat {
            let fields = Mirror(reflecting: hider).children
            guard let value = fields.first(where: { $0.label == "fitCorrection" })?.value as? CGFloat else {
                preconditionFailure("MenuBarItemHider no longer stores fitCorrection as a CGFloat")
            }
            return value
        }

        func read() {
            let previous = recording ? correction() : 0
            hider.timerTick()
            if recording && correction() > previous { fitCorrectionChangesDuringRecording += 1 }
        }

        func tick(_ seconds: Int = 1) {
            for _ in 0..<seconds {
                second += 1
                read()
            }
        }

        func event(_ description: String) { events.append("\(second) \(description)") }

        func change(_ rng: inout Generator) {
            switch rng.next(11) {
            case 0:
                pills = [[], [8], [49], [49, 20], [45, 24, 20]][rng.next(5)]
                event("pills=\(pills)")
            case 1:
                let left = display == 1 ? 960 : 650
                menuRight = CGFloat(left + rng.next(16) * 32)
                event("menus=\(menuRight)")
            case 2:
                rightApp.toggle()
                event("right app=\(rightApp)")
            case 3:
                appWidths = [[], [16], [24, 24], [16, 24, 30]][rng.next(4)]
                event("left apps=\(appWidths)")
            case 4:
                let style = rng.next(4)
                face = [17, 17, 43, 60][style]
                if style == 1 {
                    label = StatusItemController.paintedLength(imageWidth: 0, label: "0 working · 1 ask")
                }
                fitLabel()
                hider.glyphWidthChanged(to: face + label)
                event("face width=\(face)")
            case 5:
                let text: [String?] = [nil, "1 ask", "Claude 92%"]
                label = StatusItemController.paintedLength(imageWidth: 0, label: text[rng.next(3)])
                fitLabel()
                hider.glyphWidthChanged(to: face + label)
                event("label width=\(label)")
            case 6:
                display = rng.next(3)
                hider.displaysChanged()
                reflowWork?.perform()
                reflowWork = nil
                event("display=\(display)")
            case 7:
                hider.noteBarReformed("synthetic Space", light: true)
                event("Space")
            case 8:
                visible = false
                hider.noteBarDark()
                tick(3)
                visible = true
                hider.noteBarReformed("synthetic wake")
                event("wake")
            case 9:
                recording.toggle()
                event("recording=\(recording)")
            default:
                unmeasuredInset = CGFloat([0, 8, 24, 40][rng.next(4)])
                event("native inset=\(unmeasuredInset)")
            }
        }
    }

    @Test("legitimate pill changes cannot hold a short spacer after the right edge moves")
    func legitimateChangesMustNotLatch() {
        let bar = Bar()
        bar.rightApp = true
        for widths: [CGFloat] in [[], [49], [], [49], []] {
            bar.pills = widths
            bar.tick(9)
        }
        let locked = bar.hider.oscillationHold?.length
        bar.rightApp = false
        bar.tick(180)
        let visibleExtras = bar.packed(length: bar.length).kept
        let widths = bar.writes.map(\.1)
        print("R10 legitimate changes widths=\(widths) hold=\(String(describing: locked)) final=\(bar.length) visibleExtras=\(visibleExtras) covers=\(bar.hider.lastPlan.hiddenCovers)")
        #expect(locked == nil)
        #expect(visibleExtras == 0)
    }

    @Test("a right edge that moves during our write cannot release its own recovery cap")
    func responsiveRightChrome() {
        let bar = Bar()
        bar.offRow = false
        bar.responsiveRightChrome = true
        bar.tick(180)
        let lastMinute = bar.writes.filter { $0.0 > bar.second - 60 }.map(\.1)
        print("R10 responsive chrome lastMinute=\(lastMinute) hold=\(String(describing: bar.hider.oscillationHold?.length))")
        #expect(lastMinute.isEmpty)
    }

    @Test("a reveal swap cannot carry cover coordinates across displays")
    func revealSwapRespectsManagedRow() {
        let row = CGRect(x: 0, y: 0, width: 1512, height: 33)
        let otherRow = CGRect(x: 0, y: -900, width: 1440, height: 33)
        let shownElsewhere = MenuBarItem(id: "Elsewhere", ownerPID: 1234, ownerName: "Example",
                                        bounds: CGRect(x: 800, y: -896, width: 24, height: 24),
                                        title: nil, windowID: 0)
        let revealedHere = MenuBarItem(id: "Here", ownerPID: 1235, ownerName: "Example",
                                      bounds: CGRect(x: 800, y: 4, width: 24, height: 24),
                                      title: nil, windowID: 0)
        let controls = MenuBarControlFrames(hidden: CGRect(x: 1106, y: 4, width: 17, height: 24),
                                            hiddenGlyph: 17)
        let plan = MenuBarItemHider.plan(items: [shownElsewhere, revealedHere], sections: [:],
                                        row: row, otherRows: [otherRow], controls: controls,
                                        fitEdge: 902, revealed: [.hidden], coverShown: true)
        print("R10 foreign swap covers=\(plan.shownCovers)")
        #expect(plan.hidden.map(\.id) == ["Here"])
        #expect(plan.shown.map(\.id) == ["Elsewhere"])
        #expect(plan.shownCovers.isEmpty)
    }

    @MainActor
    final class ButtonStatusItem: NSStatusItem {
        private let testButton = NSStatusBarButton(frame: CGRect(x: 0, y: 0, width: 120, height: 24))
        override var button: NSStatusBarButton? { testButton }
    }

    @Test("the fallback mark still signals a waiting ask")
    func fallbackKeepsAttention() throws {
        _ = NSApplication.shared
        let item = ButtonStatusItem()
        let controller = StatusItemController(desktop: DesktopServices(makeStatusItem: { _ in item }))
        defer { controller.tearDown() }
        controller.setIconStyle(.agents, mark: .init(asks: 1))
        controller.sessionDots = (0..<6).map {
            SessionDot(id: "example-\($0)", state: .ask, accentHex: nil, dimmed: false)
        }
        let face = controller.desiredBoundaryGlyphLength
        let mark = StatusIconRenderer.markSize.width
        var widthCallbacks = 0
        controller.onBoundaryWidthChange = { widthCallbacks += 1 }
        controller.setBoundaryLength(mark, revealed: false)
        let image = try #require(item.button?.image)
        let template = image.isTemplate
        #expect(face > mark)
        #expect(controller.boundaryGlyphLength == mark)
        #expect(template == false, "a mark with an attention cap is colored")
        for _ in 0..<3 {
            controller.setBoundaryLength(face, revealed: false)
            #expect(controller.boundaryGlyphLength == face)
            controller.setBoundaryLength(face - 1, revealed: false)
            #expect(controller.boundaryGlyphLength == mark)
        }
        controller.setBoundaryLength(face, revealed: false)
        print("R10 fallback face=\(face) mark=\(mark) alertMarkTemplate=\(template) widthCallbacks=\(widthCallbacks)")
        #expect(controller.iconStyle == .agents)
        #expect(widthCallbacks == 0)
    }

    @Test("an incomplete AX inventory cannot strand an off-row mark")
    func incompleteInventoryMustStillRecover() {
        let bar = Bar()
        bar.tick(9)
        let start = bar.length
        bar.offRow = true
        bar.menuRight = 1_010
        bar.hider.listingIsComplete = { false }
        bar.tick(180)
        print("R10 incomplete AX start=\(start) final=\(bar.length) bareMarkFits=\(bar.drawable) iconDrawn=\(bar.drawn)")
        #expect(bar.drawable)
        #expect(bar.drawn)
        #expect(bar.savedWritesWhileMissing == 0)
    }
}
