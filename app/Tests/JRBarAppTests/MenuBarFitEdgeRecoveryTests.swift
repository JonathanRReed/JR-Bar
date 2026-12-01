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
        #expect(edge == 965.5)
        #expect(plan.hidden.map(\.id) == ["App A", "App B"])
        #expect(plan.shown.isEmpty)
        let island = CGRect(x: 700, y: 0, width: 180, height: 33)
        let limits = MenuBarUtility.earLimits(items: plan.shown, island: island, row: row,
                                              concealedApps: [:], sections: [:], revealed: [],
                                              ourPID: 1, chrome: plan.liveActivityFrames)
        #expect(limits.right == 897.5)
        let length = try #require(plan.hiddenControlLength)
        #expect(length == 155)
        let packed = pack(length: length, widths: [49], overflowFirst: false)
        #expect(packed.visibleApps == 0)
        let pillRemains = packed.items.contains { $0.isLiveActivity }
        #expect(pillRemains)
    }

    // Round review R2 modeled both places macOS puts its overflow button.
    // Every write below actually repacks the pill frames before the next read.
    private func pack(length: CGFloat, widths: [CGFloat], overflowFirst: Bool,
                      right: CGFloat = 1121, leftLimit: CGFloat = 862.5)
        -> (items: [MenuBarItem], visibleApps: Int) {
        for keep in [2, 1, 0] {
            var edge = right - length
            var items: [MenuBarItem] = []
            func append(_ id: String, _ width: CGFloat, pill: Bool = false, overflow: Bool = false) {
                edge -= 14 + width
                items.append(item(id, edge, width, overflow: overflow, pill: pill))
            }
            for n in 0..<keep { append("App \(n)", 24) }
            if keep < 2, !overflowFirst { append("Overflow", 26, overflow: true) }
            for (n, width) in widths.enumerated() { append("Pill \(n)", width, pill: true) }
            if keep < 2, overflowFirst { append("Overflow", 26, overflow: true) }
            if edge >= leftLimit { return (items, keep) }
        }
        var x = leftLimit
        let chrome = widths.enumerated().map { n, width in
            defer { x += width + 14 }
            return item("Pill \(n)", x, width, pill: true)
        }
        return (chrome, -1)
    }

    @Test("both moving-pill packings settle in one write, including rehide", arguments: [false, true])
    func movingPillPacking(overflowFirst: Bool) {
        let hider = MenuBarItemHider()
        var length: CGFloat = 84
        var widths: [CGFloat] = [49]
        var writes: [CGFloat] = []
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        hider.rowRect = { row }
        hider.guessedFitEdge = { 902.5 }
        hider.controlFrames = {
            let packed = pack(length: length, widths: widths, overflowFirst: overflowFirst)
            let y: CGFloat = packed.visibleApps == -1 ? 970 : 4.5
            return .init(hidden: CGRect(x: 1121 - length, y: y, width: length, height: 24), hiddenGlyph: 43)
        }
        hider.listItems = { pack(length: length, widths: widths, overflowFirst: overflowFirst).items }
        hider.setControlLength = { _, next in length = next; writes.append(next) }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.shuttersSuppressed = true
        // An unshifted bar: the recording indicator is known absent.
        hider.recordingIndicatorShown = { false }
        hider.spacerCeiling = { .infinity }
        hider.listingIsScanned = { false }
        func settle() {
            for _ in 0..<12 { clock += 1.1; hider.reconcile() }
        }

        for next: [CGFloat] in [[49], [45, 24], [45, 24, 20], [53, 24, 20], [53], []] {
            let before = writes.count
            widths = next
            settle()
            #expect(writes.count == before + 1)
            #expect(pack(length: length, widths: widths, overflowFirst: overflowFirst).visibleApps == 0)
            settle()
            #expect(writes.count == before + 1, "the repacked x positions cost no writes")

            hider.reveal([.hidden])
            let beforeRehide = writes.count
            settle()
            hider.hide()
            settle()
            #expect(writes.count == beforeRehide + 1)
            #expect(pack(length: length, widths: widths, overflowFirst: overflowFirst).visibleApps == 0)
        }
    }

    @Test("a forty-point shortfall recovers: the icon comes back first, then climbs to within one step of the room, inside the write budget", arguments: [false, true])
    func oversizeRecovery(offRow: Bool) {
        let hider = MenuBarItemHider()
        var length: CGFloat = 43
        var writes: [CGFloat] = []
        var parkedEpisodes = 0
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        let fitEdge: CGFloat = 902
        let right: CGFloat = 1121
        let maxFits = right - fitEdge - 40
        hider.rowRect = { row }
        hider.guessedFitEdge = { fitEdge }
        hider.controlFrames = {
            let y: CGFloat = offRow && length > maxFits ? 970 : 4.5
            return .init(hidden: CGRect(x: right - length, y: y, width: length, height: 24), hiddenGlyph: 43)
        }
        hider.listItems = {
            length > maxFits && !offRow ? [item("Overflow", 1080, 26, overflow: true)] : []
        }
        hider.setControlLength = { _, next in length = next; writes.append(next) }
        hider.now = { clock }
        hider.onParkedLesson = { parkedEpisodes += 1 }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.shuttersSuppressed = true
        // An unshifted bar: the recording indicator is known absent.
        hider.recordingIndicatorShown = { false }
        hider.spacerCeiling = { .infinity }
        hider.listingIsScanned = { false }

        // The plan's first ask overshoots; the icon comes back at the last
        // length that drew and climbs, each step drawn before the next
        // (pass 3's guarantees; the old 8 pt walk down is gone).
        for _ in 0..<60 { clock += 1.1; hider.reconcile() }
        #expect(writes.first == 219)
        #expect(length <= maxFits && length > maxFits - MenuBarItemHider.overflowStep, "\(writes)")
        #expect(writes.count <= MenuBarWriteBudget.perMinute, "\(writes)")
        let settled = writes.count
        for _ in 0..<15 { clock += 1.1; hider.reconcile() }
        #expect(writes.count == settled, "quiet once it has found the room")
        #expect(parkedEpisodes >= 1)
    }

    @Test("three recording captures leave the resting reservation and correction intact",
          arguments: [false, true], [false, true])
    func repeatedRecordingShift(overflowFirst: Bool, confirmedShortfall: Bool) {
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var length: CGFloat = 84
        var shift: CGFloat = 0
        let shortfall: CGFloat = confirmedShortfall ? 40 : 0
        let widths: [CGFloat] = [49]
        func packed() -> (items: [MenuBarItem], visibleApps: Int) {
            pack(length: length, widths: widths, overflowFirst: overflowFirst,
                 right: 1121 - shift, leftLimit: 862.5 + shortfall)
        }
        hider.rowRect = { row }
        hider.guessedFitEdge = { 902.5 }
        hider.listItems = {
            packed().items + [item("Clock", 1136 - shift, 31)]
        }
        hider.controlFrames = {
            let right = 1121 - shift
            let y: CGFloat = packed().visibleApps == -1 ? 970 : 4.5
            return .init(hidden: CGRect(x: right - length, y: y, width: length, height: 24), hiddenGlyph: 17)
        }
        hider.setControlLength = { _, next in length = next }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.shuttersSuppressed = true
        // The indicator shows exactly while the bar is shifted.
        hider.recordingIndicatorShown = { shift != 0 }
        hider.spacerCeiling = { .infinity }
        hider.listingIsScanned = { false }
        func ticks(_ seconds: Int) {
            for _ in 0..<seconds { clock += 1; hider.reconcile() }
        }
        // Long enough to climb to the room and for a verified rest to turn
        // the cap into the lesson (pass 3).
        ticks(60)
        let restingLength = length
        let learnedEdge = hider.fitEdge
        if confirmedShortfall {
            #expect(restingLength <= 115 && restingLength > 115 - MenuBarItemHider.overflowStep)
        } else {
            #expect(restingLength == 155)
        }
        for _ in 0..<3 {
            shift = 56
            ticks(5)
            #expect(hider.fitEdge == learnedEdge)
            shift = 0
            ticks(3)
            #expect(length == restingLength)
            #expect(hider.fitEdge == learnedEdge)
            #expect(packed().visibleApps == 0)
        }
    }

    @Test("restored room retires a correction only after the full seat is drawn")
    func decayAfterProvedSeat() {
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var length: CGFloat = 43
        var trueRoom: CGFloat = 179
        hider.rowRect = { row }
        hider.guessedFitEdge = { 902 }
        hider.controlFrames = {
            .init(hidden: CGRect(x: 1121 - length, y: length > trueRoom ? 970 : 4.5,
                                width: length, height: 24), hiddenGlyph: 17)
        }
        hider.listItems = { [item("Clock", 1136, 31)] }
        hider.setControlLength = { _, next in length = next }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.shuttersSuppressed = true
        // An unshifted bar: the recording indicator is known absent.
        hider.recordingIndicatorShown = { false }
        hider.spacerCeiling = { .infinity }
        hider.listingIsScanned = { false }
        // Climbed to within one step of the room, then a verified rest
        // turns the cap into the lesson.
        for _ in 0..<60 { clock += 1; hider.reconcile() }
        #expect(length <= 179 && length > 179 - MenuBarItemHider.overflowStep)
        #expect(hider.fitEdgeLearned)
        trueRoom = 219
        // The rest probe finds the room again (its wait doubles after a
        // failed step, so give it time).
        for _ in 0..<1_500 { clock += 1; hider.reconcile() }
        #expect(length == 219)
        #expect(!hider.fitEdgeLearned)
    }

    @Test("a crowded labelled divider recovers all the way to its mark", arguments: [false, true])
    func labelledRecovery(revealed: Bool) {
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var length: CGFloat = 17
        var room: CGFloat = 18
        hider.rowRect = { row }
        hider.guessedFitEdge = { 902 }
        hider.controlFrames = {
            .init(hidden: CGRect(x: 1121 - length, y: length > room ? 970 : 4.5,
                                width: length, height: 24),
                  hiddenGlyph: length < 100 ? 17 : 100, minimumGlyph: 17)
        }
        hider.listItems = { [item("Clock", 1136, 31)] }
        hider.setControlLength = { _, next in length = next }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.shuttersSuppressed = true
        // An unshifted bar: the recording indicator is known absent.
        hider.recordingIndicatorShown = { false }
        hider.spacerCeiling = { .infinity }
        hider.listingIsScanned = { false }
        hider.glyphWidthChanged(to: 104)
        if revealed { hider.reveal([.hidden]) }
        for _ in 0..<60 { clock += 1; hider.reconcile() }
        #expect(length == 17)
        if revealed {
            #expect(!hider.fitEdgeLearned)
            room = 219
            hider.hide()
            #expect(length == 219, "a reveal-only safety limit cannot shorten the rehide")
        }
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
        // An unshifted bar: the recording indicator is known absent.
        hider.recordingIndicatorShown = { false }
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

    @Test("a reservation with only system chrome still parks a later extra")
    func lateExtra() throws {
        let divider = CGRect(x: 1037, y: 4.5, width: 84, height: 24)
        let pill = item("Pill", 894, 49, pill: true)
        let clock = MenuBarItem(id: "Protected", ownerPID: 4321, ownerName: "MenuBarAgent",
            bounds: CGRect(x: 950, y: 4.5, width: 24, height: 24), title: nil, windowID: 0)
        let edge = MenuBarItemHider.liveFitEdge(base: 902.5, items: [pill], row: row)
        let plan = MenuBarItemHider.plan(items: [clock, pill], sections: [:], row: row,
                                         controls: .init(hidden: divider, hiddenGlyph: 43), fitEdge: edge)
        #expect(plan.hidden.isEmpty && plan.alwaysHidden.isEmpty)
        #expect(plan.shown.map(\.id) == ["Protected"])
        let length = try #require(plan.hiddenControlLength)
        #expect(pack(length: length, widths: [49], overflowFirst: false).visibleApps == 0)
    }

    @Test("an external spacer hides at the menu edge and holds through switches that clear its seat")
    func externalMenuRoom() {
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var menuRight: CGFloat = 640
        var length: CGFloat = 17
        var writes: [CGFloat] = []
        func packed() -> (items: [MenuBarItem], visibleApps: Int) {
            pack(length: length, widths: [], overflowFirst: false, leftLimit: menuRight + 14)
        }
        hider.holdsMenuRoom = { true }
        hider.guessedFitEdge = {
            MenuBarItemHider.baseFitEdge(screen: row, notchRight: nil, menuRight: menuRight)
        }
        hider.rowRect = { row }
        hider.listItems = { packed().items + [item("Clock", 1136, 31)] }
        hider.controlFrames = {
            .init(hidden: CGRect(x: 1121 - length, y: 4.5, width: length, height: 24), hiddenGlyph: 17)
        }
        hider.setControlLength = { _, size in writes.append(size); length = size }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.listingIsScanned = { false }
        hider.shuttersSuppressed = true
        // An unshifted bar: the recording indicator is known absent.
        hider.recordingIndicatorShown = { false }
        hider.spacerCeiling = { .infinity }
        func passes(_ count: Int) {
            for _ in 0..<count { clock += 1.1; hider.reconcile() }
        }

        passes(12)
        #expect(writes == [427])
        #expect(packed().visibleApps == 0, "the short menus do not leave a midpoint gap")
        menuRight = 520
        passes(12)
        #expect(writes == [427])
        #expect(!hider.lastPlan.hiddenCovers.isEmpty, "the held seat covers the gap the short menu left")
        menuRight = 640
        passes(12)
        #expect(hider.lastPlan.hiddenCovers.isEmpty)
    }

    @Test("adding and removing a pill keeps a correction for the same bar")
    func pillChangesKeepCorrection() {
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var widths: [CGFloat] = [49]
        var length: CGFloat = 84
        var writes: [CGFloat] = []
        func packed() -> (items: [MenuBarItem], visibleApps: Int) {
            pack(length: length, widths: widths, overflowFirst: false, leftLimit: 902.5)
        }
        hider.guessedFitEdge = { 902.5 }
        hider.rowRect = { row }
        hider.listItems = { packed().items + [item("Clock", 1136, 31)] }
        hider.controlFrames = {
            let y: CGFloat = packed().visibleApps == -1 ? 970 : 4.5
            return .init(hidden: CGRect(x: 1121 - length, y: y, width: length, height: 24), hiddenGlyph: 17)
        }
        hider.setControlLength = { _, size in writes.append(size); length = size }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.listingIsScanned = { false }
        hider.shuttersSuppressed = true
        // An unshifted bar: the recording indicator is known absent.
        hider.recordingIndicatorShown = { false }
        hider.spacerCeiling = { .infinity }
        func passes(_ count: Int) {
            for _ in 0..<count { clock += 1; hider.reconcile() }
        }

        // Settled at 115, then a verified rest (`restRefreshDelay`) turns
        // the park's cap into the lesson that a pill change keeps.
        passes(45 + Int(MenuBarItemHider.restRefreshDelay))
        #expect(length <= 115 && length > 115 - MenuBarItemHider.overflowStep)
        #expect(hider.fitEdgeLearned)
        let settledLength = length
        let before = writes.count
        widths = [49, 40]
        passes(12)
        // The added pill's 40 + 14 pt come straight off the learned seat.
        #expect(length == settledLength - 54)
        #expect(hider.fitEdgeLearned)
        widths = [49]
        passes(12)
        #expect(Array(writes.dropFirst(before)) == [settledLength - 54, settledLength],
                "one write each way: the lesson outlives the pill change")
        #expect(packed().visibleApps == 0)
    }

    @Test("a parked host receives a startup mark even before it has a frame", arguments: [false, true])
    func startupPark(markFits: Bool) {
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var length: CGFloat = 47
        var writes: [CGFloat] = []
        hider.guessedFitEdge = { 1104 }
        hider.rowRect = { row }
        hider.listItems = { [] }
        hider.controlFrames = {
            let shown = markFits && length <= 17
            let frame = shown ? CGRect(x: 1121 - length, y: 4, width: length, height: 24) : nil
            return .init(hidden: frame, hiddenGlyph: 17, minimumGlyph: 17, hasHost: true)
        }
        hider.setControlLength = { _, size in writes.append(size); length = size }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.listingIsScanned = { false }
        hider.shuttersSuppressed = true
        // An unshifted bar: the recording indicator is known absent.
        hider.recordingIndicatorShown = { false }
        hider.reconcile()
        #expect(writes.isEmpty)
        for _ in 0..<10 { clock += 1; hider.reconcile() }
        #expect(writes == [17])
        #expect(hider.dividerSeatNow() == (markFits ? .drawn : .parkAtMinimum))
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
        // An unshifted bar: the recording indicator is known absent.
        hider.recordingIndicatorShown = { false }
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
