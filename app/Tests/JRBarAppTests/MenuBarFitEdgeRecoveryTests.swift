import AppKit
import Testing
@testable import JRBarApp

@MainActor
@Suite("Menu Bar fit edge and display changes", .serialized)
struct MenuBarFitEdgeRecoveryTests {
    private let row = CGRect(x: 0, y: 0, width: 1512, height: 33)

    private func item(_ id: String, _ x: CGFloat, _ width: CGFloat = 24,
                      overflow: Bool = false, pill: Bool = false) -> MenuBarItem {
        MenuBarItem(id: id, ownerPID: 1234, ownerName: "Example",
                    bounds: CGRect(x: x, y: 4.5, width: width, height: 24),
                    title: nil, windowID: 0, isNativeOverflowControl: overflow,
                    subrole: pill ? "AXLiveActivity" : nil)
    }

    @Test("the recorded layout gives both app items to native overflow")
    func recordedLayout() throws {
        let icon = CGRect(x: 1037, y: 4.5, width: 84, height: 24)
        let controls = MenuBarControlFrames(hidden: icon, hiddenGlyph: 43)
        let items = [item("System pill", 897.5, 49, pill: true),
                     item("App A", 961), item("App B", 999)]
        let edge = try #require(MenuBarItemHider.liveFitEdge(base: 902.5, items: items, row: row))
        let plan = MenuBarItemHider.plan(items: items, sections: [:], row: row,
                                         controls: controls, fitEdge: edge)
        #expect(edge == 1000.5)
        #expect(plan.hidden.map(\.id) == ["App A", "App B"])
        #expect(plan.shown.isEmpty)
        let island = CGRect(x: 700, y: 0, width: 180, height: 33)
        let limits = MenuBarUtility.earLimits(items: plan.shown, island: island, row: row,
                                              concealedApps: [:], sections: [:], revealed: [],
                                              ourPID: 1, chrome: plan.liveActivityFrames)
        #expect(limits.right == 897.5)
        let length = try #require(plan.hiddenControlLength)
        #expect(length == 120.5)
        // Replaying the recorded 14 pt packing gap, the two items
        // require 76 pt to the left of the divider. With the native
        // overflow showing, only 54 - 14 - 26 - 14 = 0 pt remains.
        #expect(icon.minX - (icon.maxX - length) == 36.5)
        #expect(edge - items[0].bounds.maxX - 14 - 26 - 14 < items[1].bounds.width)
    }

    @Test("pills resize, appear and disappear once per stable layout", arguments: [false, true])
    func liveChanges(notched: Bool) {
        let hider = MenuBarItemHider()
        var seconds: TimeInterval = 1_000
        var items: [MenuBarItem] = []
        var writes: [CGFloat] = []
        var notchRight: CGFloat? = notched ? 848.5 : nil
        var menuRight: CGFloat = 540
        var base: CGFloat {
            MenuBarItemHider.baseFitEdge(screen: row, notchRight: notchRight, menuRight: menuRight)
        }
        var right: CGFloat = 1121
        var placed: CGFloat = 54
        var generation = 0
        hider.rowRect = { row }
        hider.listItems = { items }
        hider.listingGeneration = { generation }
        hider.guessedFitEdge = { base }
        hider.controlFrames = {
            MenuBarControlFrames(hidden: CGRect(x: right - placed, y: 4.5, width: placed, height: 24),
                                 hiddenGlyph: 54)
        }
        hider.setControlLength = { _, value in writes.append(value); placed = value }
        hider.listingIsScanned = { false }
        hider.shuttersSuppressed = true
        hider.barShowing = { true }
        hider.spacerCeiling = { .infinity }
        hider.now = { Date(timeIntervalSinceReferenceDate: seconds) }
        func passes(_ n: Int) {
            for _ in 0..<n {
                seconds += 1
                generation += 1
                hider.reconcile()
            }
        }

        passes(10)
        #expect(writes.count == 1)
        right -= 56
        passes(4)
        right += 56
        passes(10)
        #expect(writes.count == 1, "the screen-recording shift is shorter than the shrink hold")

        // First, a short-lived pill must not cause a spacer write.
        items = [item("pill", base - 5, 20, pill: true)]
        passes(4)
        items = []
        passes(10)
        #expect(writes.count == 1)

        for widths: [CGFloat] in [[20], [20, 25], [20, 33, 25], [20, 33], [28], []] {
            var x = base - 5
            items = widths.enumerated().map { index, width in
                defer { x += width + 4 }
                return item("pill \(index)", x, width, pill: true)
            }
            let before = writes.count
            passes(20)
            let edge = MenuBarItemHider.liveFitEdge(base: base, items: items, row: row)
            #expect(hider.fitEdge == edge)
            #expect(writes.count == before + 1)
            #expect(hider.lastPlan.shown.isEmpty && hider.lastPlan.hidden.isEmpty)
        }

        let beforeWake = writes.count
        hider.noteBarDark()
        hider.noteBarReformed("test wake")
        menuRight = base - MenuBarItemHider.fitInset + 40 // Menus extend past the notch.
        passes(2)
        #expect(writes.count == beforeWake)
        passes(20)
        #expect(writes.count == beforeWake + 1)
        #expect(hider.fitEdge == base)

        let beforeSwap = writes.count
        var displayWork: DispatchWorkItem?
        hider.readDisplayLayout = {
            .init(main: 2, displays: [2: .init(frame: self.row, scale: 1, notchRight: nil)])
        }
        hider.scheduleDisplayChange = { _, work in displayWork = work }
        notchRight = nil
        menuRight = 560
        right = 1181
        hider.displaysChanged()
        displayWork?.perform()
        passes(2)
        #expect(writes.count == beforeSwap)
        passes(20)
        #expect(writes.count == beforeSwap + 1)
        #expect(hider.fitEdge == 614)
        #expect(writes.last == 567)
    }

    @Test("pill geometry cannot become overflow proof")
    func pillIsNeverOverflow() {
        let pill = item("pill", 1045, 49, overflow: true, pill: true)
        let icon = CGRect(x: 1037, y: 4.5, width: 84, height: 24)
        #expect(!MenuBarItemHider.controlOverflowed(controlFrame: icon, items: [pill], row: row, glyph: 84))
        #expect(MenuBarWakeRecovery.overlapping(icon: icon, row: row, items: [pill], ourPID: 1).isEmpty)
        #expect(MenuBarItemHider.unzonedPlan(items: [pill], rows: [row]).shown.isEmpty)
    }

    @Test("unchanged AppKit notices never schedule a new wake episode")
    func screenNotices() {
        let hider = MenuBarItemHider()
        let screen = MenuBarDisplayLayout.Display(frame: row, scale: 2, notchRight: 848.5)
        var current = MenuBarDisplayLayout(main: 1, displays: [1: screen])
        var jobs: [DispatchWorkItem] = []
        var changes = 0
        hider.readDisplayLayout = { current }
        hider.scheduleDisplayChange = { _, work in jobs.append(work) }
        hider.onDisplayChange = { changes += 1 }
        hider.controlFrames = { MenuBarControlFrames() }
        hider.listItems = { [] }
        hider.shuttersSuppressed = true
        hider.start()
        defer { hider.stop() }
        hider.displaysChanged()
        #expect(jobs.isEmpty)
        #expect(changes == 0)

        current = MenuBarDisplayLayout(main: 2, displays: [2: screen]) // same dimensions, new display
        hider.displaysChanged()
        hider.displaysChanged()
        #expect(jobs.first?.isCancelled == true)
        jobs.last?.perform()
        #expect(changes == 1)
        hider.displaysChanged()
        #expect(jobs.count == 2)
    }
}
