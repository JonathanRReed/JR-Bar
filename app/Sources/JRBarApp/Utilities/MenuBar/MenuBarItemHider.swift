import AppKit
import JRBarCore
import OSLog

/// Where the utility's control sits right now, in Quartz coordinates.
/// A control that is not installed — or that macOS has parked off the
/// row — reports nil, and the plan treats its boundary as unknown.
///
/// One control, on purpose. A second status item of ours (the old
/// always-hidden control) traded places with the boundary every time
/// the spacer changed — a length write re-sorts the bar, and two of
/// our keys straddled the spacer's range — and each swap changed the
/// spacer again: a two-state dance at three beats a second, verified
/// live. The always-hidden section is override-only now.
struct MenuBarControlFrames: Equatable, Sendable {
    /// The boundary's live frame: JR-Bar's own status item, which hosts
    /// the hidden run. nil without a host.
    var hidden: CGRect?
    /// The boundary's glyph share: the icon's own width (a strip of
    /// session dots is wider than a chevron), or `glyphLength` when no
    /// host reports one.
    var hiddenGlyph: CGFloat = MenuBarControlFrames.glyphLength
    var minimumGlyph: CGFloat
    var hasHost: Bool

    /// The glyph's share of a control — the part that is not spacer.
    /// A collapsed control is exactly this wide; an expanded one keeps
    /// its right-most glyph and spends the rest pushing items off the
    /// row.
    nonisolated static let glyphLength: CGFloat = 24

    init(hidden: CGRect? = nil, hiddenGlyph: CGFloat = MenuBarControlFrames.glyphLength,
         minimumGlyph: CGFloat? = nil, hasHost: Bool? = nil) {
        self.hidden = hidden
        self.hiddenGlyph = hiddenGlyph
        self.minimumGlyph = minimumGlyph ?? hiddenGlyph
        self.hasHost = hasHost ?? (hidden != nil)
    }
}

/// The longest spacer the control may claim: what has been written, while
/// the plan works out what it leaves drawn.
struct MenuBarSpacerCaps: Equatable, Sendable {
    var hidden: CGFloat = .infinity
}

enum MenuBarDividerSeat: Equatable, Sendable {
    case unknown, drawn, parked, parkAtMinimum
}

/// What `reconcile` decided: every item's section, the spacer length
/// each control should claim, and the covers the explicit overrides
/// still need.
///
/// Sections are *positional*, the way Bartender's separator works: an
/// item to the left of the boundary is hidden, everything else is
/// shown, and only an explicit override makes an item always-hidden.
/// Hiding is the boundary growing a spacer: macOS 26 packs the
/// status region right-to-left and parks whatever no longer fits in
/// its own overflow — verified live — so a spacer that claims the
/// stretch left of the boundary takes the hidden items off the row
/// without moving a single one. Revealing is the spacer collapsing.
struct MenuBarHidePlan: Equatable, Sendable {
    var dividerDrawn = false
    /// Items on the row, uncovered — everything right of the boundary
    /// without an override, plus protected owners wherever they sit.
    var shown: [MenuBarItem] = []
    /// Items left of the boundary, items macOS has parked, and items
    /// covered in place by an explicit override.
    var hidden: [MenuBarItem] = []
    /// Items overridden into the deeper section — hidden even while the
    /// hidden run is revealed. Override-only: there is no second
    /// control to stand left of.
    var alwaysHidden: [MenuBarItem] = []
    /// The Quartz x-ranges the hidden shutter covers. This includes
    /// overrides and items left of the folded divider on a flat display.
    var hiddenCovers: [ClosedRange<CGFloat>] = []
    /// Same for the deeper section's overrides.
    var alwaysHiddenCovers: [ClosedRange<CGFloat>] = []
    /// Bartender Golden Gate's swap: while a reveal is out with
    /// `hideShownWhileRevealing` on, the shown run is covered too —
    /// the bar reads as hidden-run-only. Empty in every other state.
    var shownCovers: [ClosedRange<CGFloat>] = []
    /// The length the boundary should claim; nil when it is not on the
    /// row (leave it be).
    var hiddenControlLength: CGFloat?
    /// How far the spacer falls short of what would push every item left
    /// of the icon off the row: a tight moment, a system item left of the
    /// icon or the system's ceiling holds it back. 0 when it reaches (or
    /// the run is revealed). While it is short the items it cannot push off
    /// are covered in place.
    var spacerShortBy: CGFloat = 0
    var positionHidingUnavailable = false
    /// macOS's own « while it stands beside a hidden run — the Screen
    /// Bar's ear stops short of it. Quartz.
    var overflowControlFrame: CGRect?
    var liveActivityFrames: [CGRect] = []
    var visibleLiveActivityApps: [String] = []
    var coverTargets: [pid_t: Set<Int>] = [:]

    /// Which items sit in which section, frames and titles aside — what
    /// the plan log follows. A clock ticking its minute or jittering by
    /// 3 pt is not news.
    var sectionIDs: [MenuBarItemSection: Set<String>] {
        [.shown: Set(shown.map(\.id)),
         .hidden: Set(hidden.map(\.id)),
         .alwaysHidden: Set(alwaysHidden.map(\.id))]
    }
}

/// The hide machinery. Two mechanisms, one plan:
///
///   * **Spacer**: the boundary grows a
///     spacer that reaches from the *fit edge* to its glyph, so every
///     item left of it is packed off the row into macOS's own
///     overflow. Revealing collapses the spacer and the items pack
///     back where they were.
///   * **Covers**: shutter panels hide items in place when a flat display
///     needs a spacer longer than the ceiling, or for items assigned hidden
///     by hand to the right of the divider.
///
/// The fit edge is the one number the whole thing turns on: the screen
/// x where a spacer's left edge may land and still be drawn (macOS 26
/// draws a status item only when it fits; one that reaches too far is
/// overflowed with its glyph, and then hides nothing visibly). The notch,
/// the front app's menus and macOS's live activities set this edge on each
/// listing. Only a small correction from confirmed overflow survives
/// between listings, and only while the same geometry holds.
///
/// Nothing in this file posts events or moves the pointer, and nothing
/// in JR-Bar reorders the bar: that is the person's own ⌘-drag.
///
/// Reconcile runs after every AX scan, on a 1 Hz timer while a boundary
/// stands or the listing is the live window list (`timerTick`), and on
/// `didChangeScreenParameters`: items come and go as other apps add and
/// remove theirs, and the controls' frames drift when the bar reflows,
/// so each pass re-reads the cached listing, re-measures the controls,
/// and re-applies the lengths.
@MainActor
final class MenuBarItemHider {
    static let log = Logger(subsystem: "devin.jrbar", category: "menubar")
    // AX can report only the button even when the status item draws a badge
    // beside it. Allow for the badge without painting over a neighbor.
    nonisolated static let axCoverBleed: CGFloat = 5

    /// The current settings, supplied by the owning utility.
    var settings: @MainActor () -> MenuBarSettings = { MenuBarSettings() }
    /// Every reconcile hands the fresh plan up — the card's count row
    /// and the bar's tiles read it.
    var onPlan: (@MainActor (MenuBarHidePlan) -> Void)?
    var onInventoryUpdate: (@MainActor () -> Void)?
    var inventorySurfaceOpen: @MainActor () -> Bool = { false }
    private var inventoryFrame: CGRect?
    var inventoryNeeded: Bool {
        if usesPositionCovers, settleNeedsFreshListing { return true }
        return inventorySurfaceOpen() || (lastPlan.hidden + lastPlan.alwaysHidden).contains {
            !MenuBarItemLister.isProtected($0)
        }
    }

    /// The seat: what the bar's room says the item's length should be.
    private(set) var seat = MenuBarSeat()

    /// Seams so a test can drive `reconcile` without a screen, an AX
    /// scan, or control items: the row, the items the list would
    /// report, the controls' live frames, the fit edge's first guess,
    /// and the Quartz-space frames a cover must never span.
    var boundaryScreen: @MainActor () -> NSScreen? = { nil }
    var screen: NSScreen? {
        (usesPositionCovers ? boundaryScreen() : nil) ?? MenuBarItemLister.managedScreen
    }
    lazy var rowRect: @MainActor () -> CGRect = { [unowned self] in
        if self.usesPositionCovers, let screen = self.boundaryScreen() {
            return MenuBarItemLister.menuBarRow(on: screen)
        }
        return MenuBarItemLister.menuBarRow()
    }
    lazy var allowsPositionCovers: @MainActor () -> Bool = { [unowned self] in
        self.boundaryScreen().map { $0.auxiliaryTopRightArea == nil } ?? false
    }
    var onPositionCoverRowChange: (@MainActor () -> Void)?
    private(set) var usesPositionCovers = false {
        didSet { if usesPositionCovers != oldValue { onPositionCoverRowChange?() } }
    }
    var boundaryFolded: Bool { usesPositionCovers || effectiveRevealedSections.contains(.hidden) }
    var listItems: @MainActor () -> [MenuBarItem] = { MenuBarItemLister.list() }
    /// An item macOS's own switch has taken off the bar (`MenuBarSwitches`).
    /// Its app may still report a place for it, and nothing here may measure
    /// or cover that place.
    var isSwitchedOff: @MainActor (MenuBarItem) -> Bool = { _ in false }
    /// Those items, as the last pass left them out.
    private(set) var switchedOffItems: [MenuBarItem] = []
    /// Whether the listing loop keeps `listItems` fresh and reconciles
    /// after each scan — true under Accessibility, where the list is
    /// the AX scan's cache. The 1 Hz pass stands down then unless a
    /// boundary is on the row (see `timerTick`).
    var listingIsScanned: @MainActor () -> Bool = { MenuBarItemLister.axTrusted() }
    var listingIsComplete: @MainActor () -> Bool = { true }
    /// Whether anybody can see the bar: the 1 Hz pass stands down while
    /// the displays sleep or the screen is locked.
    var barIsVisible: @MainActor () -> Bool = { MenuBarItemLister.barIsVisible }
    var controlFrames: @MainActor () -> MenuBarControlFrames = { MenuBarControlFrames() }
    /// The first guess at the fit edge — `fitInset` right of the notch
    /// on a notched display. nil means unknown: the controls stay
    /// collapsed.
    lazy var guessedFitEdge: @MainActor () -> CGFloat? = { [unowned self] in
        guard let screen = self.screen else { return nil }
        return self.baseFitEdge(on: screen.frame, notchRight: screen.auxiliaryTopRightArea?.minX)
    }
    var readMenuRight: @MainActor (CGRect?) -> CGFloat? = { row in
        if let row { return AppMenuExtent.shared.rightEdge(on: row) }
        return MenuBarItemLister.appMenuEdge
    }
    func menuRight(on row: CGRect) -> CGFloat? { readMenuRight(usesPositionCovers ? row : nil) }
    func baseFitEdge(on screen: CGRect, notchRight: CGFloat?) -> CGFloat {
        Self.baseFitEdge(screen: screen, notchRight: notchRight, menuRight: menuRight(on: rowRect()))
    }
    /// The screen, for the cover colour's context.
    lazy var edgeKey: @MainActor () -> String = { [unowned self] in
        guard let screen = self.screen else { return "none" }
        let display = self.usesPositionCovers ? ScreenBarGeometry.displayID(of: screen) : CGMainDisplayID()
        return "\(display):\(screen.frame)"
    }
    var protectedFrames: @MainActor () -> [CGRect] = { [] }
    /// On-row zones where an item is drawn but unreachable — the
    /// notch band, the stretch the front app's menus overdraw. Items
    /// there plan as hidden so the Item Bar can reach them.
    var obscuredFrames: @MainActor () -> [CGRect] = { [] }
    /// The listing's generation — bumped per completed AX scan — so a
    /// rule that reads item frames after a length write can wait for a
    /// listing taken after the bar reflowed.
    var listingGeneration: @MainActor () -> Int = { MenuBarItemLister.axGeneration }
    /// Whether the menu bar is on screen to be judged: false while a
    /// full-screen app hides it. A boundary found off the row then is the
    /// bar leaving, not a spacer that was too long, and nothing is learned
    /// from it.
    lazy var barShowing: @MainActor () -> Bool = { [unowned self] in
        guard let screen = self.screen else { return true }
        return screen.frame.maxY - screen.visibleFrame.maxY > 1
    }
    /// This process, so the icon's own items never count as overlapping it.
    var ourPID: pid_t = ProcessInfo.processInfo.processIdentifier
    var setControlLength: @MainActor (MenuBarItemSection, CGFloat) -> Void = { _, _ in }
    /// Sections that stand revealed whatever the gestures say — a
    /// standing "Show everything" folds the divider away so every item
    /// is drawn, the way out that always works.
    var forcedReveal: @MainActor () -> Set<MenuBarItemSection> = { [] }
    /// The longest spacer the system draws at all: past half the screen
    /// it drops the item instead of clamping it (measured by others on
    /// macOS 27 and consistent with a 3 000 pt item parking itself here).
    lazy var spacerCeiling: @MainActor () -> CGFloat = { [unowned self] in
        self.screen.map { Self.spacerCeiling(screenWidth: $0.frame.width) } ?? .infinity
    }
    var effectiveRevealedSections: Set<MenuBarItemSection> { revealed.union(lastForced) }
    /// Whether a ⌘-drag has the bar in motion, or just finished (see
    /// `MenuBarPointerGate`). While it does, `reconcile` writes nothing,
    /// learns nothing and plans nothing: macOS is reflowing the row under
    /// the person's hand, and every frame read now is mid-move. One
    /// reconcile runs once it lets go.
    var pointerHolds: @MainActor () -> Bool = { false }
    /// How often a held reconcile asks again.
    nonisolated static let pointerPoll: TimeInterval = 0.25
    /// How a held reconcile waits between asks; a test cranks its own
    /// clock here instead of sleeping.
    var pointerSleep: @MainActor (TimeInterval) async -> Void = { seconds in
        try? await Task.sleep(nanoseconds: UInt64(seconds * 1e9))
    }
    /// Test seam: suppress the cover panels entirely — a unit test
    /// must not draw over the real menu bar.
    var shuttersSuppressed = false

    private let hiddenShutter = MenuBarShutter()
    private let alwaysHiddenShutter = MenuBarShutter()
    private var timer: Timer?
    private var coverGeometryTask: Task<Void, Never>?
    private var observers: [NSObjectProtocol] = []
    private var distributedObservers: [NSObjectProtocol] = []
    private var settleTask: Task<Void, Never>?
    /// The one reconcile waiting for the pointer to let go of the bar.
    private(set) var pointerTask: Task<Void, Never>?
    /// Sections a reveal gesture has uncovered.
    private(set) var revealed: Set<MenuBarItemSection> = []
    /// What the plan treats as revealed: the gestures' and any section a
    /// standing overlay forces open.
    private var planRevealed: Set<MenuBarItemSection> { revealed.union(forcedReveal()) }
    /// The forced sections the last pass saw, so a change writes on the
    /// spot — the person is waiting on a Show everything.
    private var lastForced: Set<MenuBarItemSection> = []
    /// The Item Bar's own reveal signal: under `.bar` style the covers
    /// never drop, so `revealed` stays empty — the utility reports the
    /// bar's open state here so `coverShown` fires under both styles.
    private var barCoveringShown = false
    /// The last plan — the card's "N hidden · M always-hidden" row.
    private(set) var lastPlan = MenuBarHidePlan()
    /// The section membership the plan log last named.
    private var loggedSections: [MenuBarItemSection: Set<String>]?
    /// The lengths last handed to `setControlLength`.
    private(set) var assignedLengths: [MenuBarItemSection: CGFloat] = [:]
    private var writtenHiddenRevealed: Bool?
    /// Whether a reveal is on the bar: one nobody asked for by hand waits
    /// for the bar to hold still first.
    var revealLanded: Bool { !revealed.contains(.hidden) || writtenHiddenRevealed == true }
    /// The listing generation at the last length write — frames from
    /// that generation predate the reflow the write caused.
    private var lengthWrittenAtGeneration = -1
    private var controlWriteRevision = 0
    private var controlListingRevision = 0
    private struct CoverSeat: Equatable {
        let row: CGRect
        let frame: CGRect?
    }
    private var coverSeat: CoverSeat?
    private var lastControlRefreshAttempt: Int?
    var hasFreshControlListing: Bool {
        listingIsComplete() && (!listingIsScanned() || controlListingRevision == controlWriteRevision)
    }
    /// When the last length went out.
    private var lastWriteAt: MenuBarElapsed?
    /// A person's own reveal or hide writes on this very pass; so does a
    /// Show everything that takes hold.
    private var writeAtOnce = false
    /// The wall clock: only for what is shown or logged (a colour sample's
    /// date). Every decision runs on `elapsedNow()`; a test that sets no
    /// `elapsedSource` cranks this and the elapsed clock follows it.
    var now: @MainActor () -> Date = { Date() } {
        didSet { wallInjected = true }
    }
    private var wallInjected = false
    /// The icon's nearest neighbours on the right and how far off they
    /// stand: where the icon would end while macOS has it parked.
    private var neighbors: [(id: String, offset: CGFloat)] = []
    /// The system item that keeps the spacer folded, for the card.
    private(set) var systemItemLeftName: String?
    /// System items that have been drawn on this bar.
    private var systemItemsSeen: Set<String> = []
    /// Since when the icon has been off the bar.
    private var missingSince: MenuBarElapsed?
    /// Room this screen keeps past the first guess: added when a length
    /// that should have fitted, on a bar that held still, parked the icon.
    private(set) var extraInset: CGFloat = 0
    /// The seat span a write has put in motion, until a listing taken
    /// after it lands: no cover is painted in it meanwhile.
    private var pendingSeatSpan: CGRect?
    /// What ends the span: AppKit's frame at the moment the span began (any
    /// other frame means AppKit applied a write), and the written width
    /// when the hider wrote it (the frame must show that width).
    private var pendingSpanFrame: CGRect?
    private var pendingSpanWidth: CGFloat?
    /// G3: from our own capture's start until the bar has been still
    /// after it, nothing is learned, judged, written or repainted.
    private var captureQuietUntil: MenuBarElapsed?
    nonisolated static let captureSettle: TimeInterval = 3
    private var captureTimes: [MenuBarElapsed] = []
    /// The one clock every timestamp and every wait in the hider runs on:
    /// monotonic in production (`elapsedSource`, the system's uptime, set
    /// by `start`), so a wall clock jumped forward or back moves no wait,
    /// quota, lease or timer. A test that cranks `now()` and sets no
    /// source gets elapsed time derived from its wall clock, which never
    /// runs backwards and believes no jump past `MenuBarElapsedClock.maxStep`.
    /// A new source continues the same timeline.
    var elapsedSource: (@MainActor () -> TimeInterval)? {
        didSet { elapsedClock.rebase() }
    }
    private var elapsedClock = MenuBarElapsedClock()
    /// A colour context the hourly quota refused: only an event, never the
    /// timer, may capture it later.
    private var parkedContext: String?
    /// Whether the pass under way came from the 1 Hz tick.
    private var passFromTimer = false
    nonisolated static let capturesPerHour = 4
    /// G5: whether macOS shows its screen-recording indicator — the
    /// `StatusIndicator` windows WindowServer puts at the top right while
    /// any app captures. nil where it cannot be read (tests): then
    /// nothing is learned about the screen.
    var recordingIndicatorShown: @MainActor () -> Bool? = {
        WindowPresenter.suppressesDesktop ? nil : MenuBarItemHider.statusIndicatorOnScreen()
    }
    /// Where a spacer's left edge may land and still be drawn.
    var fitEdge: CGFloat? { seat.current?.edge ?? guessedFitEdge().map { $0 + extraInset } }
    var fitEdgeLearned: Bool { extraInset > 0 }

    /// What the bar needs after something re-formed it (wake, displays,
    /// session, Space): a quiet spell, a clean re-measure, and one re-seat
    /// if the icon is still wrong. See `MenuBarWakeRecovery`.
    private(set) var wake = MenuBarWakeRecovery() {
        didSet {
            if wake.verdict != oldValue.verdict {
                Self.log.notice("divider check: \(String(describing: self.wake.verdict), privacy: .public)")
                onWakeVerdictChange?()
            }
        }
    }
    var onWakeVerdictChange: (@MainActor () -> Void)?
    private(set) var wakeTask: Task<Void, Never>?
    private var wakeGenerationFloor = -1
    private var wakePassFloor = -1
    var wakeSleep: @MainActor (TimeInterval) async -> Void = { seconds in
        try? await Task.sleep(nanoseconds: UInt64(seconds * 1e9))
    }
    /// Reconcile passes, the clock of "fresh looks" where no scan runs.
    private var passes = 0
    private var lengthWrittenAtPass = -1
    /// Passes in a row that found the icon not the width that was written,
    /// outside any episode, and since when.
    private var standingStrikes = 0
    private var standingSince: TimeInterval?
    /// How long the width must have been wrong, over at least three
    /// passes, before a check opens: a reflow settles inside a second.
    nonisolated static let standingHold: TimeInterval = 4
    /// One self-opened check per real event: a width that never matches
    /// (a system clamp) is reported, not chased.
    private var selfCheckSpent = false
    private var desiredFaceWidth: CGFloat?

    func glyphWidthChanged(to width: CGFloat) {
        guard width != desiredFaceWidth else { return }
        desiredFaceWidth = width
        scheduleSettle()
    }

    // What `start` listens to and asks. A test hands its own, so a started
    // hider hears no real notice and reads no real bar.
    var workspaceNotices: NotificationCenter = NSWorkspace.shared.notificationCenter
    var lockNotices: NotificationCenter = DistributedNotificationCenter.default()
    var appMenus = AppMenuExtent.shared
    var scanListing: @MainActor () async -> [MenuBarItem] = { await MenuBarItemLister.refreshAXItems() }
    /// Asks the apps that just launched, and says how long until the next look.
    var askLaunched: @MainActor () async -> TimeInterval = {
        await MenuBarItemLister.askLaunched()
        return MenuBarItemLister.nextLaunchLook()
    }
    var notePresence: @MainActor (DockTickPark.Event) -> Void = { MenuBarItemLister.notePresence($0) }
    var forgetGeometry: @MainActor () -> Void = { MenuBarItemLister.invalidateGeometry() }
    var runTimer: @MainActor (Timer) -> Void = { RunLoop.main.add($0, forMode: .common) }
    /// Every display's menu bar row.
    var menuBarRows: @MainActor () -> [CGRect] = { MenuBarItemLister.menuBarRows() }

    /// The AX listing's refresh cadence driver.
    private var listingTask: Task<Void, Never>?
    private var launchTask: Task<Void, Never>?
    let listingWait = MenuBarListingWait()
    private let launchWait = MenuBarListingWait()
    private let inventoryObserver = MenuBarInventoryObserver()
    private var displayChangeWork: DispatchWorkItem?
    private var displayLayout: MenuBarDisplayLayout?
    var readDisplayLayout: @MainActor () -> MenuBarDisplayLayout = { .current() }
    var onDisplayChange: (@MainActor () -> Void)?
    var scheduleDisplayChange: (TimeInterval, DispatchWorkItem) -> Void = { delay, work in
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    func displaysChanged() {
        displayChangeWork?.cancel()
        displayChangeWork = nil
        guard readDisplayLayout() != displayLayout else { return }
        invalidatePositionCovers()
        let work = DispatchWorkItem { [weak self] in
            guard let self else { return }
            self.displayChangeWork = nil
            let layout = self.readDisplayLayout()
            guard layout != self.displayLayout else { return }
            self.displayLayout = layout
            self.forgetGeometry()
            self.seat.forget()
            self.extraInset = 0
            self.systemItemsSeen = []
            self.systemItemLeftName = nil
            self.noteBarReformed("the displays changed")
            self.onDisplayChange?()
            self.reconcile()
        }
        displayChangeWork = work
        scheduleDisplayChange(0.35, work)
    }
    /// A listing newer than the last move is still wanted: the listing loop
    /// keeps its quick pace until one lands.
    private(set) var settleNeedsFreshListing = false
    var settleSleep: @MainActor (TimeInterval) async -> Void = { seconds in
        try? await Task.sleep(nanoseconds: UInt64(seconds * 1e9))
    }
    var refreshListingAfterReflow: @MainActor () async -> Bool = {
        await MenuBarItemLister.freshAXItems() != nil
    }
    /// The `RunningApps` listener that tells the listing about launches
    /// and quits.
    private var runningAppsListener: Int?
    /// The first guess at how far right of the notch's edge a spacer's
    /// left edge may land and still be drawn: the room macOS keeps for
    /// its own « plus its gaps. Measured on a notched MacBook Pro
    /// (2026-09-15): 54 pt held, 46 pt overflowed. A screen that needs
    /// more learns it (`extraInset`).
    nonisolated static let fitInset: CGFloat = 54
    /// The beat after a length change before the plan is re-read —
    /// the bar reflows asynchronously.
    nonisolated static let settleDelay: TimeInterval = 0.35
    var isRunning: Bool { started }
    private var started = false
    /// The 1 Hz tick stands down at rest when nothing is hidden and no
    /// surface is open; the next reconcile from any source resumes it.
    private(set) var timerSuspended = false

    /// Starts the reconcile cadence and the AX refresh loop. Safe to
    /// call twice.
    func start() {
        guard !started else { return }
        started = true
        if elapsedSource == nil, !wallInjected {
            elapsedSource = { ProcessInfo.processInfo.systemUptime }
        }
        displayLayout = readDisplayLayout()
        noteBarReformed("the divider started")
        startTimer()
        observers.append(NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.displaysChanged()
            }
        })
        MenuBarItemLister.resetPresence()
        for name in [NSWorkspace.willSleepNotification,
                     NSWorkspace.didWakeNotification,
                     NSWorkspace.screensDidSleepNotification,
                     NSWorkspace.screensDidWakeNotification,
                     NSWorkspace.sessionDidResignActiveNotification,
                     NSWorkspace.sessionDidBecomeActiveNotification,
                     NSWorkspace.activeSpaceDidChangeNotification] {
            let presence = Self.presenceEvent(for: name)
            let reforms = Self.reformsBar(name)
            observers.append(workspaceNotices.addObserver(
                forName: name, object: nil, queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    // A Space change moves no item: no cached geometry is
                    // dropped, no AX rescan forced. It only quiets the
                    // spacer while the bar changes hands.
                    if name == NSWorkspace.activeSpaceDidChangeNotification {
                        self?.noteBarReformed("the Space changed", light: true)
                        self?.scheduleSettle()
                        return
                    }
                    self?.forgetGeometry()
                    if let presence { self?.notePresence(presence) }
                    if reforms == true {
                        self?.noteBarReformed(name.rawValue)
                    } else if reforms == false {
                        self?.noteBarDark()
                    }
                    self?.scheduleSettle()
                }
            })
        }
        // A locked screen shows no bar either; the lock notices come on
        // the distributed center.
        let lockEvents: [(Notification.Name, DockTickPark.Event)] = [
            (DockTickPark.lockedNotification, .locked),
            (DockTickPark.unlockedNotification, .unlocked),
        ]
        for (name, presence) in lockEvents {
            distributedObservers.append(lockNotices.addObserver(
                forName: name, object: nil, queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    self?.notePresence(presence)
                    if presence == .unlocked { self?.noteBarReformed("the screen unlocked") }
                    if presence == .locked { self?.noteBarDark() }
                    self?.scheduleSettle()
                }
            })
        }
        appMenus.start(.divider)
        // A launch or a quit can change who owns items. The launched app
        // alone is asked, a few times, for the extra that draws late; the
        // running-app index hears helpers and agents the launch
        // notification skips.
        let launchWait = self.launchWait
        runningAppsListener = RunningApps.shared.addListener { change in
            MenuBarItemLister.noteLaunch(change.launched)
            MenuBarItemLister.noteQuit(pids: change.quit.map(\.pid))
            if !change.launched.isEmpty { launchWait.signal() }
        }
        let askLaunched = self.askLaunched
        launchTask = Task {
            while !Task.isCancelled {
                await launchWait.wait(askLaunched())
            }
        }
        // Menus that do not reach the items move none of them: the last
        // listing stands, and only the room is worked out again.
        observers.append(NotificationCenter.default.addObserver(
            forName: MenuBarItemLister.menusMoved, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.reconcile() }
        })
        // The listing refreshes off-actor; each completed scan is a
        // reconcile. Skipped entirely without Accessibility — the
        // scan would only collect errors — and while nobody can see the
        // bar (displays asleep, screen locked): the answers would go to
        // an empty room, and a closed-lid Mac kept awake for its agents
        // would ask every menu extra's app twice a second all night.
        // A bar that sits still is not asked (`MenuBarListingPace`);
        // anything that can move it ends the wait
        // (`MenuBarItemLister.barActivity`).
        observers.append(listingWait.observeActivity(MenuBarItemLister.activityChanged))
        let listingWait = self.listingWait
        listingTask = Task { [weak self] in
            let loop = MenuBarListingLoop(
                visible: { self?.barIsVisible() ?? false },
                trusted: { self?.listingIsScanned() ?? false },
                scan: { await self?.scanListing() ?? [] },
                activity: { MenuBarItemLister.barActivity },
                afterScan: { self?.inventoryDidRefresh() },
                sleep: { seconds in await listingWait.wait(seconds) },
                complete: { self?.listingIsComplete() == true && self?.settleNeedsFreshListing != true },
                needsFallbackScan: { self?.inventoryNeeded ?? false })
            await loop.run()
        }
        reconcile()
    }

    func inventoryDidRefresh() {
        inventoryFrame = controlFrames().hidden
        onInventoryUpdate?()
        let previousTargets = lastPlan.coverTargets
        reconcile()
        // A changed plan already registered these sources during reconcile.
        if previousTargets == lastPlan.coverTargets { watchInventoryGeometry() }
    }

    private func watchInventoryGeometry() {
        inventoryObserver.watch(MenuBarItemLister.inventoryWatches.filter { $0.key != ourPID },
                                coverTargets: lastPlan.coverTargets)
    }

    /// The 1 Hz pass, for what the listing loop cannot see. A boundary on
    /// the row is the divider's: the host item's frame drifts as the bar
    /// reflows and is read live each pass. Without Accessibility there is
    /// no loop and the window list is read per pass. Otherwise — with no
    /// boundary on the row and the grant — the pass would re-plan the
    /// same cached listing the loop reconciled after its last scan and run
    /// the whole `onPlan` pipeline for nothing, two passes in three.
    /// Reveals, hides, settles and screen changes still reconcile on their
    /// own.
    /// The presence fact a workspace notice carries, if it carries one.
    nonisolated static func presenceEvent(for name: Notification.Name) -> DockTickPark.Event? {
        switch name {
        case NSWorkspace.screensDidSleepNotification: return .displaysSlept
        case NSWorkspace.screensDidWakeNotification: return .displaysWoke
        case NSWorkspace.sessionDidResignActiveNotification: return .sessionLeft
        case NSWorkspace.sessionDidBecomeActiveNotification: return .sessionReturned
        default: return nil
        }
    }

    /// Whether a workspace notice re-forms the bar (true: the Mac, its
    /// displays or the session came back, or the Space changed), takes it
    /// away (false: asleep, locked, switched out) or neither (nil).
    nonisolated static func reformsBar(_ name: Notification.Name) -> Bool? {
        switch name {
        case NSWorkspace.didWakeNotification, NSWorkspace.screensDidWakeNotification,
             NSWorkspace.sessionDidBecomeActiveNotification, NSWorkspace.activeSpaceDidChangeNotification:
            return true
        case NSWorkspace.willSleepNotification, NSWorkspace.screensDidSleepNotification,
             NSWorkspace.sessionDidResignActiveNotification:
            return false
        default:
            return nil
        }
    }

    func timerTick() {
        guard barIsVisible() else { return }
        observePositionCoverSeat()
        let controls = controlFrames()
        let frame = controls.hidden
        if listingIsScanned() {
            checkCoverGeometry()
            guard controls.hasHost else { return }
            if !settleNeedsFreshListing, let frame, let inventoryFrame,
               abs(frame.maxX - inventoryFrame.maxX) > 2
                || frame.intersects(rowRect()) != inventoryFrame.intersects(rowRect()) {
                self.inventoryFrame = frame
                MenuBarItemLister.noteBarActivity()
            }
            // At rest under Accessibility the listing loop reconciles after
            // every scan that sees a change. A pass with nothing pending would
            // re-plan the same listing and run the whole `onPlan` pipeline
            // for nothing, 60 times a minute.
            if quietAtRest(controls: controls) {
                suspendTimerIfIdle(controls: controls)
                return
            }
        }
        tickFrame = frame
        passFromTimer = true
        reconcile()
        passFromTimer = false
    }

    /// For items that move without a word: some apps refuse the moved and
    /// resized notices the listing watches.
    nonisolated static let coverCheckInterval: TimeInterval = 5
    /// While the spacer is short, an icon macOS puts back stands in sight.
    nonisolated static let shortSpacerCheckInterval: TimeInterval = 2
    private var coverCheckedAt: MenuBarElapsed?
    /// The system's own item nearest the icon, beside a spacer held short.
    private var shortSpacerMark: MenuBarItem?
    /// Whether it still stands where it was listed.
    var systemItemMoved: @MainActor (MenuBarItem) async -> Bool = { item in
        guard let source = MenuBarItemLister.inventoryWatches[item.ownerPID],
              source.children.indices.contains(item.extrasIndex) else { return false }
        let frame = MenuBarAX.CoveredFrame(element: source.children[item.extrasIndex], bounds: item.bounds)
        return await Task.detached(priority: .utility) {
            MenuBarAX.coverGeometryChanged([frame], goneCounts: true)
        }.value
    }

    /// What stands between the hidden icons and a spacer that is too short
    /// to keep them out: macOS's «, or a notice. When macOS puts a hidden
    /// icon back it says nothing, but it moves this one to make the place.
    nonisolated static func shortSpacerMark(items: [MenuBarItem], plan: MenuBarHidePlan, row: CGRect,
                                            control: CGRect?) -> MenuBarItem? {
        guard plan.spacerShortBy >= spacerShortSlack, let control else { return nil }
        return items.filter {
            ($0.isNativeOverflowControl || $0.isLiveActivity) && $0.bounds.intersects(row)
                && $0.bounds.maxX <= control.minX + MenuBarSeat.slack
        }.max { $0.bounds.minX < $1.bounds.minX }
    }

    private func checkShortSpacer() {
        guard started, coverGeometryTask == nil, let mark = shortSpacerMark, !captureLeaseHeld() else { return }
        let time = elapsedNow()
        guard coverCheckedAt.map({ time - $0 >= Self.shortSpacerCheckInterval }) ?? true else { return }
        coverCheckedAt = time
        let generation = listingGeneration()
        let moved = systemItemMoved
        coverGeometryTask = Task { [weak self] in
            let changed = await moved(mark)
            guard let self, !Task.isCancelled else { return }
            self.coverGeometryTask = nil
            if changed, self.listingGeneration() == generation { self.listingWait.activityChanged() }
        }
    }

    private func checkCoverGeometry() {
        let targets = lastPlan.coverTargets
        guard shortSpacerMark == nil else { return checkShortSpacer() }
        guard started, coverGeometryTask == nil, !targets.isEmpty,
              !standingCovers.isEmpty, !captureLeaseHeld() else { return }
        let time = elapsedNow()
        guard coverCheckedAt.map({ time - $0 >= Self.coverCheckInterval }) ?? true else { return }
        coverCheckedAt = time
        let watches = MenuBarItemLister.inventoryWatches
        let items = lastPlan.hidden + lastPlan.alwaysHidden + lastPlan.shown
        let frames = items.compactMap { item -> MenuBarAX.CoveredFrame? in
            guard targets[item.ownerPID]?.contains(item.extrasIndex) == true,
                  let source = watches[item.ownerPID],
                  source.children.indices.contains(item.extrasIndex) else { return nil }
            return MenuBarAX.CoveredFrame(element: source.children[item.extrasIndex], bounds: item.bounds)
        }
        // The bar packs from the right, so anything that changes under or
        // beside a cover moves the leftmost one: that one read answers.
        guard let first = frames.min(by: { $0.bounds.minX < $1.bounds.minX }) else { return }
        let generation = listingGeneration()
        coverGeometryTask = Task { [weak self] in
            let changed = await Task.detached(priority: .utility) { MenuBarAX.coverGeometryChanged([first]) }.value
            guard let self, !Task.isCancelled else { return }
            self.coverGeometryTask = nil
            if changed, self.listingGeneration() == generation, self.lastPlan.coverTargets == targets {
                if self.usesPositionCovers {
                    self.invalidatePositionCovers()
                    self.scheduleSettle(refreshListing: true)
                }
                self.listingWait.activityChanged()
            }
        }
    }

    /// Our own frame at the last tick that reconciled.
    private var tickFrame: CGRect?
    /// The colour context the standing covers were painted in.
    private var lastPaintedContext = ""

    /// Nothing can change without the bar telling us: the same frame as
    /// the last tick, a seat that has settled with no longer length due,
    /// no check open, no cover waiting for its colour, nothing revealed.
    private func quietAtRest(controls: MenuBarControlFrames) -> Bool {
        guard let frame = controls.hidden, let last = tickFrame,
              abs(frame.maxX - last.maxX) <= 0.5, abs(frame.width - last.width) <= 0.5,
              abs(frame.minY - last.minY) <= 0.5 else { return false }
        // Split for the CI compiler's type checker (Swift 6.3.3).
        let settled = seat.still && missingSince == nil && revealed.isEmpty && !wake.isOpen
        let refreshingCovers = usesPositionCovers && settleNeedsFreshListing
        let nothingRunning = settleTask == nil && pointerTask == nil && !captureLeaseHeld() && !refreshingCovers
        let written = assignedLengths[.hidden] ?? 0
        let lengthDue = seat.worthWriting(seatLength(controls), over: written, face: faceWidth(controls),
                                          missing: false, at: elapsedNow())
        // A colour context that changed under standing covers (appearance,
        // Reduce Transparency) needs a pass even at a quiet bar.
        let colourCurrent = standingCovers.isEmpty || blendContext() == lastPaintedContext
        return settled && nothingRunning && pendingSeatSpan == nil && !lengthDue && colourCurrent
    }

    /// Stops reconciling, collapses the spacers, lifts the covers and
    /// cancels the refresh loop.
    func stop() {
        let wasRunning = isRunning
        started = false
        timerSuspended = false
        timer?.invalidate()
        timer = nil
        listingTask?.cancel()
        listingTask = nil
        coverGeometryTask?.cancel()
        coverGeometryTask = nil
        listingWait.signal()
        launchTask?.cancel()
        launchWait.signal()
        inventoryObserver.stop()
        if wasRunning { appMenus.stop(.divider) }
        inventoryFrame = nil
        displayChangeWork?.cancel()
        displayChangeWork = nil
        settleTask?.cancel()
        settleTask = nil
        wakeTask?.cancel()
        wakeTask = nil
        wake = MenuBarWakeRecovery()
        standingStrikes = 0
        standingSince = nil
        pointerTask?.cancel()
        pointerTask = nil
        if let runningAppsListener { RunningApps.shared.removeListener(runningAppsListener) }
        runningAppsListener = nil
        for observer in observers {
            NotificationCenter.default.removeObserver(observer)
            workspaceNotices.removeObserver(observer)
        }
        observers = []
        for observer in distributedObservers {
            lockNotices.removeObserver(observer)
        }
        distributedObservers = []
        restoreAll()
        // Restoring the spacer can arm a settle; stopping must retire it too.
        settleTask?.cancel()
        settleTask = nil
        settleNeedsFreshListing = false
    }

    isolated deinit {
        if isRunning { appMenus.stop(.divider) }
        timer?.invalidate()
        listingTask?.cancel()
        coverGeometryTask?.cancel()
        listingWait.signal()
        launchTask?.cancel()
        launchWait.signal()
        inventoryObserver.stop()
        displayChangeWork?.cancel()
        settleTask?.cancel()
        wakeTask?.cancel()
        pointerTask?.cancel()
        if let runningAppsListener { RunningApps.shared.removeListener(runningAppsListener) }
        for observer in observers {
            NotificationCenter.default.removeObserver(observer)
            workspaceNotices.removeObserver(observer)
        }
        for observer in distributedObservers {
            lockNotices.removeObserver(observer)
        }
    }

    /// Every spacer collapsed and every cover down: hidden runs come
    /// back, reveals forgotten.
    func restoreAll() {
        revealed = []
        lastForced = []
        barCoveringShown = false
        orderOutCovers()
        assign(desiredFaceWidth ?? controlFrames().hiddenGlyph)
        usesPositionCovers = false
        lastPlan = MenuBarHidePlan()
        loggedSections = nil
        onPlan?(lastPlan)
    }

    /// The controls were torn down and reinstalled (a host arrived):
    /// the lengths handed to the old items mean nothing to the new ones.
    func controlsReinstalled() {
        assignedLengths = [:]
        usesPositionCovers = false
        desiredFaceWidth = nil
        writtenHiddenRevealed = nil
        lastWriteAt = nil
        missingSince = nil
        noteBarReformed("the divider host changed")
        scheduleSettle()
    }

    func prepareBoundary() {
        guard assignedLengths[.hidden] == nil, allowsPositionCovers(), listingIsComplete() else { return }
        let items = listItems()
        let edge = Self.liveFitEdge(base: guessedFitEdge(), items: items, row: rowRect())
        if positionCoverProposal(controls: controlFrames(), items: items, edge: edge)?.covers == true,
           recordingIndicatorShown() != true {
            usesPositionCovers = true
        }
    }

    private func positionCoverProposal(controls: MenuBarControlFrames, items: [MenuBarItem], edge: CGFloat?)
        -> (covers: Bool, nativeLength: CGFloat?)? {
        let allowed = allowsPositionCovers()
        guard controls.hasHost, let frame = controls.hidden, allowed || usesPositionCovers else { return nil }
        let host = boundaryScreen()
        let native = nativeSpan(frame: frame, glyph: controls.hiddenGlyph, items: items, edge: edge,
                                hasHostScreen: host != nil)
        let nativeLength = native.map { min($0.needed, $0.ceiling).rounded(.down) }
        guard allowed else { return (false, nativeLength) }
        let row = host.map { MenuBarItemLister.menuBarRow(on: $0) } ?? rowRect()
        guard !Self.dividerMissing(controls: controls, row: row, items: items) else { return nil }
        if usesPositionCovers, let length = assignedLengths[.hidden],
           !Self.spanLanded(frame: frame, startFrame: nil, width: length) { return nil }
        // The covers hide the same items at the shorter length: a spacer
        // comes back only after a calm spell.
        if usesPositionCovers, let lastWriteAt, elapsedNow() - lastWriteAt < MenuBarSeat.memory {
            return (true, nativeLength)
        }
        if let native, native.needed <= native.ceiling { return (false, nativeLength) }
        guard let host else { return native.map { _ in (true, nativeLength) } }
        let base = Self.baseFitEdge(screen: row, notchRight: nil, menuRight: readMenuRight(row))
        let localEdge = base + Self.pillReservation(items: items, row: row)
        let needed = Self.spacerLength(controlFrame: frame, fitEdge: localEdge, glyph: controls.hiddenGlyph)
        return (needed > Self.spacerCeiling(screenWidth: host.frame.width), nativeLength)
    }

    private func nativeSpan(frame: CGRect, glyph: CGFloat, items: [MenuBarItem], edge: CGFloat?,
                            hasHostScreen: Bool)
        -> (needed: CGFloat, ceiling: CGFloat)? {
        if !usesPositionCovers || !hasHostScreen {
            guard frame.intersects(rowRect()), let edge else { return nil }
            let needed = Self.spacerLength(controlFrame: frame, fitEdge: edge, glyph: glyph)
            return (needed, spacerCeiling())
        }
        let row = MenuBarItemLister.menuBarRow()
        guard frame.intersects(row), let screen = MenuBarItemLister.managedScreen else { return nil }
        let notch = screen.auxiliaryTopRightArea?.minX
        let base = Self.baseFitEdge(screen: screen.frame, notchRight: notch, menuRight: readMenuRight(nil))
        let edge = base + Self.pillReservation(items: items, row: row)
        let needed = Self.spacerLength(controlFrame: frame, fitEdge: edge, glyph: glyph)
        return (needed, Self.spacerCeiling(screenWidth: screen.frame.width))
    }


    /// A gesture asks for these sections back for a while; `hide`
    /// pushes them off again.
    /// Who asked for a reveal or a hide. A person's own gesture — a click,
    /// a key, a hover on the stretch — is written at once; a rule, a scene,
    /// a timed rehide or show-for-updates waits for the bar to hold still
    /// like any other change.
    enum Actor: Sendable { case person, automatic }

    func reveal(_ sections: Set<MenuBarItemSection>, by actor: Actor = .person) {
        if actor == .person { writeAtOnce = true }
        revealed.formUnion(sections)
        MenuBarItemLister.noteBarActivity()
        reconcile()
        scheduleSettle()
    }

    /// A rehide: a person's, or the rehide timer's landing.
    func hide(by actor: Actor = .person) {
        guard !revealed.isEmpty else { return }
        if actor == .person { writeAtOnce = true }
        revealed = []
        MenuBarItemLister.noteBarActivity()
        reconcile()
        scheduleSettle()
    }

    /// The Item Bar opened or closed — the `.bar`-style half of the
    /// Golden Gate swap. The flag lives in settings; this is only the
    /// "a reveal surface is up" bit, so a mid-session toggle of the
    /// setting takes effect on the next reconcile either way.
    func setBarCoveringShown(_ covering: Bool) {
        guard barCoveringShown != covering else { return }
        barCoveringShown = covering
        MenuBarItemLister.noteBarActivity()
        reconcile()
    }

    /// One more reconcile after the bar has had a beat to reflow.
    func scheduleSettle(refreshListing: Bool = false) {
        if refreshListing, usesPositionCovers, !settleNeedsFreshListing {
            listingWait.activityChanged()
        }
        settleNeedsFreshListing = settleNeedsFreshListing || refreshListing
        settleTask?.cancel()
        let sleep = settleSleep
        settleTask = Task { [weak self] in
            await sleep(Self.settleDelay)
            guard !Task.isCancelled, let self else { return }
            if self.settleNeedsFreshListing, self.barIsVisible(), self.barShowing(), self.listingIsScanned() {
                if self.usesPositionCovers,
                   self.pointerHolds() || self.displayChangeWork != nil || self.wake.isQuiet(now: self.wakeClock) {
                    self.settleTask = nil
                    return
                }
                let revision = self.controlWriteRevision
                let seat = self.usesPositionCovers ? self.currentCoverSeat() : nil
                self.lastControlRefreshAttempt = self.listingGeneration()
                let refreshed = await self.refreshListingAfterReflow()
                guard !Task.isCancelled else { return }
                if refreshed, revision == self.controlWriteRevision,
                   seat == nil || seat == self.currentCoverSeat() {
                    self.controlListingRevision = revision
                    self.settleNeedsFreshListing = false
                }
            } else if !self.listingIsScanned() {
                self.settleNeedsFreshListing = false
            }
            self.settleTask = nil
            self.reconcile()
        }
    }

    /// A reconcile asked for while the pointer holds the bar still is
    /// not run: one task waits for the gate to let go and runs a single
    /// reconcile then, however many were asked for in between.
    private func deferForPointer() -> Bool {
        guard pointerHolds() else { return false }
        guard pointerTask == nil else { return true }
        invalidatePositionCovers()
        missingSince = nil
        pointerTask = Task { [weak self] in
            var polls = 0
            while let self, !Task.isCancelled, self.pointerHolds(), polls < 400 {
                await self.pointerSleep(Self.pointerPoll)
                polls += 1
            }
            guard let self, !Task.isCancelled else { return }
            self.pointerTask = nil
            Self.log.notice("drag: the bar is still again — reading it once")
            // A reveal or hide asked for meanwhile still stands
            // (`writeAtOnce`): this one pass takes it.
            self.reconcile()
        }
        return true
    }

    /// Recompute the plan, the spacer lengths and the covers.
    func reconcile() {
        if timerSuspended, started { startTimer() }
        observePositionCoverSeat()
        if deferForPointer() { return }
        if settleNeedsFreshListing, settleTask == nil, barIsVisible(), barShowing(), listingIsScanned(),
           lastControlRefreshAttempt != listingGeneration() {
            scheduleSettle(refreshListing: true)
        }
        let forced = forcedReveal()
        if forced != lastForced {
            // The person is waiting on a Show everything; its end waits for
            // the bar like any other change.
            if forced.contains(.hidden) { writeAtOnce = true }
            lastForced = forced
        }
        let row = rowRect()
        let controls = controlFrames()
        guard listingIsComplete() else {
            expireWakeCheck()
            if usesPositionCovers || !captureLeaseHeld() { orderOutCovers() }
            // Without a listing AppKit's frame can still read the old seat
            // although macOS parked it: a length the notch and the menus
            // alone leave no room for counts as off the bar too.
            let onRow = controls.hidden.map { $0.intersects(row) } ?? false
            let fits = (controls.hidden?.maxX ?? 0) - (assignedLengths[.hidden] ?? 0)
                >= (guessedFitEdge() ?? -.infinity) - MenuBarSeat.margin
            settleSeat(controls: controls, row: row, items: nil, missing: !onRow || !fits)
            return
        }
        let listed = listItems()
        switchedOffItems = listed.filter(isSwitchedOff)
        let items = switchedOffItems.isEmpty ? listed : listed.filter { !isSwitchedOff($0) }
        // A listing taken after the last write: the seat it put in motion
        // has landed, and the plan's frames know where.
        // G4: only a frame that shows the written width (and, under
        // Accessibility, a listing taken after the write) ends the span;
        // stale frames keep every cover clipped out of it.
        if pendingSeatSpan != nil, let frame = controls.hidden,
           Self.spanLanded(frame: frame, startFrame: pendingSpanFrame, width: pendingSpanWidth),
           !listingIsScanned() || hasFreshControlListing {
            pendingSeatSpan = nil
            pendingSpanFrame = nil
            pendingSpanWidth = nil
        }
        passes += 1
        let clock = wakeClock
        // The bar just re-formed (wake, displays, session, Space): leave
        // it alone until it has settled, learn nothing from frames read
        // mid-move, and read clean afterwards.
        let remeasure = wake.takeRemeasure(now: clock)
        if remeasure {
            seat.unsettle(at: elapsedNow())
            Self.log.notice("bar: settled after a change — measuring it again")
        }
        let settling = wake.isQuiet(now: clock)
        let showing = barShowing()
        let missing = Self.dividerMissing(controls: controls, row: row, items: items)
        let canJudge = !settling && showing && barIsVisible()
        let naturalEdge = guessedFitEdge().map { $0 + Self.pillReservation(items: items, row: row) }
        // While our own capture runs and just after, nothing is judged or
        // written, and the covers stay.
        let quiet = captureLeaseHeld()
        let open = planRevealed
        let proposal = canJudge && !quiet && !open.contains(.hidden) && recordingIndicatorShown() != true
            ? positionCoverProposal(controls: controls, items: items, edge: naturalEdge.map { $0 + extraInset }) : nil
        let inPlace = usesPositionCovers
        settleSeat(controls: controls, row: row, items: items, missing: missing, proposal: proposal)
        let changingMode = proposal.map { $0.covers != usesPositionCovers } == true
        let edge = fitEdge
        let length = seatLength(controls)
        let foldedDrawn = inPlace && !missing && canJudge && hasFreshControlListing
            && pendingSeatSpan == nil && displayChangeWork == nil
            && controls.hidden.map { Self.spanLanded(frame: $0, startFrame: nil, width: length) } == true
        let coverShown = settings().hideShownWhileRevealing
            && (revealed.contains(.hidden) || barCoveringShown)
        let otherRows = menuBarRows().filter { $0 != row }
        var plan = Self.plan(items: items,
                             sections: settings().sections, row: row,
                             otherRows: otherRows,
                             controls: controls, fitEdge: edge,
                             // Coverage measures from the natural edge: a
                             // spacer held short leaves items drawn, and
                             // they are covered.
                             coverageEdge: naturalEdge,
                             revealed: open,
                             caps: MenuBarSpacerCaps(hidden: assignedLengths[.hidden] ?? length),
                             protectedFrames: protectedFrames(),
                             obscuredFrames: obscuredFrames(),
                             coverShown: coverShown,
                             coverInPlace: foldedDrawn,
                             axCoverBleed: listingIsScanned() ? Self.axCoverBleed : 0)
        if changingMode, !inPlace {
            // Leave the items visible while the fold waits for agreement.
            // A short-spacer cover here could start a capture and delay it.
            plan = Self.unzonedPlan(items: items, rows: [row] + otherRows)
            plan.positionHidingUnavailable = controls.hasHost
        } else if inPlace {
            if !foldedDrawn || plan.positionHidingUnavailable {
                plan = Self.unzonedPlan(items: items, rows: [row] + otherRows)
                plan.positionHidingUnavailable = controls.hasHost && !open.contains(.hidden)
            }
            plan.spacerShortBy = 0
        }
        plan.hiddenControlLength = controls.hasHost ? length : nil
        let coverTargetsChanged = lastPlan.coverTargets != plan.coverTargets
        lastPlan = plan
        shortSpacerMark = inPlace ? nil
            : Self.shortSpacerMark(items: items, plan: plan, row: row, control: controls.hidden)
        if coverTargetsChanged, started { watchInventoryGeometry() }
        if inPlace != usesPositionCovers {
            lastPlan = Self.unzonedPlan(items: items, rows: [row] + otherRows)
            onPlan?(lastPlan)
            return
        }
        onPlan?(plan)
        if inPlace, pendingSeatSpan != nil || !hasFreshControlListing {
            orderOutCovers()
        } else if !quiet {
            updateShutters(plan: plan, row: row, open: open, controls: controls)
        }
        if !changingMode {
            checkIcon(controls: controls, row: row, items: items, showing: showing, missing: missing)
        }
        // Debug, and only when an item changes section: on every plan
        // difference, the clock's x jitter and minute title alone made
        // ~150 persisted lines an hour. The plan named is the one that
        // stands.
        let sections = plan.sectionIDs
        if sections != loggedSections {
            loggedSections = sections
            let describe = { (r: CGRect?) -> String in
                r.map { String(format: "%.0f–%.0f@%.0f", $0.minX, $0.maxX, $0.minY) } ?? "none"
            }
            let tag = { (i: MenuBarItem) in "\(i.id)@\(Int(i.bounds.minX))" }
            Self.log.debug("plan: boundary \(describe(controls.hidden), privacy: .public) → \(plan.hiddenControlLength.map { String(format: "%.0f", $0) } ?? "–", privacy: .public); fit edge \(edge.map { String(format: "%.0f", $0) } ?? "nil", privacy: .public)\(self.fitEdgeLearned ? " (corrected)" : " (measured)", privacy: .public); revealed \(self.revealed.map(\.rawValue).sorted().joined(separator: ","), privacy: .public); shown \(plan.shown.map(tag).joined(separator: " | "), privacy: .public); hidden \(plan.hidden.map(tag).joined(separator: " | "), privacy: .public); always \(plan.alwaysHidden.map(tag).joined(separator: " | "), privacy: .public); covers \(plan.hiddenCovers.count + plan.alwaysHiddenCovers.count, privacy: .public)")
        }
    }

    /// Now, on the hider's one clock (see `elapsedSource`).
    func elapsedNow() -> MenuBarElapsed {
        if let source = elapsedSource { return elapsedClock.read(monotonic: source()) }
        return elapsedClock.read(wall: now())
    }

    /// G3, the capture lease: held from scheduling a capture until the
    /// backend has answered and the bar has then been still for
    /// `captureSettle`. At `blendProbeDeadline` the backend is asked to
    /// cancel; at `blendLeaseLimit` the capture is abandoned and the lease
    /// lets go, so a backend that never answers cannot freeze the bar.
    /// While it is held no cover moves, no automatic length is written but
    /// a fold toward the icon, and no other capture starts.
    func captureLeaseHeld() -> Bool {
        let time = elapsedNow()
        if blendProbeInFlight {
            // The deadlines count from the moment the backend was asked.
            if let asked = blendProbeStartedAt, time - asked >= Self.blendLeaseLimit {
                abandonCapture(at: time)
                return false
            }
            if let asked = blendProbeStartedAt, time - asked >= Self.blendProbeDeadline {
                blendProbeTask?.cancel()
            }
            return true
        }
        guard let until = captureQuietUntil else { return false }
        return time < until
    }

    /// The capture in flight never answered: let the lease go, discard what
    /// it may still bring, and treat its context as failed — the cover
    /// keeps the last good colour or the material.
    private func abandonCapture(at time: MenuBarElapsed) {
        Self.log.error("cover colour: the capture never answered — abandoned; the cover keeps its safe colour")
        abandonedProbe = (blendProbeSerial, time)
        blendProbeSerial += 1
        blendProbeInFlight = false
        noteBlendFailure(context: blendProbeContext)
    }

    /// The window list's word on macOS's recording indicator: WindowServer's
    /// `StatusIndicator` windows, 28 pt squares at the top right, shown
    /// while any app captures the screen (seen live on macOS 27.3,
    /// 2026-11-30: two of them for 3.8 s around one `screencapture`).
    /// nil when the window list cannot be read — unknown, never "absent".
    /// An indicator on any display counts: it is read wherever it sits, not
    /// only on the main screen's top row.
    nonisolated static func statusIndicatorOnScreen() -> Bool? {
        guard let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly], kCGNullWindowID)
                as? [[String: Any]], !windows.isEmpty else { return nil }
        return windows.contains(where: isStatusIndicator)
    }

    nonisolated static func isStatusIndicator(_ window: [String: Any]) -> Bool {
        let owner = window[kCGWindowOwnerName as String] as? String
        let name = window[kCGWindowName as String] as? String
        if name == "StatusIndicator" { return true }
        let layer = (window[kCGWindowLayer as String] as? NSNumber)?.intValue ?? 0
        let bounds = window[kCGWindowBounds as String] as? [String: Any] ?? [:]
        let width = (bounds["Width"] as? NSNumber)?.doubleValue ?? 999
        let height = (bounds["Height"] as? NSNumber)?.doubleValue ?? width
        return owner == "Window Server" && layer == 2_147_483_630 && width <= 40 && height <= 40
    }

    /// Test seam: run as started — the timer and its standing down —
    /// without the listing loop, the observers or the screen notices.
    func markStarted() {
        started = true
        startTimer()
    }

    private func startTimer() {
        timer?.invalidate()
        let timer = Timer(timeInterval: 1.0, repeats: true,
                          block: { [weak self] _ in
            MainActor.assumeIsolated { self?.timerTick() }
        })
        timer.tolerance = 0.25
        runTimer(timer)
        self.timer = timer
        timerSuspended = false
    }

    /// Nothing hidden, no cover, no surface open, a complete listing, and
    /// the bar at rest: the tick has nothing to watch for. The listing
    /// loop's next reconcile — or a reveal, a settle, a screen notice —
    /// resumes it.
    private func suspendTimerIfIdle(controls: MenuBarControlFrames) {
        // The frame check stays on whenever the item is longer than the bare
        // mark: nothing else tells us our own item parked (the inventory
        // observer skips our pid), and a stuck icon costs more than a tick.
        let markLength = controls.minimumGlyph
        guard started, !timerSuspended, listingIsScanned(), listingIsComplete(), !inventorySurfaceOpen(),
              lastPlan.hidden.isEmpty, lastPlan.alwaysHidden.isEmpty, standingCovers.isEmpty,
              (assignedLengths[.hidden] ?? 0) <= markLength + 1 else { return }
        timer?.invalidate()
        timer = nil
        timerSuspended = true
        Self.log.debug("bar: nothing hidden and nothing moving — the tick stands down")
    }


    // MARK: When the bar re-forms

    /// The clock the wake rules run on: the hider's own, so a test cranks it.
    private var wakeClock: TimeInterval { elapsedNow().seconds }

    /// The Mac, its displays or the session came back, a display changed or
    /// a Space did: the bar is being rebuilt and every app puts its items
    /// back one at a time. Leave it alone, then measure again and check the
    /// icon once (`MenuBarWakeRecovery`).
    func noteBarReformed(_ why: String, light: Bool = false) {
        invalidatePositionCovers()
        // A re-formed bar (wake, Space, display) may be another colour:
        // the next cover reads it once.
        blendEpoch += 1
        wake.noteEvent(now: wakeClock, light: light)
        wakeGenerationFloor = listingGeneration()
        wakePassFloor = passes
        selfCheckSpent = false
        standingStrikes = 0
        standingSince = nil
        Self.log.notice("bar: \(why, privacy: .public) — leaving the spacer alone for a few seconds, then checking the icon")
        scheduleWakeCheck()
    }

    /// The person moved an item with a ⌘-drag: what was remembered about
    /// the bar's room is about the old order.
    func itemPlaced() {
        seat.forget()
        noteBarReformed("a menu bar item was placed")
    }

    /// The bar went dark: nothing to judge until it is back.
    func noteBarDark() {
        invalidatePositionCovers()
        wake.noteDark()
        wakeTask?.cancel()
        wakeTask = nil
    }

    /// Passes at the end of the quiet and after a re-seat, so the check
    /// happens even on a bar that sits still. Each pass requests a fresh
    /// listing. A final deadline closes an episode with no usable reading.
    private func scheduleWakeCheck() {
        wakeTask?.cancel()
        let sleep = wakeSleep
        wakeTask = Task { [weak self] in
            let first = MenuBarWakeRecovery.quiet + 0.1
            let retry = MenuBarWakeRecovery.reseatSettle + 0.5
            let deadline = MenuBarWakeRecovery.giveUp + 0.1 - first - 3 * retry
            let beats = [first, retry, retry, retry, deadline]
            for beat in beats {
                await sleep(beat)
                guard !Task.isCancelled, let self else { return }
                self.expireWakeCheck()
                guard self.wake.isOpen else { return }
                if self.barIsVisible(), self.barShowing(), self.listingIsScanned() {
                    _ = await self.refreshListingAfterReflow()
                    guard !Task.isCancelled else { return }
                }
                self.reconcile()
                guard self.wake.isOpen else { return }
            }
        }
    }

    /// A missing control or incomplete inventory must not leave the page
    /// saying "checking" forever. This cannot certify geometry or re-seat.
    private func expireWakeCheck() {
        _ = wake.assess(now: wakeClock, generation: -1, floor: -1,
                        judgeable: false, health: .init())
    }

    /// One look at the icon's seat: on the row, the width that was
    /// written, clear of other apps' items. Opens an episode of its own
    /// (once per event) when the width has been wrong for three passes in
    /// a row, and acts on the episode's verdict: re-seat once.
    private func checkIcon(controls: MenuBarControlFrames, row: CGRect,
                           items: [MenuBarItem], showing: Bool, missing: Bool) {
        if missing, (assignedLengths[.hidden] ?? .infinity) <= controls.minimumGlyph,
           showing, barIsVisible(), !wake.isQuiet(now: wakeClock) {
            if wake.isOpen { wake.noteDark() }
            return
        }
        guard let frame = controls.hidden else {
            expireWakeCheck()
            return
        }
        let onRow = !missing
        let scanned = listingIsScanned()
        let stands = !onRow || MenuBarWakeRecovery.widthStands(
            frame: frame, written: assignedLengths[.hidden])
        if !wake.isOpen, !selfCheckSpent, onRow, showing, !pointerHolds() {
            standingStrikes = stands ? 0 : standingStrikes + 1
            if stands { standingSince = nil } else if standingSince == nil { standingSince = wakeClock }
            if standingStrikes >= 3, let since = standingSince, wakeClock - since >= Self.standingHold {
                selfCheckSpent = true
                standingStrikes = 0
                standingSince = nil
                Self.log.notice("bar: the icon is not the width that was written — checking it")
                wake.noteEvent(now: wakeClock)
                wakeGenerationFloor = listingGeneration()
                wakePassFloor = passes
                scheduleWakeCheck()
            }
        }
        guard wake.isOpen else { return }
        // Only the icon's own face can be overlapped: the stretch of spacer
        // left of it is where pushed items pass on their way off the row.
        let face = CGRect(x: frame.maxX - controls.hiddenGlyph, y: frame.minY,
                          width: controls.hiddenGlyph, height: frame.height)
        let overlapping = scanned
            ? MenuBarWakeRecovery.overlapping(icon: face, row: row, items: items, ourPID: ourPID)
            : []
        let health = MenuBarWakeRecovery.Health(onRow: onRow, spacerStands: stands,
                                                overlapping: overlapping)
        // A folded divider has no spacer to re-seat. Wait for a clear
        // reading or let the check expire as unverified.
        let canCheck = !usesPositionCovers || health.trouble == nil
        let action = wake.assess(
            now: wakeClock,
            generation: scanned ? listingGeneration() : passes,
            floor: scanned ? max(lengthWrittenAtGeneration, wakeGenerationFloor)
                : max(lengthWrittenAtPass, wakePassFloor),
            judgeable: canCheck && showing && barIsVisible() && !pointerHolds() && assignedLengths[.hidden] != nil,
            health: health)
        if action == .reseat, let trouble = health.trouble,
           !missing || (assignedLengths[.hidden] ?? 0) > controls.minimumGlyph {
            reseat(because: trouble, controls: controls)
        } else if case .stuck(let trouble) = wake.verdict {
            Self.log.notice("bar: the icon is still wrong after one re-seat (\(String(describing: trouble), privacy: .public)) — leaving it")
        }
    }

    /// One small length change makes macOS sort the row afresh. An icon off
    /// the row needs a shorter length instead, which the seat gives it.
    private func reseat(because trouble: MenuBarWakeRecovery.Trouble, controls: MenuBarControlFrames) {
        guard trouble != .offRow, let standing = assignedLengths[.hidden] else { return }
        Self.log.notice("bar: re-seating the icon once (\(String(describing: trouble), privacy: .public))")
        let step = MenuBarSeat.margin
        assign(standing > faceWidth(controls) + step ? standing - step : standing + MenuBarSeat.slack)
    }
    func dividerSeatNow() -> MenuBarDividerSeat {
        let controls = controlFrames()
        guard controls.hasHost, barIsVisible(), barShowing(),
              listingIsComplete(), !isRunning || hasFreshControlListing else { return .unknown }
        if !Self.dividerMissing(controls: controls, row: rowRect(), items: listItems()) { return .drawn }
        let written = assignedLengths[.hidden] ?? controls.hidden?.width
        if let written, written <= controls.minimumGlyph { return .parkAtMinimum }
        return .parked
    }

    private nonisolated static func dividerMissing(controls: MenuBarControlFrames,
                                                    row: CGRect, items: [MenuBarItem]) -> Bool {
        guard controls.hasHost else { return false }
        guard let frame = controls.hidden, frame.intersects(row) else { return true }
        return controlOverflowed(controlFrame: frame, items: items, row: row, glyph: controls.hiddenGlyph)
    }

    /// macOS's own overflow control sits at the left end of the visible
    /// run; when it sits at or past our boundary's glyph, the boundary
    /// itself was overflowed (not drawn) — the spacer reached too far.
    /// Pure on the frames, so a test can pin it.
    nonisolated static func controlOverflowed(controlFrame: CGRect, items: [MenuBarItem],
                                              row: CGRect,
                                              glyph: CGFloat = MenuBarControlFrames.glyphLength) -> Bool {
        guard let overflow = items.first(where: {
            $0.isNativeOverflowControl && !$0.isLiveActivity && $0.bounds.intersects(row)
        }) else { return false }
        return overflow.bounds.minX >= controlFrame.maxX - glyph - 4
    }

    // MARK: The seat

    /// Everything the item's length follows from, or nil while the bar
    /// cannot say where the icon ends.
    private func readBar(items: [MenuBarItem], row: CGRect, controls: MenuBarControlFrames,
                         missing: Bool, covers: Bool) -> MenuBarSeat.Reading? {
        guard let base = guessedFitEdge() else { return nil }
        let right: CGFloat
        if !missing, let frame = controls.hidden {
            right = frame.maxX
            neighbors = items.filter {
                !$0.isNativeOverflowControl && !$0.isLiveActivity && $0.ownerPID != ourPID
                    && $0.bounds.intersects(row) && $0.bounds.minX >= right - 1
            }.sorted { $0.bounds.minX < $1.bounds.minX }.prefix(3).map { ($0.id, $0.bounds.minX - right) }
        } else {
            // macOS parked the icon: its neighbours on the right still say
            // where it would end.
            let places = neighbors.compactMap { neighbor in
                items.first { $0.id == neighbor.id && $0.bounds.intersects(row) }
                    .map { $0.bounds.minX - neighbor.offset }
            }
            // Under the overflow button AppKit's own frame is still on the row.
            let onRow = controls.hidden.flatMap { $0.intersects(row) ? $0.maxX : nil }
            guard let place = places.min() ?? onRow else { return nil }
            right = place
        }
        systemItemLeftName = systemItemLeft(of: right - controls.hiddenGlyph, items: items, row: row)
        return MenuBarSeat.Reading(
            right: right, edge: base + Self.pillReservation(items: items, row: row) + extraInset,
            systemLeft: systemItemLeftName != nil,
            face: faceWidth(controls), revealed: planRevealed.contains(.hidden), covers: covers)
    }

    /// A system item left of the icon: drawn there, or off the bar although
    /// it has been drawn before, which only something to its right can have
    /// done. One the person hid by name does not count.
    private func systemItemLeft(of icon: CGFloat, items: [MenuBarItem], row: CGRect) -> String? {
        let sections = settings().sections
        let system = items.filter {
            MenuBarItemLister.isSystemOwner(ownerName: $0.ownerName) && !$0.isLiveActivity
                && !$0.isNativeOverflowControl && $0.bounds.width >= MenuBarItemLister.minItemWidth
                && (sections[$0.id] ?? .shown) == .shown
        }
        let overflow = items.filter { $0.isNativeOverflowControl && $0.bounds.intersects(row) }.map(\.bounds)
        let rows = [row] + menuBarRows()
        var found: String?
        // From the right, so the leftmost drawn one is named last.
        for item in system.sorted(by: { $0.bounds.minX > $1.bounds.minX }) {
            let drawn = rows.contains { $0.intersects(item.bounds) }
                && !overflow.contains { $0.intersection(item.bounds).width >= 4 }
            if drawn {
                systemItemsSeen.insert(item.id)
                if item.bounds.intersects(row), item.bounds.minX < icon { found = item.systemName }
            } else if systemItemsSeen.contains(item.id) {
                found = found ?? item.systemName
            }
        }
        return found
    }

    private func faceWidth(_ controls: MenuBarControlFrames) -> CGFloat {
        max(controls.minimumGlyph, desiredFaceWidth ?? controls.hiddenGlyph)
    }

    /// The length the bar as it is asks for.
    private func seatLength(_ controls: MenuBarControlFrames) -> CGFloat {
        seat.length(spacer: !usesPositionCovers && !planRevealed.contains(.hidden), face: faceWidth(controls),
                    narrow: controls.minimumGlyph, ceiling: spacerCeiling(), at: elapsedNow())
    }

    /// The control loop: look, wait for the bar to hold still, write once
    /// (see `MenuBarSeat`). A person's own reveal or hide does not wait.
    private func settleSeat(controls: MenuBarControlFrames, row: CGRect, items: [MenuBarItem]?, missing: Bool,
                            proposal: (covers: Bool, nativeLength: CGFloat?)? = nil) {
        let atOnce = writeAtOnce
        writeAtOnce = false
        guard controls.hasHost || atOnce else { return }
        let time = elapsedNow()
        let judgeable = barIsVisible() && barShowing() && !wake.isQuiet(now: wakeClock) && !captureLeaseHeld()
        let changesMode = proposal.map { $0.covers != usesPositionCovers } == true
        var read = false
        if judgeable, let items,
           let reading = readBar(items: items, row: row, controls: controls, missing: missing,
                                 covers: proposal?.covers ?? usesPositionCovers) {
            seat.read(reading, at: time)
            read = true
        }
        if atOnce {
            assign(seatLength(controls))
            return
        }
        guard judgeable else {
            // An icon that was off the bar before a quiet spell waits only
            // for the bar to settle after it.
            missingSince = missing && missingSince != nil
                ? time + (MenuBarSeat.settle - MenuBarSeat.missingLimit) : nil
            return
        }
        let still = read && seat.still
        if still, changesMode, let proposal {
            assign(proposal.covers ? faceWidth(controls) : proposal.nativeLength ?? faceWidth(controls),
                   coverMode: proposal.covers)
            return
        }
        let face = faceWidth(controls)
        let written = assignedLengths[.hidden] ?? controls.hidden?.width ?? .infinity
        let target = seatLength(controls)
        missingSince = missing ? missingSince ?? time : nil
        // An icon off the bar does not wait past the limit, and each step
        // after the first only waits to see the last one land.
        let landed = lastWriteAt.map { time - $0 >= MenuBarSeat.settle } ?? true
        let lost = landed && missingSince.map { time - $0 >= MenuBarSeat.missingLimit } == true
        let due = (still || lost && read)
            && seat.worthWriting(target, over: written, face: face, missing: missing, at: time)
        if lost, !due, written > controls.minimumGlyph + 1 {
            let hadSpacer = written > face + 1
            // The length should have fitted what was last read, and no
            // recording shifted the bar: this screen keeps more room than
            // the first guess. Where a recording cannot be read nothing is
            // learned, but the next try still waits longer.
            let known = still || (!read && items != nil)
            let fitted = known && hadSpacer && seat.current.map { written <= $0.room } == true
            let recording = fitted ? recordingIndicatorShown() : nil
            if fitted, recording == false { extraInset += 2 * MenuBarSeat.margin }
            Self.log.notice("divider: the icon is off the bar, giving up the \(hadSpacer ? "spacer" : "full face", privacy: .public)")
            seat.iconLost(faceToo: !hadSpacer, unexplained: fitted && recording != true, at: time)
            assign(seatLength(controls))
            return
        }
        guard still || due else { return }
        if assignedLengths[.hidden] != nil {
            if due {
                seat.wrote(at: time)
            } else if writtenHiddenRevealed == boundaryFolded {
                return
            }
        } else if missing, target > written {
            return
        }
        assign(target)
    }
    /// One native write. A reveal can fold the blank seat even when the
    /// width stays, so the width and the reveal state are compared together.
    private func assign(_ length: CGFloat, coverMode: Bool? = nil) {
        let rounded = length.rounded()
        let folded = (coverMode ?? usesPositionCovers) || effectiveRevealedSections.contains(.hidden)
        if coverMode == nil, let current = assignedLengths[.hidden], abs(current - rounded) < 1,
           writtenHiddenRevealed == folded { return }
        if let coverMode {
            orderOutCovers()
            usesPositionCovers = coverMode
            coverSeat = nil
            seat.forget()
            missingSince = nil
        }
        if let before = controlFrames().hidden {
            // The bar packs the item from its right edge: until AppKit shows
            // the written width (and a listing taken after it lands), the
            // item may be anywhere in the old seat or the new one, and no
            // cover goes there.
            let after = CGRect(x: before.maxX - rounded, y: before.minY, width: rounded, height: before.height)
            holdSpan(before.union(after), width: rounded)
        }
        if let written = assignedLengths[.hidden], written != rounded {
            Self.log.notice("divider: \(written, privacy: .public)pt to \(rounded, privacy: .public)pt")
        }
        assignedLengths[.hidden] = rounded
        writtenHiddenRevealed = folded
        controlWriteRevision += 1
        lastControlRefreshAttempt = nil
        lengthWrittenAtGeneration = listingGeneration()
        lengthWrittenAtPass = passes
        lastWriteAt = elapsedNow()
        setControlLength(.hidden, rounded)
        scheduleSettle(refreshListing: true)
    }
    /// The bar colour `.blend` covers fill with: the last good sample and
    /// the context it was read in. A probe is a screen capture, and every
    /// capture lights macOS's recording indicator, which shifts the whole
    /// bar for a few seconds. So a sample stands for its context — the
    /// screen, the bar's appearance, Reduce Transparency, and the bar's
    /// last re-form — for as long as that context lasts: no capture runs
    /// on a timer.
    struct BlendSample: Equatable {
        var hex: String
        var at: Date
        var context: String
    }
    private var blendSample: BlendSample?
    /// The context the last failed capture was in, and how many failed.
    private var blendFailure: (context: String, count: Int)?
    private var blendProbeInFlight = false
    /// When the backend was asked for the capture in flight.
    private var blendProbeStartedAt: MenuBarElapsed?
    /// Bumped by a re-form and by a timed-out capture: a capture that
    /// lands from an older one is discarded.
    private var blendEpoch = 0
    private var blendProbeSerial = 0
    /// The probe's pixel source — the shared display filter.
    private let blendFilterSource = DisplayFilterSource()
    /// Test seam for the probe's capture; nil reads the screen.
    var captureBar: (@MainActor (CGRect) async -> CGImage?)?
    /// The menu bar's own appearance, read off the status button; nil
    /// falls back to the app's.
    var barAppearanceName: @MainActor () -> String? = { nil }
    /// The probe in flight, for a test to wait on.
    private(set) var blendProbeTask: Task<Void, Never>?

    /// A capture that has not answered by then has failed: the backend is
    /// asked to cancel.
    nonisolated static let blendProbeDeadline: TimeInterval = 10
    /// A capture that has still not answered by then is abandoned: the
    /// lease lets go, the covers keep their safe colour, and its result,
    /// should it ever come, colours nothing.
    nonisolated static let blendLeaseLimit: TimeInterval = 20
    /// After an abandoned capture, no other starts until the backend has
    /// answered it or this long has passed.
    nonisolated static let abandonedCaptureBackoff: TimeInterval = 900
    /// The capture abandoned at `blendLeaseLimit` and when; nil once its
    /// backend answers.
    private var abandonedProbe: (serial: Int, at: MenuBarElapsed)?
    private var blendProbeContext = ""

    /// What a `.blend` cover fills with now, and whether to read the bar.
    /// A sample from another context stands in while the new one is read:
    /// the bar's last good colour beats the material. A context gets one
    /// capture; a failed one is not retried on a timer — the next context
    /// (a re-form, an appearance change) reads again. Pure so a test pins it.
    nonisolated static func blendState(sample: BlendSample?, context: String,
                                       failure: (context: String, count: Int)?) -> (hex: String, probe: Bool) {
        if let sample, sample.context == context { return (sample.hex, false) }
        guard let failure, failure.context == context else { return (sample?.hex ?? "", true) }
        return (sample?.hex ?? "", false)
    }

    /// G3: a capture lights the recording indicator. It runs only from a
    /// seat that is drawn and settled — never while the icon's seat is in
    /// doubt — and at most `capturesPerHour` times an hour; otherwise the
    /// last good colour or the material stands in.
    private func captureAllowed(controls: MenuBarControlFrames, row: CGRect, plan: MenuBarHidePlan,
                                context: String) -> Bool {
        let time = elapsedNow()
        captureTimes.removeAll { time - $0 >= 3_600 }
        let onRow = controls.hidden.map { $0.intersects(row) } ?? false
        let underQuota = captureTimes.count < Self.capturesPerHour
        if !underQuota { parkedContext = context }
        // A context gets one read, when it first needs a colour — on
        // whichever pass first finds it eligible. A read the quota refused
        // waits for an event (a listing, a gesture, a re-form); the 1 Hz
        // tick never retries one, and nothing is read on a schedule.
        let notTimerParked = !(passFromTimer && parkedContext == context)
        let backendFree = abandonedProbe.map { time - $0.at >= Self.abandonedCaptureBackoff } ?? true
        let reasons: [(Bool, String)] = [
            (underQuota, "hourly cap"), (notTimerParked, "waiting for an event"),
            (backendFree, "an abandoned capture has not answered"),
            (!captureLeaseHeld(), "a capture holds the lease"), (onRow && plan.dividerDrawn, "not drawn"),
            (pendingSeatSpan == nil, "seat in motion"), (seat.still, "bar in motion"),
            (!wake.isOpen, "check open"),
            (lastWriteAt.map { time - $0 >= Self.captureSettle } ?? true, "recent write"),
        ]
        if let blocked = reasons.first(where: { !$0.0 }) {
            Self.log.debug("cover colour: no capture now (\(blocked.1, privacy: .public))")
            return false
        }
        return true
    }

    /// Where to read the bar's colour: our own blank stretch first — the
    /// one piece of bar known to be empty, since our item owns it — then
    /// a strip just outside the first covered run that touches no listed
    /// item, no pill and no other run. nil when there is no clean strip.
    nonisolated static func blendProbeRect(runs: [ClosedRange<CGFloat>], row: CGRect,
                                           itemFrames: [CGRect], control: CGRect?,
                                           glyph: CGFloat) -> CGRect? {
        if let control, control.intersects(row) {
            let blank = control.width - glyph
            if blank >= 12 {
                return CGRect(x: control.minX + 2, y: row.minY, width: min(22, blank - 4), height: row.height)
            }
        }
        guard let run = runs.first else { return nil }
        // A frame inside our own seat is a stale reading — nothing else
        // is drawn there — and the seat itself blocks.
        let blockers = itemFrames.filter { frame in
            control.map { !($0.minX - 1 <= frame.minX && frame.maxX <= $0.maxX + 1) } ?? true
        } + [control].compactMap { $0 }
        let probes = [
            CGRect(x: run.lowerBound - 26, y: row.minY, width: 22, height: row.height),
            CGRect(x: run.upperBound + 4, y: row.minY, width: 22, height: row.height),
        ]
        return probes.first { probe in
            probe.minX >= row.minX && probe.maxX <= row.maxX
                && !blockers.contains { $0.intersects(probe) }
                && !runs.contains { $0.lowerBound < probe.maxX && $0.upperBound > probe.minX }
        }
    }

    private func blendContext() -> String {
        let appearance = barAppearanceName()
            ?? (NSApp?.effectiveAppearance.bestMatch(from: [.darkAqua, .aqua]) == .darkAqua ? "dark" : "light")
        let reduced = NSWorkspace.shared.accessibilityDisplayShouldReduceTransparency
        return "\(edgeKey())|\(appearance)|\(reduced ? "opaque" : "glass")|\(blendEpoch)"
    }

    var onCoverClick: (@MainActor (NSPoint) -> Void)? {
        didSet {
            hiddenShutter.onClick = onCoverClick
            alwaysHiddenShutter.onClick = onCoverClick
        }
    }

    /// Take every cover down.
    private func orderOutCovers() {
        hiddenShutter.orderOut()
        alwaysHiddenShutter.orderOut()
    }

    private func currentCoverSeat() -> CoverSeat {
        CoverSeat(row: rowRect(), frame: controlFrames().hidden)
    }

    private func observePositionCoverSeat() {
        guard usesPositionCovers else { coverSeat = nil; return }
        let seat = currentCoverSeat()
        let rowChanged = coverSeat?.row != seat.row
        if let coverSeat, coverSeat != seat { invalidatePositionCovers() }
        coverSeat = seat
        if rowChanged { onPositionCoverRowChange?() }
    }

    func invalidatePositionCovers() {
        guard usesPositionCovers else { return }
        orderOutCovers()
        controlWriteRevision += 1
        lastControlRefreshAttempt = nil
        if listingIsScanned() {
            settleNeedsFreshListing = true
            listingWait.activityChanged()
        } else {
            MenuBarItemLister.invalidateWindowListing()
        }
    }

    var standingCovers: [ClosedRange<CGFloat>] {
        hiddenShutter.coveredRanges + alwaysHiddenShutter.coveredRanges
    }
    var standingHiddenCovers: [ClosedRange<CGFloat>] { hiddenShutter.coveredRanges }
    /// How the standing covers are painted, for diagnostics and tests.
    var coverAppearance: MenuBarCoverAppearance { hiddenShutter.appearance }

    /// Our own item's seat moved or was rebuilt: a native length change from
    /// any path — the hider's, setup, removal, a face or label that changed
    /// width — or a re-created item. G4: standing covers come off the span
    /// at once, and the span is held like the hider's own until AppKit
    /// reports `width`, the native width the host wrote; nil (no place yet)
    /// takes every cover down.
    func boundarySeatChanged(to frame: CGRect?, width: CGFloat? = nil) {
        invalidatePositionCovers()
        guard let frame else {
            orderOutCovers()
            return
        }
        holdSpan(frame, width: width)
    }

    /// G4's one protection state, for every native length change.
    private func holdSpan(_ span: CGRect, width: CGFloat?) {
        if pendingSeatSpan == nil { pendingSpanFrame = controlFrames().hidden }
        pendingSeatSpan = pendingSeatSpan.map { $0.union(span) } ?? span
        if let width { pendingSpanWidth = width }
        hiddenShutter.clip(away: span.minX...span.maxX)
        alwaysHiddenShutter.clip(away: span.minX...span.maxX)
    }

    /// Whether AppKit's frame reflects the change that opened a span: the
    /// written width, whoever wrote it. Without one, only a different width
    /// than the one standing when the span began — the item moving at its
    /// old width is the bar reflowing, not the write landing. Pure so a
    /// test pins it.
    nonisolated static func spanLanded(frame: CGRect, startFrame: CGRect?, width: CGFloat?) -> Bool {
        if let width { return abs(frame.width - width) <= 1 }
        guard let startFrame else { return true }
        return abs(frame.width - startFrame.width) > 0.5
    }

    /// Make the shutters match the plan and the reveal state.
    private func updateShutters(plan: MenuBarHidePlan, row: CGRect, open: Set<MenuBarItemSection>,
                                controls: MenuBarControlFrames) {
        guard !shuttersSuppressed else {
            orderOutCovers()
            return
        }
        var hidden = open.contains(.hidden) ? [] : plan.hiddenCovers
        var deeper = (open.contains(.alwaysHidden) ? [] : plan.alwaysHiddenCovers) + plan.shownCovers
        // A plan built before the last write knows the old seat only: no
        // cover in the span the item may be moving through.
        if let span = pendingSeatSpan {
            hidden = MenuBarShutter.ranges(hidden, without: span.minX...span.maxX)
            deeper = MenuBarShutter.ranges(deeper, without: span.minX...span.maxX)
        }
        var appearance = MenuBarCoverAppearance(settings: settings())
        if appearance.material == .blend, !(hidden + deeper).isEmpty {
            let context = blendContext()
            let state = Self.blendState(sample: blendSample, context: context, failure: blendFailure)
            appearance.blendHex = state.hex
            if state.probe, !usesPositionCovers, !blendProbeInFlight,
               captureAllowed(controls: controls, row: row, plan: plan, context: context) {
                let frames = (plan.shown + plan.hidden + plan.alwaysHidden).map(\.bounds)
                    + plan.liveActivityFrames
                if let probe = Self.blendProbeRect(runs: hidden + deeper, row: row, itemFrames: frames,
                                                   control: controls.hidden, glyph: controls.hiddenGlyph) {
                    startBlendProbe(probe, context: context)
                } else {
                    noteBlendFailure(context: context)
                }
            }
            // The safe cover goes up first: the last good colour, or the
            // material when there is none, from the current plan — a hidden
            // item is never left exposed while its colour is read. The
            // colour restyles it in place when it lands.
        } else if appearance.material == .blend {
            appearance.blendHex = blendSample?.hex ?? ""
        }
        lastPaintedContext = blendContext()
        hiddenShutter.cover(hidden, row: row, appearance: appearance)
        // The swap's covers ride this shutter: `shownCovers` paint while
        // any reveal surface is up.
        alwaysHiddenShutter.cover(deeper, row: row, appearance: appearance)
    }

    private func noteBlendFailure(context: String) {
        let count = blendFailure?.context == context ? (blendFailure?.count ?? 0) + 1 : 1
        blendFailure = (context, count)
    }

    /// One capture of `probe`, off the render path. When it lands, a pass
    /// runs: the plan is read again before any cover takes the colour.
    private func startBlendProbe(_ probe: CGRect, context: String) {
        blendProbeInFlight = true
        blendProbeContext = context
        blendProbeStartedAt = nil
        captureTimes.append(elapsedNow())
        blendProbeSerial += 1
        let serial = blendProbeSerial
        let source = blendFilterSource
        let capture = captureBar
        blendProbeTask = Task { [weak self] in
            if let self, serial == self.blendProbeSerial { self.blendProbeStartedAt = self.elapsedNow() }
            var image: CGImage?
            if let capture {
                image = await capture(probe)
            } else {
                image = await source.capture(probe)
            }
            let hex = image.flatMap { MenuBarBarSampler.averageHex(of: $0) } ?? ""
            // The backend has answered (or confirmed a cancellation): the
            // lease now runs out once the bar has been still a moment. An
            // abandoned capture's answer frees the backend and nothing else.
            if let self {
                if self.abandonedProbe?.serial == serial { self.abandonedProbe = nil }
                if serial == self.blendProbeSerial {
                    self.blendProbeInFlight = false
                    self.captureQuietUntil = self.elapsedNow() + Self.captureSettle
                }
            }
            self?.blendLanded(hex: hex, context: context, serial: serial)
        }
    }

    private func blendLanded(hex: String, context: String, serial: Int) {
        // A capture from before a re-form or past its deadline, or one
        // read in another context, colours nothing.
        guard serial == blendProbeSerial else { return }
        guard context == blendContext() else {
            reconcile()
            return
        }
        if hex.isEmpty {
            noteBlendFailure(context: context)
        } else {
            blendSample = BlendSample(hex: hex, at: now(), context: context)
            blendFailure = nil
            var appearance = hiddenShutter.appearance
            if appearance.material == .blend {
                appearance.blendHex = hex
                hiddenShutter.restyle(appearance)
                alwaysHiddenShutter.restyle(appearance)
            }
        }
        reconcile()
    }

    // MARK: Geometry

    nonisolated static func baseFitEdge(screen: CGRect, notchRight: CGFloat?, menuRight: CGFloat?) -> CGFloat {
        if let notchRight { return max(notchRight, menuRight ?? notchRight) + fitInset }
        return menuRight.map { $0 + fitInset } ?? screen.midX
    }

    /// The system packs the pills and overflow button beside the divider.
    /// Only their widths and the gaps describe room independently of packing.
    nonisolated static func liveFitEdge(base: CGFloat?, items: [MenuBarItem], row: CGRect) -> CGFloat? {
        base.map { $0 + pillReservation(items: items, row: row) }
    }

    nonisolated static func pillReservation(items: [MenuBarItem], row: CGRect) -> CGFloat {
        items.filter { $0.isLiveActivity && $0.bounds.intersects(row) }
            .reduce(0) { $0 + $1.bounds.width + 14 }
    }

    nonisolated static func spacerCeiling(screenWidth: CGFloat) -> CGFloat {
        max(MenuBarControlFrames.glyphLength, screenWidth / 2 - 24)
    }

    // MARK: Plan (pure)

    /// How far short a spacer may fall before the items it leaves are
    /// covered: within the seat's own margin no item is drawn.
    nonisolated static let spacerShortSlack: CGFloat = 2 * MenuBarSeat.margin

    /// The spacer a control on the row should claim so that every item
    /// left of it is pushed off: from the fit edge to the control's
    /// right edge (which the pack anchors), capped by what has been seen
    /// to fit, never shorter than the glyph.
    nonisolated static func spacerLength(controlFrame: CGRect, fitEdge: CGFloat,
                                         cap: CGFloat = .infinity,
                                         glyph: CGFloat = MenuBarControlFrames.glyphLength) -> CGFloat {
        max(glyph, min(cap, controlFrame.maxX - fitEdge).rounded(.down))
    }

    /// The layout for a candidate list: an item's section is its
    /// position relative to the boundary — left of its glyph is hidden,
    /// the rest shown — unless an explicit override assigns it deeper
    /// (hidden, or always-hidden), in which case it is covered where
    /// it sits. Protected
    /// owners always report shown. Items macOS has parked off the row,
    /// or stacked under its overflow control, are hidden regardless —
    /// the Item Bar reaches them through `AXPress`.
    ///
    /// The boundary's length comes out of the same pass: on the row it
    /// claims `spacerLength` unless the run is revealed, in which case
    /// it collapses to the glyph. Off the row it reports nil — nothing
    /// to do until it is back.
    ///
    /// `coverShown` is the Golden Gate swap: the pass runs normally —
    /// so the section lists stay honest — then the shown run's frames
    /// additionally become `shownCovers`, painted like any other
    /// cover. Protected owners, the native overflow control, and the
    /// utility's own boundary are never covered: the rehide affordance
    /// and the system's own items must stay reachable.
    nonisolated static func plan(items: [MenuBarItem],
                                 sections: [String: MenuBarItemSection],
                                 row: CGRect,
                                 /// Every OTHER display's bar strip —
                                 /// an item standing on one is shown,
                                 /// never parked, but the boundary and
                                 /// covers are the managed row's alone.
                                 otherRows: [CGRect] = [],
                                 controls: MenuBarControlFrames = MenuBarControlFrames(),
                                 fitEdge: CGFloat? = nil,
                                 coverageEdge: CGFloat? = nil,
                                 revealed: Set<MenuBarItemSection> = [],
                                 caps: MenuBarSpacerCaps = MenuBarSpacerCaps(),
                                 protectedFrames: [CGRect] = [],
                                 obscuredFrames: [CGRect] = [],
                                 coverShown: Bool = false,
                                 coverInPlace: Bool = false,
                                 axCoverBleed: CGFloat = 0) -> MenuBarHidePlan {
        var plan = MenuBarHidePlan()
        // A stable order: two overflowed items macOS stacks on one
        // position would otherwise trade places between listings and
        // flap the plan.
        let sorted = items.sorted {
            $0.bounds.minX != $1.bounds.minX ? $0.bounds.minX < $1.bounds.minX : $0.id < $1.id
        }
        let hiddenControl = controls.hidden.flatMap { $0.intersects(row) ? $0 : nil }
        // The boundary is the glyph's left edge: an item under the
        // spacer part of the control has been pushed, not shown.
        plan.dividerDrawn = hiddenControl != nil && !dividerMissing(controls: controls, row: row, items: items)
        let hiddenBoundary = hiddenControl.map { $0.maxX - controls.hiddenGlyph }
        let overflowFrames = sorted.filter { $0.isNativeOverflowControl && !$0.isLiveActivity && $0.bounds.intersects(row) }
            .map(\.bounds)
        let onForeignRow: (CGRect) -> Bool = { bounds in
            otherRows.contains { $0.intersects(bounds) }
        }

        // A spacer held short of the fit edge leaves the items nearest the
        // icon drawn, left of it where they should be hidden. They are
        // covered in place, the honest fallback, until the spacer reaches.
        var shortBy: CGFloat = 0
        if let hiddenControl, !revealed.contains(.hidden), let fitEdge {
            let desired = spacerLength(controlFrame: hiddenControl, fitEdge: coverageEdge ?? fitEdge,
                                       glyph: controls.hiddenGlyph)
            let assigned = spacerLength(controlFrame: hiddenControl, fitEdge: fitEdge, cap: caps.hidden,
                                        glyph: controls.hiddenGlyph)
            shortBy = max(0, desired - assigned)
        }
        let spacerShort = shortBy >= spacerShortSlack

        var hiddenToCover: [MenuBarItem] = []
        var ahToCover: [MenuBarItem] = []
        var parked: [MenuBarItem] = []
        for item in sorted where !item.isLiveActivity {
            if MenuBarItemLister.isProtected(item) {
                if item.bounds.intersects(row) || onForeignRow(item.bounds) {
                    plan.shown.append(item)
                }
                continue
            }
            // Standing means on a row — any row. The boundary compare
            // only means something on the managed strip, so a foreign-
            // display item skips it and lands shown outright.
            let managed = item.bounds.intersects(row)
            let onRow = (managed || onForeignRow(item.bounds))
                && !overflowFrames.contains { $0.intersection(item.bounds).width >= 4 }
            guard onRow else {
                parked.append(item)
                continue
            }
            let positional: MenuBarItemSection
            if !managed {
                positional = .shown
            } else if let hiddenBoundary, item.bounds.minX < hiddenBoundary {
                positional = .hidden
            } else {
                positional = .shown
            }
            let override = sections[item.id].flatMap { $0 == .shown ? nil : $0 }
            var final = override ?? positional
            // An item under the notch or under the front app's menus is
            // drawn but unreachable — macOS leaves it behind the glass.
            // Hiding it is honest: the Item Bar lists it and a cover
            // marks the stretch as ours, never the item's pixels as
            // the bar's own blank space. An always-hidden override
            // already outranks the band.
            if final == .shown,
               obscuredFrames.contains(where: { $0.intersects(item.bounds) }) {
                final = .hidden
            }
            switch final {
            case .shown:
                plan.shown.append(item)
            case .hidden:
                plan.hidden.append(item)
                // Covers are painted on the managed row — a foreign-
                // display item must never feed a run's X-range.
                if managed, coverInPlace || positional == .shown
                    || (spacerShort && !obscuredFrames.contains(where: { $0.intersects(item.bounds) })) {
                    hiddenToCover.append(item)
                }
            case .alwaysHidden:
                plan.alwaysHidden.append(item)
                // Left of the icon it is pushed — unless the spacer falls
                // short and leaves it drawn, when it is covered like any
                // hidden item.
                if managed, coverInPlace || positional == .shown
                    || (spacerShort && !obscuredFrames.contains(where: { $0.intersects(item.bounds) })) {
                    ahToCover.append(item)
                }
            }
        }
        // Parked items report after the on-row ones — their stashed
        // positions are not bar order. A parked item is hidden by
        // macOS itself; only an override can call it always-hidden.
        for item in parked {
            if sections[item.id] == .alwaysHidden {
                plan.alwaysHidden.append(item)
            } else {
                plan.hidden.append(item)
            }
        }
        // Covers span override items only. Shown items *and* the
        // utility's own controls are blockers: a run breaks rather than
        // cover either. The control blocks with its whole seat, blank
        // stretch included: nothing else can be drawn where our own
        // item stands, so a frame read there is a stale reading of an
        // item macOS already pushed, and a cover on it would paint a
        // gray box into our own blank stretch.
        let liveActivities = sorted.filter { item in
            item.isLiveActivity && (item.bounds.intersects(row) || onForeignRow(item.bounds))
        }
        plan.liveActivityFrames = liveActivities.filter { $0.bounds.intersects(row) }.map(\.bounds)
        let activityApps = Set(liveActivities.compactMap(\.liveActivityApp))
        if !activityApps.isEmpty {
            let concealed = (revealed.contains(.hidden) ? [] : plan.hidden)
                + (revealed.contains(.alwaysHidden) ? [] : plan.alwaysHidden)
            let names = concealed.compactMap { item -> String? in
                guard let bundle = item.bundleID, activityApps.contains(bundle) else { return nil }
                return item.displayName
            }
            plan.visibleLiveActivityApps = Set(names).sorted()
        }
        let fixedBlockers = protectedFrames + plan.liveActivityFrames + [hiddenControl].compactMap { $0 }
        let blockers = plan.shown.filter { $0.bounds.intersects(row) }.map(\.bounds) + fixedBlockers
        let hiddenNeighbors = revealed.contains(.alwaysHidden) ? plan.alwaysHidden : ahToCover
        let deeperNeighbors = revealed.contains(.hidden) ? plan.hidden : hiddenToCover
        let hiddenBlockers = axCoverBleed > 0
            ? blockers + hiddenNeighbors.filter { $0.bounds.intersects(row) }.map(\.bounds) : blockers
        let deeperBlockers = axCoverBleed > 0
            ? blockers + deeperNeighbors.filter { $0.bounds.intersects(row) }.map(\.bounds) : blockers
        plan.hiddenCovers = coverRuns(covered: hiddenToCover, blockers: hiddenBlockers, row: row, bleed: axCoverBleed)
        plan.alwaysHiddenCovers = coverRuns(covered: ahToCover, blockers: deeperBlockers, row: row, bleed: axCoverBleed)
        if coverInPlace {
            let coversItem = { (item: MenuBarItem, ranges: [ClosedRange<CGFloat>]) in
                let visible = item.bounds.intersection(row)
                return ranges.contains { $0.lowerBound <= visible.minX && $0.upperBound >= visible.maxX }
            }
            let exposedHidden = !revealed.contains(.hidden)
                && hiddenToCover.contains { !coversItem($0, plan.hiddenCovers) }
            let exposedDeeper = !revealed.contains(.alwaysHidden)
                && ahToCover.contains { !coversItem($0, plan.alwaysHiddenCovers) }
            plan.positionHidingUnavailable = exposedHidden || exposedDeeper
        }
        var coverTargets = (revealed.contains(.hidden) ? [] : hiddenToCover)
            + (revealed.contains(.alwaysHidden) ? [] : ahToCover)
        // The swap: with a reveal out and the flag on, the shown run is
        // covered in place. Untouchables — protected owners, the native
        // «, the boundary itself — stay as blockers so a cover can
        // never paint over the affordance that ends the reveal.
        if coverShown {
            // Covers paint on the managed row by x alone: an item on
            // another display's bar must neither be covered nor block.
            let managedShown = plan.shown.filter { $0.bounds.intersects(row) }
            let coverable = managedShown.filter {
                !MenuBarItemLister.isProtected($0) && !$0.isNativeOverflowControl
            }
            let untouchable = managedShown.filter {
                MenuBarItemLister.isProtected($0) || $0.isNativeOverflowControl
            }.map(\.bounds)
            let revealedItems = (revealed.contains(.hidden) ? plan.hidden : [])
                + (revealed.contains(.alwaysHidden) ? plan.alwaysHidden : [])
            let revealedFrames = revealedItems.filter { $0.bounds.intersects(row) }.map(\.bounds)
            let swapBlockers = untouchable + fixedBlockers + revealedFrames
            plan.shownCovers = coverRuns(covered: coverable, blockers: swapBlockers, row: row, bleed: axCoverBleed)
            coverTargets += coverable
        }
        if axCoverBleed > 0 {
            for item in coverTargets {
                plan.coverTargets[item.ownerPID, default: []].insert(item.extrasIndex)
            }
        }
        // macOS's own « sits at the visible run's left end — flush
        // against the boundary's spacer. It draws above any panel of
        // ours (a cover under it hid nothing, verified live), so it
        // stays: it says "more here", which is true, and its popover
        // lists the hidden run. The Screen Bar's ear reads its frame
        // and stops short of it so the two never overlap.
        if let hiddenControl, !revealed.contains(.hidden),
           let overflow = overflowFrames.first(where: { $0.maxX <= hiddenControl.minX + 4 }) {
            plan.overflowControlFrame = overflow
        }

        // Revealing collapses the native boundary to its painted glyph.
        // A wider spacer would push the requested items farther off the row.
        if let hiddenControl {
            if revealed.contains(.hidden) || fitEdge == nil {
                plan.hiddenControlLength = controls.hiddenGlyph
            } else if let fitEdge {
                plan.hiddenControlLength = spacerLength(
                    controlFrame: hiddenControl, fitEdge: fitEdge, cap: caps.hidden,
                    glyph: controls.hiddenGlyph)
                plan.spacerShortBy = shortBy
            }
        }
        return plan
    }

    /// The plan with the utility parked: everything on a bar's row is
    /// shown, everything off all of them is already the system's
    /// hidden — and no covers are computed, because a parked utility
    /// draws none. `rows` carries every display's strip so a
    /// secondary-screen item isn't misread as hidden.
    nonisolated static func unzonedPlan(items: [MenuBarItem], rows: [CGRect]) -> MenuBarHidePlan {
        var plan = MenuBarHidePlan()
        plan.shown = items.filter { item in !item.isLiveActivity && rows.contains { $0.intersects(item.bounds) } }
            .sorted { $0.bounds.minX < $1.bounds.minX }
        plan.alwaysHidden = items.filter { item in !item.isLiveActivity && !rows.contains { $0.intersects(item.bounds) } }
        return plan
    }

    /// Group covered item frames into cover ranges. Items merge across
    /// an empty gap — the stretch reads as ordinary menu bar under the
    /// cover and doubles as reveal space — then every blocker frame (a
    /// shown item, one of the utility's own controls) is subtracted
    /// from each run: a cover must never hide what was not assigned,
    /// even when the bar packs two items into overlapping frames mid-
    /// reflow.
    nonisolated static func coverRuns(covered: [MenuBarItem], blockers: [CGRect],
                                      row: CGRect, bleed: CGFloat) -> [ClosedRange<CGFloat>] {
        var runs: [(start: CGFloat, end: CGFloat)] = []
        for item in covered.sorted(by: { $0.bounds.minX < $1.bounds.minX }) {
            if let last = runs.last {
                let touches = item.bounds.minX <= last.end + 1
                let gapBlocked = !touches && blockers.contains {
                    $0.minX < item.bounds.minX && $0.maxX > last.end
                }
                if touches || !gapBlocked {
                    runs[runs.count - 1] = (last.start, max(last.end, item.bounds.maxX))
                    continue
                }
            }
            runs.append((item.bounds.minX, item.bounds.maxX))
        }
        var out: [ClosedRange<CGFloat>] = []
        for run in runs {
            let start = max(row.minX, run.start - bleed)
            let end = min(row.maxX, run.end + bleed)
            var segments = [(start, end)]
            for blocker in blockers where blocker.minX < end && blocker.maxX > start {
                segments = segments.flatMap { seg in
                    [ (seg.0, min(seg.1, blocker.minX)),
                      (max(seg.0, blocker.maxX), seg.1) ]
                        .filter { $0.1 - $0.0 > 4 }
                }
            }
            // If a blocker consumes the item, the margin alone isn't a cover.
            out.append(contentsOf: segments.compactMap { lower, upper in
                guard upper - lower > 4, upper > run.start, lower < run.end else { return nil }
                return lower...upper
            })
        }
        return out
    }

    /// What "changed" means for show-for-updates: the title the app
    /// writes plus the identity-level churn an icon-only rewrite
    /// carries — the `AXIdentifier`, the extras index, the window. The
    /// bounds are deliberately absent: our own reveal moves them.
    nonisolated static func updateSignature(of item: MenuBarItem) -> String {
        "\(item.title ?? "")\u{1f}\(item.identifier ?? "")\u{1f}\(item.extrasIndex)\u{1f}\(item.windowID)"
    }

    /// "Show for updates": a hidden item whose signature changed
    /// between scans updated itself — a clock's minute, a VPN's
    /// "Connected", a download's percent, an icon swap. Bartender
    /// reveals the run for it; so do we. `sections` empty means
    /// nothing new — `signatures` is the fresh map either way, so a
    /// change that lands while a reveal is open seeds quietly instead
    /// of firing late.
    nonisolated static func updatedHidden(
        previous: [String: String],
        hidden: [MenuBarItem],
        alwaysHidden: [MenuBarItem]
    ) -> (sections: Set<MenuBarItemSection>, signatures: [String: String]) {
        var sections = Set<MenuBarItemSection>()
        var signatures: [String: String] = [:]
        for item in hidden {
            signatures[item.id] = updateSignature(of: item)
            if let old = previous[item.id], old != signatures[item.id] {
                sections.insert(.hidden)
            }
        }
        for item in alwaysHidden {
            signatures[item.id] = updateSignature(of: item)
            if let old = previous[item.id], old != signatures[item.id] {
                sections.insert(.alwaysHidden)
            }
        }
        return (sections, signatures)
    }

    /// The card's override write: the single mapping, kept honest — a
    /// protected owner is never written, a shown assignment clears the
    /// key (position decides again), and an item that is not listed
    /// still records its mapping for when it returns.
    /// - Parameters:
    ///   - items: the currently listed items (used to protect system
    ///     owners; order irrelevant).
    ///   - sections: the section map as persisted.
    ///   - changedID: the item the picker assigned.
    ///   - target: the section it was assigned to.
    nonisolated static func updatedSections(items: [MenuBarItem],
                                            sections: [String: MenuBarItemSection],
                                            changedID: String,
                                            target: MenuBarItemSection) -> [String: MenuBarItemSection] {
        var result = sections
        if let item = items.first(where: { $0.id == changedID }),
           MenuBarItemLister.isProtected(item) {
            return result
        }
        if target == .shown { result[changedID] = nil } else { result[changedID] = target }
        return result
    }
}
