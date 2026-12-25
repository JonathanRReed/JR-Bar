import AppKit
import JRBarCore
@testable import JRBarApp

/// One clock for every wait the utility has. Nothing waits for real: a test
/// moves the time and whatever has come due runs.
@MainActor
final class HandClock {
    private(set) var time: TimeInterval = 0
    /// Goes up whenever somebody starts to wait.
    private(set) var asked = 0
    private var sleepers: [(due: TimeInterval, wake: CheckedContinuation<Void, Never>)] = []
    private var works: [(due: TimeInterval, run: @MainActor () -> Void)] = []

    func sleep(_ seconds: TimeInterval) async {
        asked += 1
        await withCheckedContinuation { sleepers.append((time + seconds, $0)) }
    }

    func after(_ seconds: TimeInterval, _ run: @escaping @MainActor () -> Void) {
        asked += 1
        works.append((time + seconds, run))
    }

    /// True when anything came due.
    func move(to now: TimeInterval) -> Bool {
        time = now
        let woken = sleepers.filter { $0.due <= now }
        let due = works.filter { $0.due <= now }.sorted { $0.due < $1.due }
        sleepers.removeAll { $0.due <= now }
        works.removeAll { $0.due <= now }
        woken.forEach { $0.wake.resume() }
        due.forEach { $0.run() }
        return !woken.isEmpty || !due.isEmpty
    }

    /// Lets every waiting task end.
    func finish() {
        works = []
        let left = sleepers
        sleepers = []
        left.forEach { $0.wake.resume() }
    }
}

/// The whole Menu Bar utility, started for real on a made-up bar
/// (`CalmBar`). Everything that would touch the Mac is a stand-in: the bar,
/// the listing, the notices, the keys, the pointer and the clock.
///
/// After each half second it asks what the person could ask: is every icon
/// either in sight or in the Hidden Items List, is every system icon in
/// sight, and is there a way to the hidden ones.
@MainActor
final class StartedBar {
    /// JR-Bar's one icon, as long as the bar says it is.
    @MainActor
    final class Icon: MenuBarBoundaryHost {
        let bar: CalmBar
        init(bar: CalmBar) { self.bar = bar }
        var boundaryFrame: CGRect? { bar.frame }
        var boundaryGlyphLength: CGFloat { bar.length >= bar.face ? bar.face : bar.narrow }
        var desiredBoundaryGlyphLength: CGFloat { bar.face }
        var minimumBoundaryGlyphLength: CGFloat { bar.narrow }
        func setBoundaryLength(_ length: CGFloat, revealed: Bool) { write(length) }
        func setBoundarySpacer(_ length: CGFloat) { write(bar.face + length) }
        private func write(_ length: CGFloat) {
            guard length != bar.length else { return }
            let before = bar.frame
            bar.setLength(length)
            onBoundarySeatChange?(StatusItemController.seat(from: before, length: length), length)
        }
        var barAppearance: NSAppearance? { nil }
        var onBoundaryClick: (@MainActor () -> Void)?
        var onBoundaryWidthChange: (@MainActor () -> Void)?
        var onBoundarySeatChange: (@MainActor (CGRect?, CGFloat) -> Void)?
        var canShowHiddenItems: (@MainActor () -> Bool)?
        var boundaryRoomNotice: (@MainActor () -> String?)?
        var showHiddenItemsAction: (@MainActor () -> Void)?
        var hiddenCount = 0
    }

    private final class StillPointer: PointerWatching {
        func subscribe(_ onMove: @escaping @MainActor () -> Void, onLost: @escaping @MainActor () -> Void) -> Int? { 1 }
        func unsubscribe(_ token: Int) {}
    }

    let utility = MenuBarUtility()
    let bar: CalmBar
    let icon: Icon
    let clock = HandClock()
    /// What macOS says about sleep and wake.
    let notices = NotificationCenter()
    private var presence = DockTickPark()
    private var ticker: Timer?
    var settings: MenuBarSettings
    /// False while a full-screen app hides the bar.
    var showing = true
    /// False while no app answers Accessibility.
    var answering = true
    private(set) var asks = 0
    private(set) var menus: [NSMenu] = []
    private(set) var notes: [String] = []

    /// The longest each icon was neither in sight nor in the list.
    private(set) var lost: [String: TimeInterval] = [:]
    private var lostRun: [String: TimeInterval] = [:]
    /// System icons JR-Bar listed as hidden, or that were out of sight.
    private(set) var systemTouched: Set<String> = []
    private(set) var noWayIn: TimeInterval = 0

    init(settings: MenuBarSettings = MenuBarSettings(enabled: true)) {
        self.settings = settings
        let hider = utility.hider
        let (live, frames, write) = (hider.settings, hider.controlFrames, hider.setControlLength)
        bar = CalmBar(hider: hider)
        icon = Icon(bar: bar)
        // The bar is the model's; the wiring under test stays the utility's.
        (hider.settings, hider.controlFrames, hider.setControlLength) = (live, frames, write)
        standInForTheMac(hider)
        standInForThePerson()
        utility.host = icon
    }

    private func standInForTheMac(_ hider: MenuBarItemHider) {
        let clock = clock, bar = bar
        let later: (TimeInterval, DispatchWorkItem) -> Void = { delay, work in
            MainActor.assumeIsolated { clock.after(delay) { work.perform() } }
        }
        hider.elapsedSource = { bar.time }
        hider.workspaceNotices = notices
        hider.lockNotices = notices
        hider.appMenus = AppMenuExtent()
        hider.appMenus.trusted = { false }
        hider.appMenus.owningPID = { nil }
        hider.appMenus.schedule = later
        hider.askLaunched = { .infinity }
        hider.notePresence = { [unowned self] in
            let change = presence.note($0)
            bar.dark = presence.parked
            if change == .resume { hider.listingWait.activityChanged() }
        }
        hider.forgetGeometry = {}
        hider.runTimer = { [unowned self] in ticker = $0 }
        hider.menuBarRows = { [bar.row] }
        hider.obscuredFrames = { [] }
        hider.readMenuRight = { _ in bar.menuRight }
        hider.barShowing = { [unowned self] in showing && !bar.dark }
        hider.scanListing = { [unowned self] in
            if answering { bar.takeScan() }
            return bar.scan
        }
        hider.refreshListingAfterReflow = { [unowned self] in
            asks += 1
            guard answering else { return false }
            bar.takeScan()
            return bar.complete
        }
        hider.settleSleep = clock.sleep
        hider.wakeSleep = clock.sleep
        hider.pointerSleep = clock.sleep
        hider.scheduleDisplayChange = later
        hider.listingWait.schedule = later
        hider.listingWait.now = { bar.time }
        hider.systemItemMoved = { mark in bar.place(of: mark.id) != mark.bounds }
        utility.sleep = clock.sleep
        utility.engineClock = { bar.time }
        utility.readAccessibilityTrust = { true }
        utility.readInventoryEvidence = { (bar.generation, bar.complete) }
        utility.installedApps = InstalledBundleCache(lookUp: { _ in true })
        utility.spacingWrite = { _, _ in true }
        utility.setEarItemLimits = { _, _ in }
        utility.bar.tiles.capture = { _ in nil }
    }

    private func standInForThePerson() {
        let clock = clock, bar = bar
        utility.settings = { [unowned self] in settings }
        utility.onSettingsChange = { [unowned self] next in
            let before = settings
            settings = next
            if next.requiresReapply(comparedTo: before) { utility.applySettings() }
        }
        utility.leftButtonDown = { false }
        utility.popMenu = { [unowned self] in menus.append($0) }
        utility.presentDropNote = { [unowned self] in notes.append($0) }
        utility.actions.hotkeys.registrar = HotkeyCenterTests.Recorder()
        utility.actions.parkedPaletteKey.registrar = HotkeyCenterTests.Recorder()
        utility.actions.itemHotkeys.center = HotkeyCenter(registrar: HotkeyCenterTests.Recorder())
        let reveal = utility.reveal
        reveal.pointerWatch = StillPointer()
        reveal.mouseLocation = { NSPoint(x: 10, y: 10) }
        reveal.row = { NSRect(x: 0, y: 900, width: 1512, height: 33) }
        reveal.barRows = { [] }
        reveal.itemMenuOpen = { false }
        reveal.now = { Date(timeIntervalSinceReferenceDate: bar.time) }
        reveal.scheduleRehide = { seconds, fire in
            var live = true
            clock.after(seconds) { if live { fire() } }
            return { live = false }
        }
    }

    // MARK: What happens to it

    /// Switches it on the way the app does, and lets the bar come to rest.
    func start() async {
        utility.applySettings()
        utility.startSettleUntil = .distantPast
        await run(40)
        forgetCounts()
    }

    /// The Mac shuts JR-Bar down, or the test ends.
    func end() async {
        utility.stop(forQuit: true)
        clock.finish()
        for _ in 0..<10 { await Task.yield() }
    }

    func forgetCounts() {
        bar.forgetCounts()
        lost = [:]
        lostRun = [:]
        systemTouched = []
        noWayIn = 0
    }

    func say(_ name: Notification.Name) { notices.post(name: name, object: nil) }

    func click() {
        // Two clicks a third of a second apart count once, by the wall clock.
        utility.lastChevronToggleAt = .distantPast
        icon.onBoundaryClick?()
    }

    func run(_ seconds: TimeInterval) async {
        for _ in 0..<Int(seconds * 2) {
            if bar.step() { utility.hider.listingWait.activityChanged() }
            let due = clock.move(to: bar.time)
            if bar.time.truncatingRemainder(dividingBy: 1) == 0 { ticker?.fire() }
            let since = bar.time - max(bar.changedAt, bar.writes.last?.at ?? 0)
            let watching = utility.lastPlan.spacerShortBy >= MenuBarItemHider.spacerShortSlack
            if due || since < 6 || watching { await settle() }
            bar.tally()
            tally()
        }
    }

    /// Until nobody new starts to wait.
    private func settle() async {
        var seen: Int
        repeat {
            seen = clock.asked
            for _ in 0..<6 { await Task.yield() }
        } while seen != clock.asked
    }

    // MARK: What a person would notice

    var listed: [String] { utility.barItems().map(\.id) }

    func inSight(_ id: String) -> Bool {
        guard let place = bar.place(of: id) else { return false }
        let plan = utility.lastPlan
        return !(plan.hiddenCovers + plan.alwaysHiddenCovers + plan.shownCovers).contains {
            min($0.upperBound, place.maxX) - max($0.lowerBound, place.minX) >= 4
        }
    }

    private func tally() {
        guard utility.running, !bar.dark else { return }
        let listed = Set(listed)
        for item in bar.left + bar.rightItems + [.init(id: "Clock", owner: "Control Center", width: 120)] {
            let seen = inSight(item.id)
            if item.owner == "Control Center", !seen || listed.contains(item.id) { systemTouched.insert(item.id) }
            lostRun[item.id] = seen || listed.contains(item.id) ? 0 : lostRun[item.id, default: 0] + 0.5
            lost[item.id] = max(lost[item.id, default: 0], lostRun[item.id] ?? 0)
        }
        let open = utility.bar.isOpen || !utility.hider.revealed.isEmpty
        if !listed.isEmpty, !open, !utility.canShowHiddenItems { noWayIn += 0.5 }
    }
}
