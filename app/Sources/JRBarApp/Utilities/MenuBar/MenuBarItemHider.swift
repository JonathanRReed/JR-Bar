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

/// The longest spacer the control may claim before macOS parks the
/// control itself — learned live: a control found off the row while it
/// should stand on it lowers its cap. Reset when the bar's geometry
/// changes (a screen reconfigure, another app's menus taking the left).
struct MenuBarSpacerCaps: Equatable, Sendable {
    var hidden: CGFloat = .infinity

    init(hidden: CGFloat = .infinity) {
        self.hidden = hidden
    }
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
    /// of the icon off the row: a learned cap or the system's ceiling holds
    /// it back. 0 when it reaches (or the run is revealed). While it is
    /// short the items it cannot push off are covered in place.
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
    lazy var holdsMenuRoom: @MainActor () -> Bool = { [unowned self] in
        self.screen?.auxiliaryTopRightArea == nil
    }
    /// The screen that owns the last usable concealed length.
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
    /// The utility's write path for a control's length.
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
    /// The boundary was found parked under its spacer and the cap
    /// lowered — the divider's room watch counts these.
    var onParkedLesson: @MainActor () -> Void = {}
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
    /// A recovery fold can limit this reservation without teaching a fit edge.
    var caps: MenuBarSpacerCaps { MenuBarSpacerCaps(hidden: seatCap?.length ?? .infinity) }
    /// The lengths last handed to `setControlLength`, so a parked
    /// control's cap can be derived from what it was asked to claim.
    private(set) var assignedLengths: [MenuBarItemSection: CGFloat] = [:]
    private var writtenHiddenRevealed: Bool?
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
    private var lastConcealedLength: CGFloat?
    private var lastConcealedEdgeKey: String?
    var hasFreshControlListing: Bool {
        listingIsComplete() && (!listingIsScanned() || controlListingRevision == controlWriteRevision)
    }
    /// An overflow lesson needs two fresh listings after the last write.
    private var overflowStreak = 0
    private var overflowSeenAtGeneration = -1
    private var reportedParked = false
    /// The length the last pass wanted but did not write yet — a write
    /// needs two passes in a row to agree (see `request`).
    private var pendingWrite: (length: CGFloat, coverMode: Bool?)?
    var pendingLength: CGFloat? { pendingWrite?.length }
    /// When the last length went out; the next waits `writeCooldown`.
    private var lastWriteAt: MenuBarElapsed?
    /// A reveal or a hide writes on the very next pass — the person is
    /// waiting on it. Set by `reveal`/`hide`, spent by the next write.
    private var writeAtOnce = false
    /// The wall clock: only for what is shown or logged (a colour sample's
    /// date). Every decision runs on `elapsedNow()`; a test that sets no
    /// `elapsedSource` cranks this and the elapsed clock follows it.
    var now: @MainActor () -> Date = { Date() } {
        didSet { wallInjected = true }
    }
    private var wallInjected = false
    private struct RestingSeat {
        let right: CGFloat
        let neighbors: [MenuBarItem]
    }
    private var restingSeat: RestingSeat?
    private var restMaxX: CGFloat? { restingSeat?.right }
    private var planningMaxX: CGFloat?
    private var learningAfter: MenuBarElapsed?
    private var missingSince: MenuBarElapsed?
    private var missingRight: CGFloat?
    /// The one limit on the divider's length below what the plan would
    /// claim: set by a park, by a fold to the mark, or by the backstop.
    /// The planner and the writer read the same cap, so whatever it leaves
    /// drawn the plan covers. It lets go when the independent geometry
    /// changes, when the room grows with no write of ours, when the rest
    /// probe proves the longer seat draws, or — a fold to the mark — once
    /// a seat is drawn again. Every separate latch this file had (a
    /// temporary seat, an oscillation hold) left a stuck state somewhere.
    struct SeatCap: Equatable {
        enum Kind: Equatable { case park, held, mark }
        var length: CGFloat
        /// The right edge the park was read at; nil until known.
        var right: CGFloat?
        var revealed: Bool
        /// `independentGeometry` when the cap was set.
        var geometry: String
        var kind: Kind
    }
    private(set) var seatCap: SeatCap?
    private var stableSince: MenuBarElapsed?
    /// The right edge of the last seat drawn on this geometry: what the
    /// plan measures from, so recovery measures from it too. A resting
    /// edge read on a shifted bar disagreed with the plan by the shift,
    /// and the two took turns writing (R7 B2: 83 ↔ 47 pt for minutes).
    private var lastDrawnRight: CGFloat?
    /// The length drawn at `lastDrawnRight`: a park right after a write
    /// longer than it is our own overshoot, not a shifted bar.
    private var lastDrawnLength: CGFloat?
    /// Steps shortened in the current park; past `stepsBeforeDoubling`
    /// each step doubles, so a reservation sized for another screen does
    /// not take minutes to come down.
    private var episodeSteps = 0
    nonisolated static let stepsBeforeDoubling = 5
    nonisolated static let longestStep: CGFloat = 64
    /// A drawn right edge, and since when it has held without a missing
    /// pass: past `restRefreshDelay` it becomes the rest. A recording
    /// shift lasts a few seconds, so a rest is never read off a shifted
    /// bar, and only a rest teaches a correction.
    private var restCandidate: (right: CGFloat, since: MenuBarElapsed)?
    nonisolated static let restRefreshDelay: TimeInterval = 15
    /// What our own length write cannot move: the screen, the measured
    /// base edge and pill room, and which items stand right of the icon.
    private(set) var independentGeometry = ""
    private var rightHandSet = "-"
    /// The last fresh right-edge reading and the length written when it
    /// was read. A move between two readings at the same length is the
    /// bar's doing, not ours; `independentMoves` counts them.
    private var lastReading: (right: CGFloat, length: CGFloat?)?
    private var independentMoves = 0
    /// Concealed lengths written lately, for the oscillation backstop.
    private var recentWrites: [(at: MenuBarElapsed, length: CGFloat, geometry: String, moves: Int)] = []
    /// The backstop's hold, when the cap is one.
    var oscillationHold: (length: CGFloat, geometry: String)? {
        seatCap.flatMap { $0.kind == .held ? ($0.length, $0.geometry) : nil }
    }
    nonisolated static let oscillationWindow: TimeInterval = 60
    /// The rest probe's wait: 60 s, doubling after each failed probe up
    /// to `probeWaitLongest`, back to 60 s when the geometry changes.
    private var probeWait: TimeInterval = MenuBarItemHider.correctionProbeDelay
    nonisolated static let probeWaitLongest: TimeInterval = 2_400
    /// The seat span a write has put in motion, until a listing taken
    /// after it lands: no cover is painted in it meanwhile.
    private var pendingSeatSpan: CGRect?
    /// What ends the span: AppKit's frame at the moment the span began (any
    /// other frame means AppKit applied a write), and the written width
    /// when the hider wrote it (the frame must show that width).
    private var pendingSpanFrame: CGRect?
    private var pendingSpanWidth: CGFloat?
    // MARK: Guarantees — hold whatever macOS does (see `MenuBarWriteBudget`)

    /// G1: at most `MenuBarWriteBudget.perMinute` automatic writes a minute.
    private(set) var writeBudget = MenuBarWriteBudget()
    /// G2: passes in a row the icon has not been drawn; at
    /// `iconPasses` it folds to the bare mark, listing or not, anchor or not.
    private var unseenPasses = 0
    private var unseenGeneration = -1
    nonisolated static let iconPasses = 4
    nonisolated static let iconPassesWhileRecording = 6
    /// Since when the bare mark, folded to, has been drawn still; past
    /// `markSettle` it may grow, one drawn step at a time.
    private var markDrawnSince: MenuBarElapsed?
    nonisolated static let markSettle: TimeInterval = 4
    /// The length that last failed to draw while climbing back; nil when
    /// the climb heads for the plan's length, halving the way each step.
    private var climbCeiling: CGFloat?
    /// The step being tried, and when the drawn steps may go on.
    private var climbTrial: CGFloat?
    private var climbDrawnSince: MenuBarElapsed?
    nonisolated static let climbSettle: TimeInterval = 2
    /// G3: from our own capture's start until the bar has been still
    /// after it, nothing is learned, judged, written or repainted.
    private var captureQuietUntil: MenuBarElapsed?
    nonisolated static let captureSettle: TimeInterval = 3
    private var captureTimes: [MenuBarElapsed] = []
    /// A person's gesture asked for the next write.
    private var personWritePending = false
    /// The one clock every timestamp and every wait in the hider runs on:
    /// monotonic in production (`elapsedSource`, the system's uptime, set
    /// by `start`), so a wall clock jumped forward or back moves no budget,
    /// quota, hold, lease or timer. A test that cranks `now()` and sets no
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
    /// any app captures. nil where it cannot be read (tests): then no
    /// correction is learned at all, only temporary caps.
    var recordingIndicatorShown: @MainActor () -> Bool? = {
        WindowPresenter.suppressesDesktop ? nil : MenuBarItemHider.statusIndicatorOnScreen()
    }
    private var retrySeat: CGFloat?
    nonisolated static let anchorSlack: CGFloat = 2
    /// The rest probe looks for room that came back unseen; nothing waits
    /// on it, so it waits five minutes, then doubles.
    nonisolated static let correctionProbeDelay: TimeInterval = 300

    /// Since when a shorter length has been wanted.
    private var shrinkWantedSince: MenuBarElapsed?
    private var measuredFitEdge: CGFloat?
    private var measuredPillRoom: CGFloat?
    private var measuredBaseEdge: CGFloat?
    private var fitCorrection: CGFloat = 0
    var fitEdge: CGFloat? { (measuredFitEdge ?? guessedFitEdge()).map { $0 + fitCorrection } }
    var fitEdgeLearned: Bool { fitCorrection != 0 }
    /// The learned correction itself, for diagnostics and tests.
    var learnedCorrection: CGFloat { fitCorrection }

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
        // A divider with a spacer can repaint its face inside the same seat.
        if boundaryFolded {
            pendingWrite = nil
            scheduleSettle()
        }
    }

    private func revealedLength(controls: MenuBarControlFrames) -> CGFloat {
        let desired = desiredFaceWidth ?? controls.hiddenGlyph
        let naturalRoom = planningMaxX.flatMap { right in fitEdge.map { (right - $0).rounded(.down) } }
        let room = min(naturalRoom ?? desired, seatCap?.length ?? .infinity)
        return max(controls.minimumGlyph, min(desired, room))
    }

    /// The AX listing's refresh cadence driver.
    private var listingTask: Task<Void, Never>?
    private let listingWait = MenuBarListingWait()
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
            MenuBarItemLister.invalidateGeometry()
            self.lastConcealedLength = nil
            self.measuredFitEdge = nil
            self.measuredPillRoom = nil
            self.measuredBaseEdge = nil
            self.seatCap = nil
            self.fitCorrection = 0
            self.writeBudget.reset()
            self.climbCeiling = nil
            self.climbTrial = nil
            self.resetRecoveryEvidence()
            self.noteBarReformed("the displays changed")
            self.onDisplayChange?()
            self.reconcile()
        }
        displayChangeWork = work
        scheduleDisplayChange(0.35, work)
    }
    private var settleNeedsFreshListing = false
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
    /// more learns it in `overflowStep`s.
    nonisolated static let fitInset: CGFloat = 54
    /// How far right the fit edge moves each time the « lands on the
    /// boundary's glyph.
    nonisolated static let overflowStep: CGFloat = 8
    /// The beat after a length change before the plan is re-read —
    /// the bar reflows asynchronously.
    nonisolated static let settleDelay: TimeInterval = 0.35
    /// The least time between two length writes. A write reflows the
    /// bar; frames read while it settles disagree with frames read at
    /// rest, and acting on each one is what a dance is made of.
    nonisolated static let writeCooldown: TimeInterval = 1.0
    /// How long a shorter length must be wanted before it goes out.
    /// The bar shifts left for a few seconds when macOS shows its
    /// screen-recording indicator (every Dock thumbnail capture); a
    /// spacer that chased it shrank, the indicator left, the spacer
    /// grew — a reflow each way, several times a preview. Keep that
    /// hold while the icon is visible. Fresh native overflow over its
    /// glyph bypasses the hold so the app's own control stays reachable.
    nonisolated static let shrinkHold: TimeInterval = 5.0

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
        learningAfter = elapsedNow() + MenuBarUtility.startSettle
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
            observers.append(NSWorkspace.shared.notificationCenter.addObserver(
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
                    MenuBarItemLister.invalidateGeometry()
                    if let presence { MenuBarItemLister.notePresence(presence) }
                    self?.resetRecoveryEvidence()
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
        let lockNotices: [(Notification.Name, DockTickPark.Event)] = [
            (DockTickPark.lockedNotification, .locked),
            (DockTickPark.unlockedNotification, .unlocked),
        ]
        for (name, presence) in lockNotices {
            distributedObservers.append(DistributedNotificationCenter.default().addObserver(
                forName: name, object: nil, queue: .main
            ) { [weak self] _ in
                MainActor.assumeIsolated {
                    MenuBarItemLister.notePresence(presence)
                    if presence == .unlocked { self?.noteBarReformed("the screen unlocked") }
                    if presence == .locked { self?.noteBarDark() }
                    self?.scheduleSettle()
                }
            })
        }
        AppMenuExtent.shared.start(.divider)
        // A launch or a quit changes who owns items: the next scan asks
        // the launched app, and a few later ones do too, for the extra
        // that draws late; a quit app is nobody's owner. The running-app
        // index hears helpers and agents the launch notification skips.
        runningAppsListener = RunningApps.shared.addListener { change in
            MenuBarItemLister.noteLaunch(pids: change.launched.map(\.pid))
            MenuBarItemLister.noteQuit(pids: change.quit.map(\.pid))
        }
        // The listing refreshes off-actor; each completed scan is a
        // reconcile. Skipped entirely without Accessibility — the
        // scan would only collect errors — and while nobody can see the
        // bar (displays asleep, screen locked): the answers would go to
        // an empty room, and a closed-lid Mac kept awake for its agents
        // would ask every menu extra's app twice a second all night.
        // A bar that sits still is asked about less often
        // (`MenuBarListingPace`); anything that can move it ends the
        // wait (`MenuBarItemLister.barActivity`).
        observers.append(listingWait.observeActivity(MenuBarItemLister.activityChanged))
        let listingWait = self.listingWait
        listingTask = Task { [weak self] in
            let loop = MenuBarListingLoop(
                visible: { MenuBarItemLister.barIsVisible },
                trusted: { MenuBarItemLister.axTrusted() },
                scan: { await MenuBarItemLister.refreshAXItems() },
                activity: { MenuBarItemLister.barActivity },
                afterScan: { self?.inventoryDidRefresh() },
                sleep: { seconds in await listingWait.wait(seconds) },
                complete: { MenuBarItemLister.axInventoryComplete && MenuBarItemLister.launchProbes.due.isEmpty },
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
            if quietAtRest(frame: frame) {
                suspendTimerIfIdle(controls: controls)
                return
            }
        }
        tickFrame = frame
        passFromTimer = true
        reconcile()
        passFromTimer = false
    }

    private func checkCoverGeometry() {
        let targets = lastPlan.coverTargets
        guard started, coverGeometryTask == nil, !targets.isEmpty,
              !standingCovers.isEmpty, !captureLeaseHeld() else { return }
        let watches = MenuBarItemLister.inventoryWatches
        let items = lastPlan.hidden + lastPlan.alwaysHidden + lastPlan.shown
        let frames = items.compactMap { item -> MenuBarAX.CoveredFrame? in
            guard targets[item.ownerPID]?.contains(item.extrasIndex) == true,
                  let source = watches[item.ownerPID],
                  source.children.indices.contains(item.extrasIndex) else { return nil }
            return MenuBarAX.CoveredFrame(element: source.children[item.extrasIndex], bounds: item.bounds)
        }
        guard !frames.isEmpty else { return }
        let generation = listingGeneration()
        coverGeometryTask = Task { [weak self] in
            let changed = await Task.detached(priority: .utility) { MenuBarAX.coverGeometryChanged(frames) }.value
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
    /// the last tick, a settled rest, no write pending or recent, no park
    /// being judged, no check open, no cap or correction whose probe is
    /// due, no cover waiting for its colour, nothing revealed.
    private func quietAtRest(frame: CGRect?) -> Bool {
        guard let frame, let last = tickFrame,
              abs(frame.maxX - last.maxX) <= 0.5, abs(frame.width - last.width) <= 0.5,
              abs(frame.minY - last.minY) <= 0.5 else { return false }
        let time = elapsedNow()
        let probeDue = (seatCap != nil || fitCorrection > 0)
            && (stableSince.map { time - $0 >= probeWait - Self.writeCooldown } ?? true)
        // Split for the CI compiler's type checker (Swift 6.3.3).
        let settled = restingSeat != nil && revealed.isEmpty && !wake.isOpen
        let nothingPending = pendingLength == nil && shrinkWantedSince == nil && retrySeat == nil
        let refreshingCovers = usesPositionCovers && settleNeedsFreshListing
        let nothingRunning = settleTask == nil && pointerTask == nil && !blendProbeInFlight && !refreshingCovers
        let nothingJudged = missingSince == nil && overflowStreak == 0 && pendingSeatSpan == nil
        let quietSinceWrite = lastWriteAt.map { time - $0 >= Self.restRefreshDelay } ?? true
        // A colour context that changed under standing covers (appearance,
        // Reduce Transparency) needs a pass even at a quiet bar.
        let colourCurrent = standingCovers.isEmpty || blendContext() == lastPaintedContext
        let guaranteesIdle = unseenPasses == 0 && climbTrial == nil && seatCap?.kind != .mark
            && !captureLeaseHeld()
        return settled && nothingPending && nothingRunning && nothingJudged && quietSinceWrite
            && !probeDue && colourCurrent && guaranteesIdle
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
        inventoryObserver.stop()
        if wasRunning { AppMenuExtent.shared.stop(.divider) }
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
            NSWorkspace.shared.notificationCenter.removeObserver(observer)
        }
        observers = []
        for observer in distributedObservers {
            DistributedNotificationCenter.default().removeObserver(observer)
        }
        distributedObservers = []
        restoreAll()
        // Restoring the spacer can arm a settle; stopping must retire it too.
        settleTask?.cancel()
        settleTask = nil
        settleNeedsFreshListing = false
    }

    isolated deinit {
        if isRunning { AppMenuExtent.shared.stop(.divider) }
        timer?.invalidate()
        listingTask?.cancel()
        coverGeometryTask?.cancel()
        listingWait.signal()
        inventoryObserver.stop()
        displayChangeWork?.cancel()
        settleTask?.cancel()
        wakeTask?.cancel()
        pointerTask?.cancel()
        if let runningAppsListener { RunningApps.shared.removeListener(runningAppsListener) }
        for observer in observers {
            NotificationCenter.default.removeObserver(observer)
            NSWorkspace.shared.notificationCenter.removeObserver(observer)
        }
        for observer in distributedObservers {
            DistributedNotificationCenter.default().removeObserver(observer)
        }
    }

    /// Every spacer collapsed and every cover down: hidden runs come
    /// back, reveals forgotten.
    func restoreAll() {
        revealed = []
        lastForced = []
        barCoveringShown = false
        orderOutCovers()
        pendingWrite = nil
        assign(.hidden, length: desiredFaceWidth ?? controlFrames().hiddenGlyph, exempt: true)
        usesPositionCovers = false
        lastPlan = MenuBarHidePlan()
        loggedSections = nil
        onPlan?(lastPlan)
    }

    /// A fresh geometry reading needs its own recovery proofs.
    private func resetRecoveryEvidence() {
        missingSince = nil
        overflowStreak = 0
        overflowSeenAtGeneration = -1
        pendingWrite = nil
        shrinkWantedSince = nil
    }

    /// The controls were torn down and reinstalled (a host arrived):
    /// the lengths handed to the old items mean nothing to the new ones.
    func controlsReinstalled() {
        assignedLengths = [:]
        usesPositionCovers = false
        seatCap = nil
        recentWrites = []
        lastReading = nil
        desiredFaceWidth = nil
        reportedParked = false
        lastConcealedLength = nil
        lastConcealedEdgeKey = nil
        writtenHiddenRevealed = nil
        pendingWrite = nil
        lastWriteAt = nil
        resetRecoveryEvidence()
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


    private func measureFitEdge(naturalEdge: CGFloat?, base: CGFloat?, pillRoom: CGFloat,
                                missing: Bool, remeasure: Bool) {
        var edge = naturalEdge
        if let previous = measuredFitEdge {
            // A parked run can omit a pill. Accept extra chrome while recovering.
            if missing, (edge ?? -.infinity) < previous { return }
            if let natural = edge, !missing, !remeasure, !writeAtOnce, holdsMenuRoom(),
               measuredPillRoom == pillRoom, let right = restMaxX ?? lastDrawnRight,
               let length = assignedLengths[.hidden] {
                let standing = right - length
                if natural <= standing + Self.anchorSlack {
                    edge = max(natural, min(previous, standing - fitCorrection))
                }
            }
            if let edge, abs(edge - previous) < Self.anchorSlack { return }
        }
        guard edge != measuredFitEdge else { return }
        let sameBase = base.flatMap { value in
            measuredBaseEdge.map { abs($0 - value) < Self.anchorSlack }
        } ?? false
        if !sameBase {
            fitCorrection = 0
        }
        measuredFitEdge = edge
        measuredBaseEdge = base
        measuredPillRoom = pillRoom
        stableSince = nil
        probeWait = Self.correctionProbeDelay
        retrySeat = nil
        resetRecoveryEvidence()
    }

    /// A gesture asks for these sections back for a while; `hide`
    /// pushes them off again.
    /// Who asked for a reveal or a hide. A person's own gesture — a click,
    /// a key, a hover on the stretch — is the one thing the write budget
    /// lets through; a rule, a scene, a timed rehide or show-for-updates is
    /// automatic and pays for its writes like any other. Callers say which;
    /// nothing is inferred from `forcedReveal` or `writeAtOnce`.
    enum Actor: Sendable { case person, automatic }

    func reveal(_ sections: Set<MenuBarItemSection>, by actor: Actor = .person) {
        if actor == .person { personActed() }
        revealed.formUnion(sections)
        MenuBarItemLister.noteBarActivity()
        writeOnce()
        scheduleSettle()
    }

    /// A rehide: a person's, or the rehide timer's landing.
    func hide(by actor: Actor = .person) {
        guard !revealed.isEmpty else { return }
        if actor == .person { personActed() }
        revealed = []
        MenuBarItemLister.noteBarActivity()
        writeOnce()
        scheduleSettle()
    }

    /// The one pass a reveal or a hide asks for, written at once. Its
    /// permission — to skip the damping, and a person's to pass the budget
    /// — is for this request alone: written, a no-op at a width already in
    /// place, or refused, it ends here, so no later automatic write
    /// inherits it. Deferred while the pointer holds the bar, it goes with
    /// the request to the one pass that runs at the drop, and ends there.
    private func writeOnce() {
        writeAtOnce = true
        reconcile()
        if pointerTask != nil, pointerHolds() {
            deferredRequest = (writeAtOnce, personWritePending)
        }
        retireRequest()
    }

    private func retireRequest() {
        writeAtOnce = false
        personWritePending = false
    }

    /// A reveal or hide deferred for the pointer, and whether it was a
    /// person's; the pass at the drop takes it.
    private var deferredRequest: (atOnce: Bool, person: Bool)?

    /// A person acted: in one step the budget's hold and backoff lift, the
    /// cap that rode on the hold goes with it, any climb or retry in hand is
    /// dropped, and the next write — theirs — passes the budget.
    private func personActed() {
        writeBudget.reset()
        releaseHoldState()
        personWritePending = true
    }

    /// Everything that rode on a hold, cleared together: when a hold ends
    /// or a person acts, the next plan may write its target.
    private func releaseHoldState() {
        if let cap = seatCap, cap.kind != .mark { seatCap = nil }
        climbTrial = nil
        climbDrawnSince = nil
        climbCeiling = nil
        retrySeat = nil
        pendingWrite = nil
        shrinkWantedSince = nil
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
        if pendingWrite?.coverMode != nil { pendingWrite = nil }
        restingSeat = nil
        stableSince = nil
        missingSince = nil
        overflowStreak = 0
        retrySeat = nil
        seatCap = nil
        pointerTask = Task { [weak self] in
            var polls = 0
            while let self, !Task.isCancelled, self.pointerHolds(), polls < 400 {
                await self.pointerSleep(Self.pointerPoll)
                polls += 1
            }
            guard let self, !Task.isCancelled else { return }
            self.pointerTask = nil
            Self.log.notice("drag: the bar is still again — reading it once")
            if let request = self.deferredRequest {
                self.deferredRequest = nil
                self.writeAtOnce = request.atOnce
                self.personWritePending = request.person
                self.reconcile()
                self.retireRequest()
            } else {
                self.reconcile()
            }
        }
        return true
    }

    /// Recompute the plan, the spacer lengths and the covers.
    func reconcile() {
        if timerSuspended, started { startTimer() }
        observePositionCoverSeat()
        if deferForPointer() { return }
        expireHoldIfDue()
        if settleNeedsFreshListing, settleTask == nil, barIsVisible(), barShowing(), listingIsScanned(),
           lastControlRefreshAttempt != listingGeneration() {
            scheduleSettle(refreshListing: true)
        }
        guard listingIsComplete() else {
            expireWakeCheck()
            overflowStreak = 0
            overflowSeenAtGeneration = -1
            if usesPositionCovers || !captureLeaseHeld() { orderOutCovers() }
            if pendingWrite?.coverMode != nil { pendingWrite = nil }
            foldWhenEdgeLeavesNoRoom(controls: controlFrames(), row: rowRect())
            guardIcon(controls: controlFrames(), row: rowRect(), items: nil)
            let forced = forcedReveal()
            if forced != lastForced {
                lastForced = forced
                writeAtOnce = true
            }
            if writeAtOnce || effectiveRevealedSections.contains(.hidden) {
                let row = rowRect()
                let controls = controlFrames()
                planningMaxX = controls.hidden.flatMap { $0.intersects(row) ? $0.maxX : nil }
                if boundaryFolded {
                    request(revealedLength(controls: controls), holdShrink: false)
                } else if barIsVisible(), barShowing(), planningMaxX != nil,
                          lastConcealedEdgeKey == edgeKey(), let length = lastConcealedLength {
                    assign(.hidden, length: max(controls.hiddenGlyph, min(length, spacerCeiling())))
                }
            }
            return
        }
        let row = rowRect()
        let controls = controlFrames()
        let items = listItems()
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
            resetRecoveryEvidence()
            // A re-formed bar (wake, Space, display) may be another
            // colour: the next cover reads it again, once.
            Self.log.notice("bar: settled after a change — measuring it again")
        }
        let settling = wake.isQuiet(now: clock)
        let showing = barShowing()
        let missing = Self.dividerMissing(controls: controls, row: row, items: items)
        planningMaxX = controls.hidden.flatMap { $0.intersects(row) ? $0.maxX : nil }
        let canRecover = !settling && showing && barIsVisible()
        let openForRecovery = planRevealed.contains(.hidden)
        let base = guessedFitEdge()
        let pillRoom = Self.pillReservation(items: items, row: row)
        let naturalEdge = base.map { $0 + pillRoom }
        if !settling, showing {
            measureFitEdge(naturalEdge: naturalEdge, base: base, pillRoom: pillRoom,
                           missing: missing, remeasure: remeasure)
        }
        noteIndependentGeometry(items: items, row: row, controls: controls)
        // G3: while our own capture runs and just after, nothing is judged,
        // learned or written by the geometry rules, and the covers stay.
        let quiet = captureLeaseHeld()
        let proposal = canRecover && !quiet && !openForRecovery
            ? positionCoverProposal(controls: controls, items: items, edge: fitEdge) : nil
        let changingMode = proposal.map { $0.covers != usesPositionCovers } == true
            && recordingIndicatorShown() != true
        if pendingWrite?.coverMode != nil, !changingMode { pendingWrite = nil }
        if canRecover, controls.hasHost, !quiet, !changingMode {
            let settledSinceStart = learningAfter.map { elapsedNow() >= $0 } ?? true
            let canLearn = !openForRecovery && !wake.isOpen && settledSinceStart
            reconcileSeat(controls: controls, row: row, items: items, missing: missing,
                          canLearn: canLearn, revealed: openForRecovery)
        } else {
            stableSince = nil
        }
        guardIcon(controls: controls, row: row, items: items)
        let edge = fitEdge
        let forced = forcedReveal()
        if forced != lastForced {
            lastForced = forced
            writeAtOnce = true
        }
        let open = revealed.union(forced)
        let inPlace = usesPositionCovers
        let foldedLength = revealedLength(controls: controls)
        let foldedDrawn = inPlace && !missing && canRecover && hasFreshControlListing
            && pendingSeatSpan == nil && displayChangeWork == nil
            && controls.hidden.map { Self.spanLanded(frame: $0, startFrame: nil, width: foldedLength) } == true
        let coverShown = settings().hideShownWhileRevealing
            && (open.contains(.hidden) || barCoveringShown)
        var cappedAt = caps
        cappedAt.hidden = min(caps.hidden, spacerCeiling())
        var planControls = controls
        planControls.hiddenGlyph = max(controls.minimumGlyph, min(controls.hiddenGlyph, cappedAt.hidden))
        let otherRows = MenuBarItemLister.menuBarRows().filter { $0 != row }
        var plan = Self.plan(items: items,
                             sections: settings().sections, row: row,
                             otherRows: otherRows,
                             controls: planControls, fitEdge: edge,
                             // Coverage measures from the natural edge: a
                             // learned correction or a cap that holds the
                             // spacer short leaves items drawn, and they
                             // are covered.
                             coverageEdge: naturalEdge,
                             revealed: open, caps: cappedAt,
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
            plan.hiddenControlLength = controls.hasHost ? foldedLength : nil
            plan.spacerShortBy = 0
        } else if open.contains(.hidden), plan.hiddenControlLength != nil {
            plan.hiddenControlLength = foldedLength
        }
        let coverTargetsChanged = lastPlan.coverTargets != plan.coverTargets
        lastPlan = plan
        if coverTargetsChanged, started { watchInventoryGeometry() }
        if !changingMode, !open.contains(.hidden), let length = plan.hiddenControlLength {
            lastConcealedLength = length
            lastConcealedEdgeKey = edgeKey()
        }
        let recovering = !inPlace && canRecover && missing
            && (assignedLengths[.hidden] ?? .infinity) > controls.minimumGlyph
        if changingMode, let proposal {
            let length = proposal.covers ? foldedLength : proposal.nativeLength ?? foldedLength
            request(length, holdShrink: false, coverMode: proposal.covers)
        } else if let length = plan.hiddenControlLength, !recovering, (inPlace || retrySeat == nil),
           (!missing || inPlace || writeAtOnce), !settling || writeAtOnce, !quiet || writeAtOnce {
            request(length, holdShrink: !boundaryFolded)
        }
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
        if !recovering, !changingMode {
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

    /// The geometry our own length write cannot move, read once per
    /// complete pass. The cap and the backstop's history are tied to it:
    /// when it changes, the room changed for a reason of the bar's own.
    private func noteIndependentGeometry(items: [MenuBarItem], row: CGRect,
                                         controls: MenuBarControlFrames) {
        if let frame = controls.hidden, frame.intersects(row), !Self.dividerMissing(controls: controls, row: row, items: items) {
            let right = items.filter {
                $0.bounds.intersects(row) && !$0.isLiveActivity && !$0.isNativeOverflowControl
                    && $0.ownerPID != ourPID && $0.bounds.minX >= frame.maxX - 1
            }.sorted { $0.bounds.minX < $1.bounds.minX }
            rightHandSet = right.map { "\($0.id):\(Int($0.bounds.width.rounded()))" }.joined(separator: ",")
        }
        let fmt = { (value: CGFloat?) in value.map { String(format: "%.0f", $0) } ?? "-" }
        independentGeometry = "\(edgeKey())|\(fmt(measuredBaseEdge))|\(fmt(measuredPillRoom))|\(rightHandSet)"
        // A fold to the mark is not a lesson about any geometry: it stays
        // until the mark has drawn and held still, then only the checked
        // climb grows it — whatever changed, the listing coming back
        // complete included.
        if let cap = seatCap, cap.kind != .mark, cap.geometry != independentGeometry {
            Self.log.notice("divider: the bar changed — letting go of the \(cap.length, privacy: .public)pt limit")
            seatCap = nil
            climbCeiling = nil
        }
    }

    /// G2, the icon wins: whatever the listing says — complete or not —
    /// and with or without an anchor, an icon not drawn for `iconPasses`
    /// passes in a row folds to the bare mark. Not drawn means AppKit puts
    /// it off the row or gives no frame at all for a host that exists, or
    /// a complete listing shows macOS's « over its glyph. It does not
    /// grow again until the mark has been drawn and still for
    /// `markSettle`; then it climbs, one drawn step at a time. Persistence
    /// and learning stay gated on a complete listing elsewhere.
    private func guardIcon(controls: MenuBarControlFrames, row: CGRect, items: [MenuBarItem]?) {
        let mark = controls.minimumGlyph
        guard controls.hasHost, barIsVisible(), barShowing(),
              !effectiveRevealedSections.contains(.hidden) else {
            unseenPasses = 0
            return
        }
        // A re-forming bar or a ⌘-drag cannot be judged: the count waits,
        // it does not start again.
        guard !pointerHolds(), !wake.isQuiet(now: wakeClock) else { return }
        let unseen: Bool
        // AppKit's own word (off the row, no frame) counts every pass; the
        // « over our glyph is a listing's word and counts once per fresh
        // listing — a listing from before a write proves nothing.
        var native = true
        if let frame = controls.hidden, frame.intersects(row) {
            unseen = items.map { Self.controlOverflowed(controlFrame: frame, items: $0, row: row,
                                                        glyph: controls.hiddenGlyph) } ?? false
            native = false
        } else {
            unseen = true
        }
        guard unseen else {
            unseenPasses = 0
            return
        }
        let generation = listingIsScanned() ? listingGeneration() : passes
        if native || generation != unseenGeneration {
            unseenGeneration = generation
            unseenPasses += 1
        }
        let written = assignedLengths[.hidden]
        // While macOS shows its recording indicator the bar is shifted by a
        // capture for a few seconds: wait that out, still bounded.
        let passesAllowed = recordingIndicatorShown() == true ? Self.iconPassesWhileRecording : Self.iconPasses
        guard unseenPasses >= passesAllowed, written.map({ $0 > mark + 1 }) ?? true else { return }
        // What failed is the ceiling of the climb back, unless the bar
        // was moved by something else meanwhile.
        if let written, written > mark + 1 { climbCeiling = min(climbCeiling ?? written, written) }
        climbTrial = nil
        retrySeat = nil
        Self.log.notice("divider: the icon is not drawn — folding to the mark")
        seatCap = SeatCap(length: mark, right: nil, revealed: false,
                          geometry: listingIsComplete() ? independentGeometry : "incomplete", kind: .mark)
        markDrawnSince = nil
        pendingWrite = nil
        shrinkWantedSince = nil
        assign(.hidden, length: mark, fold: true)
        // The budget never refuses a fold to the mark; should anything else
        // have, the count stands and the next pass folds again.
        if let folded = assignedLengths[.hidden], abs(folded - mark) < 1 { unseenPasses = 0 }
    }

    /// G2's climb: from a drawn seat, the next step is half the way to the
    /// plan's length (or to the last length that failed), never less than
    /// one `overflowStep`; it must draw and hold still for `climbSettle`
    /// before the next. A failed step falls back to the last length that
    /// drew (`retrySeat`), never walking down. The rest probe climbs the
    /// same way, so room that comes back part of the way is used.
    private func climbStep(frame: CGRect, controls: MenuBarControlFrames, target: CGFloat) -> Bool {
        guard let standing = assignedLengths[.hidden], target > standing + 1 else { return false }
        let ceiling = min(target + 1, climbCeiling ?? .infinity)
        guard ceiling - standing > Self.overflowStep else { return false }
        let half = ((ceiling - standing) / 2).rounded(.down)
        let trial = min(target, standing + max(Self.overflowStep, half))
        guard trial > standing + 1 else { return false }
        assign(.hidden, length: trial, probe: true)
        // Only a step that was written is a step: the budget or a lease
        // may have refused it.
        guard let written = assignedLengths[.hidden], abs(written - trial) < 1 else { return false }
        climbTrial = trial
        retrySeat = standing
        climbDrawnSince = nil
        Self.log.notice("divider: climbing from \(standing, privacy: .public)pt to \(trial, privacy: .public)pt")
        return true
    }

    /// The length the plan would claim from this drawn frame: the learned
    /// edge to the frame's right edge, under the screen's ceiling.
    private func plannedLength(frame: CGRect, controls: MenuBarControlFrames) -> CGFloat {
        guard let edge = fitEdge else { return frame.width }
        return Self.spacerLength(controlFrame: frame, fitEdge: edge, cap: spacerCeiling(),
                                 glyph: controls.hiddenGlyph)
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

    /// A hold that ran out ends here, and what rode on it goes with it.
    private func expireHoldIfDue() {
        guard writeBudget.expireHold(at: elapsedNow()) else { return }
        Self.log.notice("divider: the write budget's hold is over — the plan may write again")
        releaseHoldState()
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
        RunLoop.main.add(timer, forMode: .common)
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

    /// While the inventory is incomplete AppKit's frame can still read the
    /// old seat on the row although macOS has parked it. The edge measured
    /// without the listing (notch, menus, the last pill room) is evidence of
    /// its own: when the written seat no longer fits it, fold to the mark
    /// at once. Nothing is learned or saved from it.
    private func foldWhenEdgeLeavesNoRoom(controls: MenuBarControlFrames, row: CGRect) {
        let mark = controls.minimumGlyph
        guard controls.hasHost, barIsVisible(), barShowing(), !effectiveRevealedSections.contains(.hidden),
              !wake.isQuiet(now: wakeClock), let written = assignedLengths[.hidden], written > mark + 1,
              let base = guessedFitEdge() else { return }
        let right = controls.hidden.flatMap { $0.intersects(row) ? $0.maxX : nil } ?? lastDrawnRight
        guard let right else { return }
        let edge = base + (measuredPillRoom ?? 0) + fitCorrection
        guard right - written < edge - Self.overflowStep else { return }
        if let written = assignedLengths[.hidden] { climbCeiling = min(climbCeiling ?? written, written) }
        Self.log.notice("divider: the measured edge leaves no room while the listing is incomplete — folding to the mark")
        seatCap = SeatCap(length: mark, right: nil, revealed: false, geometry: "incomplete", kind: .mark)
        markDrawnSince = nil
        climbTrial = nil
        retrySeat = nil
        pendingWrite = nil
        assign(.hidden, length: mark, fold: true)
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
        restingSeat = nil
        restCandidate = nil
        lastReading = nil
        // A Space change moves no item: the last drawn edge still holds.
        if !light {
            lastDrawnRight = nil
            lastDrawnLength = nil
        }
        // A re-formed bar (wake, Space, display) may be another colour:
        // the next cover reads it once.
        blendEpoch += 1
        stableSince = nil
        retrySeat = nil
        probeWait = Self.correctionProbeDelay
        wake.noteEvent(now: wakeClock, light: light)
        wakeGenerationFloor = listingGeneration()
        wakePassFloor = passes
        selfCheckSpent = false
        standingStrikes = 0
        standingSince = nil
        Self.log.notice("bar: \(why, privacy: .public) — leaving the spacer alone for a few seconds, then checking the icon")
        scheduleWakeCheck()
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
            reseat(because: trouble, glyph: controls.hiddenGlyph)
        } else if case .stuck(let trouble) = wake.verdict {
            Self.log.notice("bar: the icon is still wrong after one re-seat (\(String(describing: trouble), privacy: .public)) — leaving it")
        }
    }

    /// Fold the spacer and write it again, once: a length write makes macOS
    /// sort the row afresh. Caps and lessons are forgotten with it.
    private func reseat(because trouble: MenuBarWakeRecovery.Trouble, glyph: CGFloat) {
        Self.log.notice("bar: re-seating the icon once (\(String(describing: trouble), privacy: .public))")
        resetRecoveryEvidence()
        let floor = glyph + MenuBarUtility.boundaryAffordance
        // Fold to the floor; when the item already wears it, a hair more,
        // so the write is a change the bar can feel.
        let standing = assignedLengths[.hidden] ?? 0
        let fold = standing > floor + 1 ? glyph : floor + 2
        assignedLengths[.hidden] = nil
        assign(.hidden, length: fold)
        writeAtOnce = true
    }

    func dividerSeatNow() -> MenuBarDividerSeat {
        let controls = controlFrames()
        guard controls.hasHost, barIsVisible(), barShowing(),
              listingIsComplete(), !isRunning || hasFreshControlListing else { return .unknown }
        if !Self.dividerMissing(controls: controls, row: rowRect(), items: listItems()) { return .drawn }
        if let written = assignedLengths[.hidden], written <= controls.minimumGlyph { return .parkAtMinimum }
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

    /// Use right-hand neighbors only while AppKit cannot place the icon.
    /// A neighbor's current x revalidates the old anchor on this listing.
    private func observedRight(items: [MenuBarItem], row: CGRect) -> CGFloat? {
        guard let seat = restingSeat else { return planningMaxX }
        let deltas = seat.neighbors.compactMap { old -> CGFloat? in
            guard let item = items.first(where: { $0.id == old.id && $0.ownerPID == old.ownerPID }),
                  item.bounds.intersects(row), abs(item.bounds.width - old.bounds.width) <= Self.anchorSlack
            else { return nil }
            return item.bounds.minX - old.bounds.minX
        }
        guard let delta = deltas.first else { return planningMaxX }
        guard deltas.allSatisfy({ abs($0 - delta) <= Self.anchorSlack }) else { return nil }
        let neighborRight = seat.right + delta
        // AppKit can still report the last visible frame while overflow is drawn.
        if let planningMaxX {
            if abs(planningMaxX - neighborRight) <= Self.anchorSlack { return planningMaxX }
            // Conflicting frames may justify a safety fold. They cannot
            // establish that the divider is at its unshifted position.
            if abs(delta) <= Self.anchorSlack { return nil }
        }
        return neighborRight
    }

    private func reconcileSeat(controls: MenuBarControlFrames, row: CGRect, items: [MenuBarItem],
                               missing: Bool, canLearn: Bool, revealed: Bool) {
        let scanned = listingIsScanned()
        let generation = scanned ? listingGeneration() : passes
        let floor = scanned ? lengthWrittenAtGeneration : lengthWrittenAtPass
        let right = observedRight(items: items, row: row)
        let atRest = right.flatMap { current in restMaxX.map { abs(current - $0) <= Self.anchorSlack } } ?? false
        let fresh = generation > floor && (!scanned || hasFreshControlListing || (!isRunning && atRest))
        let time = elapsedNow()
        if !revealed, seatCap?.revealed == true {
            seatCap = nil
            overflowStreak = 0
            missingSince = nil
        }
        // Two fresh readings at the same written length that disagree are
        // the bar moving on its own (a recording shift, an item to our
        // right coming or going), never our write. More room that way lets
        // a park's cap go; a move either way breaks the backstop's count.
        if fresh, let right {
            let length = assignedLengths[.hidden]
            if let previous = lastReading, previous.length == length,
               abs(right - previous.right) > Self.anchorSlack {
                independentMoves += 1
                if right > previous.right, let cap = seatCap, cap.kind != .mark {
                    Self.log.notice("divider: the bar gave back room — letting go of the \(cap.length, privacy: .public)pt limit")
                    seatCap = nil
                    climbCeiling = nil
                }
            }
            lastReading = (right, length)
        }

        if !missing {
            missingSince = nil
            overflowStreak = 0
            reportedParked = false
            guard let frame = controls.hidden,
                  MenuBarWakeRecovery.widthStands(frame: frame, written: assignedLengths[.hidden]) else { return }
            // The rest is a right edge that has held still, drawn on every
            // pass, for `restRefreshDelay` — longer than any recording
            // shift — so nothing is ever learned from a shifted bar. It is
            // AppKit's own frame, so it needs no fresh AX listing.
            if !revealed {
                if let candidate = restCandidate, abs(candidate.right - frame.maxX) <= Self.anchorSlack {
                    let settled = time - candidate.since >= Self.restRefreshDelay
                    let moved = restMaxX.map { abs($0 - frame.maxX) > Self.anchorSlack } ?? true
                    if settled, moved || atRest {
                        let neighbors = items.filter {
                            !$0.isNativeOverflowControl && !$0.isLiveActivity && $0.bounds.intersects(row)
                                && $0.bounds.minX >= frame.maxX - 1 && $0.ownerPID != ourPID
                        }.sorted { $0.bounds.minX < $1.bounds.minX }
                        restingSeat = RestingSeat(right: frame.maxX, neighbors: Array(neighbors.prefix(3)))
                    }
                } else {
                    restCandidate = (frame.maxX, time)
                }
            }
            // AppKit's own frame at the written width, on the row and clear
            // of the «, is the length that drew; no AX listing is needed.
            if let written = assignedLengths[.hidden], abs(frame.width - written) <= 1 {
                lastDrawnLength = frame.width
            }
            guard fresh else { return }
            lastDrawnRight = frame.maxX
            lastDrawnLength = frame.width
            episodeSteps = 0
            // The budget runs on the elapsed clock only; a wall date here
            // read as a jump each time and ran its minute fast.
            writeBudget.noteDrawn(frame.width, at: time)
            if seatCap != nil, seatCap?.right == nil {
                seatCap?.right = frame.maxX
            }
            if usesPositionCovers { return }
            // G2: the folded mark grows only once it has drawn and held
            // still; until then its cap stands.
            if seatCap?.kind == .mark {
                let since = markDrawnSince ?? time
                markDrawnSince = since
                guard time - since >= Self.markSettle else { return }
                let target = plannedLength(frame: frame, controls: controls)
                climbTrial = nil
                retrySeat = nil
                if climbStep(frame: frame, controls: controls, target: target) {
                    // The first step went out: the mark is the climb's floor.
                    markDrawnSince = nil
                    seatCap?.kind = .park
                    seatCap?.right = frame.maxX
                    seatCap?.geometry = independentGeometry
                } else if target <= frame.width + 1 {
                    // Nothing to climb to: the mark is the seat.
                    markDrawnSince = nil
                    seatCap = nil
                }
                // A step the budget or a lease refused leaves the mark's cap
                // standing; the climb starts when it can.
                return
            }
            // A climb step that drew: once it has held still, it is the new
            // floor, and the next step goes on toward the plan.
            if let trial = climbTrial, abs(frame.width - trial) <= 1 {
                let since = climbDrawnSince ?? time
                climbDrawnSince = since
                guard time - since >= Self.climbSettle else { return }
                climbTrial = nil
                climbDrawnSince = nil
                retrySeat = nil
                let target = plannedLength(frame: frame, controls: controls)
                if trial >= target - 1 {
                    // All the room the plan wants draws: no cap, no lesson.
                    Self.log.notice("divider: \(trial, privacy: .public)pt draws — the limit is gone")
                    seatCap = nil
                    fitCorrection = 0
                    climbCeiling = nil
                    probeWait = Self.correctionProbeDelay
                    return
                }
                seatCap = SeatCap(length: trial, right: frame.maxX, revealed: false,
                                  geometry: independentGeometry, kind: .park)
                _ = climbStep(frame: frame, controls: controls, target: target)
                return
            }
            // A climb that has a ceiling goes on from the floor it fell back
            // to, halving the gap below the step that failed, once the floor
            // has drawn and held still.
            // A ceiling within one step of the floor is converged: it stays,
            // so no probe asks again for a length known to fail, until a
            // real change lets it go.
            if let ceiling = climbCeiling, climbTrial == nil, seatCap?.kind == .park,
               let floor = seatCap?.length, abs(frame.width - floor) <= 1,
               ceiling - floor > Self.overflowStep {
                let since = climbDrawnSince ?? time
                climbDrawnSince = since
                if time - since >= Self.climbSettle {
                    climbDrawnSince = nil
                    _ = climbStep(frame: frame, controls: controls,
                                  target: plannedLength(frame: frame, controls: controls))
                    return
                }
            }
            let drawnAtRest = restMaxX.map { abs(frame.maxX - $0) <= Self.anchorSlack } ?? false
            guard canLearn, atRest, drawnAtRest else {
                stableSince = nil
                return
            }
            // G5: a lesson outlives its cap only on positive evidence that the
            // bar is not shifted by a recording: the indicator is not shown.
            // A park's cap that a verified rest proves — drawn at the cap, at
            // the right edge the park was read at — becomes the lesson then.
            if let cap = seatCap, cap.kind == .park, !cap.revealed, let parkedRight = cap.right,
               abs(parkedRight - frame.maxX) <= Self.anchorSlack, abs(frame.width - cap.length) <= 1,
               let edge = measuredFitEdge, recordingIndicatorShown() == false {
                fitCorrection = max(fitCorrection, (frame.maxX - edge - cap.length).rounded(.down))
                seatCap = nil
            }
            let since = stableSince ?? time
            stableSince = since
            guard fitCorrection > 0 || seatCap != nil,
                  time - since >= probeWait,
                  let edge = measuredFitEdge else { return }
            let target = Self.spacerLength(controlFrame: frame, fitEdge: edge, cap: spacerCeiling(),
                                           glyph: controls.minimumGlyph)
            // The rest probe climbs: half the way to the full length, step by
            // drawn step, so room that came back part of the way is used.
            // Each probe that starts doubles the wait for the next.
            probeWait = min(probeWait * 2, Self.probeWaitLongest)
            stableSince = nil
            // The probe looks all the way up again, half the way per step.
            climbCeiling = nil
            _ = climbStep(frame: frame, controls: controls, target: target)
            return
        }

        stableSince = nil
        restCandidate = nil
        guard fresh, !usesPositionCovers else { return }
        let minimum = controls.minimumGlyph
        let initialPark = assignedLengths[.hidden] == nil
        let asked = assignedLengths[.hidden] ?? (minimum + MenuBarUtility.boundaryAffordance)
        guard asked > minimum else { return }
        if missingRight != right {
            if missingRight == nil || right == nil || abs((missingRight ?? 0) - (right ?? 0)) > Self.anchorSlack {
                overflowStreak = 0
                missingSince = nil
            }
            missingRight = right
        }
        let since = missingSince ?? time
        missingSince = since
        if generation != overflowSeenAtGeneration {
            overflowSeenAtGeneration = generation
            overflowStreak = min(overflowStreak + 1, 2)
            if overflowStreak == 1, isRunning, scanned, settleTask == nil {
                scheduleSettle(refreshListing: true)
            }
        }
        guard overflowStreak == 2, lastWriteAt.map({ time - $0 >= Self.writeCooldown }) ?? true else { return }
        // The old coordinate can bound a fold for newly measured chrome.
        // It still cannot prove that the bar is at rest.
        let available = (right ?? lastDrawnRight ?? restMaxX).flatMap { anchor in
            measuredFitEdge.map { max(minimum, (anchor - $0 - fitCorrection).rounded(.down)) }
        }
        let measuredShrink = available.map { $0 < asked } ?? false
        // No anchor at all — a display change, a wake, a re-created item —
        // and stepping 8 pt at a time down from a reservation sized for
        // another screen took minutes. Fold to the mark, which draws if
        // anything does, and plan again from the seat it finds.
        if !initialPark, available == nil, retrySeat == nil, seatCap?.kind != .mark {
            overflowStreak = 0
            Self.log.notice("divider: parked with nothing to measure from — folding to the mark")
            seatCap = SeatCap(length: minimum, right: nil, revealed: revealed,
                              geometry: independentGeometry, kind: .mark)
            markDrawnSince = nil
            climbCeiling = asked
            pendingWrite = nil
            shrinkWantedSince = nil
            assign(.hidden, length: minimum, fold: true)
            return
        }
        // Without a current seat or neighbor, a short-lived park provides no
        // way to distinguish a shifted bar from one that needs less spacer.
        // A park right after our own write grew the item past the last
        // drawn length is our overshoot: nothing to wait out.
        let overshoot = lastDrawnLength.map { asked > $0 + 1 } ?? false
        if right == nil, !initialPark, !measuredShrink, retrySeat == nil, !overshoot,
           time - since < Self.shrinkHold { return }
        overflowStreak = 0
        if initialPark {
            Self.log.notice("divider: starting seat is parked; trying the mark")
            assign(.hidden, length: minimum, fold: true)
            return
        }
        let doublings = max(0, episodeSteps - Self.stepsBeforeDoubling + 1)
        let step = min(Self.longestStep, Self.overflowStep * CGFloat(1 << min(doublings, 4)))
        episodeSteps += 1
        var shorter = max(minimum, asked - step)
        // Our own write grew the item past the last length that drew: the
        // icon comes back first, at that length, and the climb goes on
        // from there with the overshoot as its ceiling.
        var fellBack = false
        if overshoot, retrySeat == nil, let drawn = lastDrawnLength, drawn >= minimum, drawn < asked - 1 {
            shorter = drawn
            fellBack = true
            climbCeiling = min(climbCeiling ?? asked, asked)
        }
        let trialLength = retrySeat
        retrySeat = nil
        if let trialLength {
            // A climb step that failed: back to the last length that drew,
            // and the step is the new ceiling.
            shorter = max(minimum, trialLength)
            climbCeiling = min(climbCeiling ?? asked, asked)
            // A step that failed says the room is tight: the next probe
            // waits at least two minutes.
            probeWait = max(probeWait, 2 * Self.correctionProbeDelay)
            climbTrial = nil
            climbDrawnSince = nil
        }
        if trialLength != nil {
            // A failed climb step falls back to the last length that drew,
            // never to a measured guess below it.
        } else if let available, measuredShrink {
            shorter = available
        } else if let right, let measuredFitEdge, canLearn, atRest, trialLength == nil, !fellBack,
                  recordingIndicatorShown() == false {
            fitCorrection = max(fitCorrection, right - measuredFitEdge - shorter)
        }
        // A chrome-derived width is already in the planner. Unknown extra
        // shortening is temporary until we can place the divider again.
        // The park is a cap for this geometry, measured shrink or not:
        // the plan must not ask for the parked length again until the
        // chrome, the menus or the display change, or the rest probe
        // proves it draws.
        if !canLearn || !atRest || measuredFitEdge == nil || trialLength != nil || revealed
            || (right == nil && measuredShrink) || fellBack || recordingIndicatorShown() != false {
            seatCap = SeatCap(length: shorter, right: right, revealed: revealed,
                              geometry: independentGeometry, kind: .park)
        }
        Self.log.notice("boundary parked at \(asked, privacy: .public)pt; shortening to \(shorter, privacy: .public)pt")
        if !reportedParked {
            reportedParked = true
            onParkedLesson()
        }
        pendingWrite = nil
        shrinkWantedSince = nil
        // Back to a length that drew is a fold toward the icon: it passes
        // the write budget's hold.
        assign(.hidden, length: shorter, fold: trialLength != nil)
    }

    /// Automatic spacer changes and all mode changes wait for two agreeing
    /// passes and the write cooldown. A reveal or hide can write at once
    /// within the current mode.
    private func request(_ length: CGFloat, holdShrink: Bool, coverMode: Bool? = nil) {
        let rounded = length.rounded()
        if coverMode == nil, let current = assignedLengths[.hidden], abs(current - rounded) < 1,
           writtenHiddenRevealed == boundaryFolded {
            pendingWrite = nil
            shrinkWantedSince = nil
            return
        }
        if coverMode == nil, writeAtOnce {
            pendingWrite = nil
            shrinkWantedSince = nil
            assign(.hidden, length: rounded)
            return
        }
        if coverMode == nil, usesPositionCovers, let written = assignedLengths[.hidden], rounded < written {
            pendingWrite = nil
            shrinkWantedSince = nil
            assign(.hidden, length: rounded, fold: true)
            return
        }
        // A held budget writes nothing; the agreement the plan builds up
        // stands, so the write goes out the moment the hold ends.
        let time = elapsedNow()
        let agrees = pendingWrite.map { abs($0.length - rounded) < 1 && $0.coverMode == coverMode } == true
        if writeBudget.holding(at: time) {
            pendingWrite = (rounded, coverMode)
            return
        }
        if holdShrink, let current = assignedLengths[.hidden], rounded < current {
            // A shorter spacer waits out `shrinkHold` — see there.
            let since = shrinkWantedSince ?? time
            shrinkWantedSince = since
            guard time - since >= Self.shrinkHold else { return }
        } else {
            shrinkWantedSince = nil
        }
        let cooled = lastWriteAt.map { time - $0 >= Self.writeCooldown } ?? true
        guard coverMode != nil || cooled else { return }
        if agrees, cooled {
            pendingWrite = nil
            assign(.hidden, length: rounded, coverMode: coverMode)
        } else {
            pendingWrite = (rounded, coverMode)
        }
    }

    /// A reveal can fold the affordance even when the planned width
    /// stays glyph-only. Deduplicate the width and reveal state together.
    private func assign(_ section: MenuBarItemSection, length: CGFloat, probe: Bool = false,
                        fold: Bool = false, exempt: Bool = false, coverMode: Bool? = nil) {
        let requested = length.rounded()
        var rounded = requested
        let asked = writeAtOnce
        writeAtOnce = false
        let hiddenRevealed = (coverMode ?? usesPositionCovers) || effectiveRevealedSections.contains(.hidden)
        // The writer reads the planner's cap: nothing but the rest probe
        // and the climb claims more than it.
        if section == .hidden, !probe, let cap = seatCap, cap.revealed == hiddenRevealed {
            rounded = min(rounded, cap.length)
        }
        guard coverMode == nil || rounded == requested else { return }
        if coverMode == nil, let current = assignedLengths[section], abs(current - rounded) < 1,
           section != .hidden || writtenHiddenRevealed == hiddenRevealed { return }
        // The person's token covers the one write their gesture asked for.
        let person = section == .hidden && personWritePending && asked
        if section == .hidden { personWritePending = false }
        // G3: our own capture holds a lease on the bar; only a fold toward
        // the icon or a person's gesture writes under it.
        if section == .hidden, !exempt, !person, !fold, captureLeaseHeld() { return }
        // G1: every automatic write passes the budget, revealed or not,
        // whatever asked for it — a rule's overlay, a timed rehide and a
        // re-seat included. Only a person's gesture and the documented
        // lifecycle writes (`exempt`: stop's restore) do not.
        if section == .hidden, !person, !exempt {
            let mark = controlFrames().minimumGlyph
            let clock = elapsedNow()
            let held = writeBudget.holding(at: clock)
            switch writeBudget.admit(rounded, fold: fold, mark: mark, at: clock) {
            case .blocked:
                return
            case .write(let admitted):
                guard coverMode == nil || admitted == requested else { return }
                if fold, admitted < rounded - 0.5 {
                    // A spent budget writes a fold as a fold to the bare
                    // mark: from there the only way up is the checked climb.
                    seatCap = SeatCap(length: admitted, right: nil, revealed: false,
                                      geometry: listingIsComplete() ? independentGeometry : "incomplete",
                                      kind: .mark)
                    markDrawnSince = nil
                    climbTrial = nil
                    retrySeat = nil
                }
                if !held, writeBudget.holding(at: clock) {
                    Self.log.notice("divider: the write budget is spent — holding \(admitted, privacy: .public)pt for a while")
                    // A fold to the mark keeps its cap: after a fold the
                    // only way up is the checked climb, hold or no hold.
                    if seatCap?.kind != .mark {
                        seatCap = SeatCap(length: admitted, right: planningMaxX, revealed: false,
                                          geometry: independentGeometry, kind: .held)
                    }
                    climbTrial = nil
                    retrySeat = nil
                }
                rounded = admitted
            }
            if coverMode == nil, let current = assignedLengths[section], abs(current - rounded) < 1,
               writtenHiddenRevealed == hiddenRevealed { return }
        }
        if let coverMode {
            orderOutCovers()
            usesPositionCovers = coverMode
            coverSeat = nil
            measuredFitEdge = nil
            measuredBaseEdge = nil
            measuredPillRoom = nil
            fitCorrection = 0
            lastConcealedLength = nil
            resetRecoveryEvidence()
        }
        if section == .hidden, let before = controlFrames().hidden {
            // The bar packs the item from its right edge: until AppKit shows
            // the written width (and a listing taken after it lands), the
            // item may be anywhere in the old seat or the new one, and no
            // cover goes there.
            let after = CGRect(x: before.maxX - rounded, y: before.minY, width: rounded, height: before.height)
            holdSpan(before.union(after), width: rounded)
        }
        let widthChanged = assignedLengths[section] != rounded
        assignedLengths[section] = rounded
        if section == .hidden { writtenHiddenRevealed = hiddenRevealed }
        controlWriteRevision += 1
        lastControlRefreshAttempt = nil
        lengthWrittenAtGeneration = listingGeneration()
        lengthWrittenAtPass = passes
        lastWriteAt = elapsedNow()
        setControlLength(section, rounded)
        if widthChanged {
            Self.log.debug("divider length: \(rounded, privacy: .public)pt")
        }
        if section == .hidden, !hiddenRevealed, !asked, !probe {
            noteConcealedWrite(rounded)
        }
        scheduleSettle(refreshListing: true)
    }

    /// The backstop: a concealed length the hider wrote on its own —
    /// never a person's reveal or hide, never the rest probe — that takes
    /// turns with one other length A, B, A, B, A inside a minute, while
    /// nothing the bar did on its own changed (the same independent
    /// geometry, no independent move of the right edge), is a loop driven
    /// by our own writes, whatever caused it. A pill coming and going, an
    /// item to our right, a recording shift all change one of those and
    /// clear the count. Hold the shorter length as the cap, say so once;
    /// the cap's own rules let it go.
    private func noteConcealedWrite(_ length: CGFloat) {
        let time = elapsedNow()
        recentWrites.append((time, length, independentGeometry, independentMoves))
        recentWrites.removeAll {
            time - $0.at > Self.oscillationWindow
                || $0.geometry != independentGeometry || $0.moves != independentMoves
        }
        if recentWrites.count > 5 { recentWrites.removeFirst(recentWrites.count - 5) }
        guard seatCap?.kind != .held,
              let shorter = Self.alternatingPair(recentWrites.map(\.length)) else { return }
        recentWrites = []
        seatCap = SeatCap(length: shorter, right: planningMaxX, revealed: false,
                          geometry: independentGeometry, kind: .held)
        Self.log.notice("divider: lengths kept taking turns — holding \(shorter, privacy: .public)pt until the bar changes")
        if length > shorter {
            pendingWrite = nil
            shrinkWantedSince = nil
            assign(.hidden, length: shorter)
        }
    }

    /// The shorter of two lengths that alternate over the last five
    /// writes (A, B, A, B, A); nil for anything else. Pure so a test
    /// pins it.
    nonisolated static func alternatingPair(_ lengths: [CGFloat]) -> CGFloat? {
        guard lengths.count >= 5 else { return nil }
        let last = Array(lengths.suffix(5))
        let a = last[0], b = last[1]
        guard abs(a - b) >= 1 else { return nil }
        for (index, value) in last.enumerated() where abs(value - (index.isMultiple(of: 2) ? a : b)) >= 1 {
            return nil
        }
        return min(a, b)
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
    /// The wait R10's retry test gives a failed capture. There is no timed
    /// retry: a failed context is read again only when the context changes.
    nonisolated static let blendRetryDelay: TimeInterval = 30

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
            (unseenPasses == 0, "unseen"), (pendingSeatSpan == nil, "seat in motion"),
            (retrySeat == nil && climbTrial == nil, "climbing"), (seatCap?.kind != .mark, "mark"),
            (!wake.isOpen, "check open"), (!writeBudget.holding(at: time), "budget hold"),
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

    /// The covers standing now, for diagnostics and tests.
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
    /// covered: a few points is the rounding of a length, not a gap.
    nonisolated static let spacerShortSlack: CGFloat = 8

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
