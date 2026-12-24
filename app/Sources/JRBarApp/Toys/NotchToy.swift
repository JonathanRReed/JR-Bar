import AppKit
import JRBarCore
import JRBarUI
import Observation
import SwiftUI

/// Notch (docs/TOYS.md): the notch island — a black capsule hugging the
/// notch that shows who's working, and the notch's drop-down. Idle, the
/// island dots the working providers. A tap, a pull, a held hover (or a
/// band click) grows it into the card, Dynamic-Island style — the same
/// `NotchCardView` the glass fallback wears, on black, contiguous with
/// the notch; a daemon event that matters morphs the capsule into a
/// notice — ask, finished, failed, quota reset, charge state — for a
/// couple of seconds. A two-finger horizontal swipe on the capsule is
/// the media transport; a downward swipe or pull dismisses the notice
/// or folds the card away. A cursor only passing through never grows
/// it — it earns the wink (`islandHoverPeek`), and nothing more.
///
/// Anything that comes out of the notch must feel like part of the
/// notch, so while this island is drawn it IS the card — the glass
/// `NotchCardPanel` only ever shows when the toy is off or an external
/// provider owns the notch, driven by the band's peek/pin as before.
/// Never both.
///
/// `provider` in settings picks who draws the island: JR-Bar's own
/// (`NotchIslandWindow` + `NotchIslandView`, fed by `NotchIsland`'s
/// pure summary), or the capsule owned by an external app — Henrik's
/// Alcove or the open-source boring.notch — and then ours stays parked.
///
/// The Screen Bar's capsule-following (`AlcoveFollower`,
/// `screen_bar_follow_alcove`) is a different feature that only makes
/// sense while the Alcove app is the renderer, so its toggle lives
/// under that provider and the follower only runs while this toy names
/// Alcove (`publishRenderer`). The island's frame is always exactly its drawn
/// shape — an invisible window would sit over the menu bar swallowing
/// clicks.
@MainActor
@Observable
final class NotchToy: Toy {
    let core: CoreModel
    /// The owning store; weak, the store keeps the toy.
    weak var store: ToysStore?
    /// The grown card's model — its own `NotchCardModel`, but built on
    /// the same timer and tray stores the glass panel's model was given,
    /// so a timer fires once no matter which surface is up.
    let cardModel: NotchCardModel
    /// The focus the card's header names — AppDelegate wires it to
    /// `PanelStore.screenBarFocus`, same read the glass card makes.
    var cardFocus: @MainActor () -> ScreenBarFocus? = { nil }
    /// The roster affordance — AppDelegate's Overview window.
    var onOpenOverview: @MainActor () -> Void = {}
    /// Poked on every reconcile so the HUD can start or drop its
    /// media-key tap as the notch gates move.
    var onMediaGateChanged: @MainActor () -> Void = {}
    /// Bumped on every app launch/terminate so the external-provider
    /// checks re-read `NSWorkspace` — and the only thing that renews the
    /// shelf rivals answer (`shelfRivalsNow`).
    private(set) var workspaceVersion = 0

    /// An app launched or quit: the external-provider checks re-read,
    /// and Dropover opening or quitting moves the shake's yield at once.
    /// Internal so the tests can stand in for the workspace's note.
    func noteWorkspaceChange() {
        workspaceVersion += 1
        syncShakeMonitor()
    }
    /// Bumped on display-parameter changes so the island reframes.
    private(set) var displayVersion = 0
    /// Whether the island panel is ordered in — the view's pulse pauses
    /// on `false` so a parked island runs no clock at all. The setter is
    /// internal so tests can run the capsule flow without a panel.
    var islandVisible = false
    /// The notification capsule on screen, if any — Alcove's instant
    /// notification: the island's only face besides idle.
    var activeCapsule: AlcoveNotice? {
        // The keyboard belongs to one ask: a different capsule (or none)
        // lets it go.
        didSet {
            if oldValue?.id != activeCapsule?.id || oldValue?.ask?.request != activeCapsule?.ask?.request {
                releaseAskKeyboard()
            }
        }
    }
    /// The ask face's keyboard: engaged only by a person asking for it
    /// (`engageAskKeyboard`), and it focuses nothing until they move.
    /// `askFocus.focused` is the verb wearing the ring.
    var askKeyboardEngaged = false
    var shelfKeyboardEngaged = false
    @ObservationIgnored var useGlassShelfKeyboard: () -> String? = { "JR-Bar is still starting." }
    @ObservationIgnored var releaseGlassShelfKeyboard: () -> Void = {}
    var askFocus = NotchAskFocus()
    @ObservationIgnored var askKeyboardRequest: String?
    @ObservationIgnored var askKeyIdleWork: DispatchWorkItem?
    /// Key feedback drawn over the face — a level, Caps Lock
    /// (`AlcoveCapsuleQueue.present`). It outranks a transient capsule
    /// for its short beat and never covers a latched ask.
    var activeOverlay: AlcoveNotice?
    @ObservationIgnored var overlayWork: DispatchWorkItem?
    /// Per ask notice id: when it was offered and whether its ask has
    /// shown up in the state yet — `NotchIsland.askStillOpen`'s inputs.
    @ObservationIgnored private var askTrack: [String: (offered: Date, seen: Bool)] = [:]
    /// What Now Playing reports, nil while MediaRemote is absent, off,
    /// or has nothing playing. The view reads it for the idle strip.
    private(set) var islandMedia: AlcoveMedia?
    /// The raw hover state: the island's `.onHover` writes it; the card
    /// it may grow drops when the hover — and any capsule in the way —
    /// is done.
    var hoverHeld = false
    /// The hover wink: a cursor ON the island earns a few points of
    /// grow — proof of life — while the intent debounce decides whether
    /// this was a pause that meant the card. The view swells the dots
    /// on it; `islandFrame` grows the idle frame on it.
    var islandHoverPeek = false
    /// The intent debounce — a cursor pausing this long on the resting
    /// island meant it; a pointer cutting across only ever earns the
    /// wink. Armed in `setHovered`, fires `hoverExpandFired`.
    @ObservationIgnored var expandWork: DispatchWorkItem?
    /// The breath's own intent delay — `NotchMotion.hoverDelay` of a
    /// resting cursor earns the few-points grow; a sweep past never
    /// arms it.
    @ObservationIgnored var peekWork: DispatchWorkItem?
    /// The swell's grace after the pointer slips off (`NotchMotion.swellGrace`):
    /// it settles when this fires, unless the pointer is back.
    @ObservationIgnored var peekReleaseWork: DispatchWorkItem?
    /// Where the pointer is, in screen coordinates. A seam, so a test
    /// can stand a pointer beside the card without moving the real one.
    @ObservationIgnored var pointerLocation: @MainActor () -> CGPoint = { NSEvent.mouseLocation }
    /// The press-and-pull is live — the finger owns the frame, so the
    /// hover debounce must not fold the card the finger is holding and
    /// a mid-pull morph calls `cancelPull` rather than fight it.
    var pullActive = false
    /// The island is grown into the card right now.
    private(set) var islandExpanded = false
    /// A band click's deliberate expand — survives pointer-leave until
    /// an outside click, a swipe-down or Esc lets it go; a hover's own
    /// expand answers to the leave debounce alone.
    var expandHeld = false
    /// A band click landed mid-capsule — the capsule owns the island
    /// until it steps down, then the expand lands.
    var bandExpandPending = false
    /// Esc lets the card go — the island never becomes key, so the toy
    /// watches for it while grown. Only an Esc no other JR-Bar window owns
    /// (`CardEscapeWatch`): a Settings sheet or a field keeps its own.
    @ObservationIgnored private var cardEscape: CardEscapeWatch?
    /// Where the Esc presses come from — AppKit's monitors; a test hands
    /// in a fake.
    @ObservationIgnored var cardKeySource: CardEscapeWatch.Source = .system
    @ObservationIgnored var cardKeysLive: (() -> Bool)?
    @ObservationIgnored var menuPopupShown = false {
        didSet {
            guard menuPopupShown != oldValue else { return }
            if menuPopupShown { releaseShelfKeyboard() }
            syncCardKeyMonitors()
        }
    }
    /// Esc is being listened for — only while the card is grown.
    var listensForEscape: Bool { cardEscape?.isListening == true }
    /// The frame last asked of the window — `reconcile` re-runs on every
    /// sessions doc, and a no-change applyFrame would snap an in-flight
    /// morph (the capsule slide-in dies on the doc that follows its
    /// event). Same target, no re-apply.
    @ObservationIgnored var desiredFrame: NSRect?
    /// The capsule decisions — pure, in `AlcoveCapsuleQueue`; the toy
    /// only owns the timers that run them.
    @ObservationIgnored var capsuleQueue = AlcoveCapsuleQueue()
    /// The pending capsule timer — the show-delay gap or the 2.4 s life.
    @ObservationIgnored var capsuleWork: DispatchWorkItem?
    /// Where the line's timers are armed — a shown capsule's life and
    /// the gap before the next — and the clock the line runs on: the
    /// queue's gaps and cooldowns, a shelved capsule's freshness. The
    /// main queue and the wall clock; the tests hand in a manual pair
    /// and step the line by hand, so a proof about it never waits on a
    /// main queue the suite is crowding.
    @ObservationIgnored var capsuleTimer: (TimeInterval, DispatchWorkItem) -> Void = { delay, work in
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }
    @ObservationIgnored var capsuleClock: () -> Date = { Date() }
    /// Where the hover path arms its timers (the swell, the grow, the
    /// prewarm, the leave debounce): the main queue; the tests hand in
    /// a hand-cranked clock and step a pointer's whole visit by hand.
    @ObservationIgnored var hoverTimer: (TimeInterval, DispatchWorkItem) -> Void = { delay, work in
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }
    /// What the island's window tells its view while a morph runs: the
    /// shape's place on the stage and how open the card is. See
    /// `NotchStageModel`.
    let stage = NotchStageModel(directional: NotchIslandWindow.stagedMotion)
    /// Whether the person asked the Mac for less motion. A seam, so a
    /// test can stand in for the system setting.
    @ObservationIgnored var reduceMotion: @MainActor () -> Bool = {
        NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
    }
    /// Where a notice is spoken for a VoiceOver user: the island's line
    /// is a picture otherwise. A seam, so a test hears it without the
    /// screen reader; by default it speaks only while VoiceOver runs.
    @ObservationIgnored var speak: @MainActor (String) -> Void = { text in
        guard NSWorkspace.shared.isVoiceOverEnabled else { return }
        AccessibilityNotification.Announcement(text).post()
    }

    /// What a shown notice says aloud, or nil for the feedback the Mac
    /// already speaks itself (a level, Caps Lock).
    func spokenText(for notice: AlcoveNotice) -> String? {
        guard !notice.kind.isFeedback else { return nil }
        if notice.kind == .ask {
            let question = askSummary(notice)
            return question.isEmpty ? "\(notice.title) needs you" : "\(notice.title) needs you. \(question)"
        }
        return notice.subtitle.isEmpty ? notice.title : "\(notice.title). \(notice.subtitle)"
    }

    /// A notice the island took, then gave up from the waiting slot to
    /// newer news of equal or higher rank (`AlcoveCapsuleQueue.onEvict`)
    /// — reported here instead of vanishing. The delegate hands the
    /// Mac's own announcements among them to the HUD's pill; the agents'
    /// news is still on the card's rows.
    @ObservationIgnored var onCapsuleEvicted: (AlcoveNotice) -> Void = { _ in }
    /// A capsule promoted into its show-gap the moment the island grew:
    /// it could never draw over the card, so `expand` shelves it here
    /// and `collapseIsland` re-shows it while it is still fresh.
    @ObservationIgnored var shelvedCapsule: (notice: AlcoveNotice, at: Date)?
    /// The Now Playing reader's token on the shared feed; held only
    /// while the island is ours, shown, and `mediaEnabled`. A parked
    /// island holds no listener.
    @ObservationIgnored private var mediaToken: UUID?
    /// The shared Now Playing source — one helper for every surface.
    @ObservationIgnored private let mediaFeed: MediaFeed
    /// The island's subscription to the shared power feed; exists only
    /// while the island is ours, shown, and `capsuleNotifications` +
    /// `capsuleKinds.charging` are on.
    @ObservationIgnored private var powerMonitor: AlcovePowerMonitor?
    /// The mic/camera poller; exists only while the island is ours,
    /// shown, and the indicators switch is on.
    @ObservationIgnored private var sensorMonitor: NotchSensorMonitor?
    /// The calendar's background heads-up and live-meeting reader —
    /// only while the island is shown with `meetingAlerts` on.
    @ObservationIgnored let meetingWatch = ShelfMeetingWatch()
    /// Meetings keyed by their notice key so a queued heads-up never replaces
    /// the visible alert's countdown or Join target.
    @ObservationIgnored private var headsUpMeetings: [String: ShelfCalendarModel.Event] = [:]

    /// The meeting the heads-up on screen is about — its face reads the
    /// times and the link off it.
    var headsUpMeeting: ShelfCalendarModel.Event? {
        guard let notice = activeCapsule, notice.kind == .meeting else { return nil }
        return headsUpMeetings[notice.key]
    }

    func headsUpMeeting(for notice: AlcoveNotice) -> ShelfCalendarModel.Event? {
        guard notice.kind == .meeting else { return nil }
        return headsUpMeetings[notice.key]
    }

    func pruneHeadsUpMeetings() {
        let candidates: [AlcoveNotice?] = [
            activeCapsule,
            capsuleQueue.current,
            capsuleQueue.pending,
            shelvedCapsule?.notice,
        ]
        var live: Set<String> = []
        for notice in candidates {
            if let notice, notice.kind == .meeting {
                live.insert(notice.key)
            }
        }
        headsUpMeetings = headsUpMeetings.filter { live.contains($0.key) }
    }
    /// What the idle face reads for its privacy dots — quiet while the
    /// monitor is off or nothing is live.
    private(set) var sensorState = NotchSensorState()
    /// The mic/camera dots' own switch — app-local persistence under a
    /// `jrbar.*` defaults key, the same place the island's wing hints
    /// keep theirs (`NotchCardView`). `NotchSettings` is ToysState's and
    /// not this file's to extend; default on, like the hardware LED it
    /// mirrors.
    static let sensorIndicatorsDefaultsKey = "jrbar.notchSensorIndicators"
    var sensorIndicatorsEnabled = true {
        didSet {
            guard sensorIndicatorsEnabled != oldValue else { return }
            UserDefaults.standard.set(sensorIndicatorsEnabled,
                                      forKey: Self.sensorIndicatorsDefaultsKey)
            if !sensorIndicatorsEnabled { sensorState = NotchSensorState() }
            syncSensorMonitor()
            reframeCurrent(animated: false)
        }
    }
    /// The hover-leave timer — a short delay so a cursor grazing the
    /// island's edge doesn't flap the card.
    @ObservationIgnored var collapseWork: DispatchWorkItem?
    @ObservationIgnored var island: NotchIslandWindow? {
        didSet {
            if oldValue !== island {
                oldValue?.setShoulderInput(nil)
                shoulderInputPath = nil
            }
        }
    }
    /// The painted shoulder's input area in the current window's top-left coordinates.
    var shoulderInputPath: CGPath?
    /// The band owns gestures beginning on its painted wing.
    @ObservationIgnored var wingOwnsGesture: (NSPoint) -> Bool = { _ in false }
    @ObservationIgnored var canRestoreIslandWings: @MainActor (NSPoint) -> Bool = { _ in false }
    @ObservationIgnored private let lifecycleHandles = FeatureLifecycleHandles()
    @ObservationIgnored private var observers: [NSObjectProtocol] = []
    /// Production owns AppKit windows and system readers. State-machine
    /// tests opt out before observation starts, so no later settings
    /// change can accidentally reconcile a real surface into the test.
    @ObservationIgnored var runtimeEnabled: Bool
    @ObservationIgnored let nativeSourcesEnabled: Bool

    /// The island's faces on the same window — idle capsule, the
    /// one-line notice capsule, the ask (a two-line capsule with its
    /// verbs, or the takeover card), the grown card.
    enum NotchIslandFace { case idle, notice, ask, expanded }

    init(core: CoreModel, store: ToysStore, cardModel: NotchCardModel,
         mediaFeed: MediaFeed? = nil, runtimeEnabled: Bool = true,
         nativeSourcesEnabled: Bool = true) {
        self.core = core
        self.store = store
        self.cardModel = cardModel
        self.mediaFeed = mediaFeed ?? MediaFeed.shared
        self.runtimeEnabled = runtimeEnabled
        self.nativeSourcesEnabled = nativeSourcesEnabled
        cardModel.core = core
        sensorIndicatorsEnabled = UserDefaults.standard.object(
            forKey: Self.sensorIndicatorsDefaultsKey) as? Bool ?? true
        // The queue only ever runs on the main actor, inside the toy's
        // own calls — its eviction report lands back here in turn.
        capsuleQueue.onEvict = { [weak self] notice in
            MainActor.assumeIsolated { self?.onCapsuleEvicted(notice) }
        }
        cardModel.onOpenRow = { [weak self] session in self?.openFromCard(session) }
        cardModel.seasonalOccasion = { [weak store] in store?.seasonal.occasion }
        cardModel.seasonalIsland = { [weak self] in
            guard let self else {
                return SeasonalIslandMetrics(notchWidth: 185, notchDepth: 32, restingRadius: 8, topPad: 36)
            }
            return SeasonalIslandMetrics(notchWidth: self.notchSlotWidth, notchDepth: self.notchDepth,
                                         restingRadius: self.notchCornerRadius, topPad: self.cardTopPad)
        }
        cardModel.onClose = { [weak self] in self?.collapseIsland() }
        cardModel.popoverHold.onChange = { [weak self] held in self?.cardPopoverHoldChanged(held) }
        cardModel.onDropHover = { [weak self] in self?.shelfDragMoved() }
        cardModel.onPageChanged = { [weak self] page in
            if page != .shelf { self?.releaseShelfKeyboard() }
            self?.remeasureOpenCard()
        }
        cardModel.onDropLanded = { [weak self] in self?.shelfDragLanded() }
        cardModel.onOpenSession = { [weak self] in
            guard let self, let session = self.cardModel.focus.clickSession else { return }
            self.openFromCard(session)
        }
        cardModel.onOpenOverview = { [weak self] in self?.onOpenOverview() }
        cardModel.mirrorEnabled = { [weak self] in self?.settings.mirror ?? false }
        wireLyrics(cardModel.utility.lyrics)
        cardModel.heldAwake = { [weak self] in self?.core.state?.power?.keepAwake == true }
        // The card's privacy line starts from the background service's reading: no
        // CoreAudio read of its own on the frame the island grows.
        cardModel.knownSensors = { [weak self] in self?.liveSensorReading }
        // A due timer morphs the island into its capsule, and a nudge
        // about a run only speaks while that run is still working.
        cardModel.timers.onFireNotice = { [weak self] entry in
            self?.flashLightsForTimer()
            self?.noteTimerFired(entry)
        }
        cardModel.timers.firePredicate = { [weak self] entry in
            guard let session = entry.watchSession else { return true }
            return self?.sessionStillWorking(session) ?? true
        }
        cardModel.presenceEnabled = { [weak self] in self?.core.settings?.document["presence_enabled"]?.boolValue ?? true }
        cardModel.mediaEnabled = { [weak self] in self?.settings.mediaEnabled ?? false }
        cardModel.calendarEnabled = { [weak self] in self?.settings.calendar ?? true }
        cardModel.remindersEnabled = { [weak self] in self?.settings.reminders ?? true }
        cardModel.calendar.onRowAppeared = { [weak self] in self?.remeasureOpenCard() }
        cardModel.reminders.onRowAppeared = { [weak self] in self?.remeasureOpenCard() }
        // The shelf's own rows: one tray serves both card surfaces, so
        // the settings ride the tray itself.
        cardModel.tray.newestFirst = { [weak self] in self?.settings.shelfNewestFirst ?? false }
        cardModel.tray.dragOutPolicy = { [weak self] in self?.settings.shelfDragOut ?? .copy }
        cardModel.tray.removeAfterDragOut = { [weak self] in self?.settings.shelfRemoveAfterDragOut ?? false }
        cardModel.tray.shelfEnabled = { [weak self] in self?.settings.shelfEnabled ?? true }
        cardModel.sessionCwd = { [weak self] id in self?.core.state?.session(withID: id)?.cwd }
        // A meeting about to start says so; one running is a quiet
        // stretch, and its end may replay what it held.
        meetingWatch.onSoon = { [weak self] event in self?.noteMeetingSoon(event) }
        meetingWatch.onLiveChange = { [weak self] _ in self?.noteQuietChange() }
        audioTap.onLevels = { [weak self] bands in
            self?.cardModel.utility.audioLevels = bands
        }
        // The row follows the tap's own edges: the start lands after
        // `sync` returns, and a dead tap must drop its bars at once.
        audioTap.onLiveChange = { [weak self] live in
            guard let utility = self?.cardModel.utility else { return }
            utility.audioTapLive = live
            if !live { utility.audioLevels = [Float](repeating: 0, count: utility.audioLevels.count) }
        }
        guard runtimeEnabled else { return }
        observe()
        // The first pass: a toy that loads enabled must not wait for a
        // change to show its island.
        reconcile()
    }

    private func installObservers() {
        guard observers.isEmpty else { return }
        let workspace = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.didLaunchApplicationNotification,
                     NSWorkspace.didTerminateApplicationNotification] {
            observers.append(workspace.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.noteWorkspaceChange() }
            })
        }
        observers.append(NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                // "Where the pointer is" seats afresh when screens come
                // and go — the only moments besides a Space change.
                ScreenBarGeometry.reseatPointer()
                self?.displayVersion += 1
            }
        })
        observers.append(workspace.addObserver(
            forName: NSWorkspace.activeSpaceDidChangeNotification, object: nil, queue: .main
        ) { _ in
            MainActor.assumeIsolated { ScreenBarGeometry.reseatPointer() }
        })
        // The Display pick or its seat moved the island: reframe there.
        observers.append(NotificationCenter.default.addObserver(
            forName: ScreenBarGeometry.preferredScreenDidChange, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.displayVersion += 1 }
        })
        for observer in observers { lifecycleHandles.track(observer: observer) }
    }

    private func removeObservers() {
        let workspace = NSWorkspace.shared.notificationCenter
        for observer in observers {
            workspace.removeObserver(observer)
            NotificationCenter.default.removeObserver(observer)
        }
        observers.removeAll()
    }

    var notificationObserverCount: Int { observers.count }

    var lifecycleResources: [String: Int] {
        ["windows": lifecycleHandles.liveWindows, "observers": lifecycleHandles.liveObservers,
         "media": mediaToken == nil ? 0 : 1, "power": powerMonitor == nil ? 0 : 1,
         "sensors": sensorMonitor == nil ? 0 : 1,
         "meeting watcher": meetingWatch.running ? 1 : 0,
         "tasks": [expandWork, prewarmWork, peekWork, peekReleaseWork, capsuleWork,
                    collapseWork, overlayWork, shelfSummonExpiry, shelfDragLeaveWork].compactMap { $0 }.count]
    }

    let id = "notch"
    let name = "Notch"
    let blurb = "Shows music, agents and timers around the notch."
    let symbol = "capsule.fill"

    var settings: NotchSettings { store?.state.notch ?? NotchSettings() }

    var isOn: Bool {
        get { settings.enabled }
        set {
            store?.state.notch.enabled = newValue
            store?.save()
            reconcile()
        }
    }

    // MARK: Status

    /// What the chip says — always a fact, never a promise.
    var status: ToyStatus {
        let settings = settings
        _ = workspaceVersion
        switch settings.provider {
        case .alcove:
            guard alcoveURL != nil else { return .unavailable("Alcove isn't installed") }
            guard settings.enabled else { return .off }
            return isAlcoveRunning
                ? .external("Alcove is rendering it")
                : .unavailable("Alcove isn't running")
        case .boringNotch:
            guard boringNotchURL != nil else { return .unavailable("Boring Notch isn't installed") }
            guard settings.enabled else { return .off }
            return isBoringNotchRunning
                ? .external("Boring Notch is rendering it")
                : .unavailable("Boring Notch isn't running")
        case .jrbar:
            if !settings.enabled { return .off }
            guard settings.islandEnabled else { return .paused("Island hidden") }
            // Ears drawn or island drawn, the notch HUD is live either
            // way — the delegated mode is not a lesser state to badge.
            return .on
        }
    }

    // MARK: External providers

    var isAlcoveRunning: Bool { ExternalProviders.alcove.running }
    var alcoveURL: URL? { ExternalProviders.alcove.url }
    var isBoringNotchRunning: Bool { ExternalProviders.boringNotch.running }
    var boringNotchURL: URL? { ExternalProviders.boringNotch.url }

    /// The URL the "Open" button launches for the chosen provider.
    var externalURL: URL? {
        switch settings.provider {
        case .jrbar: return nil
        case .alcove: return alcoveURL
        case .boringNotch: return boringNotchURL
        }
    }

    /// The picker's write path: choosing an external renderer closes our
    /// island and opens that app; JR-Bar just hands the notch back to
    /// `reconcile`.
    func setProvider(_ provider: NotchProvider) {
        guard provider == .jrbar || externalURLFor(provider) != nil else { return }
        store?.state.notch.provider = provider
        store?.save()
        guard provider != .jrbar else {
            reconcile()
            return
        }
        if runtimeEnabled { publishRenderer() }
        parkIsland()
        discardIsland()
        if let url = externalURLFor(provider) {
            DesktopServices.automatic.openApplication(at: url, configuration: NSWorkspace.OpenConfiguration()) { _, _ in }
        }
    }

    private func externalURLFor(_ provider: NotchProvider) -> URL? {
        switch provider {
        case .jrbar: return nil
        case .alcove: return alcoveURL
        case .boringNotch: return boringNotchURL
        }
    }

    /// The Screen Bar's Alcove following is opt-in by this pick: it runs
    /// only while the utility is on with Alcove drawing the notch.
    private func publishRenderer() {
        AlcoveFollower.noteRenderer(chosen: settings.enabled && settings.provider == .alcove)
    }

    func openExternal() {
        guard let url = externalURL else { return }
        DesktopServices.automatic.openApplication(at: url, configuration: NSWorkspace.OpenConfiguration()) { _, _ in }
    }

    // MARK: Island

    /// The capsule only observes the roster, groups and asks it displays.
    var islandSummary: NotchIslandSummary { islandSummary(includeRows: true) }
    /// The resting face's counts. While `observe` watches the roster the
    /// view reads a kept copy that changes only when a count does: the
    /// sessions themselves change on every tool call.
    var idleSummary: NotchIslandSummary { restingSummary ?? islandSummary(includeRows: false) }
    private var restingSummary: NotchIslandSummary?
    /// `observe` calls `noteInputsChanged` for every change of the roster.
    @ObservationIgnored var watchesRoster = false {
        didSet { if watchesRoster != oldValue { keepRestingSummary() } }
    }

    /// Everything `islandSummary` counts, for `observe` to watch: a helper
    /// starting or a group forming moves the face without a main session.
    func touchRoster() {
        _ = core.sessions
        _ = core.allSessions
        _ = core.agentGroups
        _ = core.asks
    }

    private func keepRestingSummary() {
        let next = watchesRoster ? islandSummary(includeRows: false) : nil
        if restingSummary != next { restingSummary = next }
        dropFailuresWhenTheyEnd()
    }

    /// A failure is only counted for its few seconds, and nothing else may
    /// change when they are over: count again then.
    @ObservationIgnored private var failureWork: DispatchWorkItem?
    private func dropFailuresWhenTheyEnd() {
        failureWork?.cancel()
        failureWork = nil
        guard (restingSummary?.failed ?? 0) > 0 else { return }
        let now = capsuleClock().timeIntervalSince1970
        let ends = core.sessions.compactMap(\.failureSignalWindow).filter { $0.contains(now) }.map(\.upperBound)
        guard let next = ends.min() else { return }
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.keepRestingSummary() }
        }
        failureWork = work
        capsuleTimer(next - now, work)
    }

    private func islandSummary(includeRows: Bool) -> NotchIslandSummary {
        let asks = core.asks
        let allSessions = core.allSessions
        let workers = CoreState.askingWorkers(in: allSessions, asks: asks)
        return NotchIsland.summarize(core.sessions + workers, asks: asks,
                                     groups: core.agentGroups, allSessions: allSessions, includeRows: includeRows,
                                     now: capsuleClock().timeIntervalSince1970)
    }

    /// The island's on-screen frame — part of the band's shared hover
    /// region while the island is up.
    var islandScreenRect: NSRect? {
        guard islandVisible else { return nil }
        // The Screen Bar follows each presented spring frame, including
        // interrupted expansions and pulls, rather than jumping to its goal.
        return island?.presentedFrame ?? desiredFrame
    }

    /// The one surface the notch system may show right now — the
    /// island, the glass fallback, or nothing. The glass card's
    /// presenter reads the same answer (wired in the delegate), so the
    /// two surfaces can never disagree about whose turn it is.
    var notchSurface: NotchSurface {
        NotchIsland.surface(settings, islandVisible: islandVisible)
    }

    /// True while our island is the notch's card surface — the band's
    /// peek/pin route to `expandFromBand`/`collapseFromBand` and the
    /// glass card stays dark. Only while the island is actually drawn:
    /// a parked island owns nothing and the band gets its glass
    /// fallback — unless the utility itself is off, which draws
    /// nothing at all.
    var isDrawingIsland: Bool { notchSurface == .island }

    /// The grown card's width — the slot plus its shoulders, bounded.
    var expandedCardWidth: CGFloat {
        _ = displayVersion
        guard let screen = ScreenBarGeometry.preferredScreen() else {
            return NotchIslandLayout.expandedMinWidth
        }
        let slot = ScreenBarGeometry.islandSlot(on: screen)
        return NotchIslandLayout.expandedWidth(slotWidth: slot?.width ?? 0)
    }

    /// The grown card clears the physical notch and configured status strip.
    var cardTopPad: CGFloat {
        Self.cardContentTopPad(notchDepth: notchDepth, earsDrawn: earsDrawn)
    }

    static func cardContentTopPad(notchDepth: CGFloat, earsDrawn: Bool) -> CGFloat {
        NotchIslandLayout.expandedTopInset(notchDepth: notchDepth)
            + wingContentInset(notchDepth: notchDepth, earsDrawn: earsDrawn)
    }

    /// Configuration reserves this strip even when a person dismisses a mark.
    var wingContentInset: CGFloat {
        Self.wingContentInset(notchDepth: notchDepth, earsDrawn: earsDrawn)
    }

    static func wingContentInset(notchDepth: CGFloat, earsDrawn: Bool) -> CGFloat {
        earsDrawn && notchDepth > 0 ? ScreenBarGeometry.wingEarDrop : 0
    }

    var noticeTopPad: CGFloat { notchDepth + wingContentInset }
    var askTopPad: CGFloat {
        notchDepth > 0 ? noticeTopPad : NotchIslandLayout.askFloatingTop
    }

    /// Add content clearance while retaining the silhouette's physical depth.
    static func reservingWingContent(_ size: CGSize, notchDepth: CGFloat,
                                     earsDrawn: Bool, underHousing radius: CGFloat?) -> CGSize {
        let inset = wingContentInset(notchDepth: notchDepth, earsDrawn: earsDrawn)
        guard inset > 0 else { return size }
        var result = CGSize(width: size.width, height: size.height + inset)
        guard let radius else { return result }
        let originalClimb = NotchIslandLayout.housingClimb(size: size, notchDepth: notchDepth,
                                                          restingRadius: radius)
        let contentRoom = size.height - originalClimb + inset
        while result.height - NotchIslandLayout.housingClimb(size: result, notchDepth: notchDepth,
                                                            restingRadius: radius) < contentRoom {
            result.height += 1
        }
        return result
    }

    private func noticeFaceSize(on screen: NSScreen) -> CGSize {
        let depth = ScreenBarGeometry.islandDepth(of: screen)
        let radius = housingCorner(on: screen)
        let size = NotchIslandLayout.noticeSize(slotWidth: ScreenBarGeometry.islandSlot(on: screen)?.width ?? 0,
                                               notchDepth: depth, underHousing: radius,
                                               copyWidth: noticeCopyWidth)
        return Self.reservingWingContent(size, notchDepth: depth, earsDrawn: earsDrawn,
                                         underHousing: radius)
    }

    /// Points of the notice's foot the Screen Bar's housing draws over —
    /// the view centres the line above them. Zero while no housing
    /// couples under the island.
    var noticeClimb: CGFloat {
        _ = displayVersion
        guard let screen = ScreenBarGeometry.preferredScreen(),
              let corner = housingCorner(on: screen) else { return 0 }
        let depth = ScreenBarGeometry.islandDepth(of: screen)
        let size = noticeFaceSize(on: screen)
        return NotchIslandLayout.housingClimb(size: size, notchDepth: depth, restingRadius: corner)
    }

    /// How wide the words of the one-line notice up now measure, so its
    /// shape fits them (`NotchIslandLayout.noticeWidth`). nil for a face
    /// that is not a line of words (the ask and meeting verbs, a level),
    /// which keep their own widths.
    var noticeCopyWidth: CGFloat? {
        (activeOverlay ?? activeCapsule).flatMap(Self.copyWidth(of:))
    }

    /// The line `NotchIslandView.noticeLine` draws, measured at its own
    /// sizes: the title a weight up, the rest at the regular weight after
    /// two spaces.
    static func copyWidth(of notice: AlcoveNotice) -> CGFloat? {
        guard !notice.kind.hasVerbs, notice.kind != .level else { return nil }
        let size: CGFloat = 11.5
        func width(_ text: String, weight: NSFont.Weight) -> CGFloat {
            (text as NSString).size(withAttributes: [.font: NSFont.systemFont(ofSize: size, weight: weight)]).width
        }
        var total = width(notice.title, weight: .semibold)
        if !notice.subtitle.isEmpty { total += width("  \(notice.subtitle)", weight: .regular) }
        return ceil(total)
    }

    /// Points of the ask face's foot the Screen Bar's housing draws over
    /// — the ask's verbs stand clear of it. Zero while no housing
    /// couples under the island or no ask is up.
    var askClimb: CGFloat {
        _ = displayVersion
        guard let screen = ScreenBarGeometry.preferredScreen(),
              let corner = housingCorner(on: screen),
              let size = askFaceSize(on: screen) else { return 0 }
        return NotchIslandLayout.housingClimb(size: size,
                                              notchDepth: ScreenBarGeometry.islandDepth(of: screen),
                                              restingRadius: corner)
    }

    /// The ask face's size on `screen` for the capsule up now — nil
    /// while the capsule is not an ask. The frame and the climb read
    /// the same measure.
    private func askFaceSize(on screen: NSScreen) -> CGSize? {
        guard let capsule = activeCapsule, capsule.kind.hasVerbs else { return nil }
        let depth = ScreenBarGeometry.islandDepth(of: screen)
        let radius = housingCorner(on: screen)
        let size = NotchIslandLayout.askSize(
            slotWidth: ScreenBarGeometry.islandSlot(on: screen)?.width ?? 0,
            notchDepth: depth,
            summaryLines: askSummaryLines, takeover: capsule.takeover,
            underHousing: radius)
        return Self.reservingWingContent(size, notchDepth: depth, earsDrawn: earsDrawn,
                                         underHousing: radius)
    }

    /// Lines the ask face gives its summary: one on the capsule, as many
    /// as the takeover card's width needs (capped) — decided here so the
    /// frame is exactly the drawn copy. The takeover counts the command
    /// the agent wants to run too, so the card grows to show it rather
    /// than cutting it at the first line's end.
    var askSummaryLines: Int {
        _ = displayVersion
        guard let capsule = activeCapsule, capsule.kind == .ask, capsule.takeover else { return 1 }
        let width = askWidth(takeover: true)
        let copy = [askSummary(capsule), liveAsk(for: capsule)?.previewLine]
            .compactMap { $0 }.joined(separator: " · ")
        return NotchIslandLayout.askSummaryLines(copy, width: width,
                                                 maxLines: NotchIslandLayout.askTakeoverLines)
    }

    private func askWidth(takeover: Bool) -> CGFloat {
        let slot = ScreenBarGeometry.preferredScreen().flatMap { ScreenBarGeometry.islandSlot(on: $0) }
        return NotchIslandLayout.askWidth(slotWidth: slot?.width ?? 0, takeover: takeover)
    }

    /// The width the ask face's words are drawn in, once the island is open.
    func askCopyWidth(for notice: AlcoveNotice) -> CGFloat {
        askWidth(takeover: notice.takeover) - 2 * NotchIslandLayout.askSidePad
    }

    /// The resting corner the Screen Bar's housing is measured with
    /// while it couples under the island — only when the bar is up on a
    /// real notch (a simulated one keeps the standalone band), nil
    /// otherwise.
    private func housingCorner(on screen: NSScreen) -> CGFloat? {
        guard screenBarLive, ScreenBarGeometry.notchDepth(of: screen) > 0 else { return nil }
        return notchCornerRadius
    }

    /// The island's bottom corners take the notch profile's own radius —
    /// `screen_bar_notch_profile` + `screen_bar_notch_corner`, the same
    /// read the bar's tray silhouette makes, so island and tray match.
    var notchCornerRadius: CGFloat {
        _ = displayVersion
        let doc = SettingsDocument(core.settings?.document ?? .object([:]))
        let profile = NotchProfile(setting: doc.string("screen_bar_notch_profile"))
        return profile.cornerRadius(manual: doc.double("screen_bar_notch_corner").map { CGFloat($0) })
    }

    /// The preferred screen's notch depth — the island's top clearance —
    /// re-measured whenever `displayVersion` bumps.
    var notchDepth: CGFloat {
        _ = displayVersion
        guard let screen = ScreenBarGeometry.preferredScreen() else { return 0 }
        return ScreenBarGeometry.islandDepth(of: screen)
    }

    /// The preferred screen's notch width — the reference the island's
    /// shoulders measure their growth against. 0 without a notch.
    var notchSlotWidth: CGFloat {
        _ = displayVersion
        guard let screen = ScreenBarGeometry.preferredScreen() else { return 0 }
        return ScreenBarGeometry.islandSlot(on: screen)?.width ?? 0
    }

    /// The notch's rectangle on the preferred screen, pixel-snapped — the
    /// floor the island's frame never dips under while it morphs. nil
    /// without a notch (the floating pill has nothing to cover).
    var notchFloor: CGRect? {
        _ = displayVersion
        guard let screen = ScreenBarGeometry.preferredScreen() else { return nil }
        let hardware = ScreenBarGeometry.notchHardware(of: screen)
        return hardware.hasSlot ? hardware.rect : nil
    }

    /// Whether the Screen Bar's band is on screen — wired by the
    /// delegate to `PanelStore.screenBarShown`, the flag the show/hide
    /// calls flip with the window. The daemon's
    /// `virtual_status_device_enabled` doc is deliberately NOT the read:
    /// it freezes stale whenever the core link drops, and a dead monitor
    /// left this false while the bar drew — the island grew its own
    /// shoulders over the bar's ears, a ~500 pt black slab paving the
    /// menu-bar items under it.
    var screenBarShown: @MainActor () -> Bool = { false }

    var screenBarLive: Bool { screenBarShown() }

    /// Whether the Screen Bar draws its ears over the notch's shoulders
    /// (`screen_bar_notch_wings`, on by default) — then the island's
    /// resting face stays a bare housing so the two never stack marks.
    var earsDrawn: Bool {
        guard screenBarLive, notchDepth > 0 else { return false }
        return SettingsDocument(core.settings?.document ?? .object([:]))
            .bool("screen_bar_notch_wings") ?? true
    }

    /// What the resting island draws in its shoulders — the view and
    /// the frame read the same answer.
    var idleLayout: NotchIdleLayout { idleLayout(for: idleSummary) }

    func idleLayout(for summary: NotchIslandSummary) -> NotchIdleLayout {
        NotchIsland.idleLayout(summary, media: idleMedia, earsDrawn: earsDrawn,
                               sensors: sensorIndicatorsEnabled ? sensorState : NotchSensorState())
    }

    /// True while Fold's overlay is covering the screen — the island is
    /// invisible under it, so its window must let clicks fall through.
    var foldEngaged: Bool { store?.fold?.overlayOnScreen ?? false }

    /// The hover path: a cursor on the resting island earns the wink —
    /// a few points of grow (`islandHoverPeek`), never the card — and
    /// only a cursor that STAYS, past `hoverDelays.expand`, earns the
    /// grow `expandOnHover` promised. A pointer cutting across the
    /// notch to reach a menu gets the wink and nothing else; that is
    /// the whole reason the debounce exists — and why an arrival by the
    /// menu bar's row floors at `NotchMotion.barArrivalFloor` while one
    /// straight onto the island answers quicker. On the grown card the
    /// hover just holds it open — the card IS the island's window, so
    /// the pointer wandering down into the rows is still the same
    /// hover — and leaving folds it on the short `collapseDelay`, so a
    /// brief leave-and-return doesn't ping-pong it. A showing capsule
    /// owns the island, so the hover is only remembered then — it
    /// lands its grow when the capsule steps down.
    private static let collapseDelay = NotchMotion.collapseDelay
    /// How long a resting pointer waits for the card, and for the breath
    /// before it: the Notch card's "Open after" (Alcove-quick 0.12 s by
    /// default — a pointer that reaches the notch itself wants the card),
    /// floored for an arrival down from the menu bar's row, which may
    /// only be reaching a menu (`NotchMotion.hoverDelays`).
    private var hoverDelays: (peek: TimeInterval, expand: TimeInterval) {
        NotchMotion.hoverDelays(openAfter: settings.hoverOpenDelay, fromBar: hoverArrivedFromBar)
    }
    /// The arrival path of the current hover, latched on the enter
    /// edge: an ear or tray landing starts the longer clock, and the
    /// pointer crossing on to the island mid-pause keeps it.
    private var hoverArrivedFromBar = false

    /// Whether the pointer is on the Screen Bar's region — its ears,
    /// tray or the island — right now. The band's hover is the
    /// island's hover; a leave from the island's own window onto an
    /// ear is not a leave.
    var pointerOnBand: @MainActor () -> Bool = { false }
    /// The band arbitrates island, ear and menu hover while it is visible.
    var bandHandlesHover = false {
        didSet {
            if bandHandlesHover, !oldValue {
                // A native dwell may predate the band's appearance.
                updateHover(false, fromBar: false)
            }
        }
    }

    /// ⌃⌥D and `jrbar://shelf` while the band's glass card is the
    /// notch's surface — the delegate hands in the band's own toggle
    /// (`ScreenBarInteraction.toggleShelfCard`). nil once it acted, else
    /// the sentence a link says.
    var toggleGlassShelf: @MainActor () -> String? = { "JR-Bar is still starting." }

    /// The island's screen reserving no menu-bar strip — a fullscreen
    /// app owns its space (the legacy `space_hides_menu_bar` read). A
    /// closure so tests can answer without a screen.
    var menuBarHidden: @MainActor () -> Bool = {
        ScreenBarGeometry.preferredScreen().map(ScreenBarGeometry.spaceHidesMenuBar) ?? false
    }

    /// The island's felt edges (`NotchHaptics`) — a soft trackpad tap as
    /// the card lands, as a swipe turns its page, as a gesture folds it.
    /// A closure so tests hear it without haptic hardware.
    var haptic: @MainActor (NotchHaptics.Pattern) -> Void = { pattern in
        let feedback: NSHapticFeedbackManager.FeedbackPattern =
            pattern == .generic ? .generic : .alignment
        NSHapticFeedbackManager.defaultPerformer.perform(feedback, performanceTime: .now)
    }

    /// Whether this island has a trackpad to tap: a live one does; a
    /// headless one (the tests') does not unless a test says so.
    @ObservationIgnored var hapticsLive: (() -> Bool)?

    /// A thing a hand just did: tap if the one switch allows it. Reduce
    /// Motion does not mute it (a tap is not motion).
    func feel(_ moment: NotchHaptics.Moment) {
        guard NotchHaptics.fires(moment, switchOn: settings.hapticTick, live: hapticsLive?() ?? runtimeEnabled) else { return }
        haptic(NotchHaptics.pattern(for: moment))
    }

    /// The band's hover, forwarded: the ears are the island's hover
    /// surface while the island owns the notch.
    func bandHover(_ hovering: Bool, fromBar: Bool = false) {
        updateHover(hovering, fromBar: fromBar)
    }

    func setHovered(_ hovering: Bool, fromBar: Bool = false) {
        // Hosting-view tracking changes as the stage grows. They must not
        // compete with the band's pointer and menu ownership decisions.
        guard !bandHandlesHover else { return }
        updateHover(hovering || (hoverHeld && pointerOnBand()), fromBar: fromBar)
    }

    private func updateHover(_ hovering: Bool, fromBar: Bool) {
        let s = settings
        guard s.enabled, s.provider == .jrbar, s.islandEnabled else { return }
        let arriving = hovering && !hoverHeld
        if arriving { hoverArrivedFromBar = fromBar }
        if !hovering { hoverArrivedFromBar = false }
        hoverHeld = hovering
        // The breath waits out its intent delay — a pointer sweeping
        // past never grows the island; a rest of `NotchMotion.hoverDelay`
        // does. A re-entrant call while the peek is armed or landed
        // leaves the deadline alone.
        if hovering {
            // Back on the island inside the swell's grace: it never let go.
            peekReleaseWork?.cancel()
            peekReleaseWork = nil
        }
        if hovering, !islandExpanded {
            if !islandHoverPeek, peekWork == nil {
                let delay = hoverDelays.peek
                if delay <= 0 {
                    // A pointer straight onto the island is answered on
                    // the same turn: the swell starts in the first frame.
                    landPeek()
                } else {
                    let work = DispatchWorkItem { [weak self] in
                        MainActor.assumeIsolated {
                            self?.peekWork = nil
                            self?.landPeek()
                        }
                    }
                    peekWork = work
                    hoverTimer(delay, work)
                }
            }
        } else {
            peekWork?.cancel()
            peekWork = nil
            if hovering || !islandHoverPeek || islandExpanded {
                islandHoverPeek = false
            } else if peekReleaseWork == nil {
                // Leaving a swell: it holds for `swellGrace`, so a
                // pointer riding the notch's edge does not shiver it.
                let work = DispatchWorkItem { [weak self] in
                    MainActor.assumeIsolated { self?.releasePeek() }
                }
                peekReleaseWork = work
                hoverTimer(NotchMotion.swellGrace, work)
            }
        }
        if hovering {
            collapseWork?.cancel()
            collapseWork = nil
        } else {
            island?.discardCardPrewarm()
        }
        guard activeCapsule == nil, activeOverlay == nil else { return }
        if hovering {
            if !islandExpanded {
                // A resting pointer is idle time whether or not the
                // hover grows the card — a click's card still opens
                // faster if it was got ready. One arm per hover, like
                // the grow's own: a re-entrant true keeps the deadline
                // the arrival set.
                if prewarmWork == nil {
                    armPrewarm(before: hoverDelays.expand)
                }
                if s.expandOnHover {
                    // The wink lands now; the card only after the pause.
                    reframeCurrent(
                        animated: !reduceMotion())
                    // One arm per hover: a re-entrant true — the pointer
                    // crossing from an ear onto the island — keeps the
                    // deadline the arrival already set.
                    if expandWork == nil {
                        let delay = hoverDelays.expand
                        let work = DispatchWorkItem { [weak self] in
                            MainActor.assumeIsolated { self?.hoverExpandFired() }
                        }
                        expandWork = work
                        hoverTimer(delay, work)
                    }
                }
            }
        } else {
            expandWork?.cancel()
            expandWork = nil
            prewarmWork?.cancel()
            prewarmWork = nil
            if !islandExpanded {
                reframeCurrent(
                    animated: !reduceMotion())
            }
            if islandExpanded && !expandHeld { scheduleCollapseCheck() }
        }
    }

    /// The swell lands: the island leans a few points toward the pointer.
    /// A move, so Reduce Motion keeps still.
    private func landPeek() {
        guard hoverHeld, !islandExpanded, !reduceMotion() else { return }
        islandHoverPeek = true
        reframeCurrent(animated: true)
    }

    /// The swell's grace ran out with the pointer still away: it settles.
    private func releasePeek() {
        peekReleaseWork = nil
        guard !hoverHeld, islandHoverPeek else { return }
        islandHoverPeek = false
        if !islandExpanded { reframeCurrent(animated: !reduceMotion()) }
    }

    /// The intent debounce landed: a cursor still on the island earns
    /// the card — `expandOnHover` remains the user's say over whether
    /// a held hover grows at all.
    private func hoverExpandFired() {
        expandWork = nil
        prewarmWork?.cancel()
        prewarmWork = nil
        applyHover()
    }

    // MARK: Prewarm

    /// How long a pointer rests before the card is got ready — past a
    /// cursor sweeping across the notch, well inside the hover's pause.
    static let prewarmDelay: TimeInterval = 0.04
    @ObservationIgnored var prewarmWork: DispatchWorkItem?

    /// The hover's pause before the grow is idle time: a pointer still
    /// resting after `prewarmDelay` gets the card's rows fed and the
    /// grown card measured then, so the grow's own frame only flips the
    /// island's face. Nothing private is read: the calendar, reminders
    /// and who holds the microphone wait for the pin, as before.
    private func armPrewarm(before delay: TimeInterval) {
        prewarmWork?.cancel()
        prewarmWork = nil
        // The *effective* delay, not the setting's raw number: a pointer
        // down from the menu bar gets at least 300 ms either way, which
        // is idle time the prewarm may as well spend.
        guard delay > Self.prewarmDelay * 1.5 else { return }
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.prewarmWork = nil
                guard self.hoverHeld else { return }
                self.prewarmCard()
            }
        }
        prewarmWork = work
        hoverTimer(Self.prewarmDelay, work)
    }

    /// Feed the card and measure it grown, ahead of the grow. Internal
    /// so the perf harness and the tests can run it without a pointer.
    func prewarmCard() {
        guard isDrawingIsland, !islandExpanded, let island,
              activeCapsule == nil, activeOverlay == nil else { return }
        feedCard()
        island.prewarmExpandedCard(width: expandedCardWidth)
    }

    /// The leave debounce a hover-grown card folds on — shared by the
    /// hover's exit and the pull's let-go.
    func scheduleCollapseCheck() {
        guard collapseWork == nil else { return }
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.collapseTimerFired() }
        }
        collapseWork = work
        hoverTimer(Self.collapseDelay, work)
    }

    /// The leave timer's landing: only folds while the cursor stayed
    /// away — a re-hover cancels the work before it fires, a pull owns
    /// the card it is holding, and a card the band click deliberately
    /// grew is its master's to let go.
    func collapseTimerFired() {
        collapseWork = nil
        // A popover hanging from the card (the Custom timer's entry, a
        // stack's grid, the new-reminder field) is the pointer's
        // destination, not a leave: the card holds until it closes.
        guard !hoverHeld, !pullActive, !pointerOnBand(),
              !cardModel.popoverHold.isHeld else { return }
        // A pointer that strayed a few points off the card's edge (a
        // hand overshooting a button, cutting a corner) has not left:
        // look again shortly instead of folding under it.
        if islandExpanded, !expandHeld, let card = desiredFrame,
           NotchHoverBand.holds(pointer: pointerLocation(), card: card) {
            scheduleCollapseCheck()
            return
        }
        if islandExpanded && !expandHeld { collapseIsland() }
    }

    /// A popover opened on or closed off the card. Opening needs nothing
    /// (a leave check that comes due meanwhile sees the hold and waits);
    /// closing re-runs the leave check for a hover-grown card the pointer
    /// is no longer over, so it folds as it would have.
    private func cardPopoverHoldChanged(_ held: Bool) {
        guard !held, islandExpanded, !expandHeld, !hoverHeld, !pullActive else { return }
        scheduleCollapseCheck()
    }

    /// A click or swipe on the band while our island is up: the island
    /// grows, deliberately — it stays until an outside click, a
    /// swipe-down or Esc lets it go. Mid-news the click is remembered
    /// and lands when the capsule steps down; anything that holds the
    /// island longer steps aside for it instead.
    func expandFromBand() {
        // Fold's overlay owns the screen: a band press through it must
        // not grow a card the user cannot see — it would still be open
        // when the fold lets go.
        guard isDrawingIsland, !foldEngaged else { return }
        // Key feedback is a beat, not a face worth waiting on.
        if activeOverlay != nil { endOverlay(settle: false) }
        if let capsule = activeCapsule {
            // News holds the click for its short beat, then the card
            // lands. Whatever holds the island longer yields to a
            // deliberate grow instead: a latched ask (the card carries
            // it with its verbs), a due timer's eight seconds, a
            // meeting's thirty. Waiting those out read as a click that
            // did nothing, then a card popping open unasked. The fold
            // brings the capsule back while it is still fresh.
            if let life = capsule.kind.life, life <= AlcoveCapsuleQueue.life || capsule.kind == .failed {
                bandExpandPending = true
                return
            }
            shelvedCapsule = (capsule, capsuleClock())
            activeCapsule = nil
            capsuleWork?.cancel()
            capsuleWork = nil
        }
        expand(held: true)
    }

    /// The band's dismiss paths — an outside click or a swipe up —
    /// fold the grown card whatever grew it.
    func collapseFromBand() {
        bandExpandPending = false
        collapseIsland()
    }

    /// A file or link dragged onto the island — NotchNook's shelf
    /// summon: the card grows held so the tray strip is there to take
    /// the drop. `shelfSummoned` remembers it was the drag that grew
    /// it, so an abandoned drag can fold the card it opened without
    /// unpinning one the user pinned themselves.
    private(set) var shelfSummoned = false
    /// Whether the summon itself parked a grow in `bandExpandPending`
    /// (a capsule was showing). An abandoned drag retracts exactly
    /// that ask — a pending grow a band click earned before the drag
    /// ever started is the user's, and survives it.
    private var shelfExpandPending = false

    func shelfSummon() {
        // A drag grows the card on Now: the session rows are drop
        // targets there (let go on an agent to hand it the file), and a
        // drop anywhere else lands in the tray and turns to the shelf.
        // The rows and the card are AppKit destinations of their own
        // (SwiftUI's `onDrop` views), so a drop on one never reaches
        // the hosting view; `shelfDragLeftIsland` keeps the card up
        // while the drag crosses onto them.
        guard !islandExpanded else { return }
        shelfSummoned = true
        let pendingWasClaimed = bandExpandPending
        expandFromBand()
        if bandExpandPending, !pendingWasClaimed { shelfExpandPending = true }
    }

    /// The drag left without a drop — fold the card only if the
    /// summon opened it; a card the user pinned stays pinned. A
    /// summon whose grow is still parked behind a showing capsule
    /// retracts it too: the drag is gone, so `settleToRest` must not
    /// pop the card open uninvited when the capsule steps down.
    func shelfDragAbandoned() {
        shelfSummonExpiry?.cancel()
        shelfSummonExpiry = nil
        shelfDragLeaveWork?.cancel()
        shelfDragLeaveWork = nil
        shelfDragOverIsland = false
        guard shelfSummoned else { return }
        shelfSummoned = false
        if shelfExpandPending {
            shelfExpandPending = false
            bandExpandPending = false
        }
        collapseIsland()
    }

    /// The drop landed — the card stays up (the tray just took a
    /// delivery); the flag alone clears. A grow still parked behind a
    /// capsule is the drop's own now — it stays armed and lands.
    func shelfDragLanded() {
        shelfSummonExpiry?.cancel()
        shelfSummonExpiry = nil
        shelfDragLeaveWork?.cancel()
        shelfDragLeaveWork = nil
        shelfDragOverIsland = false
        shelfSummoned = false
        shelfExpandPending = false
    }

    /// The drag is over the hosting view itself — the notch strip, or
    /// any part of the island the card's own targets do not cover.
    @ObservationIgnored var shelfDragOverIsland = false
    /// The beat before a drag that left every target folds the card.
    @ObservationIgnored var shelfDragLeaveWork: DispatchWorkItem?
    /// Long enough for the target the drag crossed onto to say so —
    /// the hosting view hears the exit first — and short enough that a
    /// drag carried away still folds the card at once.
    static let shelfDragLeaveGrace: TimeInterval = 0.3

    /// The hosting view heard the drag leave. AppKit says that too when
    /// the drag only crossed onto one of the card's own drop targets (a
    /// session row, the tray catch-all), which are destinations of their
    /// own; folding then pulled the card out from under a drag heading
    /// for an agent. The fold waits a beat and lands only if nothing in
    /// the island has the drag by then.
    func shelfDragLeftIsland() {
        shelfDragOverIsland = false
        shelfDragMoved()
    }

    /// Whether a leave fold is waiting out its grace. Tests read it
    /// instead of sleeping past the grace: "the card stays up" is then a
    /// fact about the queue, not a hope about the clock.
    var shelfDragLeavePending: Bool { shelfDragLeaveWork != nil }

    /// Runs a waiting leave fold now, exactly as its grace ending would,
    /// and drops the queued copy. Tests crank it by hand so no claim
    /// races a main queue a parallel suite has backed up.
    func fireShelfDragLeave() {
        guard let work = shelfDragLeaveWork else { return }
        work.perform()
        work.cancel()
    }

    /// The drag moved between the island and the card's targets
    /// (`NotchCardModel.dropHover`).
    func shelfDragMoved() {
        shelfDragLeaveWork?.cancel()
        shelfDragLeaveWork = nil
        if !cardModel.dropHover.isEmpty {
            // A real drag over the card backs a shake summon now; its
            // fold timer stands down, the same as at the notch.
            shelfSummonExpiry?.cancel()
            shelfSummonExpiry = nil
            return
        }
        guard shelfSummoned, !shelfDragOverIsland else { return }
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.shelfDragLeaveWork = nil
                guard !self.shelfDragOverIsland, self.cardModel.dropHover.isEmpty else { return }
                self.shelfDragAbandoned()
            }
        }
        shelfDragLeaveWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.shelfDragLeaveGrace, execute: work)
    }

    /// The drop after the summon — file URLs straight in, web links
    /// materialised as `.webloc`s first so the entry stays a file. With
    /// the shelf switched off the island takes nothing; only a session
    /// row still takes a file.
    func shelfDrop(_ urls: [URL]) {
        shelfSummonExpiry?.cancel()
        shelfSummonExpiry = nil
        guard settings.shelfEnabled else { return }
        cardModel.tray.add(ShelfTrayDrop.trayURLs(from: urls))
        // Show where it landed.
        cardModel.show(.shelf)
    }

    // MARK: - Shake to summon

    /// Told when the shelf is switched on or off — the app delegate hides
    /// the Dock's Send to Shelf while the shelf takes no files. The first
    /// reconcile runs in `init`, before anyone listens, so wiring this
    /// hears the switch as it stands right away: a shelf that launches
    /// off never leaves Send to Shelf on the Dock.
    @ObservationIgnored var onShelfSwitch: (@MainActor (Bool) -> Void)? {
        didSet {
            shelfSwitchSent = settings.shelfEnabled
            onShelfSwitch?(settings.shelfEnabled)
        }
    }
    /// The last switch `onShelfSwitch` heard, so a reconcile that moved
    /// nothing says nothing.
    @ObservationIgnored private var shelfSwitchSent: Bool?

    /// The shake recognizer's feeds — global drag/up monitors, alive
    /// only while the island is up and the setting allows. A shake
    /// during any left-button drag pulls the card open as a drop
    /// target; nothing here inspects what is being dragged.
    @ObservationIgnored var shakeDragMonitor: Any?
    @ObservationIgnored var shakeUpMonitor: Any?
    @ObservationIgnored var shakeSamples: [ShelfShakeDetector.Sample] = []
    /// How the shake's monitors are made and let go — NSEvent's global
    /// pair; a test hands in a counter so no suite watches real drags.
    @ObservationIgnored var installShakeMonitor: (NSEvent.EventTypeMask, @escaping (NSEvent) -> Void) -> Any? = {
        NSEvent.addGlobalMonitorForEvents(matching: $0, handler: $1)
    }
    @ObservationIgnored var removeShakeMonitor: (Any) -> Void = { NSEvent.removeMonitor($0) }
    /// The shelf apps that own the same shake, running now
    /// (`UtilityRivals`, `.shelfGesture`); a test hands in its own list.
    /// Asked through `shelfRivalsNow`, once per launch or quit.
    var shelfRivalsRunning: @MainActor () -> [UtilityRivals.Rival] {
        get { shelfRivalsReader }
        set {
            shelfRivalsReader = newValue
            shelfRivalsMemo = nil
        }
    }
    @ObservationIgnored private var shelfRivalsReader: @MainActor () -> [UtilityRivals.Rival] = {
        UtilityRivals.running(for: .shelfGesture)
    }
    /// The last rivals answer and the `workspaceVersion` it was read at.
    @ObservationIgnored var shelfRivalsMemo: (version: Int, rivals: [UtilityRivals.Rival])?
    /// The app in front while the pointer shakes — the exclusion list's
    /// read.
    @ObservationIgnored var shakeFrontmostApp: @MainActor () -> String? = {
        NSWorkspace.shared.frontmostApplication?.bundleIdentifier
    }
    /// The fold-back timer after a shake-summon — a card nobody
    /// dropped on folds itself rather than standing open forever.
    @ObservationIgnored var shelfSummonExpiry: DispatchWorkItem?

    /// Grow the island into the card — `held` is the band click's
    /// deliberate pin, surviving pointer-leave; a hover's expand
    /// answers to the leave debounce alone.
    func expand(held: Bool) {
        guard isDrawingIsland, !foldEngaged else { return }
        if held { expandHeld = true }
        guard !islandExpanded else { return }
        // A click on the swollen notch (or a swipe) does not wait out the
        // dwell the hover had armed: the card opens now, and the pending
        // open and swell-release have nothing left to do.
        expandWork?.cancel()
        expandWork = nil
        peekReleaseWork?.cancel()
        peekReleaseWork = nil
        // A capsule promoted into its show-gap can never draw over the
        // card — `showCurrentCapsule` guards on expanded — so its gap
        // timer must not keep running: it would fire into the early
        // return and leave `current` parked forever, wedging every
        // later offer behind it. Shelve it instead; `collapseIsland`
        // re-shows it while it is still fresh.
        if activeCapsule == nil, let promoted = capsuleQueue.current,
           shelvedCapsule?.notice != promoted {
            shelvedCapsule = (promoted, capsuleClock())
            capsuleWork?.cancel()
            capsuleWork = nil
        }
        expandedHeightHold = nil
        islandExpanded = true
        cardPresentationGeneration &+= 1
        syncAudioTap()
        // Alcove's felt edge: the grow lands with a soft trackpad tap.
        feel(.open)
        feedCard()
        cardModel.pinned = true
        syncCardKeyMonitors()
        // The shape leads and the content follows it: the card's rows
        // read the frame's own travel (`NotchReveal`). Reduce Motion and
        // an unseen window have no travel, so the card is simply there.
        let animated = island?.isVisible == true && !reduceMotion()
        stage.noteFace(expanded: true, settled: !animated)
        if !reframe(.expanded, animated: animated) {
            stage.noteFace(expanded: true, settled: true)
        }
    }

    /// Fold the grown card back — every dismiss path lands here. The
    /// held cursor goes with it: a collapse is a "let it go", so a
    /// pointer still sitting on the island (Esc, the close button, a
    /// swipe) must not re-grow the card the next time a capsule
    /// settles and re-reads the hover.
    func collapseIsland() {
        guard islandExpanded else { return }
        cardPresentationGeneration &+= 1
        defer { if island?.isAnimating != true { cardModel.pinned = false } }
        islandExpanded = false
        island?.discardCardPrewarm()
        releaseShelfKeyboard()
        expandedHeightHold = nil
        // A quiet stretch that ended under the card says its summary as
        // the card folds — behind a capsule the fold brings back, if any.
        defer { noteQuietChange() }
        expandHeld = false
        hoverHeld = false
        peekWork?.cancel()
        peekWork = nil
        islandHoverPeek = false
        stage.noteFace(expanded: false, settled: island?.isVisible != true || reduceMotion())
        syncCardKeyMonitors()
        syncAudioTap()
        // A capsule the grow shelved is still news while it is fresh —
        // the card outranked it; the user did not dismiss it. A stale
        // or orphaned `current` gets cancelled instead, so the slot can
        // never outlive the card that hid it.
        let shelved = shelvedCapsule
        shelvedCapsule = nil
        if let current = capsuleQueue.current {
            // A capsule is fresh for its own kind's life (news for its
            // beat, a timer or a meeting for theirs); a latched ask for
            // as long as it is still open.
            if let shelved, current == shelved.notice,
               current.kind.life == nil
                ? askHolds(current)
                : capsuleClock().timeIntervalSince(shelved.at) < (current.kind.life ?? AlcoveCapsuleQueue.life) {
                showCurrentCapsule()
                return
            }
            capsuleQueue.cancel(at: capsuleClock())
        }
        if !reframe(currentFace, animated: !reduceMotion()) {
            stage.noteFace(expanded: false, settled: true)
        }
    }

    /// Esc dismisses the ordinary card. Explicit keyboard mode handles
    /// its own Esc to return focus first. The local monitor
    /// takes only an Esc that belongs to the island's own window or to no
    /// window: Esc in a Settings sheet or a text field is that window's.
    func syncCardKeyMonitors() {
        cardEscape?.stop()
        cardEscape = nil
        guard cardKeysLive?() ?? runtimeEnabled, islandExpanded,
              !shelfKeyboardEngaged, !menuPopupShown else { return }
        let watch = CardEscapeWatch(
            source: cardKeySource,
            ownWindows: { [weak self] in [self?.island] },
            onEscape: { [weak self] in self?.collapseIsland() })
        cardEscape = watch
        watch.start()
    }

    /// The window's report on every tick of a face change: how far the
    /// shape has travelled between the resting island and the grown card.
    /// The content reads it (`NotchReveal`); nothing else keeps time.
    func noteOpenness(_ openness: CGFloat, dt: TimeInterval = 0) {
        stage.setOpenness(openness, expanded: islandExpanded, dt: dt)
    }

    /// Whether a notice or an ask is the face right now.
    private var noticeIsUp: Bool { activeOverlay != nil || activeCapsule != nil }

    /// A tick of the window's move: the notice's clock keeps its time.
    func noteTick(_ dt: TimeInterval) {
        stage.tickNotice(dt: dt, shown: noticeIsUp)
    }

    /// A face change is over, however it ended (landed, snapped,
    /// cancelled, parked): the card is simply there or simply gone, so
    /// it can never rest half-revealed.
    func noteMorphEnded() {
        if !islandExpanded { cardModel.pinned = false }
        stage.settleNotice(shown: noticeIsUp)
        stage.noteFace(expanded: islandExpanded, settled: true)
    }

    /// Refill the card's rows from the live state — the same facts the
    /// glass card's presenter would hand it.
    private func feedCard() {
        let summary = islandSummary
        if let focus = cardFocus() { cardModel.adoptFocus(focus, rows: summary.rows) }
        var rows = NotchCardModel.rowsForCard(summary.rows, focusSession: cardModel.focus.focusSession)
        // The Try it ask rides above the real rows, in the same card, and
        // is nowhere else: not in the summary the capsule and the count read.
        if let demo = DemoAskStore.shared.current(at: Date()) {
            rows.insert(NotchIslandRow(id: DemoAsk.sessionID, label: DemoAsk.label, provider: "jrbar-demo",
                                       activity: .waiting, ask: demo), at: 0)
        }
        cardModel.rows = rows
        let homes = sessionHomes(summary)
        if cardModel.tray.sessionHomes != homes { cardModel.tray.sessionHomes = homes }
        cardModel.workingCount = summary.working
        cardModel.meters = settings.showUsage ? UsageCenterStore.notchMeters(core: core, now: Date()) : []
    }

    /// Where each live local session works — the shelf gathers its files
    /// under its name.
    private func sessionHomes(_ summary: NotchIslandSummary) -> [ShelfTrayModel.SessionHome] {
        summary.rows.compactMap { row -> ShelfTrayModel.SessionHome? in
            guard !CoreSession.isRemoteID(row.id),
                  let cwd = core.state?.session(withID: row.id)?.cwd, !cwd.isEmpty else { return nil }
            return ShelfTrayModel.SessionHome(id: row.id, label: row.label, root: cwd)
        }
    }

    /// Hover on the island grows it — the full card, its Open and
    /// transport live. While the space hides the menu bar (a fullscreen
    /// app is frontmost) the pointer at the top edge is reaching for a
    /// bar that is not there, not for us — the grow stays down; the
    /// wink still answers, it is only a tell.
    func applyHover() {
        guard hoverHeld, settings.expandOnHover, activeCapsule == nil, activeOverlay == nil,
              !menuBarHidden() else { return }
        expand(held: false)
    }

    /// The face the window should wear right now — key feedback
    /// outranks a capsule, a capsule outranks the card, the card
    /// outranks idle. An ask capsule wears the ask face.
    var currentFace: NotchIslandFace {
        if activeOverlay != nil { return .notice }
        if let capsule = activeCapsule { return capsule.kind.hasVerbs ? .ask : .notice }
        return islandExpanded ? .expanded : .idle
    }

    /// Resize the window to `face`'s frame — the island morphs in place;
    /// there is never a second panel. A request already in flight is not
    /// re-issued (the window's frame spring retargets rather than
    /// restart, but a no-change ask is still no ask). A nudge too small
    /// to see (a session row's label settling by a point) applies
    /// without animation — animating a sub-2 pt delta reads as jitter.
    /// A morph landing mid-pull owns the frame: the pull lets go
    /// without a verdict rather than fight the spring. `measured` is
    /// `face`'s frame when the caller already took it.
    @discardableResult
    func reframe(_ face: NotchIslandFace, measured: NSRect? = nil, animated: Bool) -> Bool {
        guard let frame = measured ?? islandFrame(face: face) else { return false }
        guard frame != desiredFrame else { return false }
        if pullActive {
            pullActive = false
            island?.cancelPull()
        }
        var animated = animated
        if let last = desiredFrame,
           abs(last.height - frame.height) < 2, abs(last.width - frame.width) < 2 {
            animated = false
        }
        // A change between the card and any other face is the morph the
        // content follows; the two heights it runs between are the
        // resting face's and the card's.
        if face == .expanded {
            openHeight = frame.height
            openWidth = frame.width
            stage.cardHeight = frame.height
            stage.cardWidth = frame.width
        } else {
            restHeight = frame.height
            restWidth = frame.width
        }
        // A notice or an ask drops out of the resting island: its content
        // follows the shape between the two.
        switch face {
        case .idle:
            idleHeight = frame.height
            idleWidth = frame.width
        case .notice, .ask:
            stage.noticeMorph = NotchMorph(rest: idleHeight ?? notchDepth, open: frame.height,
                                           restWidth: idleWidth ?? notchSlotWidth, openWidth: frame.width)
        case .expanded:
            break
        }
        // A new move from rest starts the notice's content where the last
        // face left it: there, or not. A move already in flight keeps the
        // clock it has, so a reversal bends and does not jump.
        if island?.isAnimating != true {
            stage.settleNotice(shown: lastFace == .notice || lastFace == .ask)
        }
        var flip: NotchMorph?
        if (face == .expanded) != (lastFace == .expanded) {
            flip = NotchMorph(rest: restHeight ?? notchDepth, open: openHeight ?? frame.height,
                              restWidth: restWidth, openWidth: openWidth)
        }
        lastFace = face
        desiredFrame = frame
        island?.applyFrame(frame, animated: animated, flip: flip)
        return true
    }

    /// The last face `reframe` aimed at, and the heights of the resting
    /// face and the card — the ends of the morph between them.
    @ObservationIgnored private var lastFace: NotchIslandFace = .idle
    @ObservationIgnored private var restHeight: CGFloat?
    @ObservationIgnored private var openHeight: CGFloat?
    @ObservationIgnored private var restWidth: CGFloat?
    @ObservationIgnored private var idleHeight: CGFloat?
    @ObservationIgnored private var idleWidth: CGFloat?
    @ObservationIgnored private var openWidth: CGFloat?

    func reframeCurrent(animated: Bool) {
        reframe(currentFace, animated: animated)
    }

    /// The open card's content height: as it was measured, and as the card
    /// is sized now.
    private struct ExpandedHeight {
        var page: NotchCardModel.Page
        var width, measured, height: CGFloat
    }
    @ObservationIgnored private var expandedHeightHold: ExpandedHeight?
    @ObservationIgnored private var cardFitWork: DispatchWorkItem?
    /// A test's own card height, for a toy with no window to measure in.
    @ObservationIgnored var cardProbe: (() -> CGFloat)?
    /// How long the card's content stands still before the card fits it, so
    /// rows that come and go in passing never move its edge.
    static let cardFitDelay: TimeInterval = 0.4

    // Live rows scroll inside the open card instead of moving its edge down.
    // A deliberate page turn or display-width change gets a new measurement.
    func expandedContentHeight(width: CGFloat, measure: () -> CGFloat) -> CGFloat {
        if let held = expandedHeightHold, held.page == cardModel.page, held.width == width {
            return held.height
        }
        let height = measure()
        if islandExpanded {
            expandedHeightHold = ExpandedHeight(page: cardModel.page, width: width, measured: height, height: height)
        }
        return height
    }

    /// The open card turned its page, or a row it was measured without has
    /// loaded: it takes the height it needs now.
    private func remeasureOpenCard() {
        guard islandExpanded else { return }
        cardFitWork?.cancel()
        expandedHeightHold = nil
        reframe(.expanded, animated: island?.isVisible == true && !reduceMotion())
    }

    /// The open card's content, as drawn, is `height` tall now. The card
    /// closes up under an ask that was answered or music that stopped, and
    /// makes room again up to what it opened with. The Shelf's rows are the
    /// person's own doing, so that page also grows.
    func cardContentChanged(to height: CGFloat) {
        cardFitWork?.cancel()
        guard islandExpanded, height > 0 else { return }
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self, self.islandExpanded, var held = self.expandedHeightHold else { return }
                held.height = held.page == .shelf ? height : min(height, held.measured)
                self.expandedHeightHold = held
                self.reframe(.expanded, animated: self.island?.isVisible == true && !self.reduceMotion())
            }
        }
        cardFitWork = work
        hoverTimer(Self.cardFitDelay, work)
    }

    /// The island's frame for a face: centred on the notch slot, top
    /// edge pinned to the screen's top (or floating a few points under
    /// it on a notch-less screen).
    func islandFrame(face: NotchIslandFace) -> NSRect? {
        _ = displayVersion
        guard let screen = ScreenBarGeometry.preferredScreen() else { return nil }
        let slot = ScreenBarGeometry.islandSlot(on: screen)
        let depth = ScreenBarGeometry.islandDepth(of: screen)
        let centerX = slot?.centerX ?? screen.frame.midX
        let size: CGSize
        switch face {
        case .notice:
            size = noticeFaceSize(on: screen)
        case .ask:
            size = askFaceSize(on: screen)
                ?? noticeFaceSize(on: screen)
        case .expanded:
            let width = NotchIslandLayout.expandedWidth(slotWidth: slot?.width ?? 0)
            let content = expandedContentHeight(width: width) {
                cardProbe?() ?? island?.expandedCardHeight(width: width) ?? 0
            }
            size = CGSize(width: width,
                          height: cardTopPad + content)
        case .idle:
            // Notched: each shoulder carries its own content, the slot
            // stays the notch. Notch-less: the floating pill wraps the
            // row.
            let summary = idleSummary
            let layout = idleLayout(for: summary)
            var idle = depth > 0
                ? NotchIslandLayout.idleSize(
                    slotWidth: slot?.width ?? 0, notchDepth: depth,
                    leftShoulder: layout.windowShoulder, rightShoulder: layout.windowShoulder)
                : NotchIslandLayout.floatingSize(
                    contentWidth: NotchIsland.idleContentWidth(
                        summary, media: idleMedia,
                        sensors: sensorIndicatorsEnabled ? sensorState : NotchSensorState()))
            if islandHoverPeek && !settings.expandOnHover {
                // The wink's frame half — a few points of grow under
                // the pointer, symmetric on a drawn face, straight
                // down on the bare housing, never the card.
                idle = NotchIslandLayout.peekAdjusted(idle, bare: layout.bare)
            }
            size = idle
        }
        let placed = NotchIslandLayout.frame(
            screenFrame: screen.frame, centerX: centerX, size: size,
            topInset: slot == nil ? NotchIslandLayout.floatingTopInset : 0)
        // On whole device pixels, and never short of the hardware.
        return NotchIslandLayout.settled(placed, scale: screen.backingScaleFactor,
                                         over: ScreenBarGeometry.notchHardware(of: screen).rect)
    }

    /// The media the idle capsule draws — nil when the user switched
    /// Now Playing off, so the strip and its width vanish together.
    private var idleMedia: AlcoveMedia? {
        settings.mediaEnabled ? islandMedia : nil
    }

    /// One place that reads the settings and makes the panel match:
    /// ordered in and framed while the island is ours, enabled and shown;
    /// fully ordered out otherwise — a parked island runs no timers.
    private func reconcile() {
        reconcileCount += 1
        // What this pass leaves behind is what the next doc is measured
        // against — taken at the end, after the pass moved what it moves.
        defer { reconciledInputs = settings.enabled ? reconcileInputs : nil }
        guard runtimeEnabled else { return }
        if settings.enabled { installObservers() } else { removeObservers() }
        cardModel.timers.setEnabled(settings.enabled && settings.shelfEnabled)
        if shelfKeyboardEngaged, !settings.shelfEnabled || currentFace != .expanded {
            releaseShelfKeyboard()
        }
        publishRenderer()
        // The shelf's switch reaches the surfaces that offer to shelve a
        // file outside the card (the Dock's Send to Shelf).
        if shelfSwitchSent != settings.shelfEnabled {
            shelfSwitchSent = settings.shelfEnabled
            onShelfSwitch?(settings.shelfEnabled)
        }
        // The media-key tap's lifetime rides the same gates — a flip
        // must install or drop the tap now, not at the next press.
        onMediaGateChanged()
        // The simulate-notch flag every band-hanging surface reads.
        ScreenBarGeometry.simulatedNotch = settings.simulateNotch
        // The Display pick the island and the Screen Bar share.
        ScreenBarGeometry.applyDisplayPick(settings.notchDisplay)
        // Sessions, usage or the focus may have moved while the card is
        // grown — refill before the frame re-measures its height.
        if islandExpanded { feedCard() }
        // A latched ask answered anywhere else steps down on the
        // document that says so.
        noteAskState()
        // A quiet stretch ending replays what it held.
        noteQuietChange()
        // The lyrics switch: off clears the line at once, on picks the
        // playing track back up (a key compare when nothing moved).
        cardModel.utility.lyrics.note(media: cardModel.utility.media)
        // The mirror toggle while the card is already pinned — the
        // pin's own sync only runs on the edge. The lens stays shut
        // unless this open summoned it.
        cardModel.mirror.sync(enabled: cardModel.pinned && settings.mirror && cardModel.mirrorSummoned)
        let s = settings
        // The frame the guard measures is the one `reframe` would measure
        // again — for the grown card, a second layout of the height
        // probe. Reused whenever the window already existed to measure it.
        let measuredWithWindow = island != nil
        guard s.enabled, s.provider == .jrbar, s.islandEnabled else {
            parkIsland()
            discardIsland()
            return
        }
        guard let frame = islandFrame(face: currentFace) else {
            parkIsland()
            return
        }
        if island == nil {
            island = NotchIslandWindow(toy: self)
            if let island { lifecycleHandles.track(window: island) }
        }
        // Content-driven size changes — a dot arriving, the media strip
        // coming or going, the grown card's rows refilling — ease like
        // any face morph: `reframe` keeps the no-change guard and the
        // sub-2 pt nudge rule, and a raw `setFrame` here would snap an
        // in-flight morph the doc churn used to kill. `applyFrame`
        // itself snaps while the window is ordered out, so a first
        // show still lands unanimated.
        reframe(currentFace, measured: measuredWithWindow ? frame : nil,
                animated: !reduceMotion())
        if island?.isVisible != true {
            WindowPresenter.automatic.order(island)
        }
        islandVisible = true
        publishSurface()
        syncMediaMonitor()
        syncPowerMonitor()
        syncSensorMonitor()
        syncAudioTap()
        syncShakeMonitor()
        syncMeetingWatch()
    }

    /// The glass card's presenter reads the same `notchSurface` answer
    /// through `NotchCardPresenter.publishedSurface` — pushed here on
    /// every reconcile so a settings flip that never moves the island
    /// (the utility off, a provider swap while parked) still reaches it.
    private func publishSurface() {
        NotchCardPresenter.publishedSurface = notchSurface
    }

    /// Keeps the island window for the next open and stops its sources while hidden.
    private func parkIsland() {
        cardPresentationGeneration &+= 1
        islandExpanded = false
        island?.discardCardPrewarm()
        releaseShelfKeyboard()
        expandedHeightHold = nil
        expandHeld = false
        bandExpandPending = false
        cardModel.pinned = false
        syncCardKeyMonitors()
        hoverHeld = false
        islandHoverPeek = false
        pullActive = false
        island?.cancelPull()
        island?.cancelSpring()
        expandWork?.cancel()
        expandWork = nil
        prewarmWork?.cancel()
        prewarmWork = nil
        peekWork?.cancel()
        peekWork = nil
        peekReleaseWork?.cancel()
        peekReleaseWork = nil
        // A parked island forgets it was shake-summoned — the pending
        // fold must not fire into a hidden window.
        shelfSummoned = false
        shelfExpandPending = false
        shelfSummonExpiry?.cancel()
        shelfSummonExpiry = nil
        shelfDragLeaveWork?.cancel()
        shelfDragLeaveWork = nil
        shelfDragOverIsland = false
        activeCapsule = nil
        shelvedCapsule = nil
        capsuleWork?.cancel()
        capsuleWork = nil
        collapseWork?.cancel()
        collapseWork = nil
        activeOverlay = nil
        overlayWork?.cancel()
        overlayWork = nil
        askTrack.removeAll()
        capsuleQueue.clear()
        headsUpMeetings.removeAll()
        desiredFrame = nil
        lastFace = .idle
        stage.noticeMorph = nil
        idleHeight = nil
        idleWidth = nil
        stage.noteFace(expanded: false, settled: true)
        islandVisible = false
        publishSurface()
        island?.orderOut(nil)
        syncMediaMonitor()
        syncPowerMonitor()
        syncSensorMonitor()
        syncAudioTap()
        syncShakeMonitor()
        syncMeetingWatch()
    }

    /// Ends every owned runtime source and releases the island. The
    /// hosting view retains this toy through its root view, so dropping
    /// the window here is what breaks that cycle when `ToysStore` dies.
    func shutdown() {
        runtimeEnabled = false
        watchesRoster = false
        parkIsland()
        audioTap.stop()
        let workspace = NSWorkspace.shared.notificationCenter
        for observer in observers {
            workspace.removeObserver(observer)
            NotificationCenter.default.removeObserver(observer)
        }
        observers.removeAll()
        discardIsland()
    }

    private func discardIsland() {
        island?.close()
        island = nil
    }

    // MARK: Event capsules

    /// `EventCoordinator.apply` hands every daemon event here, next to
    /// the confetti call. `AlcoveEventPolicy` decides whether it earns a
    /// capsule; the queue's cooldown keeps a burst of asks from strobing
    /// the notch. While the card is grown the event is already visible
    /// in its rows — a capsule over it would only blink — so a grown
    /// island eats them quietly. `ask_resolved` is never a capsule, but
    /// it always closes one: an ask answered anywhere steps its capsule
    /// down, whatever face is up.
    func noteEvent(_ event: CoreEvent) {
        if event.kind == "ask_resolved", let session = event.session {
            resolveAsk(session: session, request: event.request)
            return
        }
        let s = settings
        guard s.enabled, s.provider == .jrbar, s.islandEnabled,
              s.capsuleNotifications, islandVisible, !islandExpanded else { return }
        let session = event.session.flatMap { core.state?.session(withID: $0) }
        guard let notice = AlcoveEventPolicy.notice(for: event, session: session,
                                                    kinds: s.capsuleKinds) else { return }
        offer(notice)
    }

    /// A battery transition the power monitor saw — `AlcovePower.notice`
    /// shapes it; the same queue and gate as daemon events. An ear that
    /// speaks for power keeps the island quiet about plugs and charge
    /// states — but not about the one thing the ear can't know: the
    /// battery running low while agents work on it.
    private func notePowerTransition(from old: AlcovePowerState, to new: AlcovePowerState) {
        let s = settings
        guard s.enabled, s.provider == .jrbar, s.islandEnabled,
              s.capsuleNotifications, islandVisible, !islandExpanded else { return }
        if let low = AlcovePower.lowBatteryNotice(from: old, to: new,
                                                  working: islandSummary.working,
                                                  id: UUID().uuidString) {
            offer(low)
            return
        }
        guard !earNoticesLive,
              let notice = AlcovePower.notice(from: old, to: new,
                                              id: UUID().uuidString,
                                              kinds: s.capsuleKinds) else { return }
        offer(notice)
    }

    /// Every capsule enters through here — daemon event or synthesized —
    /// so the cooldown and the single pending slot police them equally.
    /// The queue itself is newest-wins (`AlcoveCapsuleQueue`); the
    /// waiting slot's priority is policed here at the door: a
    /// lower-priority offer never displaces a capsule already queued —
    /// an arriving power blip does not push a waiting ask aside, it
    /// simply never enters (and so never spends its key's cooldown).
    /// Internal so tests can drive the queue straight — `noteEvent` and
    /// the power path both land here. Key feedback never queues: it goes
    /// to the overlay (`presentSystemNotice`).
    ///
    /// True when the island has the notice — shown, due after the gap,
    /// waiting its turn, or held for a quiet stretch's summary. False
    /// when it will never say it: turned away at the door by a waiting
    /// capsule that outranks it, or a repeat inside the cooldown. The
    /// agents' news can let that go (the card's rows still tell it);
    /// the Mac's announcements take the pill instead.
    @discardableResult
    func offer(_ notice: AlcoveNotice) -> Bool {
        if notice.kind.isFeedback {
            return presentFeedback(notice)
        }
        if notice.kind == .ask, core.focus?.holdsAsks == true { return false }
        // A quiet stretch holds good news back for one summary later;
        // asks and failures are not held.
        if settings.holdNewsWhileQuiet, quietContext != nil, capsuleQueue.hold(notice) { return true }
        if let pending = capsuleQueue.pending,
           notice.kind.queueRank > pending.kind.queueRank { return false }
        if notice.kind == .ask { askTrack[notice.id] = (Date(), false) }
        switch capsuleQueue.offer(notice, at: capsuleClock()) {
        case .now: showCurrentCapsule()
        case .after(let delay): scheduleCapsuleShow(after: delay)
        case .queued: break
        case .suppressed: return false
        }
        return true
    }

    /// Draw `capsuleQueue.current` as the island's face and arm its life
    /// timer. A grown island already tells the event's story in its
    /// rows — a capsule queued before the grow simply does not draw. An
    /// ask whose question has already gone (answered while it waited
    /// its turn) steps straight down instead of asking again.
    func showCurrentCapsule() {
        guard let current = capsuleQueue.current, islandVisible, !islandExpanded else { return }
        if let expires = current.expiresAt, capsuleClock().timeIntervalSince1970 >= expires {
            finishCapsule()
            return
        }
        if current.kind == .ask, !askHolds(current) {
            finishCapsule()
            return
        }
        activeCapsule = current
        reframe(currentFace, animated: !reduceMotion())
        armCapsuleLife()
        if let text = spokenText(for: current) { speak(text) }
    }

    /// The shown capsule's own life (`AlcoveNoticeKind.life`) before
    /// `finishCapsule` steps it down — the same arm a collapse-restored
    /// capsule gets. A latched ask arms nothing: it holds until it is
    /// answered, opened, swiped away or resolved.
    private func armCapsuleLife() {
        capsuleWork?.cancel()
        capsuleWork = nil
        guard let life = activeCapsule?.remainingLife(at: capsuleClock().timeIntervalSince1970) else { return }
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.finishCapsule() }
        }
        capsuleWork = work
        capsuleTimer(life, work)
    }

    // MARK: Asks

    /// The live ask behind an ask capsule — pinned in `state.asks`
    /// first, the session's own otherwise.
    func liveAsk(for notice: AlcoveNotice) -> CoreAsk? {
        guard let session = notice.session,
              var ask = NotchIsland.liveAsk(session: session, state: core.state) else { return nil }
        if let request = notice.ask?.request, request != ask.request { return nil }
        if ask.session == nil { ask.session = session }
        return ask
    }

    /// What the ask face may offer right now — read live, so a daemon
    /// that learns it can type into the terminal lights the buttons up
    /// without a new capsule.
    func askVerbs(for notice: AlcoveNotice) -> NotchAskVerbs {
        let live = liveAsk(for: notice)
        let canPin = live?.request?.isEmpty == false
        return NotchAskVerbs.resolve(live: canPin || live?.isDecided == true ? live : nil,
                                     session: notice.session)
    }

    /// The question itself — the live summary, else the event's.
    func askSummary(_ notice: AlcoveNotice) -> String {
        let live = liveAsk(for: notice)?.summary
        let text = (live?.isEmpty == false ? live : nil)
            ?? notice.ask?.summary.flatMap { $0.isEmpty ? nil : $0 }
            ?? notice.subtitle
        return text
    }

    /// Whether a latched ask capsule still holds — `NotchIsland
    /// .askStillOpen` over this notice's own bookkeeping. Reading it
    /// marks the ask seen once the state carries it.
    private func askHolds(_ notice: AlcoveNotice) -> Bool {
        let live = liveAsk(for: notice)
        var track = askTrack[notice.id] ?? (Date(), false)
        if live != nil { track.seen = true }
        askTrack[notice.id] = track
        return NotchIsland.askStillOpen(notice, live: live, seenLive: track.seen,
                                        age: Date().timeIntervalSince(track.offered))
    }

    /// The state moved: a shown ask whose question is gone — answered in
    /// the terminal, replaced by a new request, the session ended —
    /// steps down. `reconcile` calls it on every document; internal so
    /// tests can run it without one.
    func noteAskState() {
        let failures = [capsuleQueue.current, capsuleQueue.pending, shelvedCapsule?.notice]
            .compactMap { $0 }.filter { $0.kind == .failed }
        for notice in failures {
            guard let id = notice.session, let session = core.state?.session(withID: id),
                  session.supersedesFailure(at: notice.expiresAt.map { $0 - 5 },
                                            now: capsuleClock().timeIntervalSince1970) else { continue }
            if shelvedCapsule?.notice.id == notice.id { shelvedCapsule = nil }
            if capsuleQueue.resolveFailure(session: id) { finishCapsule() }
        }
        if let capsule = activeCapsule, capsule.kind == .ask, !askHolds(capsule) {
            if let ask = capsule.ask { cardModel.askDesk()?.discardPicks(for: ask) }
            finishCapsule()
        }
        let live = Set([capsuleQueue.current?.id, capsuleQueue.pending?.id,
                        shelvedCapsule?.notice.id].compactMap { $0 })
        askTrack = askTrack.filter { live.contains($0.key) }
    }

    /// An ask was answered — here, in the panel, or in the terminal. A
    /// waiting capsule about it is dropped; the shown one steps down and
    /// whatever waits behind it gets its turn. A capsule the card
    /// shelved goes too, so the fold never replays a settled question.
    func resolveAsk(session: String, request: String?) {
        let shown = capsuleQueue.resolveAsk(session: session, request: request)
        if let shelved = shelvedCapsule, shelved.notice.kind == .ask,
           shelved.notice.session == session,
           request == nil || shelved.notice.ask?.request == nil || shelved.notice.ask?.request == request {
            shelvedCapsule = nil
        }
        guard shown else { return }
        finishCapsule()
    }

    /// Open on the ask face, or a tap on any capsule about a session:
    /// news you tap takes you to the thing. The capsule steps down once
    /// the session is in front — the person acted on it; a refusal
    /// stays on the capsule instead. The returned task is the open in
    /// flight.
    @discardableResult
    func openCapsuleSession() -> Task<Void, Never>? {
        guard let capsule = activeCapsule, let session = capsule.session else { return nil }
        openRequestGeneration &+= 1
        let request = openRequestGeneration
        let task = Task { [weak self] in
            guard let self else { return }
            guard await self.open(session: session, whileCurrent: {
                self.openRequestGeneration == request && self.activeCapsule?.id == capsule.id
            }) else { return }
            self.dismissCapsule()
        }
        openInFlight = task
        return task
    }

    // MARK: Opening

    /// The one way the notch opens a session (`SessionOpener`): the
    /// daemon's raise, and the Dock's window locator when the daemon
    /// cannot find a session still running here. Tests swap it.
    @ObservationIgnored var openSession: @MainActor (_ session: String) async -> String? = { id in
        await SessionOpener.open(id)
    }
    /// The last click's open, still on its way — tests await it.
    @ObservationIgnored var openInFlight: Task<Void, Never>?
    @ObservationIgnored private var openRequestGeneration = 0
    @ObservationIgnored private var cardPresentationGeneration = 0

    /// Open `session`'s own window. True once it is in front; a refusal
    /// is kept on the card model for the row and the ask face to show.
    @discardableResult
    func open(session: String, whileCurrent: @MainActor () -> Bool = { true }) async -> Bool {
        guard !Task.isCancelled, whileCurrent() else { return false }
        let refusal = await openSession(session)
        guard !Task.isCancelled, whileCurrent() else { return false }
        guard let refusal else { return true }
        cardModel.noteOpenRefused(refusal, session: session)
        return false
    }

    /// A row or the header's Open on the grown card: the card folds once
    /// the session is in front; a refusal stays on the card to be read.
    private func openFromCard(_ session: String) {
        openRequestGeneration &+= 1
        let request = openRequestGeneration
        let presentation = cardPresentationGeneration
        openInFlight = Task { [weak self] in
            guard let self else { return }
            guard await self.open(session: session, whileCurrent: {
                self.openRequestGeneration == request && self.cardPresentationGeneration == presentation
            }) else { return }
            self.collapseIsland()
        }
    }

    // MARK: Quiet hold

    /// The quiet stretch the Mac is in, by name — nil when it isn't.
    /// The daemon's `state.focus` is one signal (a macOS Focus synced
    /// in, quiet hours, or a quiet mode picked by hand); the Mac's own
    /// Focus, as `NotchAnnouncements` reads it, is the other — so the
    /// hold works on a Mac whose daemon never syncs the Focus. A Focus
    /// goes by the name the Mac gave it.
    var quietContext: String? {
        if let focus = core.state?.focus,
           let context = AlcoveCapsuleQueue.quietContext(mode: focus.mode, source: focus.source,
                                                         focusName: macFocus) {
            return context
        }
        if let macFocus { return macFocus }
        return settings.meetingAlerts ? meetingWatch.live?.title : nil
    }

    /// The last quiet stretch seen — its end is what replays the hold.
    @ObservationIgnored private var lastQuiet: String?
    /// The Mac's Focus while one is on ("Work"), nil otherwise.
    @ObservationIgnored private(set) var macFocus: String?

    /// The Mac's Focus settled (`NotchAnnouncements.onFocus`): its name
    /// while on, and a Focus ending may end the quiet stretch.
    func noteMacFocus(name: String, on: Bool) {
        macFocus = on ? name : nil
        noteQuietChange()
    }

    /// Losing the source clears its reading without announcing a Focus ending.
    func stopObservingMacFocus() {
        macFocus = nil
        if quietContext == nil {
            if let ended = lastQuiet {
                _ = capsuleQueue.releaseHeld(id: UUID().uuidString, during: ended)
            }
            lastQuiet = nil
        } else {
            noteQuietChange()
        }
    }

    /// Something quiet moved: a stretch that just ended replays what it
    /// held as one summary capsule ("While you were in Work · 3
    /// finished"). `reconcile`, the Focus and the card's fold call it;
    /// internal for the tests.
    ///
    /// The end is only spent once the summary can be said. A Focus
    /// ended from Control Center while the card is up (or the island is
    /// hidden, or under Fold) keeps the edge and the hold, and the fold
    /// or the next reconcile replays it — offered under the card, it
    /// would have been cancelled as an orphan by the fold. Capsules
    /// switched off entirely have no voice to wait for: the hold goes.
    func noteQuietChange() {
        let now = quietContext
        guard now == nil, let ended = lastQuiet else {
            lastQuiet = now
            return
        }
        let s = settings
        guard s.enabled, s.provider == .jrbar, s.islandEnabled, s.capsuleNotifications else {
            lastQuiet = nil
            _ = capsuleQueue.releaseHeld(id: UUID().uuidString, during: ended)
            return
        }
        guard islandVisible, !islandExpanded, !foldEngaged else { return }
        lastQuiet = nil
        if let summary = capsuleQueue.releaseHeld(id: UUID().uuidString, during: ended) {
            offer(summary)
        }
    }

    /// A Focus turning on says what the island will do about it: good
    /// news waits for the end, asks still show.
    static func focusPolicyNotice(_ notice: AlcoveNotice, holding: Bool) -> AlcoveNotice {
        guard holding, notice.kind == .focus, notice.key == "focus:on" else { return notice }
        var said = notice
        said.subtitle = "Focus on · news waits"
        return said
    }

    // MARK: Meetings

    /// The meeting watch lives exactly as long as the island is shown
    /// with the heads-up and the calendar both on; `reconcile` and
    /// `parkIsland` land here. `runtimeEnabled` is folded in, so the
    /// state-machine tests never make an EventKit store.
    private func syncMeetingWatch() {
        let s = settings
        meetingWatch.sync(enabled: runtimeEnabled && nativeSourcesEnabled && islandVisible
                          && s.meetingAlerts && s.calendar && s.provider == .jrbar)
    }

    /// Two minutes out: the island says which meeting, when, and offers
    /// Join (and the Mirror, for a last look). Internal for the tests.
    func noteMeetingSoon(_ event: ShelfCalendarModel.Event) {
        let s = settings
        guard s.enabled, s.provider == .jrbar, s.islandEnabled, s.meetingAlerts,
              islandVisible, !islandExpanded else { return }
        let key = "meeting:\(ShelfMeetingWatch.key(event))"
        if headsUpMeetings[key] == nil {
            headsUpMeetings[key] = event
        }
        let notice = AlcoveNotice(id: key, kind: .meeting, title: event.title,
                                  subtitle: ShelfMeetingWatch.detail(event), key: key)
        _ = offer(notice)
        pruneHeadsUpMeetings()
    }

    /// Sink for opening a meeting's join URL; tests override it to capture the target.
    @ObservationIgnored var openMeetingURL: @MainActor (URL) -> Void = { _ = DesktopServices.automatic.open($0) }

    /// The heads-up's Join: the link opens in the browser (only an
    /// http(s) one ever reaches here) and the heads-up steps down.
    func joinHeadsUpMeeting(for notice: AlcoveNotice? = nil) {
        let target: ShelfCalendarModel.Event?
        if let notice {
            guard activeCapsule?.key == notice.key else { return }
            target = headsUpMeeting(for: notice)
        } else {
            target = headsUpMeeting
        }
        if let url = target?.url { openMeetingURL(url) }
        dismissCapsule()
    }

    /// The heads-up's Mirror: a last look before the call — the card
    /// opens straight onto the lens.
    func mirrorBeforeMeeting() {
        dismissCapsule()
        summonMirror()
    }

    // MARK: Timers

    /// A shelf timer came due: the island says so for longer than news
    /// (`AlcoveCapsuleQueue.timerLife`) — it was set to be noticed. A
    /// nudge names its session, so a tap on it opens the run. The card,
    /// when grown, already shows the Done chip.
    func noteTimerFired(_ entry: ShelfTimerModel.Entry) {
        let s = settings
        guard s.enabled, s.provider == .jrbar, s.islandEnabled, islandVisible,
              !islandExpanded, let deadline = Int(clampingFinite: entry.deadline.timeIntervalSince1970) else { return }
        offer(AlcoveNotice(id: "timer:\(entry.id):\(deadline)",
                           kind: .timer, title: entry.label,
                           subtitle: entry.watchSession != nil ? "still working" : "done",
                           session: entry.watchSession,
                           key: "timer:\(entry.id):\(deadline)"))
    }

    /// A due timer breathes the strips, whether or not the island can
    /// say it — the lights are how it reaches across the room.
    func flashLightsForTimer() {
        guard NotchTimerLights.shouldFlash(enabled: settings.timerLights, devices: core.devices,
                                           quiet: quietContext != nil) else { return }
        core.previewProgram(surface: "hardware", program: NotchTimerLights.program,
                            seconds: NotchTimerLights.seconds)
    }

    /// Whether a session is still working — a nudge's condition.
    func sessionStillWorking(_ id: String) -> Bool {
        guard let session = core.state?.session(withID: id) else { return false }
        return SessionActivity.reduce(session) == .working
    }

    // MARK: Takeover

    /// The `takeover` tier's stage 3 (`EventDelivery.takeover`): the
    /// island grows into the ask card and holds it until the person
    /// answers, opens or swipes it away. The card already open carries
    /// the ask in its rows, so a grown island is left alone; so is a
    /// session with no open ask left to show.
    func noteTakeover(_ event: CoreEvent) {
        let s = settings
        guard s.enabled, s.provider == .jrbar, s.islandEnabled, islandVisible,
              core.focus?.holdsAsks != true,
              !islandExpanded, !foldEngaged, let session = event.session,
              let live = NotchIsland.liveAsk(session: session, state: core.state) else { return }
        let opened = CoreEvent(id: "takeover:\(event.id)", kind: "ask_opened", session: session,
                               label: event.label, provider: event.provider,
                               detail: live.summary, request: live.request)
        // The tier is its own opt-in: the capsule switches do not gate it.
        guard let notice = AlcoveEventPolicy.notice(
            for: opened, session: core.state?.session(withID: session),
            kinds: AlcoveCapsuleKinds()) else { return }
        endOverlay(settle: false)
        capsuleWork?.cancel()
        capsuleWork = nil
        shelvedCapsule = nil
        bandExpandPending = false
        capsuleQueue.takeOver(notice, at: capsuleClock())
        if let current = capsuleQueue.current, askTrack[current.id] == nil {
            askTrack[current.id] = (Date(), true)
        }
        activeCapsule = capsuleQueue.current
        reframe(currentFace, animated: !reduceMotion())
        if let shown = activeCapsule, let text = spokenText(for: shown) { speak(text) }
    }

    /// The escalation stood down without the ask closing (its pane came
    /// to the front): the card shrinks back to the ask capsule, which
    /// keeps holding.
    func releaseTakeover() {
        guard activeCapsule?.takeover == true else { return }
        capsuleQueue.releaseTakeover()
        activeCapsule = capsuleQueue.current
        reframe(currentFace, animated: !reduceMotion())
    }

    /// Writes a level the scroll asked for — the system's own paths, the
    /// same ones the consuming key tap drives. False when the Mac said
    /// no (no settable volume on this output, no built-in panel). The
    /// tests stand in a recorder.
    @ObservationIgnored var levelWriter: (NotchLevelScrub.Target, Float) -> Bool = { target, value in
        switch target {
        case .volume:
            if value > 0, SystemLevelReader.outputMuted() == true { _ = SystemLevelReader.setOutputMuted(false) }
            return SystemLevelReader.setOutputVolume(value)
        case .brightness: return SystemLevelReader.setDisplayBrightness(value)
        case .keyboard: return false
        }
    }

    // MARK: Now Playing

    /// The feed subscription lives exactly as long as the island is
    /// shown with `mediaEnabled` on; `reconcile`/`parkIsland` both land
    /// here. The feed itself is shared with the card's row, so the two
    /// can never disagree about the track.
    private func syncMediaMonitor() {
        let want = nativeSourcesEnabled && islandVisible && settings.mediaEnabled
        if want {
            if mediaToken == nil {
                mediaToken = mediaFeed.subscribe { [weak self] media in self?.noteMedia(media) }
            }
        } else {
            if let mediaToken { mediaFeed.unsubscribe(mediaToken) }
            mediaToken = nil
            if islandMedia != nil {
                islandMedia = nil
                noteIslandArtwork(nil)
                reframeCurrent(animated: false)
            }
        }
    }

    /// A now-playing refresh landed: keep the media, and reframe — the
    /// strip changes the idle width. The capsule face does not measure
    /// media, so a mid-capsule update just waits. Internal for the
    /// render proofs.
    func noteMedia(_ media: AlcoveMedia?) {
        guard media != islandMedia else { return }
        islandMedia = media
        noteIslandArtwork(media?.artworkData)
        if currentFace != .notice {
            reframeCurrent(animated: !reduceMotion())
        }
        syncAudioTap()
    }

    /// The idle strip's cover, decoded once off the main thread
    /// (`NotchArtworkStore`) — the strip draws it on every breath tick.
    private(set) var islandArtwork: NSImage?
    /// The print of the cover `islandArtwork` was made from.
    @ObservationIgnored private var islandArtworkSource: ArtworkPrint?

    private func noteIslandArtwork(_ data: Data?) {
        let print = ArtworkPrint(data)
        guard print != islandArtworkSource else { return }
        islandArtworkSource = print
        guard let data else {
            islandArtwork = nil
            return
        }
        // A headless toy (tests, render proofs) draws in the same turn.
        NotchArtworkStore.shared.art(for: data, inline: !runtimeEnabled) { [weak self] art in
            guard let self, self.islandArtworkSource == print else { return }
            self.islandArtwork = art?.image
        }
    }

    /// The island's swipe transport lands here.
    func mediaNextTrack() { mediaFeed.send(.nextTrack) }
    func mediaPreviousTrack() { mediaFeed.send(.previousTrack) }

    // MARK: Audio visualizer

    /// The system-audio level tap feeding the media row's live bars.
    /// Owned here so its lifecycle rides the island's — a parked
    /// island holds no tap. `runtimeEnabled` is folded into the gate,
    /// so state-machine tests never build a Core Audio object.
    @ObservationIgnored let audioTap = AudioLevelTap()

    /// Push the gating facts. The media row is on screen only while
    /// the card is grown (no notice kind carries media today — the
    /// "notice showing media" branch of the spec's gate is vacuous),
    /// and the strip's decorative bars stay the answer whenever the
    /// tap isn't running.
    private func syncAudioTap() {
        audioTap.sync(visible: islandExpanded && islandVisible,
                      playing: islandMedia?.playing == true,
                      enabled: runtimeEnabled && nativeSourcesEnabled && settings.audioVisualizer,
                      clientBundleID: islandMedia?.bundleIdentifier)
    }

    // MARK: Power

    /// Whether the Screen Bar's ears announce device transitions now —
    /// drawn, with `screen_bar_wing_notices` on. Then the ear is the one
    /// announcer for power and the audio route: the island keeps quiet
    /// about both rather than say a charger plug twice.
    var earNoticesLive: Bool {
        guard earsDrawn else { return false }
        return SettingsDocument(core.settings?.document ?? .object([:]))
            .bool("screen_bar_wing_notices") ?? true
    }

    /// The island's subscription to the shared power feed lives exactly
    /// as long as the island is shown with both capsule switches on —
    /// with the ears speaking for power it stays only for the low-battery
    /// word; `reconcile`/`parkIsland` land here. The feed is one poll
    /// whoever listens.
    private func syncPowerMonitor() {
        let s = settings
        let want = nativeSourcesEnabled && islandVisible && s.capsuleNotifications && s.capsuleKinds.charging
        if want {
            if powerMonitor == nil {
                let monitor = AlcovePowerMonitor()
                monitor.onTransition = { [weak self] old, new in
                    self?.notePowerTransition(from: old, to: new)
                }
                powerMonitor = monitor
            }
            powerMonitor?.start()
        } else {
            powerMonitor?.stop()
            powerMonitor = nil
        }
    }

    // MARK: Sensors

    /// Another surface that draws the privacy dots — the Screen Bar's
    /// ears, which carry them while the island rests bare under them.
    /// Asked on every sync; the delegate re-syncs when its answer moves.
    var sensorsWantedElsewhere: @MainActor () -> Bool = { false }
    /// The daemon's presence report, which needs the mic and camera
    /// whether or not anything draws them — a call is a call with the
    /// island off and the dots switched off. Re-synced the same way.
    var sensorsWantedForPresence: @MainActor () -> Bool = { false }
    /// Every edge the background service reads, for those takers — the raw reading,
    /// whatever the dots' own switch says.
    var onSensorsChanged: (@MainActor (NotchSensorState) -> Void)?
    /// Whether the background service is reading right now, for whichever taker —
    /// the Screen Bar's camera hold has a camera to hold on only then.
    private(set) var sensorsReading = false

    /// The background service's own reading while it runs, whatever the dots'
    /// switch says; nil while no monitor reads.
    var liveSensorReading: NotchSensorState? {
        guard let monitor = sensorMonitor, monitor.running else { return nil }
        return monitor.state
    }

    /// Whether any surface can draw the dots right now: the island's own
    /// face when the ears are not drawn, or a surface that asked.
    var sensorsDrawable: Bool {
        Self.sensorsDrawable(earsDrawn: earsDrawn, wantedElsewhere: sensorsWantedElsewhere())
    }

    static func sensorsDrawable(earsDrawn: Bool, wantedElsewhere: Bool) -> Bool {
        !earsDrawn || wantedElsewhere
    }

    /// Whether the background service runs: with the dots' switch on, a surface that
    /// draws them — the island's own face (shown, no ears over its
    /// shoulders) or one elsewhere; and the presence report, switch or
    /// not. `runtimeEnabled` is folded in, so state-machine tests never
    /// build a CoreAudio/CoreMediaIO read.
    static func wantsSensorMonitor(runtimeEnabled: Bool, islandVisible: Bool, indicatorsOn: Bool,
                                   earsDrawn: Bool, wantedElsewhere: Bool,
                                   wantedForPresence: Bool) -> Bool {
        let drawn = indicatorsOn && ((islandVisible && !earsDrawn) || wantedElsewhere)
        return runtimeEnabled && (drawn || wantedForPresence)
    }

    /// The mic/camera monitor lives exactly as long as somebody takes
    /// the reading; `reconcile`/`parkIsland` land here, and the delegate
    /// calls it when a taker elsewhere comes or goes.
    func syncSensorMonitor() {
        let want = Self.wantsSensorMonitor(runtimeEnabled: runtimeEnabled && nativeSourcesEnabled, islandVisible: islandVisible,
                                           indicatorsOn: sensorIndicatorsEnabled && (core.settings?.document["presence_enabled"]?.boolValue ?? true), earsDrawn: earsDrawn,
                                           wantedElsewhere: sensorsWantedElsewhere(),
                                           wantedForPresence: sensorsWantedForPresence())
        if sensorsReading != want { sensorsReading = want }
        if want {
            if sensorMonitor == nil {
                let monitor = NotchSensorMonitor()
                // Every taker hears every edge; the dots take theirs
                // through `noteSensors`, which the switch can blank.
                monitor.onChange = { [weak self] state in
                    self?.onSensorsChanged?(state)
                    self?.noteSensors(state)
                }
                sensorMonitor = monitor
            }
            sensorMonitor?.start()
            // The dots switched back on while the background service kept reading
            // for another taker: pick its reading up now rather than at
            // the next edge.
            if sensorIndicatorsEnabled, let monitor = sensorMonitor, monitor.state != sensorState {
                noteSensors(monitor.state)
            }
        } else {
            let wasReading = sensorMonitor != nil
            sensorMonitor?.stop()
            sensorMonitor = nil
            if wasReading { onSensorsChanged?(NotchSensorState()) }
            if sensorState.anyInUse {
                sensorState = NotchSensorState()
                if islandVisible, currentFace == .idle {
                    reframeCurrent(animated: false)
                }
            }
        }
    }

    /// A sensor edge landed: publish it, and reframe when the resting
    /// face is up — the dots change the shoulder's width. Mid-capsule
    /// or mid-card it just waits; the next idle reframe picks it up.
    private func noteSensors(_ state: NotchSensorState) {
        guard state != sensorState else { return }
        sensorState = state
        // An open card names who is listening; an edge re-reads it.
        if cardModel.pinned { cardModel.refreshPrivacy() }
        if currentFace == .idle {
            reframeCurrent(animated: !reduceMotion())
        }
    }

    /// One observation pass over every input, re-armed on each change —
    /// the same pattern `NotchBuddyToy.observeSessions` uses. `sessions`
    /// and `asks` hang off the whole `state` document, so every doc the
    /// daemon sends wakes this; `noteInputsChanged` decides whether it
    /// moved anything the notch shows.
    private func observe() {
        guard runtimeEnabled else { return }
        watchesRoster = settings.enabled
        withObservationTracking {
            _ = store?.state.notch
            guard settings.enabled else { return }
            touchRoster()                 // a pinned ask answered elsewhere steps its capsule down
            _ = core.usage
            _ = core.focus                // a quiet stretch ending replays what it held
            _ = core.settings?.document   // screen_bar_notch_wings → earsDrawn
            _ = screenBarShown()          // PanelStore.screenBarShown → earsDrawn, the notice's housing climb
            _ = displayVersion
            _ = cardModel.mirror.state    // the lens going live grows the card to hold it
            _ = cardModel.page            // a page turn re-measures the card
            _ = AskExpansion.shared.expanded // an ask opened on the card re-measures it
            _ = DemoAskStore.shared.ask      // the Try it ask comes and goes on the card
            _ = cardModel.privacyLine     // the off-main privacy read lands after the grow; re-measure
        } onChange: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, self.runtimeEnabled else { return }
                self.noteInputsChanged()
                self.observe()
            }
        }
    }

    // MARK: Reconcile gate

    /// What `reconcile` reads from the inputs `observe` watches, reduced
    /// to what the notch shows: the island's summary rather than the raw
    /// sessions (a working session's `updated_at`, tool and message move
    /// on nearly every doc), the meters rather than the usage document
    /// (its refresh stamp moves every time). While the card is grown it
    /// also carries what `feedCard` refills the card from.
    var reconcileInputs: NotchReconcileInputs {
        let settings = settings
        // The rows are the card's; at rest a new tool name is nothing to show.
        let summary = islandExpanded ? islandSummary : idleSummary
        var inputs = NotchReconcileInputs(
            notch: settings,
            summary: summary,
            asks: core.asks,
            meters: settings.showUsage ? UsageCenterStore.notchMeters(core: core, now: Date()) : [],
            focus: core.focus,
            settingsGeneration: core.settings?.generation,
            screenBarShown: screenBarShown(),
            displayVersion: displayVersion,
            mirror: cardModel.mirror.state,
            page: cardModel.page)
        if islandExpanded {
            inputs.card = NotchReconcileInputs.Card(focus: cardFocus(), homes: sessionHomes(summary),
                                                    demo: DemoAskStore.shared.current(at: Date()))
        }
        return inputs
    }

    /// The inputs the last `reconcile` left behind.
    @ObservationIgnored private(set) var reconciledInputs: NotchReconcileInputs?
    /// How many times `reconcile` has run — the tests' window on the gate.
    @ObservationIgnored private(set) var reconcileCount = 0

    /// An input `observe` watches changed. Most `state` docs change
    /// nothing the notch shows, and a full `reconcile` on each one landed
    /// a 13–26 ms stall in whatever the island was animating; those skip
    /// it. The two checks that age on their own still run on every doc:
    /// an ask capsule whose ask never reached the state steps down after
    /// its grace, and a quiet stretch that ended while it could not be
    /// said gets said. Internal so the tests can drive it without a
    /// runtime.
    func noteInputsChanged() {
        keepRestingSummary()
        guard settings.enabled else { reconcile(); return }
        guard reconcileInputs == reconciledInputs else {
            reconcile()
            return
        }
        noteAskState()
        noteQuietChange()
        // The grown card's height also follows what no doc carries — a
        // timer set, a file shelved — and every doc
        // used to re-measure it. Still do: with nothing changed the probe
        // answers from the layout it already has, and the frame guard
        // makes an unchanged height no request at all.
        if islandVisible, islandExpanded {
            reframeCurrent(animated: !reduceMotion())
        }
    }
}
