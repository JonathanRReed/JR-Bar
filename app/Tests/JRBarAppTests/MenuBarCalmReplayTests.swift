import AppKit
import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

/// A bar that packs right to left and parks what does not fit, a clock
/// cranked by hand, and the hider on top. The listing trails the bar as the
/// live one does: a scan every two seconds, and an incomplete one while
/// something has just come or gone. AppKit's own frame is always live.
/// Each scenario counts what a person sees: width writes, and how long the
/// icon was off the bar.
@MainActor
final class CalmBar {
    struct Item { var id: String; var owner: String; var width: CGFloat; var title: String? }

    let hider: MenuBarItemHider
    var time: TimeInterval = 1_000
    var row = CGRect(x: 0, y: 0, width: 1512, height: 33)
    var notchRight: CGFloat? = 848.5
    var menuRight: CGFloat = 700
    /// Where the icon ends when nothing shifts the bar.
    var restRight: CGFloat = 1_097
    var shift: CGFloat = 0
    /// Nearest the icon first.
    var left: [Item] = [.init(id: "Alpha", owner: "Alpha", width: 26), .init(id: "Beta", owner: "Beta", width: 26)]
    /// Nearest the icon first; the clock stands at the end.
    var rightItems: [Item] = [.init(id: "Wi-Fi", owner: "Control Center", width: 26)]
    var pills: [(id: String, width: CGFloat)] = []
    var onBar = true
    var dark = false
    let face: CGFloat = 37
    let narrow: CGFloat = 17
    /// macOS has room for the icons on the left and has not put them back yet.
    var notBackYet = false
    /// How much further right than JR-Bar's guess macOS stops drawing.
    var tighter: CGFloat = 0

    private(set) var length: CGFloat = 67
    private(set) var writes: [(at: TimeInterval, length: CGFloat)] = []
    private(set) var missing: TimeInterval = 0
    private(set) var longestMissing: TimeInterval = 0
    private var missingRun: TimeInterval = 0
    private(set) var scan: [MenuBarItem] = []
    private(set) var generation = 0
    private(set) var complete = true
    private var contents = ""
    private(set) var changedAt: TimeInterval = 0
    /// For a long replay of pills alone.
    var onlyWritesLeaveWork = false
    private(set) var systemHidden: TimeInterval = 0
    var sections: [String: MenuBarItemSection] = [:]

    init(hider: MenuBarItemHider = MenuBarItemHider()) {
        self.hider = hider
        hider.now = { [unowned self] in Date(timeIntervalSinceReferenceDate: self.time) }
        hider.settings = { [unowned self] in
            var settings = MenuBarSettings(enabled: true)
            settings.sections = self.sections
            return settings
        }
        hider.rowRect = { [unowned self] in self.row }
        hider.guessedFitEdge = { [unowned self] in self.base }
        hider.edgeKey = { [unowned self] in "\(self.row)" }
        hider.spacerCeiling = { [unowned self] in MenuBarItemHider.spacerCeiling(screenWidth: self.row.width) }
        hider.listItems = { [unowned self] in self.scan }
        hider.listingIsScanned = { true }
        hider.listingIsComplete = { [unowned self] in self.complete }
        hider.listingGeneration = { [unowned self] in self.generation }
        hider.settleSleep = { _ in }
        hider.refreshListingAfterReflow = { [unowned self] in
            self.takeScan()
            return self.complete
        }
        hider.barIsVisible = { [unowned self] in !self.dark }
        hider.barShowing = { [unowned self] in !self.dark }
        hider.recordingIndicatorShown = { [unowned self] in self.shift > 0 }
        hider.controlFrames = { [unowned self] in
            .init(hidden: self.frame, hiddenGlyph: self.length >= self.face ? self.face : self.narrow,
                  minimumGlyph: self.narrow, hasHost: true)
        }
        hider.setControlLength = { [unowned self] in self.setLength($1) }
        hider.shuttersSuppressed = true
        hider.scheduleDisplayChange = { _, work in work.perform() }
        hider.readDisplayLayout = { [unowned self] in
            MenuBarDisplayLayout(main: 1, displays: [
                1: .init(frame: self.row, scale: 2, notchRight: self.notchRight),
            ])
        }
        hider.glyphWidthChanged(to: face)
    }

    func setLength(_ next: CGFloat) {
        if next != length { writes.append((time, next)) }
        length = next
    }

    var right: CGFloat { restRight - shift - rightItems.dropFirst().reduce(0) { $0 + $1.width + 14 } }
    var base: CGFloat {
        MenuBarItemHider.baseFitEdge(screen: row, notchRight: notchRight, menuRight: menuRight)
    }
    private var floorX: CGFloat { max(notchRight ?? 0, menuRight) + 14 + tighter }

    /// How many of `left` are drawn, their frames, and where the run ends;
    /// nil when the icon itself does not fit.
    private func packed() -> (frames: [CGRect], pills: [CGRect], overflow: CGRect?)? {
        guard onBar, length <= hider.spacerCeiling() else { return nil }
        for keep in stride(from: notBackYet ? 0 : left.count, through: 0, by: -1) {
            var x = right - length
            let place = { (width: CGFloat) -> CGRect in
                x -= 14 + width
                return CGRect(x: x, y: 4, width: width, height: 24)
            }
            let frames = left.prefix(keep).map { place($0.width) }
            let overflow = keep < left.count ? place(26) : nil
            let pillFrames = pills.map { place($0.width) }
            if x >= floorX { return (Array(frames), pillFrames, overflow) }
        }
        return nil
    }

    var drawn: Bool { packed() != nil }
    var frame: CGRect { CGRect(x: right - length, y: drawn ? 4 : 970, width: length, height: 24) }
    func isDrawn(_ id: String) -> Bool {
        guard let packed = packed(), let index = left.firstIndex(where: { $0.id == id }) else { return false }
        return index < packed.frames.count
    }

    /// Where the item is drawn on the bar right now; nil while it is parked.
    func place(of id: String) -> CGRect? {
        listing().first { $0.id == id && $0.bounds.intersects(row) }?.bounds
    }

    private func listing() -> [MenuBarItem] {
        func item(_ id: String, _ owner: String, _ bounds: CGRect, title: String? = nil, pill: Bool = false,
                  overflow: Bool = false) -> MenuBarItem {
            MenuBarItem(id: id, ownerPID: 1234, ownerName: owner, bounds: bounds, title: title, windowID: 0,
                        identifier: id == "Battery" ? "com.apple.menuextra.battery" : nil,
                        isNativeOverflowControl: overflow, subrole: pill ? "AXLiveActivity" : nil)
        }
        let packed = packed()
        var out: [MenuBarItem] = []
        for (index, entry) in left.enumerated().reversed() {
            let frame = packed.flatMap { index < $0.frames.count ? $0.frames[index] : nil }
            out.append(item(entry.id, entry.owner, frame ?? CGRect(x: 900, y: 970, width: entry.width, height: 24),
                            title: entry.title))
        }
        for (index, pill) in pills.enumerated() {
            let frame = packed?.pills[index] ?? CGRect(x: floorX + CGFloat(index) * 80, y: 4, width: pill.width, height: 24)
            out.append(item(pill.id, "MenuBarAgent", frame, pill: true))
        }
        if let overflow = packed?.overflow { out.append(item("Overflow", "MenuBarAgent", overflow, overflow: true)) }
        var x = right + 8
        for entry in rightItems.reversed() {
            out.append(item(entry.id, entry.owner, CGRect(x: x, y: 4, width: entry.width, height: 24), title: entry.title))
            x += entry.width + 14
        }
        out.append(item("Clock", "Control Center", CGRect(x: x, y: 4, width: 120, height: 24)))
        return out
    }

    func takeScan() {
        generation += 1
        complete = time - changedAt >= 1
        if complete { scan = listing() }
    }

    /// Half a second at a time: the timer's beat every second, a scan and
    /// its pass every two.
    func run(_ seconds: TimeInterval) async {
        for _ in 0..<Int(seconds * 2) {
            step()
            if time.truncatingRemainder(dividingBy: 2) == 0, !dark {
                takeScan()
                hider.inventoryDidRefresh()
            }
            if time.truncatingRemainder(dividingBy: 1) == 0 { hider.timerTick() }
            // The hider's own tasks follow a write, a wake or a new display. A
            // quiet bar has none, and each turn waits for every other suite.
            if time - max(onlyWritesLeaveWork ? 0 : changedAt, writes.last?.at ?? 0) < 6 {
                for _ in 0..<4 { await Task.yield() }
            }
            tally()
        }
    }

    /// Half a second passes. True when the bar holds something else now.
    @discardableResult
    func step() -> Bool {
        time += 0.5
        let now = "\(left) \(rightItems) \(pills.map(\.id)) \(menuRight) \(shift)"
        guard now != contents else { return false }
        contents = now
        changedAt = time
        return true
    }

    func tally() {
        guard !dark, onBar else { return }
        if drawn {
            missingRun = 0
        } else {
            missing += 0.5
            missingRun += 0.5
            longestMissing = max(longestMissing, missingRun)
        }
        let system = left.filter { $0.owner == "Control Center" }
        if system.contains(where: { !isDrawn($0.id) }) { systemHidden += 0.5 }
    }

    /// Everything counted so far is the bar settling in, not the scenario.
    func begin() async {
        await run(40)
        forgetCounts()
    }

    func forgetCounts() {
        writes = []
        missing = 0
        longestMissing = 0
        systemHidden = 0
    }

    var folds: Int { writes.filter { $0.length < face }.count }

    /// Print the counts and hold the scenario to its bound. Whatever the
    /// bar does, the full meters stay unless there is no room for them, no
    /// system item is pushed off, and the icon is back within four seconds.
    func check(_ name: String, writes most: Int, folds: Int = 0) {
        report(name)
        #expect(writes.count <= most, "\(name): \(writes.map(\.length))")
        #expect(self.folds == folds, "\(name): the full meters gave way")
        #expect(systemHidden == 0, "\(name): a system item was pushed off the bar")
        #expect(longestMissing <= 4, "\(name): the icon was off the bar")
        #expect(drawn, "\(name): the icon is on the bar at the end")
    }

    private func report(_ name: String) {
        print("CALM | \(name) | writes \(writes.count) | folds below the full meters \(folds) | "
            + "icon off the bar \(missing) s, longest \(longestMissing) s | system item hidden \(systemHidden) s | "
            + writes.prefix(12).map { "\(Int($0.at - 1_040)):\(Int($0.length))" }.joined(separator: " "))
    }
}

@MainActor
@Suite("Menu Bar — the bar stays calm", .serialized, .hangGuard)
struct MenuBarCalmReplayTests {
    /// Seconds into the 90-minute live log of 2026-12-23, and the points of
    /// room the bar had lost from then on. The losses are the log's own
    /// (parked length less measured length); where the log does not say when
    /// the room came back, it comes back halfway to the next loss.
    static let liveLog: [(second: Int, lost: CGFloat)] = [
        (50, 73), (51, 0), (69, 73), (90, 0), (110, 58), (112, 0), (327, 46), (328, 0), (373, 58),
        (379, 0), (392, 58), (412, 0), (421, 58), (423, 0), (447, 58), (470, 0), (594, 73), (595, 0),
        (637, 50), (865, 0), (865, 43), (866, 0), (1145, 50), (1155, 0), (1277, 73), (1305, 0), (1332, 73),
        (1564, 0), (1795, 73), (1825, 0), (1855, 73), (1875, 0), (1894, 81), (1904, 0), (1914, 73), (1929, 0),
        (1944, 73), (1952, 0), (1960, 73), (1962, 0), (2024, 73), (2037, 0), (2051, 73), (2059, 0), (2068, 73),
        (2083, 0), (2098, 58), (2100, 0), (2166, 53), (2172, 0), (2179, 73), (2204, 0), (2228, 73), (2267, 0),
        (2305, 73), (2312, 0), (2320, 73), (2364, 0), (2407, 73), (2408, 0), (2676, 81), (2776, 0), (2876, 81),
        (2904, 0), (2932, 73), (2963, 0), (2994, 73), (3062, 0), (3131, 81), (3140, 0), (3149, 73), (3166, 0),
        (3182, 73), (3263, 0), (3344, 81), (3347, 0), (3350, 51), (3436, 0), (3497, 96), (3511, 0), (3524, 96),
        (3602, 0), (3623, 73), (3756, 0), (3889, 81), (3911, 0), (3934, 81), (3949, 0), (3964, 73), (3997, 0),
        (4029, 73), (4121, 0), (4213, 73), (4214, 0), (4401, 73), (4403, 0), (4405, 73), (4410, 0), (4415, 81),
        (4421, 0), (4427, 73), (4428, 0), (4732, 81), (4733, 0), (4975, 73), (4976, 0), (5182, 73), (5194, 0),
        (5267, 73),
    ]

    @Test("the live log")
    func liveLogReplay() async {
        let bar = CalmBar()
        await bar.begin()
        bar.onlyWritesLeaveWork = true
        var previous = 0
        for step in Self.liveLog {
            await bar.run(TimeInterval(step.second - previous))
            previous = step.second
            bar.pills = step.lost > 0 ? [("Pill", step.lost - 14)] : []
        }
        await bar.run(60)
        bar.check("live log, 90 min", writes: 10)
    }

    @Test("a pill that comes and goes within a second")
    func shortPill() async {
        let bar = CalmBar()
        await bar.begin()
        bar.pills = [("Mic", 59)]
        await bar.run(1)
        bar.pills = []
        await bar.run(60)
        bar.check("pill for 1 s", writes: 0)
    }

    @Test("a pill that stays")
    func lastingPill() async {
        let bar = CalmBar()
        await bar.begin()
        bar.pills = [("Mic", 59)]
        await bar.run(60)
        bar.check("pill arrives and stays", writes: 1)
    }

    @Test("three items churning for 30 s")
    func churn() async {
        let bar = CalmBar()
        await bar.begin()
        for beat in 0..<30 {
            bar.pills = [("Mic", 59), ("Audio", 44)].enumerated()
                .filter { (beat / ($0.offset + 1)).isMultiple(of: 2) }.map(\.element)
            bar.rightItems = [.init(id: "Wi-Fi", owner: "Control Center", width: 26)]
                + (beat % 3 == 0 ? [.init(id: "Gamma", owner: "Gamma", width: 26)] : [])
            await bar.run(1)
        }
        bar.pills = []
        bar.rightItems = [.init(id: "Wi-Fi", owner: "Control Center", width: 26)]
        await bar.run(60)
        bar.check("three items churning 30 s", writes: 1)
    }

    @Test("the recording indicator shifts the bar 56 pt for four seconds")
    func recordingShift() async {
        let bar = CalmBar()
        await bar.begin()
        for _ in 0..<5 {
            bar.shift = 56
            await bar.run(4)
            bar.shift = 0
            await bar.run(40)
        }
        bar.check("recording shift, 5 times", writes: 1)
    }

    @Test("an app with long menus comes and goes")
    func longMenus() async {
        let bar = CalmBar()
        await bar.begin()
        for _ in 0..<5 {
            bar.menuRight = 940
            await bar.run(20)
            bar.menuRight = 700
            await bar.run(20)
        }
        bar.check("long menus, 5 switches", writes: 1)
    }

    @Test("a wake: the bar goes and its items come back one at a time")
    func wake() async {
        let bar = CalmBar()
        await bar.begin()
        bar.dark = true
        bar.hider.noteBarDark()
        await bar.run(30)
        bar.dark = false
        let whole = bar.rightItems
        bar.rightItems = []
        bar.left = []
        bar.hider.noteBarReformed("woke")
        await bar.run(1)
        bar.rightItems = whole
        await bar.run(1)
        bar.left = [.init(id: "Alpha", owner: "Alpha", width: 26), .init(id: "Beta", owner: "Beta", width: 26)]
        await bar.run(60)
        bar.check("wake", writes: 0)
    }

    @Test("a display change and back")
    func displayChange() async {
        let bar = CalmBar()
        await bar.begin()
        bar.row = CGRect(x: 0, y: 0, width: 1920, height: 24)
        bar.notchRight = nil
        bar.restRight = 1_515
        bar.hider.displaysChanged()
        await bar.run(60)
        bar.check("display change", writes: 1)
    }

    @Test("the battery stands left of the icon")
    func batteryLeft() async {
        let bar = CalmBar()
        bar.left = [.init(id: "Wi-Fi", owner: "Control Center", width: 24),
                    .init(id: "Battery", owner: "Control Center", width: 40),
                    .init(id: "Beta", owner: "Beta", width: 26)]
        await bar.begin()
        await bar.run(60)
        bar.pills = [("Mic", 30)]
        await bar.run(20)
        bar.pills = []
        await bar.run(60)
        bar.check("battery left of the icon", writes: 0)
        #expect(bar.isDrawn("Battery"))
        #expect(!bar.hider.lastPlan.hiddenCovers.isEmpty, "the items to hide are covered where they stand")
        #expect(bar.isDrawn("Wi-Fi"))
        #expect(bar.hider.systemItemLeftName == "Battery", "the leftmost is the one to drag the icon past")
    }

    @Test("almost no room: only the narrow meters fit")
    func almostNoRoom() async {
        let bar = CalmBar()
        await bar.begin()
        bar.pills = [("Mic", 80), ("Audio", 62)]
        await bar.run(60)
        bar.check("almost no room", writes: 1, folds: 1)
        #expect(bar.length == bar.narrow)
    }
}
