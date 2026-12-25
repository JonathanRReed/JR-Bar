import AppKit
import JRBarCore
import JRBarLEDS
import OSLog
import QuartzCore

/// Builds one Screen Bar keyframe plan at a time. A burst of new programs
/// keeps only the newest request behind the one already running, so a slow
/// plan cannot turn brightness changes into an unbounded detached-task queue.
@MainActor
final class ScreenBarPlanQueue {
    typealias Renderer = @Sendable (LEDSSampler) async -> LEDSKeyframePlan?
    typealias Result = @MainActor (_ generation: UInt64, _ sampler: LEDSSampler,
                                   _ plan: LEDSKeyframePlan?) -> Void

    struct Request {
        let generation: UInt64
        let sampler: LEDSSampler
        let transfer: CoreStripTransfer?
    }

    static let defaultRenderer: Renderer = { sampler in
        await Task.detached(priority: .userInitiated) {
            LEDSKeyframePlan.render(sampler: sampler)
        }.value
    }

    private let renderer: Renderer
    private var active: Request?
    private var pending: Request?
    private var worker: Task<Void, Never>?
    private var idleWaiters: [CheckedContinuation<Void, Never>] = []
    var onResult: Result?

    /// Test diagnostics for the scheduling contract, not product state.
    private(set) var renderStarts = 0
    var activeGeneration: UInt64? { active?.generation }
    var pendingGeneration: UInt64? { pending?.generation }

    init(renderer: @escaping Renderer = ScreenBarPlanQueue.defaultRenderer) {
        self.renderer = renderer
    }

    func submit(generation: UInt64, sampler: LEDSSampler, transfer: CoreStripTransfer? = nil) {
        let request = Request(generation: generation, sampler: sampler, transfer: transfer)
        guard active == nil else {
            pending = request
            return
        }
        start(request)
    }

    func contains(generation: UInt64) -> Bool {
        active?.generation == generation || pending?.generation == generation
    }

    /// Parking drops work that has not started. The active synchronous
    /// renderer may finish, but no successor starts until admission reopens.
    func discardPending() {
        pending = nil
        if active == nil { resumeIdleWaiters() }
    }

    func pause() {
        worker?.cancel()
        worker = nil
        active = nil
        pending = nil
        resumeIdleWaiters()
    }

    func cancel() {
        pause()
        onResult = nil
    }

    /// Deterministic test seam: waits for the active render and its one
    /// coalesced successor, without polling a clock.
    func waitUntilIdle() async {
        if active == nil, pending == nil { return }
        await withCheckedContinuation { idleWaiters.append($0) }
    }

    private func start(_ request: Request) {
        active = request
        renderStarts += 1
        let renderer = self.renderer
        worker = Task { @MainActor [weak self] in
            guard !Task.isCancelled else { return }
            let plan: LEDSKeyframePlan?
            if let transfer = request.transfer {
                // The frame clock is already showing this program. The plan
                // only decides when that clock can stop, so it yields to
                // anything a person is waiting on.
                plan = await Task.detached(priority: .utility) {
                    ScreenBarLightTransfer.plan(sampler: request.sampler, transfer: transfer)
                }.value
            } else {
                plan = await renderer(request.sampler)
            }
            guard !Task.isCancelled else { return }
            self?.finish(request, plan: plan)
        }
    }

    private func finish(_ request: Request, plan: LEDSKeyframePlan?) {
        guard active?.generation == request.generation,
              active?.sampler === request.sampler else { return }
        // Keep the active slot occupied through the callback. A callback may
        // synchronously submit a newer program; it must replace `pending`,
        // never start a second renderer beside this finishing one.
        onResult?(request.generation, request.sampler, plan)
        guard active?.generation == request.generation,
              active?.sampler === request.sampler else { return }
        active = nil
        worker = nil
        if let pending {
            self.pending = nil
            start(pending)
        } else {
            resumeIdleWaiters()
        }
    }

    private func resumeIdleWaiters() {
        let waiters = idleWaiters
        idleWaiters.removeAll()
        for waiter in waiters { waiter.resume() }
    }
}

/// Owns the Screen Bar panel, the program currently on it, and how it moves.
///
/// A program is rendered once into keyframe tracks (`LEDSKeyframePlan`) and
/// handed to Core Animation, phase-locked to the daemon's anchor. The
/// render server interpolates without app frame ticks. A program whose
/// cycle is too long to keyframe keeps the older frame clock: a
/// `CADisplayLink` preferring 60 Hz that runs the sampler on ticks and pauses whenever
/// the program has gone still or nobody can see the bar
/// (`ScreenBarVisibility`).
@MainActor
final class ScreenBarController {
    /// The document value's default when the daemon has not sent
    /// `virtual_status_device_wraps_menu_bar`: wrap, as it always was.
    static let defaultWrapMenuBar = true

    /// `virtual_status_device_wraps_menu_bar`, live from the settings
    /// document: the wings along the menu bar. Off means a plain band
    /// exactly the notch gap wide.
    var wrapMenuBar = ScreenBarController.defaultWrapMenuBar {
        didSet { if wrapMenuBar != oldValue { reposition() } }
    }
    /// `screen_bar_show_in_full_screen` (absent = show, as it always was):
    /// whether the panel keeps its `.fullScreenAuxiliary` membership.
    var showsInFullScreen = true {
        didSet {
            panel?.showsInFullScreen = showsInFullScreen
            if showsInFullScreen != oldValue { updateVideoGuard() }
        }
    }
    /// `jrbar.screenBarHideOverVideo` (default on): with Show in full
    /// screen on, the band still steps aside while the frontmost app is
    /// the one playing media and fills the screen — over a movie, not
    /// over a full-screen terminal with music behind it. App-local, like
    /// the camera hold: the band and the now-playing reading are the app's.
    static let hideOverVideoDefaultsKey = "jrbar.screenBarHideOverVideo"
    private var hideOverVideo = UserDefaults.standard.object(forKey: ScreenBarController.hideOverVideoDefaultsKey) as? Bool ?? true
    /// The defaults watch that re-reads the two switches above; held for
    /// the controller's life, which is the app's.
    private var defaultsObserver: NSObjectProtocol?
    /// `screen_bar_hidden_apps`, live from the settings document: while
    /// one of these apps is frontmost the band steps aside exactly as it
    /// does over a full-screen video — ordered in, faded out, answering
    /// nothing — and comes back when another app takes the front.
    var hiddenApps: [String] = [] {
        didSet { if hiddenApps != oldValue { updateVideoGuard() } }
    }
    /// The now-playing app's bundle id while it is actually playing; nil
    /// when nothing plays or the source named no app.
    var nowPlaying: String? {
        didSet { if nowPlaying != oldValue { updateVideoGuard() } }
    }
    /// Whether the band has stepped aside for a full-screen video: the
    /// panel stays ordered in (no Space dance) at zero alpha, and it
    /// answers no hover or click while it does.
    var steppedAsideForVideo: Bool { visibility.steppedAside }
    /// Shown, asleep, stepped aside — and whether anybody can see the
    /// band at all, whose edges park and restart its clocks.
    private var visibility = ScreenBarVisibility()
    private var loggedVisibility = ScreenBarVisibility()
    private var outsideAllowedSpace = false
    private var loggedOutsideAllowedSpace = false
    private var loggedWindowOrder: Bool?
    private var loggedLight: LightOutput?
    private var programIsDark = false
    private enum LightOutput: String {
        case waiting = "waiting for a valid light program"
        case dark = "light off by program"
        case playing = "light program active"
    }
    var isLiveOnScreen: Bool { visibility.live }
    /// A pull can clear a cover. Only an AppKit occlusion event plus
    /// its matching read can confirm a new one.
    var occlusionReading: (@MainActor (NSWindow) -> Bool?)?
    var displaySleepReading: (@MainActor () -> Bool?)?
    var visibilityNotice: (@MainActor (String) -> Void)?
    private static let visibilityLog = Logger(subsystem: "devin.jrbar", category: "screen-bar")
    var onWillReveal: (@MainActor () -> Void)?
    /// Every edge of "somebody can see the band": the hover poll
    /// (`ScreenBarInteraction.setParked`) follows it.
    var onLiveChange: (@MainActor (Bool) -> Void)?
    /// `screen_bar_gap_width`, live from the settings document: the manual
    /// width of the notch gap the band is centred on. nil is Automatic.
    var gapWidth: CGFloat? {
        didSet { if gapWidth != oldValue { reposition() } }
    }
    /// `screen_bar_wing_length`, live from the settings document: manual
    /// points of wing per side. nil is Automatic (measured).
    var wingLength: CGFloat? {
        didSet { if wingLength != oldValue { reposition() } }
    }
    /// `screen_bar_notch_wings` (absent = on): the status slots in the
    /// menu-bar areas flanking the notch — the selected task and the
    /// attention count on the left, the headline usage meter on the right.
    var notchWingsEnabled = true {
        didSet {
            guard notchWingsEnabled != oldValue else { return }
            if !notchWingsEnabled { clearWingDismissals() }
            reposition()
            updateNoticeMonitors()
            updateAppMenuWatch()
        }
    }
    /// `screen_bar_wing_notices` (absent = on): the device transitions —
    /// charger, battery full, output route — that hold a wing for a beat.
    var wingNoticesEnabled = true {
        didSet { if wingNoticesEnabled != oldValue { updateNoticeMonitors() } }
    }
    /// `screen_bar_notch_profile` + `screen_bar_notch_corner`: which
    /// MacBook's notch the bar's bottom corners copy, and the custom
    /// radius when the profile is `custom`.
    var notchProfile: NotchProfile = .auto {
        didSet { if notchProfile != oldValue { syncNotchCorner() } }
    }
    var notchCornerManual: CGFloat? {
        didSet { if notchCornerManual != oldValue { syncNotchCorner() } }
    }
    /// The slots' base content, pushed from the panel store on each core
    /// change. A nil slot collapses: the window claims no room for it.
    var wings: ScreenBarWings = .empty {
        didSet {
            if wings != oldValue {
                // Update content without changing the user's dismissal.
                pushWings()
            }
        }
    }
    /// The ears' own marks on top of `wings` — the ask-age ring and the
    /// quiet moon — pushed beside the slots on each core change.
    var earMarks = ScreenBarEarMarks() {
        didSet {
            guard earMarks != oldValue else { return }
            pushWings()
            // A hanging peek names the keep-awake hold at its foot.
            if earMarks.awake != oldValue.awake { syncPeek() }
        }
    }
    /// The island's mic/camera reading. Privacy dots belong to the right
    /// wing while it is visible; restoring it restores those marks too.
    var sensors = NotchSensorState() {
        didSet {
            guard sensors != oldValue else { return }
            pushWings()
            if sensors.cameraInUse != oldValue.cameraInUse, stillOnCamera {
                syncPlanAdmission()
                present()
            }
        }
    }
    /// `jrbar.screenBarStillOnCamera` (default on): while any camera is
    /// live the band holds its program still — the Reduce Motion path —
    /// so nothing pulses millimetres from the lens or in the glasses of
    /// the person on the call; an ask stays a steady amber.
    static let stillOnCameraDefaultsKey = "jrbar.screenBarStillOnCamera"
    private var stillOnCamera = UserDefaults.standard.object(forKey: ScreenBarController.stillOnCameraDefaultsKey) as? Bool ?? true
    private var holdsStill: Bool { reduceMotion || (stillOnCamera && sensors.cameraInUse) }
    /// Whether the ears can draw the privacy dots right now: shown, the
    /// wings on, no external capsule holding the flanks. The read the
    /// sensor poll's owner can gate on — a reading nothing can draw is
    /// a poll worth stopping.
    var drawsSensorDots: Bool { isShown && notchWingsEnabled && capsule == nil }
    var canCycleCompactAwake: Bool {
        guard visibility.live, (panel?.isVisible ?? false), carriesMenuBarMarks,
              !sensors.anyInUse, !dismissedWings.contains(.right),
              let slot = effectiveWings.right, slot.accessory != nil,
              view.wingGeometry.notchDepth > 0,
              let rect = view.rightWingRect else { return false }
        return rect.width >= max(15, slot.minimumMarkWidth)
            && rect.width <= ScreenBarGeometry.wingMenuRowExtent
    }

    /// The slots as the ears present them: the store's pick, dressed
    /// with the menu bar's marks and the ears' own. Dismissal and the
    /// draw both read this, so a flick on the moon dismisses the moon.
    private var markedWings: ScreenBarWings {
        ScreenBarEarMarks.apply(earMarks, to: ScreenBarMenuBarMarks.apply(
            menuBarMarks(menuBarFeed), to: wings))
    }

    /// The menu bar's marks for `feed`: a nudge's glyph only while its
    /// beat on the ear lasts.
    private func menuBarMarks(_ feed: MenuBarEarFeed?) -> ScreenBarMenuBarMarks {
        ScreenBarMenuBarMarks(feed: feed, showsNudge: nudgeMark != nil && nudgeMark?.id == feed?.nudge?.id)
    }

    /// The nudge whose glyph holds the right ear, and until when; nil
    /// once its beat is over — the peek keeps offering its choices after.
    private var nudgeMark: (id: String, until: Date)?
    private var nudgeMarkWork: DispatchWorkItem?
    /// How long a nudge's glyph holds the right ear: long enough to be
    /// seen and reached, then the side goes back to what it showed.
    static let nudgeMarkLife: TimeInterval = 10

    /// A new nudge in the feed stands its glyph on the ear for its beat;
    /// the beat holds while the peek is open on it.
    private func noteNudge(_ feed: MenuBarEarFeed?) {
        guard let id = feed?.nudge?.id else {
            nudgeMark = nil
            nudgeMarkWork?.cancel()
            nudgeMarkWork = nil
            return
        }
        guard nudgeMark?.id != id, id != lastNudgeID else { return }
        lastNudgeID = id
        nudgeMark = (id, Date().addingTimeInterval(Self.nudgeMarkLife))
        scheduleNudgeMarkLapse(after: Self.nudgeMarkLife)
    }
    /// The last nudge given its beat — one beat per nudge.
    private var lastNudgeID: String?

    private func scheduleNudgeMarkLapse(after seconds: TimeInterval) {
        nudgeMarkWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.nudgeMark != nil else { return }
                // The person is reading its peek: the mark stays.
                if self.peek.isShown {
                    self.scheduleNudgeMarkLapse(after: 2)
                    return
                }
                self.nudgeMark = nil
                self.pushWings()
            }
        }
        nudgeMarkWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: work)
    }

    /// What the menu bar tells the right ear — its hidden runs' tiles —
    /// pushed from the utility's feed (`attachMenuBar`). The ears re-lay
    /// only when the marks it makes move; a new photograph only touches
    /// the peek.
    var menuBarFeed: MenuBarEarFeed? {
        didSet {
            guard menuBarFeed != oldValue else { return }
            let before = menuBarMarks(oldValue)
            noteNudge(menuBarFeed)
            if menuBarMarks(menuBarFeed) != before {
                pushWings()
            }
            syncPeek()
        }
    }
    /// The black peek that hangs from the right ear — the menu bar's
    /// reveal surface (`ScreenBarPeek`).
    let peek = ScreenBarPeek()

    /// Dismissals belong to this Screen Bar on its current display.
    private var dismissedWings: Set<ScreenBarWingSide> = []
    var hasDismissedWings: Bool { !dismissedWings.isEmpty }
    /// The former wing rect in screen coordinates. The panel can shrink
    /// when the wing goes away, but a swipe can still start there.
    private var dismissedWingRects: [ScreenBarWingSide: CGRect] = [:]

    /// Two slots are the same wing when they present the same subject:
    /// the provider glyph, the symbol, or the live equalizer. The meter
    /// ticking 41%→42% is the same ear; the equalizer replacing the
    /// meter is a different one. `a` is the slot now, `b` the one that was
    /// dismissed: the same agent now asking or failing is news and revives
    /// the ear, while one that calms down stays put.
    nonisolated static func sameWingSubject(_ a: ScreenBarWingSlot, _ b: ScreenBarWingSlot) -> Bool {
        // Working providers share one carousel. Its next turn should not
        // undo a swipe, but an ask, failure or different mark still can.
        func isWorkingTurn(_ slot: ScreenBarWingSlot) -> Bool {
            slot.workingActivity && slot.tone == .neutral && slot.provider != nil
                && slot.meter == nil && slot.askAge == nil && slot.symbol == nil
                && !slot.visualizer && slot.artwork == nil && slot.glyph == nil && slot.markID == nil
        }
        let sameProvider = a.provider == b.provider || (isWorkingTurn(a) && isWorkingTurn(b))
        return a.tone.urgency <= b.tone.urgency
            && sameProvider && a.symbol == b.symbol && a.visualizer == b.visualizer
            && (a.artwork != nil) == (b.artwork != nil)
            && (a.glyph != nil) == (b.glyph != nil) && a.markID == b.markID
    }
    /// The device notice holding a side, and when it lets go.
    private var wingNotice: (side: ScreenBarWingSide, slot: ScreenBarWingSlot, until: Date)?
    private var wingNoticeWork: DispatchWorkItem?
    /// Same-subject notices already shown (audio route names); the
    /// cooldown lives in `ScreenBarNotices.audio`.
    private var recentAudioNotices: [String: Date] = [:]
    /// Devices that already spoke inside the cooldown
    /// (`ScreenBarNotices.hardware`).
    private var recentDeviceNotices: [String: Date] = [:]
    /// When the background service's device list went live — the start of its settle
    /// window; nil while the background service is away.
    private var hardwareLiveSince: Date?
    /// The background service's device rows while it is live, nil while it is not.
    /// A monitor going away is not every strip unplugging, so the next
    /// live list is a fresh baseline rather than a burst of arrivals.
    /// A strip or Dot coming or going holds the right ear for a beat —
    /// only while the ears and their notices are up; otherwise the list
    /// just moves the baseline. So does every list inside the background service's
    /// first seconds live (`ScreenBarNotices.hardwareSettle`): its device
    /// scan lands after its first state, and a strip that was there all
    /// along is not an arrival.
    var hardware: [CoreDevice]? {
        didSet {
            guard let hardware else { hardwareLiveSince = nil; return }
            guard hardware != oldValue else { return }
            let now = Date()
            if oldValue == nil { hardwareLiveSince = now }
            if Self.stripLeft(from: oldValue, to: hardware) { crossfadeNextProgram() }
            let settling = ScreenBarNotices.hardwareSettling(liveSince: hardwareLiveSince, now: now)
            let result = ScreenBarNotices.hardware(from: settling ? nil : oldValue, to: hardware,
                                                   recent: recentDeviceNotices, now: now)
            recentDeviceNotices = result.recent
            if noticeMonitorsRunning, let slot = result.slot { presentWingNotice(.right, slot: slot) }
        }
    }

    /// Whether a strip that was lit in `old` is gone from `new` — the
    /// moment the band stops mirroring it. A baseline (`old` nil) is not.
    nonisolated static func stripLeft(from old: [CoreDevice]?, to new: [CoreDevice]) -> Bool {
        guard let old else { return false }
        let present = Set(new.filter { $0.kind == "pro" && $0.isPresent }.map(\.id))
        return old.contains { $0.kind == "pro" && $0.isPresent && !present.contains($0.id) }
    }

    /// A strip leaving makes the band's next program change a cross-fade
    /// instead of a cut, for a few seconds: the MacBook's SD reader can
    /// power the Pro off on its own, and a snap from the strip's program
    /// to the band's own display reads as a glitch where a fade reads as
    /// meant. The fade is armed on the view when the program lands.
    private var crossfadeUntil: Date?
    static let unplugCrossfadeWindow: TimeInterval = 5
    static let unplugCrossfadeSeconds: CFTimeInterval = 1.2

    func crossfadeNextProgram() {
        crossfadeUntil = Date().addingTimeInterval(Self.unplugCrossfadeWindow)
    }

    /// How long a level-only change eases for.
    static let levelCrossfadeSeconds: CFTimeInterval = 0.6
    /// How long any other new program takes to replace the last one. A strip
    /// carries a moving light on to the nearest LED; this hides the rest.
    static let programCrossfadeSeconds: CFTimeInterval = 0.25

    /// Whether `new` is `old` with only its `brightness` lines changed —
    /// the same steps, colours and timings at another level. Brightness
    /// is global in the firmware, wherever the line sits, so the lines
    /// are compared without it; blank lines and surrounding space never
    /// count.
    nonisolated static func onlyBrightnessChanged(from old: String, to new: String) -> Bool {
        func split(_ text: String) -> (steps: [String], levels: [String]) {
            var steps: [String] = []
            var levels: [String] = []
            for raw in text.split(omittingEmptySubsequences: true, whereSeparator: \.isNewline) {
                let line = raw.trimmingCharacters(in: .whitespaces)
                guard !line.isEmpty else { continue }
                if line.lowercased().hasPrefix("brightness") { levels.append(line.lowercased()) } else { steps.append(line) }
            }
            return (steps, levels)
        }
        let before = split(old), after = split(new)
        return !before.steps.isEmpty && before.steps == after.steps && before.levels != after.levels
    }
    private let powerMonitor = AlcovePowerMonitor()
    private let audioMonitor = ScreenBarAudioMonitor()
    private var noticeMonitorsRunning = false
    /// `JRBAR_LOG_MOTION=1` logs which path each program takes.
    private static let logsMotion = ProcessInfo.processInfo.environment["JRBAR_LOG_MOTION"] != nil

    private let lifecycleHandles = FeatureLifecycleHandles()
    private var panel: ScreenBarPanel!
    private var observersInstalled = false
    var ownsPanel: Bool { panel != nil }
    var ownsDisplayLink: Bool { displayLink != nil }
    var observingSystem: Bool { observersInstalled }
    var lifecycleResources: [String: Int] {
        ["panels": lifecycleHandles.liveWindows, "display links": lifecycleHandles.liveDisplayLinks,
         "observers": observersInstalled ? 1 : 0, "timers": lifecycleHandles.liveTimers,
         "notice monitors": noticeMonitorsRunning ? 1 : 0,
         "plan work": (planQueue.pendingGeneration == nil ? 0 : 1) + (planQueue.activeGeneration == nil ? 0 : 1),
         "tasks": (islandRescanWork == nil ? 0 : 1) + (videoGuardRecheck == nil ? 0 : 1)]
    }

    private let view: ScreenBarView
    private var displayLink: CADisplayLink?
    private var sampler: LEDSSampler?
    private var plan: LEDSKeyframePlan?
    private let planQueue: ScreenBarPlanQueue
    private var planGeneration: UInt64 = 0
    private var desiredPlan: (generation: UInt64, sampler: LEDSSampler)?
    /// Includes nil results: a program too large to keyframe stays on its
    /// frame-clock fallback instead of retrying on every visibility edge.
    private var completedPlanGeneration: UInt64?
    private var anchor: CFTimeInterval = 0
    private var lastCodes: [RGB8] = []
    private var lastRaw: [RGB8] = Array(repeating: .black, count: ScreenBarGeometry.ledCount)
    /// The island frame the last scan saw — the watcher's dedup, so a
    /// poll that finds nothing new runs no layout.
    private var lastIslandScan: NSRect?
    private var lastIslandStageScan: NSRect?
    /// The island watch: a pure safety net under the pushes. The island
    /// posts its moves, resizes and orderings (`islandWindowChanged`),
    /// the menu-bar utility pushes its ear limits through
    /// `ScreenBarGeometry.earLimitsChanged`. No change
    /// reaches the band through the poll alone any more; it only bounds
    /// a missed push to a second, so it runs at 1 Hz with a quarter
    /// second of slack to ride other wakeups, not the 4 Hz it once did.
    private var islandWatch: Timer?
    private static let islandWatchInterval: TimeInterval = 1.0
    /// The parked watch is a backstop for a notice macOS never sent; wake,
    /// display and Space changes re-read at once. Ten seconds keeps a
    /// hidden bar from waking the app more than it needs to.
    private static let parkedWatchInterval: TimeInterval = 10.0
    struct DisplayPlacement: Equatable {
        let id: CGDirectDisplayID
        let frame: NSRect
        let scale: CGFloat
    }
    private var positionedDisplay: DisplayPlacement?
    /// The pending settle pass (`scheduleIslandRescan`).
    private var islandRescanWork: DispatchWorkItem?
    /// The daemon's last epoch anchor — kept so wake can re-lock: the
    /// strip's firmware clock runs through sleep while `CACurrentMediaTime`
    /// pauses, so the media-time anchor computed before the sleep no longer
    /// maps to the strip's phase afterwards.
    private var lastAnchorEpoch: Double?
    /// Reduce Motion: the band holds the program's brightest frame instead
    /// of playing it. Live-read and re-presented on the workspace's change.
    private var reduceMotion = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    /// Tests pin this across workspace notifications. Production leaves it
    /// nil and continues following the live system preference.
    private var reduceMotionOverride: Bool?
    /// Tests supply the frontmost video's screen match without relying on
    /// whichever windows happen to be on the desktop.
    private let videoGuardOverride: (@MainActor () -> Bool)?
    var isShown: Bool { visibility.shown }
    /// The frame clock is ticking right now — false whenever nobody can
    /// see the band (the off-cost check reads it).
    var clockRunning: Bool { displayLink.map { !$0.isPaused } ?? false }
    var keyframesRunning: Bool { view.isPlayingKeyframes }
    var planBuildStarts: Int { planQueue.renderStarts }
    var planBuildPending: Bool { planQueue.pendingGeneration != nil }
    var programAnchorEpoch: Double? { lastAnchorEpoch }
    func waitForPlanBuilds() async {
        await planQueue.waitUntilIdle()
        await view.waitForKeyframes()
    }
    var keyframesInstalled: Bool { view.keyframesInstalled }
    var fallbackFrameRate: CAFrameRateRange? { displayLink?.preferredFrameRateRange }
    /// The band's window is on screen.
    var panelOnScreen: Bool { (panel?.isVisible ?? false) }
    private(set) var programText: String = ""
    /// The raw text of the last ACCEPTED program -- refusal never reaches
    /// it, so a refused republish can neither dedupe against nor move the
    /// anchor of the program actually on the bar.
    private var lastRawText = ""
    /// What `apply` was last handed, accepted or not: the dedupe pair.
    /// `lastRawText` cannot do this job -- a refused program must be
    /// re-checked (the compiler's answer could change) but must never be
    /// mistaken for the running one.
    private var lastSeenText = ""
    private var lastSeenTransfer: CoreStripTransfer?
    private var lastSeenSourceCount: Int?
    private var lastSeenDisplayFloor: Double?
    private var stripTransfer: CoreStripTransfer?
    private var sourceLedCount = ScreenBarGeometry.ledCount
    private var lastSeenAnchor: Double?
    private(set) var lastRejection: String?

    /// Settings › Screen Bar › Minimum glow — the lit display floor,
    /// pushed live from the settings document.
    var minGlow: CGFloat {
        get { view.minGlow }
        set {
            let clamped = newValue.isFinite ? min(1, max(0, newValue)) : ScreenBarDesign.minGlow
            guard view.minGlow != clamped else { return }
            view.minGlow = clamped
            recheckActiveProgramForDisplayFloor()
        }
    }

    private func recheckActiveProgramForDisplayFloor() {
        guard !lastRawText.isEmpty, sampler != nil else { return }
        let decision = Self.programDecision(
            lastRawText,
            sourceLedCount: sourceLedCount,
            fallback: LEDSPresentationCompiler.safeFallbackProgram,
            displayFloor: view.displayFloor,
            stripTransfer: stripTransfer
        )
        if let program = decision.program, let compiledText = decision.programText {
            guard compiledText != programText else { return }
            installProgram(program, compiledText: compiledText, sourceCount: sourceLedCount,
                           anchorEpoch: lastAnchorEpoch, transferChanged: false)
        } else if let safe = try? LEDSProgram.parse(LEDSPresentationCompiler.safeFallbackProgram, ledCount: sourceLedCount) {
            let wasRefusing = lastRejection != nil
            let reason = decision.rejection ?? "unsafe_program"
            lastRejection = reason
            lastRawText = LEDSPresentationCompiler.safeFallbackProgram
            NSLog("JR-Bar: refusing LEDS program (%@); falling back to safe dark program", reason)
            if !wasRefusing, let slot = ScreenBarNotices.refused(reason) {
                presentWingNotice(.right, slot: slot)
            }
            installProgram(safe, compiledText: LEDSPresentationCompiler.safeFallbackProgram,
                           sourceCount: sourceLedCount, anchorEpoch: nil, transferChanged: true)
        }
    }

    /// Alcove's capsule when the band follows it; nil hugs the notch.
    var capsule: AlcoveCapsule? {
        didSet {
            guard capsule != oldValue else { return }
            reposition()
            updateNoticeMonitors()
            updateAppMenuWatch()
            publishStatus()
        }
    }

    /// Native menu-title geometry for diagnostics and menu interaction.
    /// It does not change the user's wing visibility.
    private let appMenus = AppMenuExtent.shared

    let notificationCenter: NotificationCenter
    let workspaceCenter: NotificationCenter
    private let nativeNoticesEnabled: Bool
    private let windowPresenter: WindowPresenter

    init(planRenderer: @escaping ScreenBarPlanQueue.Renderer = ScreenBarPlanQueue.defaultRenderer,
         reduceMotionOverride: Bool? = nil,
         gradientRenderer: @escaping ScreenBarView.GradientRenderer = ScreenBarView.defaultGradientRenderer,
         videoGuardOverride: (@MainActor () -> Bool)? = nil,
         nativeNoticesEnabled: Bool = true,
         notificationCenter: NotificationCenter? = nil,
         workspaceCenter: NotificationCenter? = nil,
         windowPresenter: WindowPresenter = .automatic) {
        self.notificationCenter = notificationCenter
            ?? (WindowPresenter.suppressesDesktop ? NotificationCenter() : .default)
        self.workspaceCenter = workspaceCenter
            ?? (WindowPresenter.suppressesDesktop ? NotificationCenter() : NSWorkspace.shared.notificationCenter)
        self.nativeNoticesEnabled = nativeNoticesEnabled
        self.windowPresenter = windowPresenter
        planQueue = ScreenBarPlanQueue(renderer: planRenderer)
        self.reduceMotionOverride = reduceMotionOverride
        self.videoGuardOverride = videoGuardOverride
        let screen = ScreenBarGeometry.preferredScreen()
        // The settings-document geometry lands through the properties
        // above on the first `coreDidChange`; the first frame uses the
        // defaults (`wrap`, no manual gap or wing).
        let frame = screen.map { ScreenBarGeometry.windowFrame(for: $0, wrapMenuBar: Self.defaultWrapMenuBar, capsule: nil) }
            ?? NSRect(x: 0, y: 0, width: ScreenBarDesign.windowWidth, height: ScreenBarGeometry.windowHeight(notchDepth: 0))
        view = ScreenBarView(frame: NSRect(origin: .zero, size: frame.size))
        view.relayout()
        view.gradientRenderer = gradientRenderer
        if !WindowPresenter.suppressesDesktop { view.lightFeed = .shared }
        view.onKeyframesChanged = { [weak self] in self?.updateClock() }
        view.installsHeld = { [weak self] in self?.islandBusy() ?? false }
        if let reduceMotionOverride { reduceMotion = reduceMotionOverride }
        planQueue.onResult = { [weak self] generation, sampler, plan in
            self?.accept(plan: plan, generation: generation, sampler: sampler)
        }

        // A device transition takes the ambient wing for a beat, then the
        // slot it replaced comes back — the queue's life constant is the
        // same beat the island's capsules hold.
        powerMonitor.onTransition = { [weak self] old, new in
            guard let self, let slot = ScreenBarNotices.power(from: old, to: new) else { return }
            self.presentWingNotice(.right, slot: slot)
        }
        peek.anchor = { [weak self] in self?.peekAnchor }
        audioMonitor.onChange = { [weak self] name, transport in
            guard let self else { return }
            let result = ScreenBarNotices.audio(name: name, transport: transport,
                                                recent: self.recentAudioNotices, now: Date())
            self.recentAudioNotices = result.recent
            if let slot = result.slot { self.presentWingNotice(.right, slot: slot) }
        }
    }

    private func installObservers() {
        guard !observersInstalled else { return }
        observersInstalled = true
        let center = self.notificationCenter
        center.addObserver(self, selector: #selector(screensChanged(_:)), name: NSApplication.didChangeScreenParametersNotification, object: nil)
        center.addObserver(self, selector: #selector(occlusionChanged(_:)),
                           name: NSWindow.didChangeOcclusionStateNotification, object: panel)
        // The Notch card's Display pick moved the island: the band follows.
        center.addObserver(self, selector: #selector(screensChanged(_:)), name: ScreenBarGeometry.preferredScreenDidChange, object: nil)
        // The island's frame is the band's silhouette while it is drawn:
        // every setFrame — each step of a morph included — re-reads it,
        // and the ordering notifications catch a show or a park that
        // never moves a point.
        for name in [NSWindow.didMoveNotification, NSWindow.didResizeNotification,
                     NSWindow.didExposeNotification, NSWindow.didChangeOcclusionStateNotification,
                     NotchIslandWindow.didChangeOrderingNotification] {
            center.addObserver(self, selector: #selector(islandWindowChanged(_:)), name: name, object: nil)
        }
        // The flank limits change on the menu-bar utility's reconcile; the
        // utility pushes them here, which beats waiting for the watch.
        ScreenBarGeometry.earLimitsChanged = { [weak self] in
            self?.islandFrameChanged()
            self?.scheduleIslandRescan()
        }
        appMenus.onChange = { [weak self] in self?.reposition() }
        let workspace = self.workspaceCenter
        workspace.addObserver(self, selector: #selector(screensDidSleep(_:)), name: NSWorkspace.screensDidSleepNotification, object: nil)
        workspace.addObserver(self, selector: #selector(screensDidWake(_:)), name: NSWorkspace.screensDidWakeNotification, object: nil)
        workspace.addObserver(self, selector: #selector(sessionDidResignActive(_:)), name: NSWorkspace.sessionDidResignActiveNotification, object: nil)
        workspace.addObserver(self, selector: #selector(sessionDidBecomeActive(_:)), name: NSWorkspace.sessionDidBecomeActiveNotification, object: nil)
        workspace.addObserver(self, selector: #selector(reduceMotionChanged(_:)), name: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification, object: nil)
        // The video guard's two moving parts besides the media feed: who
        // is frontmost, and a window going full screen (its own Space).
        workspace.addObserver(self, selector: #selector(frontmostMayHaveChanged(_:)), name: NSWorkspace.didActivateApplicationNotification, object: nil)
        workspace.addObserver(self, selector: #selector(frontmostMayHaveChanged(_:)), name: NSWorkspace.activeSpaceDidChangeNotification, object: nil)
        // Settings › Screen Bar's camera hold is an app-local default;
        // re-read it whenever the defaults move. A main-queue block, not
        // a selector: the notification posts on whichever thread wrote
        // the default, and a framework writing off the main thread must
        // not trip this main-actor class's isolation check.
        defaultsObserver = center.addObserver(forName: UserDefaults.didChangeNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.defaultsChanged() }
        }

    }

    private func removeObservers() {
        notificationCenter.removeObserver(self)
        workspaceCenter.removeObserver(self)
        if let defaultsObserver { notificationCenter.removeObserver(defaultsObserver) }
        defaultsObserver = nil
        observersInstalled = false
    }

    isolated deinit {
        planQueue.cancel()
        displayLink?.invalidate()
        islandWatch?.invalidate()
        islandRescanWork?.cancel()
        removeObservers()
        powerMonitor.stop()
        audioMonitor.stop()
        appMenus.stop(.screenBar)
        panel?.close()
    }

    /// The band's rounded rect in screen coordinates, for hit testing.
    var bandScreenRect: NSRect? {
        guard isShown, (panel?.isVisible ?? false), !steppedAsideForVideo else { return nil }
        return panel.convertToScreen(view.convert(view.bandRect, to: nil))
    }

    /// The hover and click zones in screen coordinates: the band plus each
    /// drawn wing chip. The panel is click-through, so these are only ever
    /// read by `ScreenBarInteraction`'s monitors — and they are exactly the
    /// drawn capsules, so a click on one is a click on something of ours.
    var hoverScreenRects: [NSRect] {
        guard isShown, (panel?.isVisible ?? false), !steppedAsideForVideo else { return [] }
        return view.interactionRects
            .map { panel.convertToScreen(view.convert($0, to: nil)) }
    }

    var shoulderScreenPath: CGPath? {
        guard visibility.live, isShown, (panel?.isVisible ?? false), !steppedAsideForVideo, let path = view.nativeShoulderPath else { return nil }
        let origin = panel.convertPoint(toScreen: view.convert(.zero, to: nil))
        var transform = CGAffineTransform(translationX: origin.x, y: origin.y)
        return path.copy(using: &transform)
    }

    func shoulderContains(_ point: NSPoint) -> Bool {
        guard visibility.live, isShown, (panel?.isVisible ?? false), !steppedAsideForVideo, let path = view.nativeShoulderPath else { return false }
        let local = view.convert(panel.convertPoint(fromScreen: point), from: nil)
        return path.contains(local)
    }

    var onGeometryChange: (@MainActor () -> Void)?
    /// The notch island is hovered, open or moving. While it is, the band
    /// stays on its frame clock and no keyframe plan is installed: the
    /// install is a main-thread cost the island's move would stutter on
    /// (`ScreenBarView.installsHeld`). The delegate wires it to the notch.
    var islandBusy: @MainActor () -> Bool = { false }
    var onAccessibilityPress: (@MainActor () -> Bool)?
    var onAccessibilityWing: (@MainActor (ScreenBarWingSide) -> Bool)?

    /// A short reason the band is not animating, for the status menu —
    /// nil while it plays normally. Frame-path detail stays in NSLog.
    var menuMotionNote: String? {
        guard sampler != nil else { return "no sampler" }
        if plan?.isStatic == true { return "a still program" }
        if reduceMotion { return "still under Reduce Motion" }
        if holdsStill { return "still while the camera is on" }
        return nil
    }

    /// "keyframes (12 + 61 frames)" or "frame clock", for the log.
    var motionDescription: String {
        guard sampler != nil else { return "nothing" }
        if plan?.isStatic == true { return "static" }
        if reduceMotion { return "still (Reduce Motion)" }
        if holdsStill { return "still (camera on)" }
        if let plan {
            return "keyframes (\(plan.lead?.count ?? 0) + \(plan.loop?.count ?? 0) frames)"
        }
        return "frame clock"
    }

    // MARK: Visibility

    /// The band eases in and out like every other surface (the tooltip's
    /// 0.18 s); Reduce Motion keeps the instant swap.
    private static let fadeSeconds: TimeInterval = 0.18

    private func fadeVisibility(to opacity: Float, from start: Float? = nil) {
        guard let layer = view.layer else { return }
        NotchSurfaceMotion.fade(layer: layer, to: opacity, from: start,
                                duration: Self.fadeSeconds, reduced: reduceMotion)
    }

    var contentOpacity: Float { view.layer?.opacity ?? 0 }

    func show() {
        if isShown {
            refreshVisibility(discardCover: true, checkVideo: true)
            return
        }
        visibility.occluded = false
        if panel == nil {
            panel = ScreenBarPanel(frame: view.frame)
            lifecycleHandles.track(window: panel)
            panel.contentView = view
            panel.showsInFullScreen = showsInFullScreen
        }
        installObservers()
        visibility.shown = true
        reposition()
        fadeVisibility(to: 0, from: 0)
        refreshVisibility(discardCover: true, checkVideo: true, animateReveal: true)
        updateNoticeMonitors()
        updateAppMenuWatch()
    }

    func hide() {
        clearWingDismissals()
        visibility.shown = false
        visibility.sessionActive = true
        visibility.occluded = false
        visibility.steppedAside = false
        outsideAllowedSpace = false
        peek.hide()
        // Settings' "Stepped aside for Keynote" line goes with the band.
        if ScreenBarLiveStatus.shared.steppedAsideForApp != nil {
            ScreenBarLiveStatus.shared.steppedAsideForApp = nil
        }
        publishStatus()
        updateNoticeMonitors()
        updateAppMenuWatch()
        settleVisibility()
        displayLink?.invalidate()
        displayLink = nil
        planQueue.pause()
        view.stopKeyframes()
        view.lightFeed?.publish(.dark)
        NotchSurfaceMotion.cancelFade(layer: view.layer)
        islandRescanWork?.cancel()
        islandRescanWork = nil
        removeObservers()
        videoGuardRecheck?.cancel()
        videoGuardRecheck = nil
        panel?.contentView = nil
        panel?.close()
        panel = nil
        positionedDisplay = nil
    }

    @objc private func screensChanged(_ note: Notification) {
        // The preferred screen can change hands here. The shared menu
        // reader handles title refreshes when the display layout changes.
        updateAppMenuWatch()
        reposition()
        // A video may fill the old screen but not the new one, or the
        // other way around, without any frontmost-app or Space change.
        refreshVisibility(discardCover: true, checkVideo: true)
    }

    /// The island moved, resized, or crossed the visible threshold —
    /// re-read its frame and reseat the band. Filtered to the island's
    /// own window: the band's panel fires the same notifications and
    /// must never answer them.
    @objc private func islandWindowChanged(_ note: Notification) {
        guard note.object is NotchIslandWindow else { return }
        islandFrameChanged()
        scheduleIslandRescan()
    }

    /// A settle pass once the run loop turns: a frame write posts before
    /// the order-in lands, the utility sets its two ear limits one after
    /// the other (and pushes a handle flip on the same route), and a
    /// handle click flips the hidden run right after the hit test
    /// answers. One debounced look covers them all.
    private func scheduleIslandRescan() {
        guard isShown, visibility.sessionActive else { return }
        islandRescanWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.islandFrameChanged() }
        }
        islandRescanWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.06, execute: work)
    }

    /// The poll that owns the coupling's truth: when the island's
    /// on-screen frame is not what the band was last laid out against —
    /// including gone — reposition. The window notifications land here
    /// too, so the morph's steps and the poll share one dedup.
    private func islandFrameChanged() {
        guard visibility.sessionActive else { return }
        let island = ScreenBarGeometry.islandScreenRect
        let stage = ScreenBarGeometry.islandStageScreenRect
        let avoidL = ScreenBarGeometry.earItemLimitLeft
        let avoidR = ScreenBarGeometry.earItemLimitRight
        guard island != lastIslandScan || stage != lastIslandStageScan || avoidL != lastEarAvoidLeft
                || avoidR != lastEarAvoidRight else { return }
        reposition()
    }

    /// The flank item edges the ears were last laid out against.
    private var lastEarAvoidLeft: CGFloat?
    private var lastEarAvoidRight: CGFloat?

    /// One watch while the setting is on. While parked it only checks
    /// how to come back, and runs at half the visible geometry rate.
    private func syncIslandWatch() {
        let interval = visibility.live ? Self.islandWatchInterval : Self.parkedWatchInterval
        if isShown, visibility.sessionActive, islandWatch?.timeInterval == interval { return }
        islandWatch?.invalidate()
        islandWatch = nil
        guard isShown, visibility.sessionActive else { return }
        let timer = Timer(timeInterval: interval, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.recheckVisibility() }
        }
        timer.tolerance = interval / 4
        lifecycleHandles.track(timer: timer)
        RunLoop.main.add(timer, forMode: .common)
        islandWatch = timer
        if visibility.live { islandFrameChanged() }
    }

    func recheckVisibility() {
        refreshVisibility(discardCover: true, checkVideo: visibility.steppedAside)
        if visibility.live { islandFrameChanged() }
    }

    private func readOcclusion() -> Bool? {
        guard let panel else { return nil }
        if let occlusionReading { return occlusionReading(panel) }
        guard panel.isVisible else { return nil }
        return !panel.occlusionState.contains(.visible)
    }

    private func refreshVisibility(discardCover: Bool, checkVideo: Bool, animateReveal: Bool = false) {
        guard isShown, visibility.sessionActive, let panel else { return }
        let previous = visibility
        let screen = ScreenBarGeometry.preferredScreen()
        visibility.displayUnavailable = screen == nil && !WindowPresenter.suppressesDesktop
        if let screen {
            let display = Self.displayPlacement(of: screen)
            let asleep: Bool?
            if let displaySleepReading { asleep = displaySleepReading() }
            else { asleep = WindowPresenter.suppressesDesktop ? nil : CGDisplayIsAsleep(display.id) != 0 }
            if let asleep {
                if visibility.displayAsleep, !asleep { realignAfterWake() }
                visibility.displayAsleep = asleep
            }
            if positionedDisplay != display { reposition() }
        }
        let videoChanged = checkVideo && syncVideoGuard()
        // AppKit enforces the full-screen collection behavior. Retry
        // ordering on recovery so a missed Space event cannot strand it.
        if !visibility.displayUnavailable, !visibility.displayAsleep, !panel.isVisible {
            windowPresenter.order(panel)
        }
        outsideAllowedSpace = !WindowPresenter.suppressesDesktop
            && !showsInFullScreen && !panel.isOnActiveSpace
        let covered = readOcclusion()
        // AppKit has no timestamp for occlusionState. A covered value
        // can still be from the old Space, or from a missed event. Give
        // confirmed cover one parked watch interval, then fail open.
        if discardCover || covered != true { visibility.occluded = false }
        if previous != visibility || islandWatch == nil || contentOpacity != (visibility.live ? 1 : 0) {
            settleVisibility(animateReveal: animateReveal || videoChanged)
        } else {
            noteVisibilityEdges()
        }
        if videoChanged { onGeometryChange?() }
    }

    /// A visibility fact moved: on an edge of "somebody can see it", the
    /// island watch, the hover poll, the frame clock and the ears'
    /// timelines start or park together.
    private func settleVisibility(animateReveal: Bool = false) {
        if !visibility.live, contentOpacity != 0 {
            let stepAside = isShown && visibility.steppedAside && !visibility.displayAsleep
                && !visibility.occluded && !visibility.displayUnavailable
            fadeVisibility(to: 0, from: stepAside ? nil : 0)
        }
        let edge = visibility.settle()
        let revealing = visibility.live && contentOpacity != 1
        if edge == true || revealing { onWillReveal?() }
        updateAccessibility()
        syncPlanAdmission()
        syncIslandWatch()
        if let live = edge, live == visibility.live {
            view.wingsLive = live
            present()
            onLiveChange?(live)
        }
        if revealing, visibility.live {
            view.layoutSubtreeIfNeeded()
            fadeVisibility(to: 1, from: animateReveal ? 0 : 1)
        }
        noteVisibilityEdges()
    }

    @objc private func occlusionChanged(_ note: Notification) {
        guard isShown, let covered = readOcclusion() else { return }
        setOccluded(covered)
    }

    func setOccluded(_ occluded: Bool) {
        guard isShown, occluded != visibility.occluded else { return }
        visibility.occluded = occluded
        settleVisibility()
    }

    @objc private func screensDidSleep(_ note: Notification) {
        visibility.displayAsleep = true
        settleVisibility()
    }
    @objc private func screensDidWake(_ note: Notification) {
        let interval = AppLatency.begin("Screen Bar wake")
        defer { AppLatency.end("Screen Bar wake", interval) }
        visibility.displayAsleep = false
        guard visibility.sessionActive else { return }
        realignAfterWake()
        refreshVisibility(discardCover: true, checkVideo: true)
        // Refresh playback even if a missed sleep left the band live.
        present()
    }

    @objc private func sessionDidResignActive(_ note: Notification) {
        visibility.sessionActive = false
        islandRescanWork?.cancel()
        islandRescanWork = nil
        videoGuardRecheck?.cancel()
        videoGuardRecheck = nil
        settleVisibility()
    }

    @objc private func sessionDidBecomeActive(_ note: Notification) {
        visibility.sessionActive = true
        realignAfterWake()
        screensChanged(note)
    }

    private func realignAfterWake() {
        if let epoch = lastAnchorEpoch {
            let now = CACurrentMediaTime()
            // The strip keeps looping through sleep, even when its program
            // began before this Mac booted. Only invalid anchors restart here.
            anchor = Self.mediaTime(forEpoch: epoch, mediaNow: now) ?? now
        }
    }

    private func noteVisibilityEdges() {
        var changes: [String] = []
        if visibility.shown != loggedVisibility.shown {
            changes.append(isShown ? "shown" : "hidden by setting")
        }
        if visibility.displayAsleep != loggedVisibility.displayAsleep {
            changes.append(visibility.displayAsleep ? "display asleep" : "display awake")
        }
        if visibility.occluded != loggedVisibility.occluded {
            changes.append(visibility.occluded ? "covered" : "cover no longer confirmed")
        }
        if visibility.steppedAside != loggedVisibility.steppedAside {
            changes.append(visibility.steppedAside ? "stepped aside for video or hidden app" : "step-aside cleared")
        }
        if visibility.displayUnavailable != loggedVisibility.displayUnavailable {
            changes.append(visibility.displayUnavailable ? "display unavailable" : "display available")
        }
        if outsideAllowedSpace != loggedOutsideAllowedSpace {
            changes.append(outsideAllowedSpace ? "outside active Space with full-screen display off" : "Space allows the band")
        }
        let order = isShown && !WindowPresenter.suppressesDesktop ? panel?.isVisible : nil
        if order != loggedWindowOrder, let order {
            changes.append(order ? "window ordered in" : "window ordered out")
        }
        let light: LightOutput? = isShown ? (sampler == nil ? .waiting : programIsDark ? .dark : .playing) : nil
        if light != loggedLight, let light { changes.append(light.rawValue) }
        loggedVisibility = visibility
        loggedOutsideAllowedSpace = outsideAllowedSpace
        loggedWindowOrder = order
        loggedLight = light
        guard !changes.isEmpty else { return }
        let message = changes.joined(separator: ", ")
        Self.visibilityLog.notice("Screen Bar visibility: \(message, privacy: .public)")
        visibilityNotice?(message)
    }

    /// Reduce Motion toggled in System Settings: freeze the moving program
    /// or hand a still one back to Core Animation.
    @objc private func reduceMotionChanged(_ note: Notification) {
        refreshReduceMotion()
    }

    func refreshReduceMotion() {
        applyReduceMotion(reduceMotionOverride
                          ?? NSWorkspace.shared.accessibilityDisplayShouldReduceMotion)
    }

    func setReduceMotion(_ reduced: Bool) {
        if reduceMotionOverride != nil { reduceMotionOverride = reduced }
        applyReduceMotion(reduced)
    }

    private func applyReduceMotion(_ reduced: Bool) {
        guard reduceMotion != reduced else { return }
        reduceMotion = reduced
        syncPlanAdmission()
        present()
    }

    /// The camera hold's or the video guard's switch moved (or any other
    /// default did — the reads are cheap and only a real change acts).
    private func defaultsChanged() {
        let overVideo = UserDefaults.standard.object(forKey: Self.hideOverVideoDefaultsKey) as? Bool ?? true
        if overVideo != hideOverVideo {
            hideOverVideo = overVideo
            updateVideoGuard()
        }
        let wanted = UserDefaults.standard.object(forKey: Self.stillOnCameraDefaultsKey) as? Bool ?? true
        guard wanted != stillOnCamera else { return }
        stillOnCamera = wanted
        if sensors.cameraInUse {
            syncPlanAdmission()
            present()
        }
    }

    @objc private func frontmostMayHaveChanged(_ note: Notification) {
        if note.name == NSWorkspace.activeSpaceDidChangeNotification {
            refreshVisibility(discardCover: true, checkVideo: true)
        } else {
            updateVideoGuard()
        }
        // A window entering or leaving full screen is still resizing when
        // the Space change lands; look again once it has settled.
        videoGuardRecheck?.cancel()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.refreshVisibility(discardCover: false, checkVideo: true) }
        }
        videoGuardRecheck = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.0, execute: work)
    }

    private var videoGuardRecheck: DispatchWorkItem?

    // MARK: Full-screen video

    /// Whether the band should step aside right now: shown over full
    /// screen, the guard on, and the frontmost app both the one playing
    /// and filling the band's screen.
    private func wantsVideoGuard() -> Bool {
        if let videoGuardOverride { return isShown && videoGuardOverride() }
        let front = NSWorkspace.shared.frontmostApplication
        let aside = Self.stepsAside(forFrontmost: front?.bundleIdentifier, hiddenApps: hiddenApps)
        // Named only while the band is shown: a band that is off steps
        // aside for nobody, whatever is in front.
        let name = (isShown && aside) ? front?.localizedName : nil
        if ScreenBarLiveStatus.shared.steppedAsideForApp != name { ScreenBarLiveStatus.shared.steppedAsideForApp = name }
        if isShown, aside { return true }
        guard isShown, showsInFullScreen, hideOverVideo,
              let playing = nowPlaying,
              let front,
              front.bundleIdentifier == playing,
              let screen = ScreenBarGeometry.preferredScreen() else { return false }
        return Self.windowFillsScreen(pid: front.processIdentifier, screen: screen)
    }

    /// Whether the app in front is one the person listed under "Hide
    /// over these apps".
    nonisolated static func stepsAside(forFrontmost front: String?, hiddenApps: [String]) -> Bool {
        guard let front else { return false }
        return hiddenApps.contains(front)
    }

    /// Fades the band out over a full-screen video, and back in after.
    private func updateVideoGuard() {
        refreshVisibility(discardCover: false, checkVideo: true)
    }

    private func syncVideoGuard() -> Bool {
        hideOverVideo = UserDefaults.standard.object(forKey: Self.hideOverVideoDefaultsKey) as? Bool ?? true
        let want = wantsVideoGuard()
        guard want != steppedAsideForVideo, isShown else { return false }
        visibility.steppedAside = want
        if want { peek.hide() }
        publishStatus()
        return true
    }

    /// Whether `pid` has an ordinary on-screen window filling `screen`: its
    /// whole width and height, the top allowed to start under the camera
    /// housing, where a notched MacBook puts full-screen content by
    /// default. Window bounds and owners need no Screen Recording grant;
    /// titles would.
    static func windowFillsScreen(pid: pid_t, screen: NSScreen) -> Bool {
        guard let info = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] else { return false }
        let bounds = info.compactMap { window -> CGRect? in
            guard (window[kCGWindowOwnerPID as String] as? pid_t) == pid,
                  (window[kCGWindowLayer as String] as? Int) == 0,
                  let raw = window[kCGWindowBounds as String] as? NSDictionary else { return nil }
            return CGRect(dictionaryRepresentation: raw as CFDictionary)
        }
        let primaryHeight = NSScreen.screens.first?.frame.height ?? screen.frame.height
        return coversScreen(windowBounds: bounds, screenFrame: screen.frame, primaryHeight: primaryHeight,
                            topInset: screen.safeAreaInsets.top)
    }

    /// The pure half: a window rect (Quartz, top-left origin) spanning the
    /// screen's frame (AppKit, bottom-left origin) side to side and to the
    /// bottom, its top no lower than the camera housing's inset. A zoomed
    /// window stops under the menu bar, which on a notched screen is one
    /// point deeper than the housing (33 against 32 on a 14-inch), so the
    /// top gets only half a point of slack; the sides and bottom a point.
    nonisolated static func coversScreen(windowBounds: [CGRect], screenFrame: CGRect, primaryHeight: CGFloat,
                                         topInset: CGFloat = 0) -> Bool {
        let quartz = CGRect(x: screenFrame.minX, y: primaryHeight - screenFrame.maxY,
                            width: screenFrame.width, height: screenFrame.height)
        return windowBounds.contains { window in
            window.minX <= quartz.minX + 1 && window.maxX >= quartz.maxX - 1
                && window.maxY >= quartz.maxY - 1 && window.minY <= quartz.minY + max(0, topInset) + 0.5
        }
    }

    /// Hands what the band is doing to Settings' "Right now" line.
    private func publishStatus() {
        let status = ScreenBarLiveStatus.shared
        if status.rejection != lastRejection { status.rejection = lastRejection }
        let note = menuMotionNote
        if status.motionNote != note { status.motionNote = note }
        if status.followingAlcove != (capsule != nil) { status.followingAlcove = capsule != nil }
        // A listed app in front is its own reason, named on the card's
        // hidden-apps row — not a video.
        let overVideo = steppedAsideForVideo && status.steppedAsideForApp == nil
        if status.steppedAsideForVideo != overVideo { status.steppedAsideForVideo = overVideo }
    }

    /// Each side's content-wing claim: the measured flank room beside the
    /// notch, or a fixed reach beside the band where there is no safe area
    /// to measure. A side with no slot claims nothing, and while the band
    /// follows an external capsule the flanks belong to it — both stand down.
    private func wingExtents(on screen: NSScreen, notchWidth: CGFloat, notchDepth: CGFloat) -> (left: CGFloat, right: CGFloat) {
        let shown = effectiveWings
        guard notchWingsEnabled, capsule == nil else { return (0, 0) }
        if notchDepth <= 0 {
            return (shown.left == nil ? 0 : ScreenBarGeometry.notchlessWingClaim,
                    shown.right == nil ? 0 : ScreenBarGeometry.notchlessWingClaim)
        }
        guard shown.left != nil || shown.right != nil else { return (0, 0) }
        return (ScreenBarGeometry.contentWingExtent(of: screen, side: .left, notchWidth: notchWidth),
                ScreenBarGeometry.contentWingExtent(of: screen, side: .right, notchWidth: notchWidth))
    }

    /// The base slots minus what the user flicked away, plus a live
    /// device notice — the wings the view and the geometry share.
    private var effectiveWings: ScreenBarWings {
        var shown = markedWings
        if let notice = wingNotice, notice.until > Date() {
            shown[notice.side] = notice.slot
        }
        shown = ScreenBarWings.withSensors(sensors, on: shown)
        for side in dismissedWings { shown[side] = nil }
        return shown
    }

    /// The view keeps the effective slots; `reposition` reads them
    /// through `wingExtents`, so the geometry and the draw never split.
    private var lastWingOwnerDiagnostic: String?

    private func syncWings() {
        if ScreenBarInteraction.diagnosticsEnabled {
            let raw = ScreenBarInteraction.diagnosticProvider(wings.left?.provider)
            let effective = ScreenBarInteraction.diagnosticProvider(effectiveWings.left?.provider)
            let message = "wings owner raw=\(raw) effective=\(effective) enabled=\(notchWingsEnabled) capsule=\(capsule != nil) dismissed=\(dismissedWings.contains(.left))"
            if message != lastWingOwnerDiagnostic {
                lastWingOwnerDiagnostic = message
                ScreenBarInteraction.diag(message)
            }
        }
        view.wings = effectiveWings
    }

    /// A wing state change outside `reposition`'s own path — dismiss,
    /// summon, notice — pushes the slots and relayouts once.
    private func pushWings() {
        guard ScreenBarGeometry.preferredScreen() != nil else {
            syncWings()
            return
        }
        reposition()
    }

    // MARK: Wing gestures and device notices

    /// Which drawn wing a screen point is over — the dismiss swipe's
    /// target. The band and empty flank room answer nil.
    func wingSide(atScreenPoint point: NSPoint) -> ScreenBarWingSide? {
        guard isShown, (panel?.isVisible ?? false), !steppedAsideForVideo else { return nil }
        let local = view.convert(panel.convertPoint(fromScreen: point), from: nil)
        guard view.isMenuSafePoint(local) else { return nil }
        for (side, rect) in [(ScreenBarWingSide.left, view.leftWingRect),
                             (.right, view.rightWingRect)] {
            guard effectiveWings[side] != nil else { continue }
            if let rect, panel.convertToScreen(view.convert(rect, to: nil))
                .insetBy(dx: -2, dy: -3).contains(point) { return side }
        }
        return nil
    }

    func wingRestorationContains(_ point: NSPoint, island: CGRect?, headerHeight: CGFloat) -> Bool {
        guard hasDismissedWings, isShown, (panel?.isVisible ?? false), !steppedAsideForVideo,
              capsule == nil else { return false }
        let local = view.convert(panel.convertPoint(fromScreen: point), from: nil)
        return Self.wingRestorationContains(point, dismissedRects: dismissedWingRects,
            band: bandScreenRect, island: island, headerHeight: headerHeight, isMenuSafe: view.isMenuSafePoint(local))
    }

    nonisolated static func wingRestorationContains(_ point: NSPoint,
        dismissedRects: [ScreenBarWingSide: CGRect], band: CGRect? = nil, island: CGRect?, headerHeight: CGFloat,
        isMenuSafe: Bool) -> Bool {
        // The current tray may have shrunk past the saved rect.
        if dismissedRects.values.contains(where: { $0.contains(point) }) { return true }
        guard isMenuSafe else { return false }
        // A shoulder can own input over the strip under a grown island.
        if band?.contains(point) == true { return true }
        guard let island else { return false }
        let height = max(island.height, headerHeight)
        let header = CGRect(x: island.minX, y: island.maxY - height,
                            width: island.width, height: height)
        return ScreenBarInteraction.isWingRestorationHeader(point, frame: header, headerHeight: headerHeight)
    }

    /// The outward flick keeps the side down until the user restores it.
    /// The previous rect remains a restoration target.
    func dismissWing(_ side: ScreenBarWingSide) {
        guard effectiveWings[side] != nil else { return }
        NotchCardModel.wingGesturesUsed = true
        if let panel, let viewRect = side == .left ? view.leftWingRect : view.rightWingRect {
            dismissedWingRects[side] = panel.convertToScreen(view.convert(viewRect, to: nil))
        }
        dismissedWings.insert(side)
        pushWings()
        onGeometryChange?()
    }

    func restoreWings() {
        guard hasDismissedWings else { return }
        clearWingDismissals()
        pushWings()
        onGeometryChange?()
    }

    private func clearWingDismissals() {
        dismissedWings.removeAll()
        dismissedWingRects.removeAll()
    }

    /// The ear rides a dismiss-pull — the view owns the easing; the
    /// controller only forwards the finger's travel.
    func pullWing(_ side: ScreenBarWingSide, to dx: CGFloat) {
        guard isShown else { return }
        view.setWingPull(side, to: dx)
    }

    /// The pull ended short of a flick — the ear springs home.
    func releaseWingPull(_ side: ScreenBarWingSide) {
        view.setWingPull(side, to: 0, springBack: true)
    }

    /// A device transition holds the ambient wing for `life`, then the
    /// slot it replaced returns.
    private func presentWingNotice(_ side: ScreenBarWingSide, slot: ScreenBarWingSlot) {
        wingNotice = (side, slot, Date().addingTimeInterval(ScreenBarNotices.life))
        pushWings()
        wingNoticeWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.wingNotice = nil
                self.pushWings()
            }
        }
        wingNoticeWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + ScreenBarNotices.life, execute: work)
    }

    /// The transition monitors earn their keep only while the wings are
    /// actually up — the island's own pollers take over when the band
    /// follows an Alcove capsule.
    private func updateNoticeMonitors() {
        let want = nativeNoticesEnabled && isShown && notchWingsEnabled && wingNoticesEnabled && capsule == nil
        guard want != noticeMonitorsRunning else { return }
        noticeMonitorsRunning = want
        if want {
            powerMonitor.start()
            audioMonitor.start()
        } else {
            powerMonitor.stop()
            audioMonitor.stop()
        }
    }

    /// Read title geometry on activation while the bar can draw ears.
    private func updateAppMenuWatch() {
        let notched = ScreenBarGeometry.preferredScreen().map(ScreenBarGeometry.hasNotch) ?? false
        if isShown && notchWingsEnabled && capsule == nil && notched {
            appMenus.start(.screenBar)
        } else {
            appMenus.stop(.screenBar)
        }
    }

    /// Resolves the profile (and the custom slider) into the corner the
    /// tray draws — the bezel's own radius on this Mac.
    private func syncNotchCorner() {
        view.notchCornerRadius = notchProfile.cornerRadius(manual: notchCornerManual)
    }

    private static func displayPlacement(of screen: NSScreen) -> DisplayPlacement {
        DisplayPlacement(id: ScreenBarGeometry.displayID(of: screen), frame: screen.frame,
                         scale: screen.backingScaleFactor)
    }

    func noteDisplayPlacement(_ display: DisplayPlacement) {
        if let positionedDisplay, positionedDisplay != display { clearWingDismissals() }
        positionedDisplay = display
    }

    private func reposition() {
        guard panel != nil else { return }
        guard let screen = ScreenBarGeometry.preferredScreen() else { return }
        noteDisplayPlacement(Self.displayPlacement(of: screen))
        let oldRects = (view.bandRect, view.leftWingRect, view.rightWingRect, view.housingRect, view.nativeShoulderPath?.boundingBoxOfPath)
        let oldWingGeometry = view.wingGeometry
        let depth = ScreenBarGeometry.notchDepth(of: screen)
        // Our notch island, while it is drawn: the band couples to it —
        // the strip runs the island's width under it and the black
        // housing continues its silhouette. Only on the notched screen
        // the band belongs to; a floating island on a notch-less display
        // keeps the standalone band, as does any other provider's.
        let island = ScreenBarGeometry.islandScreenRect
        let islandStage = ScreenBarGeometry.islandStageScreenRect
        lastIslandScan = island
        lastIslandStageScan = islandStage
        lastEarAvoidLeft = ScreenBarGeometry.earItemLimitLeft
        lastEarAvoidRight = ScreenBarGeometry.earItemLimitRight
        let coupledIsland = island.flatMap { rect -> NSRect? in
            guard depth > 0, rect.width > 1,
                  screen.frame.contains(NSPoint(x: rect.midX, y: rect.midY)) else { return nil }
            return rect
        }
        let canvasIsland = coupledIsland.map { shape in islandStage ?? shape }
        let notchWidth = ScreenBarGeometry.resolvedNotchWidth(slotWidth: ScreenBarGeometry.slotWidth(of: screen),
                                                            gapWidth: gapWidth)
        let extents = wingExtents(on: screen, notchWidth: notchWidth, notchDepth: depth)
        let rawSlot = ScreenBarGeometry.physicalCutout(of: screen)
        let proposed = ScreenBarGeometry.windowFrame(for: screen, wrapMenuBar: wrapMenuBar,
            gapWidth: gapWidth, wingLength: wingLength, capsule: capsule,
            contentExtent: max(extents.left, extents.right), coupledIsland: canvasIsland)
        let seated = rawSlot.map { slot in
            capsule == nil && canvasIsland == nil ? proposed.offsetBy(dx: slot.midX - proposed.midX, dy: 0) : proposed
        } ?? proposed
        let frame = ScreenBarGeometry.pixelAlignedFrame(seated, over: capsule == nil ? rawSlot : nil,
                                                        scale: screen.backingScaleFactor)
        let bandSpan = ScreenBarGeometry.windowFrame(for: screen, wrapMenuBar: wrapMenuBar,
                                                      gapWidth: gapWidth, wingLength: wingLength,
                                                      capsule: capsule).width
        let wingGeometry = ScreenBarWingGeometry(notchWidth: notchWidth, notchDepth: depth,
                                                  bandSpan: bandSpan,
                                                  leftExtent: extents.left, rightExtent: extents.right,
                                                  menuRowStemWidth: rawSlot?.width ?? 0,
                                                  notchCenterX: rawSlot.map { $0.midX - frame.minX },
                                                  backingScale: screen.backingScaleFactor, followsCapsule: capsule != nil)
        // Each ear stops short of the nearest status item or app menu
        // title on its flank — the « a hidden run keeps beside the notch,
        // our own chevron, whatever macOS parks there, a long menu bar's
        // last titles. A drawn wing paving a real item hides it and
        // swallows its clicks (screen x → view x). The gap
        // is a real 8 pt: transient indicators macOS drops in the flank
        // — the mic pill, a voice-recording mark — are never in the
        // listing, and a 2 pt seam reads as overlap when one lands.
        let limits = ScreenBarGeometry.earLimits(itemLeft: lastEarAvoidLeft, itemRight: lastEarAvoidRight,
                                                 menuTitles: appMenus.titles, screen: screen.frame,
                                                 notchMidX: rawSlot?.midX ?? frame.midX)
        let rightEarLimit = limits.right.map { $0 - frame.minX - 8 }
        let leftEarLimit = limits.left.map { $0 - frame.minX + 8 }
        let frameChanged = panel.frame != frame
        view.updateLayout {
            if frameChanged {
                panel.setFrame(frame, display: false)
                view.frame = NSRect(origin: .zero, size: frame.size)
            }
            view.bandSpan = bandSpan
            view.islandFrame = coupledIsland.map { island in
                CGRect(x: island.minX - frame.minX, y: island.minY - frame.minY,
                       width: island.width, height: island.height)
            }
            view.configureWingLayout(geometry: wingGeometry, leftLimit: leftEarLimit, rightLimit: rightEarLimit)
            syncWings()
        }
        if frameChanged {
            lastCodes = []
            present()
        }
        // Wing chips come and go without a frame change; the hit region
        // follows the drawn capsules, not the window.
        if view.wingGeometry != oldWingGeometry
            || (view.bandRect, view.leftWingRect, view.rightWingRect, view.housingRect, view.nativeShoulderPath?.boundingBoxOfPath) != oldRects {
            onGeometryChange?()
        }
        updateAccessibility()
        // A peek hanging from the right ear follows it — or folds with it.
        syncPeek()
    }

    // MARK: The menu bar's peek

    var carriesMenuBarMarks: Bool {
        isShown && notchWingsEnabled && capsule == nil && !steppedAsideForVideo
    }

    var peekAvailable: Bool {
        carriesMenuBarMarks && (panel?.isVisible ?? false) && view.rightWingRect != nil
            && !(menuBarFeed?.isEmpty ?? true)
    }

    func peekZone(atScreenPoint point: NSPoint) -> Bool {
        guard peekAvailable, let ear = view.rightWingRect else { return false }
        return panel.convertToScreen(view.convert(ear, to: nil))
            .insetBy(dx: -2, dy: -3).contains(point)
    }

    var peekFrame: NSRect? { peek.frame }

    /// Whether a screen point is on the corridor from the ear down to the
    /// hanging peek — the peek, the ear, and the band's stretch between
    /// them, so crossing the light on the way to a glyph never counts as
    /// leaving. False while the peek is down.
    func peekCorridor(contains point: NSPoint) -> Bool {
        guard let frame = peek.hoverFrame else { return false }
        return ScreenBarPeekLayout.corridorContains(point, popup: frame, ear: rightEarScreenRect ?? frame)
    }

    /// The right ear's drawn bounds in screen coordinates while it
    /// stands.
    private var rightEarScreenRect: NSRect? {
        guard isShown, (panel?.isVisible ?? false), !steppedAsideForVideo, let rect = view.rightWingRect else { return nil }
        return panel.convertToScreen(view.convert(rect, to: nil))
    }

    private var peekAnchor: ScreenBarPeekAnchor? {
        guard let ear = rightEarScreenRect,
              let screen = panel?.screen ?? ScreenBarGeometry.preferredScreen() else { return nil }
        return ScreenBarPeekAnchor(ear: ear, band: bandScreenRect, screen: screen.frame)
    }

    /// The pointer's ask of the peek.
    func handlePeek(_ intent: ScreenBarPeekIntent) {
        switch intent {
        case .resumeHover:
            guard peekAvailable, peek.canResumeHover else { return }
            syncPeekModel()
            peek.show(pinned: false)
        case .leave:
            peek.hide(resumable: true)
        case .hover:
            guard peekAvailable, !peek.isShown else { return }
            syncPeekModel()
            peek.show(pinned: false)
        case .pin:
            guard peekAvailable else { return }
            syncPeekModel()
            peek.show(pinned: true)
        case .toggle:
            if peek.isShown, peek.isPinned {
                peek.hide()
            } else if peekAvailable {
                syncPeekModel()
                peek.show(pinned: true)
            }
        case .close:
            peek.hide()
        }
    }

    /// A hanging peek follows the feed and the ear, and folds once there
    /// is nothing left to show or no ear to hang from.
    private func syncPeek() {
        guard peek.isShown else { return }
        guard peekAvailable else { peek.hide(); return }
        syncPeekModel()
        peek.relayout()
    }

    private func syncPeekModel() {
        let tiles = menuBarFeed?.hidden ?? []
        if peek.model.tiles != tiles { peek.model.tiles = tiles }
        if peek.model.nudge != menuBarFeed?.nudge { peek.model.nudge = menuBarFeed?.nudge }
        if peek.model.awake != earMarks.awake { peek.model.awake = earMarks.awake }
        let width = ScreenBarPeekLayout.width(tileWidths: tiles.map(\.width), hasWords: peek.model.hasWords)
        if peek.model.width != width { peek.model.width = width }
    }

    // MARK: Programs

    /// Parses `text` and puts it on the bar. Refused programs (the firmware
    /// would strobe red) keep the previous program and are reported, never shown.
    ///
    /// `anchorEpoch` is the daemon's `lights.surfaces.screen_bar.anchor`: the
    /// Unix time at which the strip started this program. Passing it
    /// phase-locks the band to the hardware, so a pulse on the desk and the
    /// pulse under the notch swell together. Without it the program starts
    /// now, as a file feed would.
    func apply(programText text: String, anchorEpoch: Double? = nil, stripTransfer transfer: CoreStripTransfer? = nil, sourceLedCount requestedSource: Int? = nil) {
        if visibility.occluded {
            refreshVisibility(discardCover: false, checkVideo: false)
        }
        let sourceCount = requestedSource ?? ScreenBarGeometry.ledCount
        let sameProgram = sourceCount == sourceLedCount && text == lastRawText && transfer == stripTransfer && sampler != nil
        if sameProgram, lastRejection != nil {
            lastRejection = nil
            publishStatus()
            updateAccessibility()
        }
        if sourceCount == lastSeenSourceCount, text == lastSeenText, anchorEpoch == lastSeenAnchor,
           transfer == lastSeenTransfer, view.displayFloor == lastSeenDisplayFloor, sampler != nil {
            // A verbatim republish -- same text at the same epoch -- carries
            // no new information at all.
            return
        }
        lastSeenText = text
        lastSeenAnchor = anchorEpoch
        lastSeenTransfer = transfer
        lastSeenSourceCount = sourceCount
        lastSeenDisplayFloor = view.displayFloor
        if sameProgram {
            // Same program: only a moved anchor is a reason to act at all,
            // and a re-aligned anchor replays the plan instead of paying
            // for a recompile. A nil anchor carries no phase word, so an
            // identical republish never restarts.
            lastAnchorEpoch = anchorEpoch
            guard let anchorEpoch else { return }
            let now = CACurrentMediaTime()
            guard let locked = Self.mediaTime(forEpoch: anchorEpoch, mediaNow: now) else { return }
            if abs(locked - anchor) < 0.02 { return }
            anchor = locked
            present()
            return
        }
        let decision = Self.programDecision(
            text,
            sourceLedCount: sourceCount,
            fallback: programText.isEmpty ? LEDSPresentationCompiler.safeFallbackProgram : programText,
            displayFloor: view.displayFloor,
            stripTransfer: transfer
        )
        let wasRefusing = lastRejection != nil
        lastRejection = decision.rejection
        guard let program = decision.program, let compiledText = decision.programText else {
            // Refused: `lastRawText`/`lastAnchorEpoch` keep describing the
            // program still on the bar -- a refused text must not move the
            // running program's anchor (it used to, through `lastRawText`).
            NSLog("JR-Bar: refusing LEDS program (%@); keeping the previous one", decision.rejection ?? "?")
            // The first refusal in a run holds the right ear for a beat —
            // a mark, not words: the band kept the last safe program and
            // says so where the eye already is.
            if !wasRefusing, let slot = ScreenBarNotices.refused(decision.rejection) {
                presentWingNotice(.right, slot: slot)
            }
            publishStatus()
            return
        }
        let previousText = lastRawText
        let transferChanged = transfer != stripTransfer || sourceCount != sourceLedCount
        stripTransfer = transfer
        lastRawText = text
        // Only a band on screen arms a fade: armed while hidden, it would
        // wait for whatever change came after the next show.
        if !isShown {
            crossfadeUntil = nil
        } else if let until = crossfadeUntil, until > Date() {
            crossfadeUntil = nil
            view.crossfadeNextChange(over: Self.unplugCrossfadeSeconds)
        } else if Self.onlyBrightnessChanged(from: previousText, to: text) {
            // A dimmer step (the panel's slider, idle dim, a Focus rule)
            // rewrites the program with a new `brightness N` and nothing
            // else; the band eases to the new level instead of jumping.
            crossfadeUntil = nil
            view.crossfadeNextChange(over: Self.levelCrossfadeSeconds)
        } else if !previousText.isEmpty {
            view.crossfadeNextChange(over: Self.programCrossfadeSeconds)
        }
        installProgram(program, compiledText: compiledText, sourceCount: sourceCount,
                       anchorEpoch: anchorEpoch, transferChanged: transferChanged)
    }

    private func installProgram(
        _ program: LEDSProgram,
        compiledText: String,
        sourceCount: Int,
        anchorEpoch: Double?,
        transferChanged: Bool
    ) {
        // The firmware starts a new program from the colours currently showing.
        let now = CACurrentMediaTime()
        if let sampler, !transferChanged {
            lastRaw = sampler.rawCodes(atMilliseconds: milliseconds(now))
        } else if transferChanged {
            lastRaw = Array(repeating: .black, count: ScreenBarGeometry.ledCount)
        }
        programText = compiledText
        let initial = (0..<sourceCount).map { lastRaw[$0 * lastRaw.count / sourceCount] }
        sourceLedCount = sourceCount
        let sampler = LEDSSampler(program: program, ledCount: sourceCount, initialCodes: initial,
                                  outputLedCount: ScreenBarGeometry.ledCount)
        self.sampler = sampler
        programIsDark = sampler.brightness == 0 || compiledText.trimmingCharacters(in: .whitespacesAndNewlines) == "off"
            || (sampler.isStatic && sampler.codes(atMilliseconds: 0).allSatisfy { $0 == .black })
        plan = nil
        planGeneration &+= 1
        let generation = planGeneration
        desiredPlan = (generation, sampler)
        anchor = now
        lastAnchorEpoch = anchorEpoch
        if let anchorEpoch,
           let locked = Self.mediaTime(forEpoch: anchorEpoch, mediaNow: now) {
            anchor = locked
        }
        lastCodes = []
        // The new program appears at its current phase at once through the
        // existing frame clock. The expensive keyframe pass runs off-main;
        // once ready it takes over at this same anchor.
        present()
        syncPlanAdmission()
        noteVisibilityEdges()
    }

    /// Planning is display work. Hidden, sleeping, stepped-aside and held
    /// bars remember only the current desired sampler; a live moving edge
    /// admits it once, unless a nil result already chose the fallback.
    private func syncPlanAdmission() {
        guard visibility.live, !holdsStill else {
            planQueue.discardPending()
            return
        }
        guard plan == nil, let desiredPlan,
              completedPlanGeneration != desiredPlan.generation,
              !planQueue.contains(generation: desiredPlan.generation) else { return }
        planQueue.submit(generation: desiredPlan.generation, sampler: desiredPlan.sampler, transfer: stripTransfer)
    }

    /// A finished plan may belong to a program superseded while it rendered.
    /// Both the monotonic request and the immutable sampler identity must
    /// still match before it can pause the current program's frame clock.
    private func accept(plan built: LEDSKeyframePlan?, generation: UInt64,
                        sampler: LEDSSampler) {
        guard generation == planGeneration, self.sampler === sampler else { return }
        completedPlanGeneration = generation
        plan = built
        present()
    }

    /// The compile-and-parse verdict `apply` reaches before anything moves:
    /// the program to install and its canonical text, or the refusal reason
    /// (the firmware would strobe red). Pure — no panel, no clock — so the
    /// acceptance rules are testable. On refusal nothing is installed and
    /// `lastRejection` carries the reason; the previous program stays.
    nonisolated static func programDecision(
        _ text: String,
        sourceLedCount: Int = ScreenBarGeometry.ledCount,
        fallback: String,
        displayFloor: Double = LEDSTransfer.linearToSRGB(Double(ScreenBarDesign.minGlow)),
        stripTransfer: CoreStripTransfer? = nil
    ) -> (program: LEDSProgram?, programText: String?, rejection: String?) {
        guard sourceLedCount == 2 || sourceLedCount == ScreenBarGeometry.ledCount else {
            return (nil, nil, "unsupported source LED count")
        }
        let compiled = LEDSPresentationCompiler.compile(text, ledCount: sourceLedCount, fallback: fallback)
        guard compiled.accepted else {
            // The compiler's own reasons when the raw text parses; the
            // parse error itself when it does not — the more specific
            // sentence is the one worth logging.
            do {
                _ = try LEDSProgram.parse(text, ledCount: sourceLedCount)
                return (nil, nil, compiled.reasons.joined(separator: ", "))
            } catch {
                return (nil, nil, error.description)
            }
        }
        do {
            var program = try LEDSProgram.parse(compiled.program, ledCount: sourceLedCount)
            var programText = compiled.program
            if let slowed = try applyScreenBarDisplaySafety(
                program: program,
                sourceLedCount: sourceLedCount,
                displayFloor: displayFloor,
                stripTransfer: stripTransfer
            ) {
                program = slowed.program
                programText = slowed.text
            }
            return (program, programText, nil)
        } catch let error as LEDSParseError {
            return (nil, nil, error.description)
        } catch {
            return (nil, nil, "unsafe_program")
        }
    }

    /// Enforces the 2 Hz (1 Hz saturated red) flash limit on the Screen Bar's
    /// post-transform output: brightness, optional strip transfer, display
    /// floor (`minGlow`), and global resting-housing visibility.
    private nonisolated static func applyScreenBarDisplaySafety(
        program: LEDSProgram,
        sourceLedCount: Int,
        displayFloor: Double,
        stripTransfer: CoreStripTransfer?
    ) throws -> (program: LEDSProgram, text: String)? {
        guard program.brightness > 0,
              program.steps.contains(where: { if case .repeat = $0 { return true } else { return false } }),
              let loopMs = LEDSFlashAnalysis.loopDurationMs(program.steps, ledCount: sourceLedCount),
              loopMs > 0 else { return nil }
        let factor = screenBarSlowdownFactor(
            program: program,
            sourceLedCount: sourceLedCount,
            loopMs: loopMs,
            displayFloor: displayFloor,
            stripTransfer: stripTransfer
        )
        guard factor > 1 else { return nil }
        let scaledSteps = try LEDSPresentationCompiler.scaleLoop(program.steps, factor: factor)
        let rendered = LEDSRenderer.render(scaledSteps)
        let reparsed = try LEDSProgram.parse(rendered, ledCount: sourceLedCount)
        return (reparsed, rendered)
    }

    private nonisolated static func screenBarSlowdownFactor(
        program: LEDSProgram,
        sourceLedCount: Int,
        loopMs: Int,
        displayFloor: Double,
        stripTransfer: CoreStripTransfer?
    ) -> Int {
        let rendered = LEDSFlashAnalysis.renderFrames(program.steps, ledCount: sourceLedCount, passes: 2)
        guard rendered.frames.count >= 3 else { return 1 }
        let brightnessScale = Double(program.brightness) / 255.0
        var saturatedRed = program.steps.contains { step in
            guard case .paint(let segments) = step else { return false }
            return segments.contains { segment in
                switch segment.kind {
                case .wholeBar(let color):
                    return color.map(LEDSPresentationCompiler.isSaturatedRed) ?? false
                case .colorList(let colors):
                    return colors.contains(where: LEDSPresentationCompiler.isSaturatedRed)
                case .indexed(let assignments):
                    return assignments.contains { LEDSPresentationCompiler.isSaturatedRed($0.color) }
                }
            }
        }
        var bandLuminance: [[Double]] = []
        var backingVisibility: [[Double]] = []
        bandLuminance.reserveCapacity(rendered.frames.count)
        backingVisibility.reserveCapacity(rendered.frames.count)

        for rawFrame in rendered.frames {
            let colors: [RGB]
            if let stripTransfer {
                colors = ScreenBarLightTransfer.colors(rawFrame, brightness: program.brightness, transfer: stripTransfer)
            } else if program.brightness == LEDSLimits.maxBrightness {
                colors = rawFrame.map(\.rgb)
            } else {
                colors = rawFrame.map { code in
                    RGB8(
                        r: UInt8((Double(code.r) * brightnessScale).rounded()),
                        g: UInt8((Double(code.g) * brightnessScale).rounded()),
                        b: UInt8((Double(code.b) * brightnessScale).rounded())
                    ).rgb
                }
            }
            let peak = ScreenBarBlend.framePeak(colors)
            let visibility = Double(ScreenBarBlend.restingVisibility(peak: peak))
            backingVisibility.append([visibility])

            let lifted = ScreenBarBlend.applyDisplayFloor(colors, displayFloor: displayFloor)
            if !saturatedRed, lifted.contains(where: { LEDSPresentationCompiler.isSaturatedRed($0.codes) }) {
                saturatedRed = true
            }
            bandLuminance.append(lifted.map { LEDSFlashAnalysis.relativeLuminance(rgb: $0) })
        }

        let sampledSpanMs = max(rendered.interval, rendered.frames.count * rendered.interval)
        let effectiveSpanMs = rendered.frames.count < LEDSFlashAnalysis.maxSamples
            ? min(sampledSpanMs, max(1, loopMs))
            : sampledSpanMs
        let band = LEDSFlashAnalysis.measureLuminance(frames: bandLuminance, spanMs: effectiveSpanMs, repeats: true)
        let backing = LEDSFlashAnalysis.measureLuminance(frames: backingVisibility, spanMs: effectiveSpanMs, repeats: true)
        let measured = max(band.hertz, backing.hertz)
        let limit = saturatedRed ? LEDSPresentationCompiler.maxSaturatedRedHz : LEDSPresentationCompiler.maxPresentationHz
        guard measured > limit else { return 1 }
        return max(1, Int((measured / limit).rounded(.up)))
    }

    /// Converts a Unix timestamp into the display link's `CACurrentMediaTime` clock.
    nonisolated static func mediaTime(forEpoch epoch: Double,
                                     mediaNow: CFTimeInterval) -> CFTimeInterval? {
        ScreenBarPlaybackAnchor.mediaTime(forEpoch: epoch,
                                         wallNow: Date().timeIntervalSince1970,
                                         mediaNow: mediaNow)
    }

    /// Seconds since the current program's t=0 (for the menu's "why" line).
    var programAge: TimeInterval { CACurrentMediaTime() - anchor }

    private func milliseconds(_ time: CFTimeInterval) -> Int {
        Int(((time - anchor) * 1000.0).rounded(.down))
    }

    // MARK: Presentation

    /// Puts the current program on the layers: keyframes when the plan fits,
    /// else the frame clock — or, under Reduce Motion, one still frame and
    /// no clock at all. The colour still carries the state; the motion is
    /// what goes away.
    private func present() {
        guard sampler != nil else { updateClock(); return }
        if Self.logsMotion { NSLog("JR-Bar: screen bar %@, anchor %.1f s ago", motionDescription, programAge) }
        updateAccessibility()
        defer { publishStatus() }
        guard visibility.live else {
            view.stopKeyframes()
            displayLink?.isPaused = true
            return
        }
        if holdsStill {
            view.stopKeyframes()
            displayLink?.isPaused = true
            renderStillFrame()
            return
        }
        if let plan {
            // Standalone programs have a daemon epoch too. The transfer
            // identifies a mirror that must keep the strip's frame cadence.
            if isShown { view.play(plan: plan, anchor: anchor, linked: stripTransfer != nil) }
            updateClock()
        } else {
            view.stopKeyframes()
            renderCurrentFrame()
            updateClock()
        }
    }

    /// The frame Reduce Motion holds: the brightest instant of the program's
    /// first cycle — the same still `LEDStripPreview` shows — so a pulse
    /// keeps its peak and a chase keeps its gradient, not a dark first frame.
    private func renderStillFrame() {
        guard let sampler else { return }
        var t = 0.0
        let span = sampler.cycleDuration ?? sampler.motionEndsAt ?? 0
        if span > 0 {
            var bestLevel = -1.0
            for k in 0..<12 {
                let probe = span * Double(k) / 12
                let level = sampler.colors(at: probe).map(\.maxChannel).reduce(0, +)
                if level > bestLevel { bestLevel = level; t = probe }
            }
        }
        let ms = Int((t * 1000).rounded())
        let codes = stripTransfer == nil ? sampler.codes(atMilliseconds: ms) : sampler.rawCodes(atMilliseconds: ms)
        lastCodes = codes
        view.display(colors: displayColors(codes, brightness: sampler.brightness),
                     preservingPendingKeyframes: plan != nil)
    }

    /// VoiceOver's name for the band: the current focus session when one is
    /// on the band ("Screen Bar — Codex, needs you"), else what the band is;
    /// either way it owns up when a program was refused. Refreshed from
    /// `present()` and from `coreDidChange`, so a state change that doesn't
    /// move the light still reaches VoiceOver.
    var focusProvider: (@MainActor () -> ScreenBarFocus?)?
    func updateAccessibility() {
        let live = visibility.live && (panel?.isVisible ?? false) && !view.bandRect.isEmpty
        view.setAccessibilityElement(live)
        guard live else {
            view.setAccessibilityCustomActions([])
            return
        }
        let summary = focusProvider?().map { "\($0.label): \($0.word.lowercased())" }
        view.setAccessibilityLabel(lastRejection == nil
            ? "Screen Bar: \(summary ?? "agent status light")"
            : "Screen Bar: \(summary ?? "agent status light"); a program was refused, showing the last safe one")
        view.onAccessibilityPress = { [weak self] in self?.onAccessibilityPress?() ?? false }
        var actions: [NSAccessibilityCustomAction] = []
        if let slot = effectiveWings.left, view.leftWingRect != nil {
            actions.append(NSAccessibilityCustomAction(name: "Activate left ear, \(slot.text)") { [weak self] in
                self?.onAccessibilityWing?(.left) ?? false
            })
        }
        if let slot = effectiveWings.right, view.rightWingRect != nil {
            actions.append(NSAccessibilityCustomAction(name: "Activate right ear, \(slot.text)") { [weak self] in
                self?.onAccessibilityWing?(.right) ?? false
            })
        }
        view.setAccessibilityCustomActions(actions)
    }

    // MARK: Frame clock (fallback)

    private func updateClock() {
        guard let sampler, !view.keyframesInstalled else { displayLink?.isPaused = true; return }
        let stillMoving: Bool
        if let end = sampler.motionEndsAt {
            stillMoving = CACurrentMediaTime() - anchor < end + 0.1
        } else {
            stillMoving = true
        }
        let shouldRun = visibility.live && !holdsStill && stillMoving
        if shouldRun {
            if displayLink == nil {
                let link = view.displayLink(target: self, selector: #selector(tick(_:)))
                lifecycleHandles.track(displayLink: link)
                link.preferredFrameRateRange = CAFrameRateRange(minimum: 24, maximum: 60, preferred: 60)
                link.add(to: .main, forMode: .common)
                displayLink = link
            }
            displayLink?.isPaused = false
        } else {
            displayLink?.isPaused = true
        }
    }

    @objc private func tick(_ link: CADisplayLink) {
        guard !view.keyframesInstalled, visibility.live, !holdsStill else { link.isPaused = true; return }
        renderCurrentFrame(at: link.targetTimestamp)
        if let sampler, let end = sampler.motionEndsAt, link.targetTimestamp - anchor >= end + 0.1 {
            // Final frame is on screen; stop asking for more.
            link.isPaused = true
        }
    }

    /// Both playback paths use the program's phase, including its entrance.
    func frameCodes(atMilliseconds ms: Int) -> [RGB8] {
        guard let sampler else { return [] }
        if stripTransfer != nil { return sampler.rawCodes(atMilliseconds: ms) }
        return plan?.codes(atMilliseconds: ms) ?? sampler.codes(atMilliseconds: ms)
    }

    private func renderCurrentFrame(at time: CFTimeInterval? = nil) {
        guard let sampler else { return }
        let ms = max(0, milliseconds(time ?? CACurrentMediaTime()))
        let codes = frameCodes(atMilliseconds: ms)
        if codes == lastCodes { return }
        lastCodes = codes
        view.display(colors: displayColors(codes, brightness: sampler.brightness),
                     preservingPendingKeyframes: plan != nil)
    }

    private func displayColors(_ codes: [RGB8], brightness: Int) -> [RGB] {
        guard let stripTransfer else { return codes.map(\.rgb) }
        return ScreenBarLightTransfer.colors(codes, brightness: brightness, transfer: stripTransfer)
    }
}

/// Whether anybody can see the band: shown, the display awake, and not
/// stepped aside for a full-screen video. Everything that exists only to
/// be seen — the hover poll, the island watch, the frame clock, the
/// ears' timelines — runs while `live` and parks on its edge down, so an
/// overnight run with the display asleep, or a movie, wakes nothing.
struct ScreenBarVisibility: Equatable {
    var shown = false
    var sessionActive = true
    var displayAsleep = false
    var occluded = false
    var steppedAside = false
    var displayUnavailable = false
    /// The `live` the clocks were last set to.
    private(set) var applied = false

    var live: Bool { shown && sessionActive && !displayAsleep && !occluded && !steppedAside && !displayUnavailable }

    /// The edge since the last settle, once: true starts the clocks,
    /// false parks them, nil leaves them as they are.
    mutating func settle() -> Bool? {
        guard live != applied else { return nil }
        applied = live
        return live
    }
}

/// What the band is doing right now, published by the controller for
/// Settings › Devices & Lighting › Screen Bar — the same facts the status menu's
/// lights line reads, in one observable place.
@MainActor
@Observable
final class ScreenBarLiveStatus {
    static let shared = ScreenBarLiveStatus()
    /// The last refused program's reason while the band holds the
    /// previous one; nil while the running program is the latest.
    var rejection: String?
    /// Why the band is not moving ("still under Reduce Motion"), or nil.
    var motionNote: String?
    var followingAlcove = false
    var steppedAsideForVideo = false
    /// The listed app the band has stepped aside for right now, by name;
    /// nil while none of them is in front.
    var steppedAsideForApp: String?
    /// True while the notch island's mic/camera poll runs — the only
    /// camera reading the band has (`ScreenBarCameraHold.readable`).
    /// Without it "Hold still on camera" has nothing to hold on, and the
    /// card says so instead of promising it.
    var cameraReadable = false
    /// What the band plays while the background service is offline — the file feed
    /// the app fell back to — so the line names the idle breath as the
    /// idle breath, not as the strip's last program.
    var offlineFeed: ScreenBarSourceLine.OfflineFeed?

    /// The fallback put `source` on the band. It re-lands on every offline
    /// refresh, so only a different feed touches the observed value.
    func noteOfflineFeed(_ source: LEDFeed.Source) {
        let feed = ScreenBarSourceLine.OfflineFeed(source)
        if offlineFeed != feed { offlineFeed = feed }
    }
}

/// The Screen Bar card's "Right now" line: which source the band plays,
/// whether a program was refused, and why it may be still — the answers
/// the card never gave ("whose clock is it on?", "why is it frozen?").
enum ScreenBarSourceLine {
    /// The app's own fallback while the background service is away (`LEDFeed`): the
    /// strip's `LEDS.LED`, an override feed file, or the built-in breath.
    enum OfflineFeed: Equatable {
        case strip, file, idleBreath

        init(_ source: LEDFeed.Source) {
            switch source {
            case .device: self = .strip
            case .stateFile: self = .file
            case .builtInIdle: self = .idleBreath
            }
        }

        var playing: String {
            switch self {
            case .strip: return "playing the last program the strip was sent"
            case .file: return "playing the feed file's program"
            case .idleBreath: return "playing the built-in idle breath"
            }
        }
    }

    static func describe(live: Bool, mirrorSetting: Bool, stripPresent: Bool, phaseOffsetMs: Double?,
                         why: String?, rejection: String?, motionNote: String?, followingAlcove: Bool,
                         steppedAsideForVideo: Bool = false, cue: String? = nil,
                         offlineFeed: OfflineFeed? = nil, devicesChecking: Bool = false,
                         service: String = MonitorWords.unavailable) -> String {
        var parts: [String] = []
        if !live {
            parts.append("\(service) · " + (offlineFeed ?? .strip).playing)
        } else if devicesChecking {
            parts.append("Checking for devices")
        } else if mirrorSetting, stripPresent {
            var mirror = "Mirroring the strip, phase-locked"
            if let offset = phaseOffsetMs, abs(offset) >= 1 {
                mirror += " (nudged \(offset > 0 ? "+" : "−")\(Int(saturating: abs(offset).rounded())) ms)"
            }
            parts.append(mirror)
        } else if mirrorSetting {
            parts.append("Its own display. No strip to mirror")
        } else {
            parts.append("Its own display")
        }
        if live, let why, !why.isEmpty {
            parts.append(why.replacingOccurrences(of: "_", with: " "))
        }
        if live, let cue, !cue.isEmpty { parts.append("cue: \(cue)") }
        if let rejection {
            parts.append("refused a program (\(rejection)), holding the last safe one")
        }
        if let motionNote { parts.append(motionNote) }
        if followingAlcove { parts.append("following Alcove") }
        if steppedAsideForVideo { parts.append("stepped aside for a full-screen video") }
        return parts.joined(separator: " · ")
    }
}
