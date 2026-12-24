import ApplicationServices
import AppKit
import CoreGraphics
import Foundation
import Testing
@testable import JRBarApp

/// The Accessibility listing's pace: a bar that sits still is asked about
/// less often, a bar nobody can see is not asked at all, and anything that
/// can move the bar brings the quick pace back. The loop runs on a clock
/// the test turns by hand, one beat per sleep.
@Suite("Menu Bar — the listing loop's pace")
struct MenuBarListingLoopTests {
    private func item(_ id: String, x: CGFloat, y: CGFloat = 0, width: CGFloat = 30, pid: pid_t = 100) -> MenuBarItem {
        MenuBarItem(id: id, ownerPID: pid, ownerName: id, bounds: CGRect(x: x, y: y, width: width, height: 24),
                    title: nil, windowID: 0)
    }

    /// What the loop's closures share with the test.
    @MainActor
    final class Room {
        var visible = true
        var trusted = true
        var complete = true
        var activity: UInt64 = 0
        var items: [MenuBarItem] = []
        var scans: [Int] = []
        var reconciles = 0
        var beats = 0
        var limit = 0
        /// Run at the end of each beat, with the beat's number.
        var onBeat: (Int) -> Void = { _ in }
    }

    @MainActor
    private func run(_ room: Room, beats: Int) async {
        room.limit = beats
        let loop = MenuBarListingLoop(
            visible: { room.visible },
            trusted: { room.trusted },
            scan: {
                room.scans.append(room.beats)
                return room.items
            },
            activity: { room.activity },
            afterScan: { room.reconciles += 1 },
            sleep: { seconds in
                room.beats += Int(seconds / MenuBarListingPace.beat)
                room.onBeat(room.beats)
            },
            complete: { room.complete },
            keepGoing: { room.beats < room.limit })
        await loop.run()
    }

    @Test("one scan that finds the bar as it was ends the polling, but for a half-hourly safety scan")
    func paceLadder() {
        var pace = MenuBarListingPace()
        #expect(pace.interval == 2)
        pace.scanned(sameAsBefore: false)
        #expect(pace.interval == 2)
        for _ in 0..<100 { pace.scanned(sameAsBefore: true) }
        #expect(pace.interval == 1_800)
        pace.restart()
        #expect(pace.interval == 2)
        pace.scanned(sameAsBefore: false)
        #expect(pace.interval == 2)
    }

    @MainActor
    @Test("incomplete scans retry for thirty seconds before backing off")
    func incompleteScansDoNotBecomeCalm() async {
        let failed = Room()
        failed.items = [item("fixture", x: 900)]
        failed.complete = false
        await run(failed, beats: 60)
        #expect(failed.scans == Array(0..<16))
        let recovered = Room()
        recovered.items = failed.items
        await run(recovered, beats: 60)
        #expect(recovered.scans.count < failed.scans.count)
    }

    @Test("two scans of the same bar differ by nothing the eye can see: a point or two of the clock's width is not news")
    func sameListing() {
        let a = [item("clock", x: 1200, width: 80), item("wifi", x: 1150)]
        let nudged = [item("clock", x: 1198.5, width: 81.5), item("wifi", x: 1148.5)]
        #expect(MenuBarItemLister.sameListing(a, nudged))
        #expect(MenuBarItemLister.sameListing([], []))
        #expect(!MenuBarItemLister.sameListing(a, [item("clock", x: 1200, width: 80)]), "an item left")
        #expect(!MenuBarItemLister.sameListing(a, [item("clock", x: 1200, width: 80), item("battery", x: 1150)]),
                "a different item in the same place")
        #expect(!MenuBarItemLister.sameListing(a, [item("clock", x: 1200, width: 80), item("wifi", x: 1130)]),
                "an item moved twenty points")
        #expect(!MenuBarItemLister.sameListing(a, [item("clock", x: 1200, width: 80), item("wifi", x: 1150, pid: 101)]),
                "another app now owns it")
    }

    @MainActor
    @Test("a bar that keeps changing stays on the quick pace")
    func movingBarStaysQuick() async {
        let room = Room()
        room.items = [item("clock", x: 1200)]
        room.onBeat = { beat in room.items = [self.item("meter", x: CGFloat(1000 + beat * 20))] }

        await run(room, beats: 100)

        #expect(room.scans.count == 100)
    }

    @MainActor
    final class VirtualListing {
        let wait = MenuBarListingWait()
        var time: TimeInterval = 0
        var jobs: [(TimeInterval, DispatchWorkItem)] = []
        var scans: [TimeInterval] = []
        var running = true

        init() {
            wait.now = { [unowned self] in time }
            wait.schedule = { [unowned self] delay, work in jobs.append((time + delay, work)) }
        }

        func settled() async {
            for _ in 0..<1_000 {
                if wait.waiting || !running { return }
                await Task.yield()
            }
            Issue.record("listing did not reach its virtual wait")
        }

        func advance(to target: TimeInterval) async {
            while let next = jobs.indices.min(by: { jobs[$0].0 < jobs[$1].0 }), jobs[next].0 <= target {
                let (at, work) = jobs.remove(at: next)
                time = at
                if !work.isCancelled {
                    work.perform()
                    await settled()
                }
            }
            time = target
        }
    }

    @MainActor
    @Test("bar activity is counted and announced")
    func barActivityIsAnnounced() {
        @MainActor final class Heard { var count = 0 }
        let heard = Heard()
        let token = NotificationCenter.default.addObserver(
            forName: MenuBarItemLister.activityChanged, object: nil, queue: nil) { _ in
            MainActor.assumeIsolated { heard.count += 1 }
        }
        defer { NotificationCenter.default.removeObserver(token) }
        // Nothing here waits, so no other test can add to the count.
        let before = MenuBarItemLister.barActivity
        MenuBarItemLister.noteBarActivity()
        #expect(MenuBarItemLister.barActivity == before + 1)
        #expect(heard.count == 1)
    }

    @MainActor
    @Test("inventory notifications interrupt a calm wait after the debounce")
    func activityBringsTheQuickPaceBack() async {
        let room = VirtualListing()
        // Its own centre and count: the app's are shared with every other
        // menu bar test running at the same moment.
        let center = NotificationCenter()
        var activity: UInt64 = 0
        let token = room.wait.observeActivity(MenuBarItemLister.activityChanged, in: center)
        defer { center.removeObserver(token) }
        let loop = MenuBarListingLoop(
            visible: { true }, trusted: { true },
            scan: { room.scans.append(room.time); return [self.item("fixture", x: 900)] },
            activity: { activity }, afterScan: {},
            sleep: { await room.wait.wait($0) }, keepGoing: { room.running })
        let task = Task { await loop.run() }
        await room.settled()
        await room.advance(to: 10)
        #expect(room.scans == [0, 2])
        activity += 1
        center.post(name: MenuBarItemLister.activityChanged, object: nil)
        await room.advance(to: 10.74)
        #expect(room.scans == [0, 2])
        await room.advance(to: 60)
        #expect(room.scans == [0, 2, 10.75], "one look, and the bar was as it had been")
        room.running = false
        room.wait.signal()
        await task.value
    }

    @MainActor
    @Test("an hour of a still bar costs two safety scans, however many helpers start and quit")
    func stillBarIsNotScanned() async {
        let room = VirtualListing()
        var activity: UInt64 = 0
        let loop = MenuBarListingLoop(
            visible: { true }, trusted: { true },
            scan: { room.scans.append(room.time); return [self.item("fixture", x: 900)] },
            activity: { activity }, afterScan: {},
            sleep: { await room.wait.wait($0) }, keepGoing: { room.running })
        let task = Task { await loop.run() }
        await room.settled()
        for minute in 1...62 {
            await room.advance(to: Double(minute) * 60)
            // Between two waits, so no other suite's activity gets in.
            let before = MenuBarItemLister.barActivity
            for helper in 0..<40 {
                let pid = pid_t(900_000 + helper)
                MenuBarItemLister.noteLaunch([RunningApp(pid: pid, bundleID: nil, name: "Helper", policy: .accessory)])
                MenuBarItemLister.noteQuit(pids: [pid])
            }
            if MenuBarItemLister.barActivity != before {
                activity += 1
                room.wait.activityChanged()
            }
        }
        #expect(room.scans == [0, 2, 1_802, 3_602])
        room.running = false
        room.wait.signal()
        await task.value
    }

    @Test("an app's menus ask for a scan only when they reach the drawn items")
    func menusThatReachTheItems() {
        let row = CGRect(x: 0, y: 0, width: 1512, height: 33)
        let items = [item("parked", x: 400, y: 970), item("icon", x: 910), item("clock", x: 1200)]
        #expect(!MenuBarItemLister.menusTouch(items: items, rows: [row], reach: 640))
        #expect(MenuBarItemLister.menusTouch(items: items, rows: [row], reach: 850))
        #expect(MenuBarItemLister.menusTouch(items: [], rows: [row], reach: 100), "nothing listed yet: look")
    }

    @MainActor
    @Test("no hidden items and no open surface means activity-only inventory")
    func noIdleFallback() async {
        let room = VirtualListing()
        let loop = MenuBarListingLoop(
            visible: { true }, trusted: { true },
            scan: { room.scans.append(room.time); return [] }, activity: { 0 }, afterScan: {},
            sleep: { await room.wait.wait($0) }, needsFallbackScan: { false },
            keepGoing: { room.running })
        let task = Task { await loop.run() }
        await room.settled()
        await room.advance(to: 600)
        #expect(room.scans == [0, 2])
        room.wait.activityChanged()
        await room.advance(to: 601)
        #expect(room.scans == [0, 2, 600.75])
        room.running = false
        room.wait.signal()
        await task.value
    }

    @MainActor
    @Test("one hundred signals in a virtual second produce at most one scan per beat")
    func burstIsBounded() async {
        let room = VirtualListing()
        let loop = MenuBarListingLoop(
            visible: { true }, trusted: { true },
            scan: { room.scans.append(room.time); return [] }, activity: { 0 }, afterScan: {},
            sleep: { await room.wait.wait($0) }, keepGoing: { room.running })
        let task = Task { await loop.run() }
        await room.settled()
        for i in 0..<100 {
            await room.advance(to: Double(i) / 100)
            room.wait.activityChanged()
        }
        await room.advance(to: 1.99)
        #expect(room.scans == [0])
        await room.advance(to: 2)
        #expect(room.scans == [0, 2])
        room.running = false
        room.wait.signal()
        await task.value
    }

    @MainActor
    @Test("a noisy app's window creations do not wake the inventory")
    func appNoiseIsOutsideInventoryWatch() async {
        let room = VirtualListing()
        let app = AXUIElementCreateApplication(9_000)
        let bar = AXUIElementCreateApplication(9_001)
        let extra = AXUIElementCreateApplication(9_002)
        let source = MenuBarInventoryObserver.Source(bar: bar, children: [extra], pills: [])
        let watched = MenuBarInventoryObserver.registrations(for: source)[kAXCreatedNotification] ?? []
        #expect(watched.count == 2)
        let loop = MenuBarListingLoop(
            visible: { true }, trusted: { true },
            scan: { room.scans.append(room.time); return [] }, activity: { 0 }, afterScan: {},
            sleep: { await room.wait.wait($0) }, needsFallbackScan: { false },
            keepGoing: { room.running })
        let task = Task { await loop.run() }
        await room.settled()
        await room.advance(to: 30)
        for _ in 0..<100 where watched.contains(where: { CFEqual($0, app) }) {
            room.wait.activityChanged()
        }
        await room.advance(to: 60)
        #expect(room.scans == [0, 2])
        for _ in 0..<100 where watched.contains(where: { CFEqual($0, bar) }) {
            room.wait.activityChanged()
        }
        await room.advance(to: 61)
        #expect(room.scans == [0, 2, 60.75])
        room.running = false
        room.wait.signal()
        await task.value
    }

    @Test("geometry notifications watch cover targets and live activities")
    func watchCoveredGeometry() {
        let bar = AXUIElementCreateApplication(9_100)
        let covered = AXUIElementCreateApplication(9_101)
        let shown = AXUIElementCreateApplication(9_102)
        let pill = AXUIElementCreateApplication(9_103)
        let source = MenuBarInventoryObserver.Source(bar: bar, children: [covered, shown, pill], pills: [pill])
        let registrations = MenuBarInventoryObserver.registrations(for: source, coverIndices: [0])
        for name in [kAXMovedNotification, kAXResizedNotification] {
            let watched = registrations[name] ?? []
            #expect(watched.count == 2)
            #expect(watched.contains { CFEqual($0, covered) })
            #expect(watched.contains { CFEqual($0, pill) })
        }
    }

    @Test("a cover frame check detects width changes without an AX notification")
    func checkWidthWithoutNotification() {
        let element = AXUIElementCreateApplication(9_101)
        let original = CGRect(x: 993, y: 4, width: 24, height: 24)
        let frames = [MenuBarAX.CoveredFrame(element: element, bounds: original)]
        #expect(!MenuBarAX.coverGeometryChanged(frames, read: { _ in original }))
        #expect(MenuBarAX.coverGeometryChanged(frames, read: { _ in original.insetBy(dx: -5, dy: 0) }))
        #expect(!MenuBarAX.coverGeometryChanged(frames, read: { _ in nil }))
    }

    @MainActor
    @Test("the divider and Screen Bar share a settled title read")
    func sharedMenuReader() async {
        let extent = AppMenuExtent()
        var owner: pid_t = 100
        var reads: [pid_t] = []
        var work: [DispatchWorkItem] = []
        extent.owningPID = { owner }
        extent.trusted = { true }
        extent.desktopTop = { 982 }
        extent.readFrames = { pid in
            reads.append(pid)
            return [CGRect(x: 0, y: 0, width: CGFloat(pid), height: 24)]
        }
        extent.schedule = { _, job in work.append(job) }
        extent.start(.divider)
        extent.start(.screenBar)
        defer { extent.stop(.screenBar); extent.stop(.divider) }
        extent.requestRead()
        #expect(work.count == 1)
        owner = 101
        extent.requestRead()
        owner = 102
        extent.requestRead()
        work.forEach { $0.perform() }
        for _ in 0..<1000 {
            if extent.rightEdge == 102 { break }
            await Task.yield()
        }
        #expect(reads == [102])
        #expect(extent.rightEdge == 102)
        #expect(extent.titles.map(\.maxX) == [102])
        extent.stop(.screenBar)
        #expect(extent.titles.isEmpty)
        #expect(extent.rightEdge == 102)
    }

    @Test("inventory observes lifetime changes and replaces item registrations for an existing owner")
    func inventoryRegistrations() {
        let bar = AXUIElementCreateApplication(9_001)
        let first = AXUIElementCreateApplication(9_002)
        let replacement = AXUIElementCreateApplication(9_003)
        let delta = MenuBarInventoryObserver.changes(from: [bar, first], to: [bar, replacement])
        #expect(delta.removed.count == 1 && CFEqual(delta.removed[0], first))
        #expect(delta.added.count == 1 && CFEqual(delta.added[0], replacement))
        let unchanged = MenuBarInventoryObserver.changes(from: [bar, replacement], to: [bar, replacement])
        #expect(unchanged.added.isEmpty && unchanged.removed.isEmpty)
    }

    @MainActor
    @Test("nothing is scanned while the displays sleep or the screen is locked, and scanning resumes on the wake")
    func parkedBarIsNotScanned() async {
        let room = Room()
        room.items = [item("clock", x: 1200)]
        room.visible = false

        await run(room, beats: 600)
        #expect(room.scans.isEmpty && room.reconciles == 0, "twenty minutes asleep, no Accessibility calls")

        room.visible = true
        room.activity += 1
        await run(room, beats: 610)
        #expect(room.scans.first == 600, "the first scan comes on the first beat after the wake")
    }

    @MainActor
    @Test("without the Accessibility grant nothing is scanned")
    func untrustedIsNotScanned() async {
        let room = Room()
        room.trusted = false

        await run(room, beats: 100)

        #expect(room.scans.isEmpty)
    }

    @MainActor
    @Test("stopping during a scan does not reconcile its late answer")
    func stoppedScanDoesNotReconcile() async {
        var running = true
        var reconciles = 0
        let loop = MenuBarListingLoop(
            visible: { true }, trusted: { true },
            scan: { running = false; return [] },
            activity: { 0 }, afterScan: { reconciles += 1 },
            sleep: { _ in }, keepGoing: { running })
        await loop.run()
        #expect(reconciles == 0)
    }

    @MainActor
    @Test("a display that sleeps during a scan does not reconcile its late answer")
    func sleepingScanDoesNotReconcile() async {
        var visible = true
        var running = true
        var reconciles = 0
        let loop = MenuBarListingLoop(
            visible: { visible }, trusted: { true },
            scan: { visible = false; return [] },
            activity: { 0 }, afterScan: { reconciles += 1 },
            sleep: { _ in running = false }, keepGoing: { running })
        await loop.run()
        #expect(reconciles == 0)
    }

    @MainActor
    @Test("activity interrupts a calm wait and retires its timeout")
    func eventInterruptsWait() async {
        let wait = MenuBarListingWait()
        var scheduled: DispatchWorkItem?
        var delay: TimeInterval?
        wait.schedule = { seconds, work in
            delay = seconds
            scheduled = work
            wait.signal()
        }
        await wait.wait(30)
        #expect(delay == 30)
        #expect(scheduled?.isCancelled == true)
        #expect(!wait.waiting)
    }

    @MainActor
    @Test("display notification bursts schedule one remeasurement")
    func displayChangesDebounce() {
        let hider = MenuBarItemHider()
        var work: [DispatchWorkItem] = []
        hider.scheduleDisplayChange = { _, item in work.append(item) }
        for _ in 0..<48 { hider.displaysChanged() }
        #expect(work.count == 48)
        let retired = work.dropLast().allSatisfy { $0.isCancelled }
        #expect(retired)
        #expect(work.last?.isCancelled == false)
        hider.stop()
        #expect(work.last?.isCancelled == true)
    }

    @Test("the workspace notices that park the bar are the four that carry a presence fact")
    func presenceNotices() {
        #expect(MenuBarItemHider.presenceEvent(for: NSWorkspace.screensDidSleepNotification) == .displaysSlept)
        #expect(MenuBarItemHider.presenceEvent(for: NSWorkspace.screensDidWakeNotification) == .displaysWoke)
        #expect(MenuBarItemHider.presenceEvent(for: NSWorkspace.sessionDidResignActiveNotification) == .sessionLeft)
        #expect(MenuBarItemHider.presenceEvent(for: NSWorkspace.sessionDidBecomeActiveNotification) == .sessionReturned)
        #expect(MenuBarItemHider.presenceEvent(for: NSWorkspace.willSleepNotification) == nil)
        #expect(MenuBarItemHider.presenceEvent(for: NSWorkspace.didWakeNotification) == nil)
    }

    @MainActor
    @Test("the 1 Hz pass stands down while nobody can see the bar")
    func timerPassStandsDown() {
        let hider = MenuBarItemHider()
        var plans = 0
        hider.onPlan = { _ in plans += 1 }
        hider.rowRect = { CGRect(x: 0, y: 0, width: 1440, height: 24) }
        hider.listItems = { [] }
        hider.listingIsScanned = { false }
        hider.barIsVisible = { false }

        hider.timerTick()
        #expect(plans == 0)

        hider.barIsVisible = { true }
        hider.timerTick()
        #expect(plans == 1)
    }
}
