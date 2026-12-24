import AppKit
import JRBarCore
import OSLog

/// The gestures that bring the hidden run back: the pointer entering
/// the menu bar row, a click on empty bar space (one that lands on no
/// item frame), or a scroll over the bar — each behind its own setting.
/// A gesture lifts the covers through `onReveal` and arms a rehide for
/// `rehideSeconds`; while the pointer is still on the row or the open
/// Item Bar the timer re-arms instead of firing, so a reveal never folds
/// away under the hand that is using it. `rehideMode == .untilClick`
/// arms no clock at all: the reveal stands until a click lands off the
/// row — the fold `outsideDown` already performs for the timed mode.
///
/// Hover follows the app's `PointerWatcher`: the pointer is read when
/// it moves, and while an entry's dwell runs, never while it rests. It
/// is never a global `mouseMoved` NSEvent monitor, whose every delivery
/// cost a `TCCAccessRequest` round trip (the tccd flood); the watcher
/// listens on a tap of its own thread.
/// Where the watcher hears nothing the hover is a poll timer as before:
/// with hover reveal switched off it idles and reads nothing. Either
/// way it parks outright while the displays sleep, the session is
/// switched away or the screen is locked. One global
/// monitor covers the discrete gestures (click, scroll); local
/// monitors are gone entirely, so a click on our own chevron or Item
/// Bar can never be mistaken for an empty-space gesture.
@MainActor
final class MenuBarReveal {
    /// The current settings, supplied by the owning utility.
    var settings: @MainActor () -> MenuBarSettings = { MenuBarSettings() }
    /// Every layer-25 frame on the row in *AppKit* screen coordinates —
    /// the empty-space click's hit test.
    var itemFrames: @MainActor () -> [NSRect] = { [] }
    /// The stretch a hover or an empty-space click means "show me what
    /// is hidden": the blank run left of the boundary, in AppKit screen
    /// coordinates. nil widens the gesture to the whole row (the old
    /// rule) — a pointer crossing the app menus or the notch's island
    /// must not pop the run, so the utility always supplies one.
    var revealZone: @MainActor () -> NSRect? = { nil }
    /// Blank regions that can override item-frame exclusions within the reveal zone.
    var hotFrames: @MainActor () -> [NSRect] = { [] }
    /// A drawn Notch or its attached menu owns the current gesture.
    var gestureOwnedElsewhere: @MainActor (NSPoint) -> Bool = { _ in false }
    /// Controls that answer their own click.
    var clickHandledFrames: @MainActor () -> [NSRect] = { [] }
    /// The Item Bar panel's frame while it is up — a surface a reveal
    /// stays alive for.
    var barFrame: @MainActor () -> NSRect? = { nil }
    /// Whether a listed item's owner has a menu-layer window open —
    /// the reveal must not fold the run out from under a menu the
    /// person is reading.
    var itemMenuOpen: @MainActor () -> Bool = { false }
    /// A gesture landed: drop the covers.
    var onReveal: @MainActor () -> Void = {}
    /// The rehide timer's landing: the covers go back.
    var onHide: @MainActor () -> Void = {}
    /// Whether the gestures stand down right now: a ⌘-drag is in flight
    /// (or just landed), or a mouse button is held. The drop of a drag
    /// lands in the blank stretch more often than not, and a hover there
    /// popped the Item Bar under the hand. While it holds, the pointer's
    /// presence is tracked but never counts; a fresh entry after it
    /// waits the full dwell. The rehide clock re-arms instead of folding.
    var suppressed: @MainActor () -> Bool = { false }
    /// A ⌘-press anywhere, in AppKit screen coordinates — the start of a
    /// drag the divider holds still for.
    var onCommandDown: @MainActor (NSPoint, NSEvent.ModifierFlags) -> Void = { _, _ in }
    /// The release that ends a ⌘-press on a bar, in AppKit screen
    /// coordinates — the end of a drag. No other release is
    /// handed over.
    var onPointerUp: @MainActor (NSPoint, NSEvent.ModifierFlags) -> Void = { _, _ in }

    /// Seams so a test can drive the gestures without a screen, a
    /// pointer, or a real clock.
    var row: @MainActor () -> NSRect? = { MenuBarReveal.currentMenuBarRow() }
    /// Every display's menu bar band, for the ⌘-drag's fallback.
    var barRows: @MainActor () -> [NSRect] = { MenuBarReveal.everyMenuBarRow() }
    var mouseLocation: @MainActor () -> NSPoint = { NSEvent.mouseLocation }
    /// The dwell's clock — a test steers it.
    var now: @MainActor () -> Date = { Date() }
    /// The rehide clock; returns a cancel for the armed fire. Tests
    /// inject a manual clock.
    var scheduleRehide: @MainActor (TimeInterval, @escaping @MainActor () -> Void) -> () -> Void = { seconds, fire in
        let work = DispatchWorkItem { MainActor.assumeIsolated { fire() } }
        DispatchQueue.main.asyncAfter(deadline: .now() + max(0.1, seconds), execute: work)
        return { work.cancel() }
    }

    /// While the Item Bar is open a reveal cannot fold away under it —
    /// the utility sets this from the bar's open changes.
    var holdOpen = false

    /// True while a reveal is out.
    private(set) var revealed = false
    private var revealedByHover = false
    var diagnostic: (@MainActor (String) -> Void)?

    private func trace(_ message: @autoclosure () -> String) {
        if let diagnostic { diagnostic(message()) }
        else if ScreenBarInteraction.diagnosticsEnabled { ScreenBarInteraction.diag("menu " + message()) }
    }
    private var hoverExitGrace: TimeInterval { MenuBarSettings.clampedHoverHide(settings().hoverHideSeconds) }

    private var globalMonitor: Any?
    /// The front-app watch behind `RehideMode.focusChange`.
    private var focusObserver: NSObjectProtocol?
    /// Where pointer moves come from. While it hears them the hover is
    /// read only when the pointer moves — and at `hoverPollInterval`
    /// while an entry's dwell runs — so a still pointer costs nothing.
    /// Where it can't, the poll runs as it always did.
    var pointerWatch: any PointerWatching = PointerWatcher.shared
    /// The subscription while `pointerWatch` hears moves for the reveal.
    private var moveToken: Int?
    private var hoverTimer: Timer?
    /// Whether the hover poll runs — between `startHoverPoll()` and
    /// `stop()`, parked or not.
    private var polling = false
    private(set) var parkReasons: Set<ParkReason> = []
    private var presenceObservers: [(center: NotificationCenter, token: NSObjectProtocol)] = []
    /// The armed rehide's cancel token, whatever clock supplied it.
    private var cancelPendingRehide: (() -> Void)?
    /// Goes up whenever the clock is set, cancelled or fired.
    private(set) var rehideRevision = 0
    private enum RehideReason { case gesture, barClose, rule, focusChange }
    private var rehideReason: RehideReason?
    private var revealMode: MenuBarSettings.RehideMode?
    private var revealSeconds: TimeInterval?
    private var screenObserver: NSObjectProtocol?
    /// The poll's last inside-ness — entry is the gesture, not presence.
    private var hoverInside = false
    private var lastHoverPoint: NSPoint?
    /// The pointer must stay near this point until the deadline.
    private var pendingHover: (point: NSPoint, deadline: Date)?
    /// The last gesture, including one that only extended the reveal.
    private var lastGestureAt = Date.distantPast

    /// How far past the row's band a pointer can sit and still count as
    /// "on the bar" — the reveal is not a pixel hunt.
    nonisolated static let rowSlack: CGFloat = 3
    /// The hover poll's cadence — fast enough that entry feels instant
    /// near the bar; a pointer far below it is read a few times a
    /// second (twenty wakeups a second across three polls kept the
    /// CPU from idling).
    nonisolated static let hoverPollInterval: TimeInterval = 0.1
    nonisolated static let farPollInterval: TimeInterval = 0.33
    /// With hover reveal off nothing reads the pointer: the poll only
    /// checks, this often, whether the setting has come back on — the
    /// utility tells the reveal nothing when a toggle flips.
    nonisolated static let idlePollInterval: TimeInterval = 1.0
    /// The share of each wait the system may shift a poll by, so the
    /// menu bar's, the Screen Bar's and the Dock's pointer polls land
    /// on the same wakeups instead of three chains of their own.
    nonisolated static let pollTolerance: Double = 0.2
    /// How far below the row "far" starts.
    nonisolated static let nearReach: CGFloat = 120
    /// A gesture burst this close together is one reveal, not many —
    /// a scroll stream would otherwise reconcile per tick.
    nonisolated static let revealThrottle: TimeInterval = 0.5
    /// How long a pointer must rest in the zone before a hover counts —
    /// a graze across the stretch on the way to the clock is not a
    /// gesture. Two polls at the near cadence; an instance property so
    /// a test can pin the old fire-on-entry timing.
    nonisolated static let defaultHoverDwell: TimeInterval = MenuBarSettings.defaultHoverRevealSeconds
    /// Small pointer tremor still counts as resting.
    nonisolated static let hoverRestSlop: CGFloat = 3
    private var hoverDwellOverride: TimeInterval?
    var hoverDwell: TimeInterval {
        get { hoverDwellOverride ?? MenuBarSettings.clampedHoverReveal(settings().hoverRevealSeconds) }
        set { hoverDwellOverride = newValue }
    }

    /// The row rect the off-actor monitor reads; a lock keeps the
    /// read whole against a screens-changed rewrite.
    private final class RowGate: @unchecked Sendable {
        let lock = NSLock()
        var row: NSRect = .zero
        /// Every display's menu bar band — where a ⌘-press may start a
        /// drag, another display's included (the drop gets its note).
        var barRows: [NSRect] = []
        /// A ⌘-press on a bar went to the main actor and its release has
        /// not: the one mouse-up the background service forwards.
        var commandHeld = false
    }
    nonisolated private let gate = RowGate()

    func start() {
        guard globalMonitor == nil else { return }
        refreshRowCache()
        screenObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.refreshRowCache() }
        }
        // One tap, one mask: every additional global monitor is another
        // event stream the TCC service gets pinged for. Mouse-ups are
        // discrete like the downs — they end a ⌘-drag — so they bring
        // back no flood.
        if !WindowPresenter.suppressesDesktop {
            globalMonitor = NSEvent.addGlobalMonitorForEvents(
                matching: [.leftMouseDown, .leftMouseUp, .scrollWheel],
                handler: { [weak self] event in
                    self?.noteGlobalEvent(event.type, at: NSEvent.mouseLocation, flags: event.modifierFlags)
                })
        }
        watchFocus()
        watchPresence()
        startHoverPoll(initialPresence: DesktopPresence.current())
    }

    /// The hover poll alone, without the gestures' monitor — `start()`
    /// runs it, and a test can.
    func startHoverPoll(initialPresence: DesktopPresence = .init()) {
        if initialPresence.displaysAsleep { park(.displaysAsleep) }
        if initialPresence.locked { park(.locked) }
        if initialPresence.sessionInactive { park(.sessionInactive) }
        polling = true
        guard !isParked else { return }
        armPointerWatch()
    }

    /// Start reading the pointer: the watcher's moves when it hears
    /// them, else the poll.
    private func armPointerWatch() {
        if offerPointerWatch() { return }
        guard moveToken == nil else { return }
        scheduleHoverPoll(after: Self.hoverPollInterval)
    }

    /// One offer to the watcher — a granted token drives the reads
    /// again; nil leaves the poll carrying them.
    @discardableResult
    private func offerPointerWatch() -> Bool {
        guard moveToken == nil,
              let token = pointerWatch.subscribe(
                { [weak self] in self?.pointerMovedByWatch() },
                onLost: { [weak self] in self?.pointerWatchLost() })
        else { return false }
        moveToken = token
        pointerMovedByWatch()
        return true
    }

    /// The watcher's source died under a held token — Accessibility
    /// pulled. The token hears nothing ever again: drop it and poll as
    /// a refused arm would. Each poll beat offers the watcher another
    /// token, so a grant given back hands the moves over on its own.
    private func pointerWatchLost() {
        moveToken = nil
        scheduleHoverPoll(after: Self.hoverPollInterval)
    }

    /// Stop reading the pointer: the subscription and any poll go.
    private func disarmPointerWatch() {
        if let moveToken { pointerWatch.unsubscribe(moveToken) }
        moveToken = nil
        hoverTimer?.invalidate()
        hoverTimer = nil
    }

    /// A move the watcher heard. An entry arms the dwell, and the dwell
    /// is read out at the poll's cadence even if the pointer stops —
    /// the reveal answers a pointer that came to rest in the zone.
    private func pointerMovedByWatch() {
        guard moveToken != nil, hoverTimer == nil else { return }
        _ = hoverTick()
        keepPollingThroughDwell()
    }

    private func keepPollingThroughDwell() {
        guard moveToken != nil, hoverTimer == nil, pendingHover != nil else { return }
        let timer = Timer(timeInterval: Self.hoverPollInterval, repeats: false, block: { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.hoverTimer = nil
                guard self.moveToken != nil else { return }
                _ = self.hoverTick()
                self.keepPollingThroughDwell()
            }
        })
        timer.tolerance = Self.hoverPollInterval * Self.pollTolerance
        RunLoop.main.add(timer, forMode: .common)
        hoverTimer = timer
    }

    /// One-shot, re-armed at the cadence the last poll earned.
    private func scheduleHoverPoll(after interval: TimeInterval) {
        hoverTimer?.invalidate()
        hoverTimer = nil
        guard polling, !isParked else { return }
        let timer = Timer(timeInterval: interval, repeats: false, block: { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.hoverTimer = nil
                // The watch may be back — a refused subscribe costs
                // nothing — and granted, its moves carry on from here.
                if self.offerPointerWatch() { return }
                self.scheduleHoverPoll(after: self.hoverTick())
            }
        })
        timer.tolerance = interval * Self.pollTolerance
        RunLoop.main.add(timer, forMode: .common)
        hoverTimer = timer
    }

    /// Whether the pointer watch is armed — the subscription or the
    /// poll; false while parked or stopped.
    var hoverPollArmed: Bool { hoverTimer != nil || moveToken != nil }
    var hoverTimerArmed: Bool { hoverTimer != nil }

    // MARK: Parking

    /// Why the hover poll sleeps: nobody points at a bar on a display
    /// that is asleep, in a session switched away, or behind the lock
    /// screen. The poll parks on the first reason and resumes once every
    /// one has cleared — a wake that still shows the lock screen stays
    /// parked until the unlock.
    enum ParkReason: Hashable, Sendable {
        case displaysAsleep, sessionInactive, locked
    }

    var isParked: Bool { !parkReasons.isEmpty }

    func park(_ reason: ParkReason) {
        parkReasons.insert(reason)
        disarmPointerWatch()
        // Entry is learned afresh on the way back.
        hoverInside = false
        lastHoverPoint = nil
        pendingHover = nil
    }

    func unpark(_ reason: ParkReason) {
        guard parkReasons.remove(reason) != nil, !isParked, polling else { return }
        armPointerWatch()
    }

    /// Ice's "smart" rehide: under `.focusChange` a reveal folds when
    /// another app comes to the front — the person has moved on.
    private func watchFocus() {
        guard focusObserver == nil else { return }
        focusObserver = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.frontAppChanged() }
        }
    }

    /// Another app came to the front. Under `.focusChange` the reveal
    /// folds — unless a listed item's menu is open (its app may well be
    /// the one that activated) or a drag holds the bar.
    func frontAppChanged() {
        guard revealed, settings().rehideMode == .focusChange else { return }
        if itemMenuOpen() || suppressed() || holdOpen {
            armClock(Self.hoverPollInterval, reason: .focusChange)
            return
        }
        Self.log.notice("reveal: the front app changed")
        cancelReveal()
        onHide()
    }

    /// The display, session and lock notices that park and resume the
    /// poll, for as long as the reveal runs.
    private func watchPresence() {
        let workspace = NSWorkspace.shared.notificationCenter
        let distributed = DistributedNotificationCenter.default()
        let notices: [(NotificationCenter, Notification.Name, ParkReason, Bool)] = [
            (workspace, NSWorkspace.screensDidSleepNotification, .displaysAsleep, true),
            (workspace, NSWorkspace.screensDidWakeNotification, .displaysAsleep, false),
            (workspace, NSWorkspace.sessionDidResignActiveNotification, .sessionInactive, true),
            (workspace, NSWorkspace.sessionDidBecomeActiveNotification, .sessionInactive, false),
            (distributed, Notification.Name("com.apple.screenIsLocked"), .locked, true),
            (distributed, Notification.Name("com.apple.screenIsUnlocked"), .locked, false),
        ]
        for (center, name, reason, parks) in notices {
            let token = center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    if parks { self?.park(reason) } else { self?.unpark(reason) }
                }
            }
            presenceObservers.append((center, token))
        }
    }

    /// One poll, and the wait it earns: fast near the bar, slower far
    /// below it — and with hover reveal off, none of the zone, item or
    /// hot-frame reads at all, only the idle check for the setting.
    /// Entry is re-learned from scratch when it comes back on.
    func hoverTick() -> TimeInterval {
        guard settings().revealOnHover else {
            hoverInside = false
            lastHoverPoint = nil
            pendingHover = nil
            return Self.idlePollInterval
        }
        pollHover()
        let near = (row().map { $0.minY - Self.nearReach } ?? 0) <= mouseLocation().y
        return near ? Self.hoverPollInterval : Self.farPollInterval
    }

    func stop() {
        if let globalMonitor { NSEvent.removeMonitor(globalMonitor) }
        globalMonitor = nil
        if let focusObserver { NSWorkspace.shared.notificationCenter.removeObserver(focusObserver) }
        focusObserver = nil
        disarmPointerWatch()
        polling = false
        parkReasons = []
        for observer in presenceObservers { observer.center.removeObserver(observer.token) }
        presenceObservers = []
        if let screenObserver { NotificationCenter.default.removeObserver(screenObserver) }
        screenObserver = nil
        cancelReveal()
        holdOpen = false
        hoverInside = false
        lastHoverPoint = nil
        pendingHover = nil
        lastGestureAt = .distantPast
    }

    isolated deinit {
        if let globalMonitor { NSEvent.removeMonitor(globalMonitor) }
        if let focusObserver { NSWorkspace.shared.notificationCenter.removeObserver(focusObserver) }
        if let moveToken { pointerWatch.unsubscribe(moveToken) }
        hoverTimer?.invalidate()
        for observer in presenceObservers { observer.center.removeObserver(observer.token) }
        if let screenObserver { NotificationCenter.default.removeObserver(screenObserver) }
        cancelPendingRehide?()
    }

    /// The row in AppKit coordinates, slack included: the top of the
    /// screen carrying the menu bar, `thickness` (or the notch's depth)
    /// deep. Nil when no screen carries a menu bar.
    static func currentMenuBarRow() -> NSRect? {
        guard let screen = MenuBarItemLister.managedScreen else { return nil }
        let depth = max(NSStatusBar.system.thickness, ScreenBarGeometry.notchDepth(of: screen))
        return NSRect(x: screen.frame.minX, y: screen.frame.maxY - max(depth, 1),
                      width: screen.frame.width, height: max(depth, 1))
            .insetBy(dx: 0, dy: -rowSlack)
    }

    /// Every screen's menu bar band in AppKit coordinates, slack
    /// included — each as deep as its own notch.
    private static func everyMenuBarRow() -> [NSRect] {
        NSScreen.screens.map { screen in
            let depth = max(NSStatusBar.system.thickness, ScreenBarGeometry.notchDepth(of: screen), 1)
            return NSRect(x: screen.frame.minX, y: screen.frame.maxY - depth,
                          width: screen.frame.width, height: depth)
                .insetBy(dx: 0, dy: -rowSlack)
        }
    }

    /// Refresh the rows read by the global monitor when their geometry changes.
    func refreshRowCache() {
        let rect = row() ?? .zero
        let bars = [rect] + barRows()
        gate.lock.lock()
        gate.row = rect
        gate.barRows = bars
        gate.lock.unlock()
    }

    /// Whether the background service hands a left-button event to the ⌘-drag's
    /// fallback: a ⌘-press on a menu bar, then the one release that
    /// ends it. Every other press and release stays off the main actor,
    /// and a plain press while one is held means that release was lost —
    /// the next release belongs to the plain click, never to the drag.
    nonisolated static func forwardsDragEvent(down: Bool, command: Bool, onBar: Bool,
                                              held: inout Bool) -> Bool {
        if down {
            held = command && onBar
            return held
        }
        guard held else { return false }
        held = false
        return true
    }

    // MARK: Monitor handler (off-actor)

    /// The one global tap: click or scroll inside the row band. The
    /// row hit-test happens here on the cached rect so a stray event
    /// never pays a main-actor hop.
    nonisolated func noteGlobalEvent(_ type: NSEvent.EventType, at point: NSPoint, flags: NSEvent.ModifierFlags) {
        let down = type == .leftMouseDown
        // A ⌘-press on a bar is a drag's start: reported, and never a
        // reveal click; its release is its end. Any other press or
        // release costs no hop here.
        let command = down && flags.contains(.command)
        if down || type == .leftMouseUp {
            gate.lock.lock()
            let onBar = gate.barRows.contains { $0.contains(point) }
            let forward = Self.forwardsDragEvent(down: down, command: command, onBar: onBar,
                                                 held: &gate.commandHeld)
            gate.lock.unlock()
            if forward, down {
                Task { @MainActor [weak self] in self?.onCommandDown(point, flags) }
            } else if forward {
                Task { @MainActor [weak self] in self?.onPointerUp(point, flags) }
            }
            if !down { return }
        }
        gate.lock.lock()
        let inside = gate.row.contains(point)
        gate.lock.unlock()
        guard inside else {
            // Off the row is outside the gesture entirely — except a
            // click, which while a reveal is out is the dismiss, the
            // same rule the Item Bar's own panel follows.
            if down {
                Task { @MainActor [weak self] in self?.outsideDown(at: point) }
            }
            return
        }
        switch type {
        case .leftMouseDown:
            guard !command else { return }
            Task { @MainActor [weak self] in self?.pointerDown(at: point) }
        case .scrollWheel:
            Task { @MainActor [weak self] in self?.scrolled(at: point) }
        default:
            break
        }
    }

    // MARK: Gestures (main actor)

    /// The hover gesture, polled: entering the *zone* is the reveal —
    /// the row band minus other apps' item frames, so the gesture is
    /// hovering a covered or empty stretch, not parking on
    /// the clock. Item frames are the *shown* items only — a covered
    /// stretch is exactly the zone a gesture belongs to. A pointer
    /// parked in the zone is not a stream of gestures, and the rehide
    /// timer already re-arms while the pointer stays on the row.
    func pollHover() {
        let point = mouseLocation()
        let moved = lastHoverPoint.map { $0 != point } ?? true
        lastHoverPoint = point
        if gestureOwnedElsewhere(point) {
            hoverInside = false
            pendingHover = nil
            return
        }
        let inZone = admitsReveal(at: point)
        if suppressed() {
            // A drag in flight or a held button: presence is tracked, so
            // the pointer still resting where the drop landed is not an
            // entry once it lifts; a fresh entry waits the full dwell.
            hoverInside = inZone
            pendingHover = nil
            return
        }
        // Divider and item reflow is not pointer intent. Keep the entry
        // available for real motion, while an existing dwell still runs.
        if inZone && !hoverInside && !moved { return }
        let entered = inZone && !hoverInside
        hoverInside = inZone
        guard inZone else {
            pendingHover = nil
            return
        }
        let drifted = pendingHover.map {
            max(abs(point.x - $0.point.x), abs(point.y - $0.point.y)) > Self.hoverRestSlop
        } ?? false
        if entered || drifted {
            pendingHover = (point, now().addingTimeInterval(hoverDwell))
        }
        guard let pending = pendingHover, now() >= pending.deadline else { return }
        pendingHover = nil
        pointerEnteredRow(at: point)
    }

    static let log = Logger(subsystem: "devin.jrbar", category: "menubar")

    private func admitsReveal(at point: NSPoint) -> Bool {
        guard (revealZone() ?? row() ?? .zero).contains(point) else { return false }
        return !itemFrames().contains(where: { $0.contains(point) })
            || hotFrames().contains(where: { $0.contains(point) })
    }

    func pointerEnteredRow(at point: NSPoint? = nil) {
        let origin = point ?? mouseLocation()
        guard settings().revealOnHover, !gestureOwnedElsewhere(origin), !suppressed(),
              admitsReveal(at: origin) else { return }
        triggerReveal("hover entered the blank stretch", fromHover: true)
    }

    func pointerDown(at point: NSPoint) {
        guard settings().revealOnClick, !gestureOwnedElsewhere(point) else { return }
        guard !clickHandledFrames().contains(where: { $0.contains(point) }) else { return }
        // Only empty space in the zone counts — a click on an item is
        // that item's, a click on the far side of the bar is nobody's.
        if let zone = revealZone(), !zone.contains(point) { return }
        guard !itemFrames().contains(where: { $0.contains(point) }) else { return }
        triggerReveal("click on the blank stretch")
    }

    func scrolled(at point: NSPoint? = nil) {
        let origin = point ?? mouseLocation()
        guard settings().revealOnScroll, !gestureOwnedElsewhere(origin), !suppressed(),
              admitsReveal(at: origin) else { return }
        triggerReveal("scroll on the blank stretch")
    }

    /// A click anywhere off the row while a reveal is out folds it —
    /// the inline reveal's click-outside dismiss. A click on the open
    /// Item Bar is the bar's own business (its monitors fold it), and
    /// a listed item's open menu holds the run out: folding under a
    /// menu the person is reading strands the click's answer.
    private func outsideDown(at point: NSPoint) {
        guard revealed else { return }
        if let frame = barFrame(), frame.insetBy(dx: -2, dy: -2).contains(point) { return }
        guard !itemMenuOpen() else { return }
        Self.log.notice("reveal: click off the row")
        cancelReveal()
        onHide()
    }

    /// Any gesture: reveal once, then keep the timer fresh. A burst
    /// inside `revealThrottle` re-arms without re-firing `onReveal` —
    /// reveal and hide are transitions, and a scroll stream must not
    /// turn into a reconcile storm. The notice names the gesture once
    /// per reveal that fires: logged per event, a trackpad scroll wrote
    /// 65 lines in one second (2026-09-22).
    func triggerReveal(_ gesture: String = "gesture", fromHover: Bool = false) {
        retireDeferredFocusHide()
        let hoverOwned = fromHover && (!revealed || revealedByHover)
        revealedByHover = hoverOwned
        let now = self.now()
        let continuingBurst = revealed && now.timeIntervalSince(lastGestureAt) < Self.revealThrottle
        lastGestureAt = now
        if continuingBurst {
            armRehide(hoverOwned ? hoverExitGrace : settings().rehideSeconds)
            return
        }
        revealed = true
        Self.log.notice("reveal: \(gesture, privacy: .public)")
        onReveal()
        armRehide(hoverOwned ? hoverExitGrace : settings().rehideSeconds)
    }

    /// Extend the current reveal's clock without re-firing `onReveal` —
    /// a click on a bar tile is a gesture too, but the bar itself is
    /// already going away.
    func rearm() {
        retireDeferredFocusHide()
        revealedByHover = false
        revealed = true
        armRehide(settings().rehideSeconds)
    }

    /// A reveal with an explicit clock — the trigger engine's
    /// `.reveal(seconds)` action. The caller drops the covers; this
    /// arms their return. The rule named its own seconds, so the
    /// `rehideMode` setting does not gate it.
    func rearm(for seconds: TimeInterval) {
        retireDeferredFocusHide()
        revealedByHover = false
        revealed = true
        armClock(max(0.5, seconds), reason: .rule)
    }

    /// A deliberate hide — the chevron's own toggle. Drops the pending
    /// clock so a stale fire cannot land a second `onHide` after the
    /// covers already stand.
    func cancelReveal() {
        trace("cancel revealed=\(revealed) revision=\(rehideRevision)")
        revealed = false
        revealedByHover = false
        cancelRehideClock()
    }

    private func cancelRehideClock() {
        rehideRevision += 1
        cancelPendingRehide?()
        cancelPendingRehide = nil
        rehideReason = nil
    }

    private func retireDeferredFocusHide() {
        guard rehideReason == .focusChange else { return }
        cancelRehideClock()
    }

    /// Apply a changed rehide setting to the items already revealed.
    func noteRehideSettings() {
        let current = settings()
        let durationChanged = current.rehideMode == .timed && rehideReason == .gesture && !revealedByHover
            && current.rehideSeconds != revealSeconds
        guard current.rehideMode != revealMode || durationChanged else { return }
        revealMode = current.rehideMode
        revealSeconds = current.rehideSeconds
        guard revealed, rehideReason != .rule else { return }
        if current.rehideMode == .timed {
            armRehide(revealedByHover ? hoverExitGrace : current.rehideSeconds)
        } else {
            cancelRehideClock()
        }
    }

    /// The bar dismissed: if a reveal is still out, give it a short
    /// clock rather than leaving the items up indefinitely. Under the
    /// click-scoped mode the surface was the reveal — its close is
    /// the fold.
    func noteBarClosed() {
        guard revealed else { return }
        if settings().rehideMode == .timed {
            armRehide(0.6, reason: .barClose)
        } else {
            cancelReveal()
            onHide()
        }
    }

    /// The settings-driven clock. Click-scoped mode arms none — a
    /// click off the row (`outsideDown`) is the only fold it knows.
    private func armRehide(_ seconds: TimeInterval, reason: RehideReason = .gesture) {
        let current = settings()
        revealMode = current.rehideMode
        revealSeconds = current.rehideSeconds
        guard current.rehideMode == .timed else {
            if rehideReason == .gesture { cancelRehideClock() }
            return
        }
        armClock(seconds, reason: reason)
    }

    /// The clock itself — the explicit `rearm(for:)` seconds and the
    /// re-arm a fired timer earns are clocks regardless of mode.
    private func armClock(_ seconds: TimeInterval, reason: RehideReason) {
        cancelRehideClock()
        rehideReason = reason
        let revision = rehideRevision
        trace("armed seconds=\(seconds) hover=\(revealedByHover) revision=\(revision)")
        cancelPendingRehide = scheduleRehide(seconds) { [weak self] in
            guard let self else { return }
            self.trace("fired revision=\(revision) current=\(self.rehideRevision)")
            guard self.rehideRevision == revision else { return }
            self.rehideRevision += 1
            self.cancelPendingRehide = nil
            self.rehideReason = nil
            self.rehideTimerFired(reason)
        }
    }

    /// The timer's landing: if the pointer is still on a surface the
    /// reveal serves — the row or the open bar — or a listed item's
    /// menu is open, it re-arms briefly instead of folding the items
    /// out from under it.
    private func rehideTimerFired(_ reason: RehideReason) {
        // A cancelled reveal owes no hide — the covers already stand.
        guard revealed else { return }
        if (reason == .gesture || reason == .barClose), settings().rehideMode != .timed { return }
        if reason == .focusChange {
            guard settings().rehideMode == .focusChange else { return }
            if itemMenuOpen() || suppressed() || holdOpen {
                armClock(Self.hoverPollInterval, reason: reason)
                return
            }
            cancelReveal()
            onHide()
            return
        }
        let point = mouseLocation()
        let onRow = row()?.contains(point) ?? false
        let onBar = barFrame()?.insetBy(dx: -2, dy: -2).contains(point) ?? false
        let surfaceHeld = onRow || onBar || holdOpen
        let menuOpen: Bool? = surfaceHeld ? nil : itemMenuOpen()
        let isSuppressed: Bool? = surfaceHeld || menuOpen == true ? nil : suppressed()
        trace("guard row=\(onRow) bar=\(onBar) hold=\(holdOpen) menu=\(menuOpen.map { String($0) } ?? "skipped") suppressed=\(isSuppressed.map { String($0) } ?? "skipped")")
        if surfaceHeld || menuOpen == true || isSuppressed == true {
            armClock(revealedByHover ? hoverExitGrace : 0.5, reason: reason)
            return
        }
        revealed = false
        revealedByHover = false
        Self.log.notice("reveal: rehide")
        onHide()
    }
}
