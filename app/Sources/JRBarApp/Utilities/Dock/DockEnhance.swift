import AppKit
import ApplicationServices
import JRBarCore
import Observation
import OSLog
import QuartzCore

// MARK: - Parking (pure, tested)

/// When nobody can point at the Dock — the displays asleep, the screen
/// locked, the session switched to another user — the preview tick has
/// nothing to watch, and it parked nothing: it woke main eight times a
/// second all night. Each notice flips its own fact; the tick parks when
/// the first one holds and resumes when the last one lets go.
struct DockTickPark: Equatable {
    enum Event: Equatable, Sendable {
        case displaysSlept, displaysWoke, locked, unlocked, sessionLeft, sessionReturned
    }

    enum Change: Equatable { case park, resume }

    static let lockedNotification = Notification.Name("com.apple.screenIsLocked")
    static let unlockedNotification = Notification.Name("com.apple.screenIsUnlocked")

    private(set) var displaysAsleep = false
    private(set) var locked = false
    private(set) var sessionInactive = false

    var parked: Bool { displaysAsleep || locked || sessionInactive }

    /// Apply a notice; the change it makes to the tick, if any.
    mutating func note(_ event: Event) -> Change? {
        let before = parked
        switch event {
        case .displaysSlept: displaysAsleep = true
        case .displaysWoke: displaysAsleep = false
        case .locked: locked = true
        case .unlocked: locked = false
        case .sessionLeft: sessionInactive = true
        case .sessionReturned: sessionInactive = false
        }
        guard parked != before else { return nil }
        return parked ? .park : .resume
    }
}

/// One live refresh at a time. A burst of window notifications that lands
/// while a read is out is folded into a single re-run for when it returns,
/// so a terminal that spins its title cannot queue a read behind a read.
struct DockLiveRefreshGate: Equatable {
    /// What a burst that arrived mid-read asks for on the way back.
    struct Rerun: Equatable {
        /// Whether any of the folded asks was forced (a New window's
        /// follow-up), which a re-run must honour.
        var force: Bool
    }

    private(set) var inFlight = false
    private var rerun: Rerun?

    /// True when the caller may start a read now. False when one is
    /// already out: the ask is kept as the re-run.
    mutating func request(force: Bool) -> Bool {
        guard inFlight else {
            inFlight = true
            return true
        }
        rerun = Rerun(force: force || (rerun?.force ?? false))
        return false
    }

    /// The read came back. The re-run the bursts asked for meanwhile, if
    /// any — the caller asks for it as a fresh request.
    mutating func finish() -> Rerun? {
        inFlight = false
        defer { rerun = nil }
        return rerun
    }
}

/// Keep Dock AX reads live while the pointer moves, then reuse them while
/// it rests. A stationary preview needs a timer for hover, not a full
/// Dock tree walk on every timer fire.
@MainActor
struct DockAXReadCadence {
    static let settleInterval: TimeInterval = 0.4
    static let restedTTL: TimeInterval = 0.5
    /// A pointer that has sat still this long with no preview up has
    /// nothing live to follow. Sampled on 2026-10-08 with the pointer
    /// parked over the Dock: the tile walk was 292 of the tick's 304
    /// main-thread milliseconds in eight seconds, one blocking
    /// Accessibility round trip per tile twice a second, for as long as
    /// the pointer stayed.
    static let longRestInterval: TimeInterval = 3
    /// The walk's lifetime for a pointer that long at rest. A tile coming
    /// or going changes the list's frame, which is still read every
    /// `restedTTL` and drops the cached walk by itself.
    static let longRestedItemsTTL: TimeInterval = 2

    private var lastPoint: CGPoint?
    private var lastMovedAt: TimeInterval = 0

    mutating func observe(pointer: CGPoint, at now: TimeInterval) {
        guard let lastPoint else {
            self.lastPoint = pointer
            lastMovedAt = now
            return
        }
        let dx = pointer.x - lastPoint.x
        let dy = pointer.y - lastPoint.y
        if dx * dx + dy * dy >= 1 {
            self.lastPoint = pointer
            lastMovedAt = now
        }
    }

    private func rested(at now: TimeInterval) -> Bool {
        now - lastMovedAt >= Self.settleInterval
    }

    /// Still for `longRestInterval`: nothing live is being followed.
    func restedLong(at now: TimeInterval) -> Bool {
        now - lastMovedAt >= Self.longRestInterval
    }

    func reuseList(cachedAt: TimeInterval, inside: Bool, nearEdge: Bool,
                   force: Bool, at now: TimeInterval) -> Bool {
        guard !force, now >= cachedAt else { return false }
        let age = now - cachedAt
        if inside { return rested(at: now) && age < Self.restedTTL }
        let ttl = nearEdge ? DockEnhanceController.edgeListFrameTTL : DockEnhanceController.listFrameTTL
        return age < ttl
    }

    /// `live`: the tracker names a tile as shown. `previewUp`: a panel is
    /// actually on screen or coming (defaults to `live`) — the tracker
    /// calls a folder's tile shown too, though it earns no panel.
    func reuseItems(cachedAt: TimeInterval, live: Bool, force: Bool,
                    at now: TimeInterval, previewUp: Bool? = nil) -> Bool {
        guard !force, now >= cachedAt else { return false }
        let age = now - cachedAt
        if rested(at: now) {
            let up = previewUp ?? live
            return age < (restedLong(at: now) && !up ? Self.longRestedItemsTTL : Self.restedTTL)
        }
        return !live && age < DockEnhanceController.itemsTTL
    }
}

// MARK: - A tile's app

/// A running app as a hover reads it: the facts a card shows, copied off
/// the `NSRunningApplication` so a test can stand one in without an app.
struct DockTileApp {
    var pid: pid_t
    var name: String?
    var bundleID: String?
    var bundleURL: URL?
    var icon: NSImage?
    var isTerminated: Bool
}

extension DockTileApp {
    @MainActor
    init(_ app: NSRunningApplication) {
        self.init(pid: app.processIdentifier, name: app.localizedName, bundleID: app.bundleIdentifier,
                  bundleURL: app.bundleURL, icon: app.bundleURL.map { ExternalFileMetadata.shared.icon($0) }, isTerminated: app.isTerminated)
    }
}

/// How a hover finds the running app behind a tile or a pid. Never an AX
/// read — both are workspace lookups, which is why they stay on main.
struct DockTileApps {
    /// The app a tile stands for: by bundle id, else by the tile's title
    /// among the regular apps.
    var forTile: @MainActor (DockAXItem, String?) -> DockTileApp? = { item, bundleID in
        let running = bundleID.flatMap {
            NSRunningApplication.runningApplications(withBundleIdentifier: $0).first
        } ?? NSWorkspace.shared.runningApplications.first {
            $0.localizedName == item.title && $0.activationPolicy == .regular
        }
        return running.map { DockTileApp($0) }
    }
    /// A regular app by pid: the owner a minimized-window tile resolved to.
    var forPID: @MainActor (pid_t) -> DockTileApp? = { pid in
        guard let app = NSRunningApplication(processIdentifier: pid),
              app.activationPolicy == .regular else { return nil }
        return DockTileApp(app)
    }
}

/// What a Dock tile resolved to on main before any Accessibility read.
private struct PreviewTile {
    var bundleID: String?
    /// The app is on the never-preview list.
    var excluded = false
    var app: DockTileApp?
}

/// What a tile needs read off main before its card can land.
private enum PreviewPlan {
    /// Nothing: a folder, an excluded or not-running app, a tile with no
    /// title to find an owner by.
    case none
    /// An app tile: that pid's window list.
    case windows(pid_t)
    /// A minimized-window tile: the owner of the window with this title,
    /// among these off-screen rows, and its window list.
    case minimized(title: String, rows: [SwitcherWindowRow])
}

/// What the read brought back, as the fill takes it.
private enum PreviewAnswer {
    case none
    case windows(DockPreviewRead)
    case minimized(DockMinimizedRead, rows: [SwitcherWindowRow])

    /// An app tile's cards: what it answered with, none for an app that
    /// did not answer or is resting.
    var windows: [DockPreviewWindow] {
        guard case .windows(let read) = self else { return [] }
        return read.answered ?? []
    }
}

/// Queued reads hold this weakly so retiring the pending show prevents
/// them from reaching another app's Accessibility API.
private final class PreviewReadLifetime: Sendable {}

/// A show waiting on its read. Its landing stays on main.
private struct PreviewLanding {
    let readLifetime = PreviewReadLifetime()
    let item: DockAXItem
    let tile: PreviewTile
    /// The generation the show took. The landing is dropped unless it is
    /// still the latest: a retarget or a hide in between bumps it.
    let generation: Int
    /// ⌥`: the walk starts on the app's next window once the list lands.
    let keyboardOpened: Bool
    /// A minimized tile's off-screen rows, which the owner check ran against.
    var rows: [SwitcherWindowRow] = []
}

// MARK: - Controller

/// Enhance mode: Apple's Dock stays; we watch the pointer over it
/// through Accessibility and float a window-preview panel above a
/// rested icon (docs/TOY-PARITY.md: "Hover a Dock icon → live window
/// previews … AX to hit-test the Dock, SCScreenshotManager one-shots
/// per window, no stream so no purple indicator").
///
/// The watch is a tick the pointer's moves run (`PointerWatcher`) — a
/// 20 Hz timer where the watcher hears nothing. Per tick it reads the
/// pointer and compares it against a *cached* dock-list frame — the AX
/// walk to the Dock process runs at most once a second while the
/// pointer is away, and per-item hit-testing only while it is inside.
/// The TCC probes are cached: `AXIsProcessTrusted` for
/// `permissionTTL`, the Screen Recording preflight — a tccd round
/// trip on every call — through `FoldCapturePermission`'s shared
/// 30 s cache (see `refreshPermissions`). With the displays asleep, the
/// screen locked or the session switched away the timer parks
/// (`DockTickPark`).
///
/// Nothing on the hover path waits on another app's Accessibility answer.
/// A tile's window list and every card verb run on the preview lane of
/// `DockAXWorker`, and the cards land on main when the answer comes back
/// (`showPreview`, `land`), unless the preview has retargeted or closed in
/// the meantime. An app that does not answer rests in the same backoff the
/// ⌥⇥ strip keeps.
@MainActor
@Observable
final class DockEnhanceController {
    let preferences: DockEnhancePreferences
    /// What the panel shows right now — the view binds to it.
    let preview = DockPreviewContent()

    /// Set by `start` and `stop`; the tests set it to exercise the
    /// gestures without installing the real monitors.
    var running = false
    /// Cached TCC answers; `refreshPermissions()` re-reads when stale.
    var accessibilityTrusted = false {
        didSet { if !accessibilityTrusted { frontAppRequest = nil } }
    }
    private(set) var screenCaptureGranted = false
    var captureProbe: (Bool) -> Bool = { force in
        force ? FoldCapturePermission.recheck() : FoldCapturePermission.granted
    }
    var freshThumbnail: @MainActor (CGWindowID, pid_t, String?) async -> NSImage? = {
        await DockThumbnailer.fresh(windowID: $0, pid: $1, tag: $2)
    }
    @ObservationIgnored private var permissionsCheckedAt = Date.distantPast
    /// Accessibility's answer — `AXIsProcessTrusted` unless a test swaps it.
    @ObservationIgnored var trustProbe: () -> Bool = { AXIsProcessTrusted() }
    /// The minimum gap between Accessibility and magnification
    /// re-reads. Screen Recording keeps its own 30 s cache — see
    /// `refreshPermissions`.
    nonisolated static let permissionTTL: TimeInterval = 3

    nonisolated static let pollInterval: TimeInterval = 0.05
    /// The cadence while the pointer is far from every screen edge a
    /// Dock could live on — 8 Hz keeps the idle read near-free (the
    /// AX walk stays TTL-bound, not poll-bound) while halving the
    /// worst-case wait before a dock-ward pointer is noticed.
    nonisolated static let farPollInterval: TimeInterval = 0.125
    /// The beat of a pointer parked over the Dock with nothing to follow —
    /// no preview up, no tile under it, no key held. The pointer watcher
    /// ticks the instant the pointer moves, so the beat only has to catch
    /// what changes under a still pointer: a tile sliding in, a Dock
    /// unhiding. Measured 2026-10-08 with the pointer parked there for
    /// half an hour: the app idled at 96 wakeups a second, 20 of them this
    /// tick.
    nonisolated static let parkedPollInterval: TimeInterval = 0.25
    /// How long a dock-list frame stays trusted while the pointer is
    /// away from it — and a much shorter trust while the pointer is
    /// near a screen edge, where an auto-hidden Dock slides in and its
    /// frame moves on screen.
    nonisolated static let listFrameTTL: TimeInterval = 1.0
    nonisolated static let edgeListFrameTTL: TimeInterval = 0.2
    /// How long the tiles read from the list stay trusted while the
    /// pointer is over it — the tick hit-tests these in memory instead
    /// of walking the Dock's tree twenty times a second.
    nonisolated static let itemsTTL: TimeInterval = 0.25
    /// How close to a screen edge counts as "near" for the fast refresh.
    nonisolated static let edgeReach: CGFloat = 120
    /// The dock list's frame, inflated toward the screen so a
    /// magnified icon's overflow still counts as "over the dock".
    nonisolated static let listSlop: CGSize = CGSize(width: 20, height: 96)
    /// The list frame inflated by `listSlop` — the "over the dock"
    /// reach the tick's hit-test, the frame cache's freshness rule,
    /// the quick-quit hit-test and the poll cadence all share.
    nonisolated static func listReach(of frame: CGRect) -> CGRect {
        frame.insetBy(dx: -listSlop.width, dy: -listSlop.height)
    }

    @ObservationIgnored private var timer: Timer?
    /// Where pointer moves come from. While it hears them the tick runs
    /// on a move near a screen edge or the Dock, and keeps its 20 Hz
    /// beat only while the pointer rests where a preview can be at stake
    /// (`tickEngaged`) — a still pointer anywhere else costs nothing.
    /// Where it can't, the tick polls as it always did.
    @ObservationIgnored var pointerWatch: any PointerWatching = PointerWatcher.shared
    /// The subscription while `pointerWatch` hears moves for the Dock.
    @ObservationIgnored private var moveToken: Int?
    /// Displays asleep, locked, switched away: the tick stops until the
    /// matching wake (`DockTickPark`).
    @ObservationIgnored private(set) var presence = DockTickPark()
    @ObservationIgnored private var presenceObservers: [NSObjectProtocol] = []
    @ObservationIgnored private var lockObservers: [NSObjectProtocol] = []
    @ObservationIgnored private var panelWarmupTimer: Timer?
    @ObservationIgnored private var tracker = DockHoverTracker()
    @ObservationIgnored private var panel: DockPreviewPanel?
    /// Esc and a click anywhere else close the preview even though it
    /// can't take key status.
    @ObservationIgnored private let watchers = DockPanelWatchers()
    /// Bumped per show so a slow thumbnail batch can't land on a
    /// preview that has since retargeted.
    @ObservationIgnored private var generation = 0
    @ObservationIgnored private var frontAppRequest: (id: UUID, pid: pid_t)?
    @ObservationIgnored private let hoverRead = DockHoverRead()
    @ObservationIgnored private var quickQuitReadPending = false
    /// The dock list element and its AX frame, with the time read.
    @ObservationIgnored private var cachedList: (element: AXUIElement, frame: CGRect, at: TimeInterval)?
    @ObservationIgnored private var axReadCadence = DockAXReadCadence()
    /// Apple's Dock magnification, re-read with the permission probe.
    /// Under magnification the tiles' Accessibility frames are the
    /// unmagnified layout while the icons slide under the pointer: a
    /// panel centred on the frame sat 200 pt off the icon (measured:
    /// tile 288–325, pointer 542). The pointer is where the icon is.
    @ObservationIgnored private var magnificationOn = false
    /// The Dock's magnified icon size (`largesize`), read with the flag;
    /// nil when it was never set — the Dock then swells to 128.
    @ObservationIgnored private var magnifiedSize: CGFloat?
    /// The list's app tiles, read once per `itemsTTL` for the list
    /// frame they were read under.
    @ObservationIgnored private var cachedItems: (listFrame: CGRect, items: [DockAXItem], at: TimeInterval)?
    /// The tile the visible panel is anchored to and the edge it opens
    /// from — re-anchored every tick while the pointer stays on the
    /// tile, so a Dock still sliding in carries the panel with it and
    /// a size measured before the content settled is corrected a beat
    /// later.
    @ObservationIgnored private var anchor: (item: DockAXItem, edge: DockEdge, screen: CGRect)?
    @ObservationIgnored private var anchorRect: CGRect?

    /// The hold that keeps an auto-hiding Dock out while the panel is
    /// up — injectable; the default resolves the CoreDock verbs.
    @ObservationIgnored let autohideHold: DockAutohideHold
    /// ⌥⇥ — the utility's window switcher, DockDoor's other half. The
    /// Dock utility owns its lifecycle (it runs with the previews parked
    /// too); the watcher only borrows its key tap for the preview's keys.
    @ObservationIgnored let switcher: DockSwitcherController
    /// The quick-quit watch: ⌘+right-click on a Dock tile. A global
    /// monitor (observe-only — the Dock's own menu still opens).
    @ObservationIgnored private var quickQuitMonitor: Any?
    /// The Middle Click trigger's watch — only while that trigger is picked.
    @ObservationIgnored private var middleClickMonitor: Any?
    /// Scroll on a Dock icon — only while scroll gestures are on.
    @ObservationIgnored private var scrollMonitor: Any?
    /// Click the front app's icon — only while click-to-minimize is on.
    @ObservationIgnored private var clickMonitor: Any?
    /// The last app activation seen, stamped in system uptime — the
    /// click-to-minimize rule's "was it already in front".
    @ObservationIgnored private var lastActivation: (pid: pid_t, at: TimeInterval)?
    @ObservationIgnored private var activationObserver: NSObjectProtocol?
    /// The scroll gesture's running total, per tile.
    @ObservationIgnored private var scrollFlick = DockEnhanceMath.SwipeAccumulator()
    @ObservationIgnored private var scrollTile: String?
    @ObservationIgnored var nativePreviews = DockNativePreviews()
    /// The daemon's live sessions as marks — wired by `DockUtility`.
    @ObservationIgnored var agentMarks: @MainActor () -> [DockAgentMark] = { [] }
    /// The notch Shelf's tray — wired by the app delegate. A folder
    /// chip or a document card's "Send to Shelf" stages the file there.
    @ObservationIgnored var sendToShelf: (@MainActor ([URL]) -> Void)? {
        didSet { wireShelf() }
    }

    private func wireShelf() {
        guard let panel else { return }
        guard let send = sendToShelf else {
            panel.actions.onSendToShelf = nil
            return
        }
        panel.actions.onSendToShelf = { url in send([url]) }
    }

    /// The notch Shelf's synced lyrics for the playing track — wired by
    /// the app delegate; the player row shows its current line.
    @ObservationIgnored var lyrics: @MainActor () -> SyncedLyrics? = { nil } {
        didSet { panel?.actions.lyrics = lyrics }
    }
    /// × / Quit on a window or app hosting a live agent needs a second press.
    @ObservationIgnored private var agentGuard = DockAgentGuard()
    /// The open panel's live list — the previewed app's window events.
    @ObservationIgnored private let windowObserver = DockWindowObserver()
    /// The quick-quit tiles last mirrored into the switcher's tap, and
    /// the tile read they came from.
    @ObservationIgnored private var mirroredQuitTargets: [CGRect] = []
    @ObservationIgnored private var quitTargetsStamp: (at: TimeInterval, listFrame: CGRect)?
    /// Tile URL → bundle id, so the mirror never re-opens a bundle it
    /// already read. A tile no bundle answers for stays nil.
    /// The preview action keys last mirrored into the tap.
    @ObservationIgnored private var mirroredChars: Set<String> = []
    /// Windows whose hovered still is being re-taken — one capture each.
    @ObservationIgnored private var freshening: [CGWindowID: UUID] = [:]
    /// The opt-in live card's stream — at most one window at a time.
    @ObservationIgnored let liveStill = DockLiveStill()
    /// A preview ⌥` opened from the keyboard: the pointer never rested
    /// on its tile, so the rest-and-grace rules don't close it — Esc,
    /// Return, a click away or resting on another tile do.
    @ObservationIgnored private var keyboardPinned = false

    @ObservationIgnored var openCalendarDate: @MainActor (Date) async throws -> Void = { day in
        try await DockCalendarDateOpener.open(day)
    }

    // MARK: Seams

    /// The preview's Accessibility calls and the lane they run on. A hover
    /// reaches AX no other way: every read and every card verb runs on the
    /// preview lane, never on main. Tests replace it.
    @ObservationIgnored var ax = DockPreviewAX()
    /// System uptime — the clock the hung-app backoff rests by, the
    /// switcher's own. Tests pass a fake.
    @ObservationIgnored var uptime: @MainActor () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }
    /// How a tile or a pid finds its running app. Tests pass fakes.
    @ObservationIgnored var apps = DockTileApps()
    @ObservationIgnored var minimizedRows: @MainActor () -> [SwitcherWindowRow] = { DockSwitcherList.offScreenRows() }
    /// The Dock's pid and the front app, as ⌥` and the gestures find them
    /// (workspace reads, not AX). Tests pass fakes.
    @ObservationIgnored var dockPID: @MainActor () -> pid_t? = { AppleDockReader.dockPID() }
    /// The clock the tile caches are stamped and aged by. Tests crank it.
    @ObservationIgnored var mediaNow: @MainActor () -> TimeInterval = { CACurrentMediaTime() }
    @ObservationIgnored var frontApp: @MainActor () -> (pid: pid_t, bundleURL: URL?, name: String?)? = {
        NSWorkspace.shared.frontmostApplication.map {
            ($0.processIdentifier, $0.bundleURL, $0.localizedName)
        }
    }
    /// The panel's show — placement, watchers, the live observer and the
    /// side reads — once the cards have landed. nil runs `presentLanded`;
    /// a test records the call instead, so nothing orders a window front.
    @ObservationIgnored var presenter: (@MainActor (DockAXItem, Int) -> Void)?
    /// A preview has landed and its panel is up: from a show's landing to
    /// the next hide.
    @ObservationIgnored private(set) var previewUp = false
    /// The show whose window read is out on the preview lane. Nothing of
    /// its tile is on the panel until that lands, and an older panel stays
    /// as it was — `anchorPanel` holds still — so a retarget swaps the
    /// cards in one step.
    @ObservationIgnored private var pendingShow: PreviewLanding?
    /// The tile whose cards are on the panel, from a landing to the next
    /// hide.
    @ObservationIgnored private(set) var landedHoverID: String?
    /// Which way the pointer is going: up to the panel, or along the Dock.
    @ObservationIgnored private var pointerAim = DockPointerAim()
    /// The open panel's live refresh: one read in flight at a time.
    @ObservationIgnored private var liveRefresh = DockLiveRefreshGate()

    /// Default-argument expressions are evaluated in the caller's
    /// (nonisolated) context under Swift 6, so the main-actor
    /// `DockEnhancePreferences()` can't be a default value — callers
    /// pass nil and the main-actor body builds it.
    init(preferences: DockEnhancePreferences? = nil,
         autohideHold: DockAutohideHold? = nil,
         switcher: DockSwitcherController? = nil) {
        self.preferences = preferences ?? DockEnhancePreferences()
        self.autohideHold = autohideHold ?? DockAutohideHold()
        self.switcher = switcher ?? DockSwitcherController()
        watchers.onEscape = { [weak self] in
            self?.tracker.reset()
            self?.hidePreview()
        }
        watchers.onOutside = { [weak self] in
            self?.tracker.reset()
            self?.hidePreview()
        }
        watchers.isInside = { [weak self] in
            guard let self, let panel, panel.isVisible else { return true }
            return panel.frame.insetBy(dx: -4, dy: -4).contains(NSEvent.mouseLocation)
        }
        watchers.onKey = { [weak self] keyCode in
            self?.panelKey(keyCode) ?? false
        }
        // The switcher's event tap eats the preview's keys while the
        // panel floats — the watchers only fire with the pointer on
        // the panel, the tap fires with it parked on the Dock too.
        self.switcher.onPreviewKey = { [weak self] code in
            self?.previewTapKey(code)
        }
        self.switcher.onQuickQuit = { [weak self] point, force in
            self?.quickQuit(axPoint: point, force: force)
        }
        self.switcher.onPreviewAction = { [weak self] action in
            self?.previewAction(action)
        }
        self.switcher.onFrontPreview = { [weak self] in self?.previewFrontApp() }
        self.switcher.cachedBadges = { [weak self] in self?.freshBadges() }
        windowObserver.onChange = { [weak self] in self?.refreshLiveWindows() }
        liveStill.onFrame = { [weak self] windowID, image in
            guard let self, self.screenCaptureGranted,
                  let row = self.preview.windows.firstIndex(where: { $0.windowID == windowID })
            else { return }
            self.preview.windows[row].thumbnail = image
        }
    }

    isolated deinit {
        stop()
    }

    // MARK: Lifecycle

    func start() {
        guard !running else { return }
        running = true
        refreshPermissions(force: true)
        if !accessibilityTrusted {
            // Register + prompt once: nothing else ever calls the
            // prompting API, so a stale or missing TCC entry (a
            // re-signed reinstall loses the grant silently) used to
            // leave the preview dead with no path back but manual
            // pane surgery. With an entry already decided this is a
            // cheap no-op — the system prompts only on an undecided one.
            _ = AXIsProcessTrustedWithOptions(
                ["AXTrustedCheckOptionPrompt": true] as CFDictionary)
        }
        if !screenCaptureGranted && preferences.showThumbnails {
            // The same registration gap: CGPreflightScreenCaptureAccess
            // never creates the pane entry, so a missing grant left the
            // thumbnails on "No preview" with nothing for the user to
            // toggle. Requesting once registers JR-Bar and prompts only
            // while the answer is still undecided.
            screenCaptureGranted = FoldCapturePermission.request()
        }
        Self.log.notice("enhance start: accessibility \(self.accessibilityTrusted, privacy: .public), screen recording \(self.screenCaptureGranted, privacy: .public)")
        quickQuitMonitor = NSEvent.addGlobalMonitorForEvents(matching: .rightMouseDown) { [weak self] event in
            guard event.modifierFlags.contains(.command) else { return }
            let force = event.modifierFlags.contains(.option)
            let point = NSEvent.mouseLocation
            Task { @MainActor [weak self] in self?.quickQuit(at: point, force: force) }
        }
        installGestureMonitors()
        watchPresence()
        armPointerWatch()
        schedulePanelWarmup(layoutOnly: panel != nil)
    }

    /// The sleep, lock and session notices the tick parks on — for as
    /// long as the watcher runs.
    private func watchPresence() {
        guard presenceObservers.isEmpty, lockObservers.isEmpty else { return }
        let workspace = NSWorkspace.shared.notificationCenter
        let notices: [(Notification.Name, DockTickPark.Event)] = [
            (NSWorkspace.screensDidSleepNotification, .displaysSlept),
            (NSWorkspace.screensDidWakeNotification, .displaysWoke),
            (NSWorkspace.sessionDidResignActiveNotification, .sessionLeft),
            (NSWorkspace.sessionDidBecomeActiveNotification, .sessionReturned),
        ]
        for (name, event) in notices {
            presenceObservers.append(workspace.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.notePresence(event) }
            })
        }
        let distributed = DistributedNotificationCenter.default()
        let lockNotices: [(Notification.Name, DockTickPark.Event)] = [
            (DockTickPark.lockedNotification, .locked),
            (DockTickPark.unlockedNotification, .unlocked),
        ]
        for (name, event) in lockNotices {
            lockObservers.append(distributed.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated { self?.notePresence(event) }
            })
        }
    }

    private func unwatchPresence() {
        for observer in presenceObservers { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
        for observer in lockObservers { DistributedNotificationCenter.default().removeObserver(observer) }
        presenceObservers = []
        lockObservers = []
        presence = DockTickPark()
    }

    /// A sleep, lock or session notice: the tick parks when the first
    /// reason holds — an open preview closes with it and lets the Dock
    /// go — and comes back at its near rate when the last one lifts.
    func notePresence(_ event: DockTickPark.Event) {
        switch presence.note(event) {
        case .park?:
            hoverRead.invalidate()
            lastQuickQuit = nil
            disarmPointerWatch()
            if tracker.shown != nil {
                tracker.reset()
                hidePreview()
            }
            Self.log.notice("preview tick parked: \(String(describing: event), privacy: .public)")
        case .resume?:
            guard running else { return }
            Self.log.notice("preview tick resumed: \(String(describing: event), privacy: .public)")
            armPointerWatch()
        case nil:
            break
        }
    }

    /// Whether the pointer watch is armed — the subscription or the
    /// poll — the tests read it.
    var isTicking: Bool { timer != nil || moveToken != nil }

    /// The Dock-icon gestures the card asks for: a middle-click monitor
    /// under the Middle Click trigger, a scroll monitor with scroll
    /// gestures on. Observe-only global monitors — Apple's Dock ignores
    /// both, nothing is eaten or synthesized — re-seated on every
    /// settings apply so a card edit lands without a restart.
    func installGestureMonitors() {
        let wantsClick = running && preferences.previewTrigger == .middleClick
        if wantsClick, middleClickMonitor == nil {
            middleClickMonitor = NSEvent.addGlobalMonitorForEvents(matching: .otherMouseDown) { [weak self] event in
                guard event.buttonNumber == 2 else { return }
                let point = NSEvent.mouseLocation
                Task { @MainActor [weak self] in self?.middleClick(at: point) }
            }
        } else if !wantsClick, let monitor = middleClickMonitor {
            NSEvent.removeMonitor(monitor)
            middleClickMonitor = nil
        }
        let wantsScroll = running && preferences.scrollGestures
        if wantsScroll, scrollMonitor == nil {
            scrollMonitor = NSEvent.addGlobalMonitorForEvents(matching: .scrollWheel) { [weak self] event in
                guard event.momentumPhase == [] else { return }
                let deltaY = DockEnhanceMath.scrollAmount(event.scrollingDeltaY,
                                                          precise: event.hasPreciseScrollingDeltas)
                let inverted = event.isDirectionInvertedFromDevice
                let now = event.timestamp
                let point = NSEvent.mouseLocation
                Task { @MainActor [weak self] in
                    self?.scroll(at: point, deltaY: deltaY, inverted: inverted, now: now)
                }
            }
        } else if !wantsScroll, let monitor = scrollMonitor {
            NSEvent.removeMonitor(monitor)
            scrollMonitor = nil
        }
        let wantsMinimize = running && preferences.clickToMinimize
        if wantsMinimize, clickMonitor == nil {
            activationObserver = NSWorkspace.shared.notificationCenter.addObserver(
                forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
            ) { [weak self] note in
                let pid = (note.userInfo?[NSWorkspace.applicationUserInfoKey] as? NSRunningApplication)?
                    .processIdentifier
                let at = ProcessInfo.processInfo.systemUptime
                MainActor.assumeIsolated {
                    if let pid { self?.lastActivation = (pid, at) }
                }
            }
            clickMonitor = NSEvent.addGlobalMonitorForEvents(matching: .leftMouseDown) { [weak self] event in
                guard event.modifierFlags.intersection([.command, .option, .control, .shift]).isEmpty else { return }
                let point = NSEvent.mouseLocation
                let at = event.timestamp
                Task { @MainActor [weak self] in self?.clickToMinimize(at: point, clickAt: at) }
            }
        } else if !wantsMinimize, let monitor = clickMonitor {
            NSEvent.removeMonitor(monitor)
            clickMonitor = nil
            if let activationObserver { NSWorkspace.shared.notificationCenter.removeObserver(activationObserver) }
            activationObserver = nil
            lastActivation = nil
        }
    }

    func stop() {
        guard running else { return }
        running = false
        disarmPointerWatch()
        unwatchPresence()
        panelWarmupTimer?.invalidate()
        panelWarmupTimer = nil
        tracker.reset()
        hoverRead.invalidate()
        lastQuickQuit = nil
        cachedList = nil
        cachedItems = nil
        axReadCadence = DockAXReadCadence()
        mirroredQuitTargets = []
        quitTargetsStamp = nil
        switcher.setQuickQuitTargets([])
        if let quickQuitMonitor { NSEvent.removeMonitor(quickQuitMonitor) }
        quickQuitMonitor = nil
        installGestureMonitors()
        hidePreview()
    }

    /// The card's appear hook and the tick's gate: re-read TCC only
    /// when the cache is stale (or `force`). Accessibility and the
    /// magnification flag ride the tick's TTL — neither costs an IPC
    /// after the first call. The Screen Recording preflight costs one
    /// every call (2026-09-22: a TCCAccessRequest line on the main
    /// thread every 3.02 s for as long as the app ran), and nothing on
    /// the tick needs it — only thumbnails and the card's row do. So
    /// the tick takes the shared 30 s cache — dropped on re-activate,
    /// when a new grant lands — and only `force` (start, the card
    /// appearing) asks TCC outright.
    func refreshPermissions(force: Bool = false) {
        guard force || Date().timeIntervalSince(permissionsCheckedAt) > Self.permissionTTL else { return }
        permissionsCheckedAt = Date()
        let wasTrusted = accessibilityTrusted
        let wasCaptureGranted = screenCaptureGranted
        accessibilityTrusted = trustProbe()
        if wasTrusted, !accessibilityTrusted {
            hoverRead.invalidate()
            lastQuickQuit = nil
            cachedList = nil
            cachedItems = nil
            mirrorQuickQuitTargets()
        }
        screenCaptureGranted = captureProbe(force)
        if wasCaptureGranted, !screenCaptureGranted {
            liveStill.stop()
            DockThumbnailer.invalidateCaptures()
            freshening.removeAll()
            for index in preview.windows.indices { preview.windows[index].thumbnail = nil }
        }
        let dockDefaults = UserDefaults(suiteName: "com.apple.dock")
        magnificationOn = dockDefaults?.bool(forKey: "magnification") ?? false
        magnifiedSize = (dockDefaults?.object(forKey: "largesize") as? NSNumber).map { CGFloat($0.doubleValue) }
        if running, !wasTrusted, accessibilityTrusted {
            schedulePanelWarmup(layoutOnly: panel != nil)
        }
        // Accessibility arriving after launch is when a key tap macOS
        // refused at start can finally be made. The switcher gates this
        // on its own running, so it holds with the previews parked too.
        if !wasTrusted, accessibilityTrusted { switcher.reviveTap() }
    }

    /// Prepare the retained, empty panel before the first hover. Default
    /// run-loop mode avoids doing this while a menu or drag is tracking.
    /// Separate turns keep construction and first layout from forming one
    /// long synchronous operation. Nothing is shown or captured here.
    private func schedulePanelWarmup(layoutOnly: Bool) {
        panelWarmupTimer?.invalidate()
        let timer = Timer(timeInterval: layoutOnly ? 0.1 : 1.0, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.panelWarmupTimer = nil
                guard self.running, self.accessibilityTrusted else { return }
                let start = ProcessInfo.processInfo.systemUptime
                if layoutOnly {
                    guard let panel = self.panel, !panel.isVisible else { return }
                    _ = panel.fittingSize()
                } else {
                    guard self.panel == nil else { return }
                    _ = self.ensurePanel()
                    self.schedulePanelWarmup(layoutOnly: true)
                }
                let milliseconds = (ProcessInfo.processInfo.systemUptime - start) * 1000
                Self.log.notice("preview warmup \(layoutOnly ? "layout" : "construction", privacy: .public): \(milliseconds, privacy: .public) ms")
            }
        }
        panelWarmupTimer = timer
        RunLoop.main.add(timer, forMode: .default)
    }

    /// The frame a panel anchors on: the tile's, or under magnification
    /// the tile's size at the pointer along the dock's run — x for a
    /// bottom Dock, y for a side one.
    private func anchorFrame(for item: DockAXItem, edge: DockEdge, pointer: NSPoint) -> CGRect {
        let tile = DockEnhanceMath.appKitRect(item.frame, mainScreenHeight: DockDisplays.primaryHeight())
        // A keyboard-opened preview: the pointer isn't on the Dock, so
        // nothing is magnified and the tile's own frame is the icon.
        guard magnificationOn, !keyboardPinned else { return tile }
        return DockEnhanceMath.magnifiedAnchor(tile: tile, edge: edge, pointer: pointer)
    }

    // MARK: The tick

    /// Start watching the pointer: the watcher's moves when it hears
    /// them, else the poll. The first tick runs at the near cadence
    /// either way.
    private func armPointerWatch() {
        offerPointerWatch()
        scheduleTick(after: Self.pollInterval)
    }

    /// One offer to the watcher — a granted token drives the ticks;
    /// nil leaves the poll carrying them.
    @discardableResult
    private func offerPointerWatch() -> Bool {
        guard moveToken == nil,
              let token = pointerWatch.subscribe(
                { [weak self] in self?.pointerMovedByWatch() },
                onLost: { [weak self] in self?.pointerWatchLost() })
        else { return false }
        moveToken = token
        return true
    }

    /// The watcher's source died under a held token — Accessibility
    /// pulled. The token hears nothing ever again: drop it so the tick
    /// falls back to polling, and each tick offers the watcher another
    /// token — a grant given back hands the moves over on its own.
    private func pointerWatchLost() {
        moveToken = nil
        if running, !presence.parked, timer == nil {
            scheduleTick(after: Self.pollInterval)
        }
    }

    private func disarmPointerWatch() {
        if let moveToken { pointerWatch.unsubscribe(moveToken) }
        moveToken = nil
        timer?.invalidate()
        timer = nil
    }

    /// A move the watcher heard — already paced to 20 Hz. Near a screen
    /// edge, over the Dock or with a preview at stake it ticks now and
    /// keeps the beat going; anywhere else a moving pointer has nothing
    /// to do with the Dock.
    private func pointerMovedByWatch() {
        guard moveToken != nil, running, !presence.parked, timer == nil else { return }
        let axPoint = DockEnhanceMath.axPoint(NSEvent.mouseLocation,
                                              mainScreenHeight: DockDisplays.primaryHeight())
        guard Self.nearScreenEdge(axPoint) || tickEngaged(at: axPoint) else { return }
        runTick()
    }

    /// Wake a resting tick — a preview opened from the keyboard or a
    /// gesture, with the pointer perhaps nowhere near the Dock.
    private func wakeTick() {
        guard moveToken != nil, running, !presence.parked, timer == nil else { return }
        scheduleTick(after: Self.pollInterval)
    }

    /// Whether a still pointer still needs the beat: a preview up or
    /// about to open, the pointer on the panel, over the Dock's reach,
    /// or on the very edge an auto-hidden Dock slides in from.
    private func tickEngaged(at axPoint: CGPoint) -> Bool {
        if tracker.shown != nil || tracker.hovered != nil || keyboardPinned { return true }
        if panel?.isVisible == true || pointerInPanel() { return true }
        if let list = cachedList, Self.listReach(of: list.frame).contains(axPoint) { return true }
        return Self.atScreenEdge(axPoint)
    }

    /// One tick, and the wait it earns.
    private func runTick() {
        // The watch may be back — a refused subscribe costs nothing —
        // and granted, its moves drive the ticks again.
        if moveToken == nil { offerPointerWatch() }
        tick()
        let axPoint = DockEnhanceMath.axPoint(NSEvent.mouseLocation,
                                              mainScreenHeight: DockDisplays.primaryHeight())
        let watching = moveToken != nil
        let engaged = watching && tickEngaged(at: axPoint)
        let overDock = cachedList.map { Self.listReach(of: $0.frame).contains(axPoint) } ?? false
        let near = !watching && (Self.nearScreenEdge(axPoint) || overDock
            || tracker.shown != nil || pointerInPanel())
        if let wait = Self.nextTickWait(watching: watching, engaged: engaged, near: near,
                                        parked: engaged && pointerParked()) {
            scheduleTick(after: wait)
        }
    }

    /// The pointer has sat still over the Dock for longer than any dwell
    /// (a second at most) and no panel is up, none is coming and no key
    /// pinned one — and the trigger is not ⌥-hover, whose press changes
    /// nothing the pointer watcher could hear. The tracker may still name
    /// a tile as shown: a folder or the Trash earns no panel but stays
    /// "shown" to the tracker, and that alone must not keep a 20 Hz beat.
    private func pointerParked() -> Bool {
        guard axReadCadence.restedLong(at: CACurrentMediaTime()) else { return false }
        guard pendingShow == nil, !keyboardPinned,
              preferences.previewTrigger != .optionHover else { return false }
        return panel?.isVisible != true && !pointerInPanel()
    }

    /// The wait the next tick earns, pure so a test pins it: under the
    /// watcher, the 20 Hz beat while something is at stake, a slow beat
    /// for a parked pointer, and none otherwise — the next move near the
    /// Dock picks it up again; polling, 20 Hz near the Dock's edges and
    /// 8 Hz elsewhere.
    nonisolated static func nextTickWait(watching: Bool, engaged: Bool, near: Bool,
                                         parked: Bool = false) -> TimeInterval? {
        if watching {
            guard engaged else { return nil }
            return parked ? parkedPollInterval : pollInterval
        }
        return near ? pollInterval : farPollInterval
    }

    /// One-shot, re-armed at the cadence the pointer's position earns:
    /// 20 Hz near a screen edge, inside the dock's own reach, or while
    /// a panel is up — the band a first hover can land in — 8 Hz
    /// elsewhere. In-reach polling pays the same per-tick cost the
    /// pointer already costs while resting on the Dock; the far band
    /// stays cheap. Parked (`presence`), nothing is re-armed.
    private func scheduleTick(after interval: TimeInterval) {
        self.timer?.invalidate()
        let timer = Timer.scheduledTimer(withTimeInterval: interval, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.timer = nil
                guard self.running, !self.presence.parked else { return }
                self.runTick()
            }
        }
        // A tenth of the period (5 ms near, 12.5 ms far) lets these
        // wakes coalesce with the system's own; a hover never feels it.
        timer.tolerance = interval / 10
        self.timer = timer
    }

    private func tick(usingFreshReading: Bool = false) {
        refreshPermissions()
        let inPanel = pointerInPanel()
        guard accessibilityTrusted else {
            if tracker.shown != nil { tracker.reset(); hidePreview() }
            return
        }
        let axPoint = DockEnhanceMath.axPoint(
            NSEvent.mouseLocation, mainScreenHeight: DockDisplays.primaryHeight())
        let now = CACurrentMediaTime()
        axReadCadence.observe(pointer: axPoint, at: now)
        if !usingFreshReading, needsHoverRead(at: axPoint, now: now), let pid = dockPID() {
            let read = ax.dockTiles
            hoverRead.request(on: ax.hoverLane, read: { read(pid) }) { [weak self] reading in
                guard let self, self.running, self.accessibilityTrusted, !self.presence.parked,
                      self.dockPID() == pid else { return }
                self.landTileReading(reading, at: CACurrentMediaTime())
                // Hit-test the current pointer against the fresh inventory.
                self.tick(usingFreshReading: true)
                self.wakeTick()
            }
            return
        }
        let hovered = cachedTile(at: axPoint)
        // The tap decides synchronously whether a ⌘-right-click is a
        // quick quit — it reads this mirror, not the main-actor cache.
        mirrorQuickQuitTargets()
        mirrorPreviewChars(pointerInPanel: inPanel)
        let tracked = DockHoverTracker.trackedItem(
            hovered?.hoverID, shown: tracker.shown, trigger: preferences.previewTrigger,
            optionHeld: NSEvent.modifierFlags.contains(.option))
        // A keyboard-opened preview holds like one with the pointer on it.
        let aiming = pointerAim.note(pointer: NSEvent.mouseLocation, at: now, edge: anchor?.edge ?? .bottom)
        let action = tracker.note(hovered: tracked, pointerInPanel: inPanel || keyboardPinned,
                                  now: now, delay: preferences.previewDelay, aimingAtPanel: aiming)
        switch action {
        case .show:
            if let hovered {
                keyboardPinned = false
                showPreview(for: hovered)
            }
        case .hide:
            hidePreview()
        case .none:
            dropPendingShow(unlessHovered: tracker.hovered)
            if let hovered, hovered.hoverID == tracker.shown, pendingShow == nil { anchorPanel(to: hovered) }
        }
    }

    /// A show whose window list is still out belongs to the tile the
    /// pointer rested on. Once the pointer has settled on another tile, or
    /// left the Dock past the seam's grace, that show is dropped: its app
    /// would otherwise come up under a pointer that is no longer there.
    /// A panel already on screen stays as it is and the tracker goes back
    /// to it. ⌥`'s show has no pointer on its tile and is never dropped
    /// this way.
    func dropPendingShow(unlessHovered hovered: String?) {
        guard let landing = pendingShow, !landing.keyboardOpened, !keyboardPinned,
              hovered != landing.item.hoverID else { return }
        pendingShow = nil
        tracker.abandonShow(backTo: previewUp ? landedHoverID : nil)
    }

    /// Mirror the tiles quick quit can act on into the tap, re-derived
    /// only when the tile read or the list's frame changed: the tick
    /// re-reads the tiles whenever the pointer is in the Dock's reach,
    /// so a ⌘-right-click on a tile always meets a fresh mirror. A list
    /// that moved or hid since its tiles were read mirrors nothing.
    private func mirrorQuickQuitTargets() {
        var targets: [CGRect] = []
        if let list = cachedList, let cached = cachedItems, cached.listFrame == list.frame {
            if let stamp = quitTargetsStamp, stamp.at == cached.at, stamp.listFrame == list.frame {
                return
            }
            quitTargetsStamp = (cached.at, list.frame)
            let running = RunningApps.shared.bundleIDs
            targets = Self.quickQuitTargets(
                cached.items, running: running, resolve: bundleID(forTile:))
        } else {
            quitTargetsStamp = nil
        }
        guard targets != mirroredQuitTargets else { return }
        mirroredQuitTargets = targets
        switcher.setQuickQuitTargets(targets)
    }

    /// The frames a ⌘-right-click is eaten over: the tiles quick quit
    /// acts on — a running app that isn't JR-Bar. Folders, the Trash, a
    /// pinned app that isn't running and the air above the tiles all
    /// keep their click, and so does the window under them.
    static func quickQuitTargets(_ tiles: [(frame: CGRect, kind: DockAXItem.Kind, bundleID: String?)],
                                 running: Set<String>) -> [CGRect] {
        tiles.compactMap { tile in
            guard tile.kind == .app, let id = tile.bundleID, running.contains(id),
                  !MenuBarUtility.isOwnFamily(id) else { return nil }
            return tile.frame
        }
    }

    static func quickQuitTargets(_ items: [DockAXItem], running: Set<String>,
                                 resolve: (URL) -> String?) -> [CGRect] {
        quickQuitTargets(items.filter { $0.kind == .app }.map {
            ($0.frame, $0.kind, $0.url.flatMap(resolve))
        }, running: running)
    }

    private func bundleID(forTile url: URL) -> String? {
        ExternalFileMetadata.shared.bundleID(url)
    }

    private func cachedTile(at point: CGPoint) -> DockAXItem? {
        guard let list = cachedList, Self.listReach(of: list.frame).contains(point),
              let items = cachedItems, items.listFrame == list.frame else { return nil }
        return items.items.first { $0.frame.contains(point) }
    }

    private func needsHoverRead(at point: CGPoint, now: TimeInterval) -> Bool {
        guard let list = cachedList else { return Self.nearScreenEdge(point) }
        let inside = Self.listReach(of: list.frame).contains(point)
        let near = Self.nearScreenEdge(point)
        guard inside || near else { return false }
        if !axReadCadence.reuseList(cachedAt: list.at, inside: inside, nearEdge: near, force: false, at: now) {
            return true
        }
        guard inside else { return false }
        guard let items = cachedItems, items.listFrame == list.frame else { return true }
        let previewUp = panel?.isVisible == true || pendingShow != nil || keyboardPinned
        return !axReadCadence.reuseItems(cachedAt: items.at, live: tracker.shown != nil,
                                         force: false, at: now, previewUp: previewUp)
    }

    private func landTileReading(_ reading: DockTileReading?, at now: TimeInterval) {
        if let reading {
            cachedList = (reading.list.element, reading.frame, now)
            cachedItems = (reading.frame, reading.items, now)
        } else {
            AppleDockReader.forgetDockPID()
            cachedList = nil
            cachedItems = nil
        }
    }

    /// The Dock's unread badges from the tile read the tick keeps, while
    /// it is inside `itemsTTL` — the ⌥⇥ strip's cards take them without
    /// a walk of their own. nil once the read has aged.
    func freshBadges(now: TimeInterval = CACurrentMediaTime()) -> [String: String]? {
        guard let cached = cachedItems, now - cached.at < Self.itemsTTL else { return nil }
        return DockSwitcherList.badges(of: cached.items)
    }

    static let log = Logger(subsystem: "devin.jrbar", category: "dock")

    /// How close to a screen edge a resting pointer keeps the tick's
    /// beat: an auto-hidden Dock slides in under a pointer parked on the
    /// edge, with no move to say so.
    nonisolated static let edgeRestReach: CGFloat = 4

    /// Whether an AX-space point rests on the bottom, left or right edge
    /// of the screen that holds it.
    private static func atScreenEdge(_ axPoint: CGPoint) -> Bool {
        let height = DockDisplays.primaryHeight()
        let appKit = CGPoint(x: axPoint.x, y: height - axPoint.y)
        guard let screen = NSScreen.screens.first(where: { $0.frame.contains(appKit) }) else { return false }
        let f = screen.frame
        return appKit.y - f.minY < Self.edgeRestReach || appKit.x - f.minX < Self.edgeRestReach
            || f.maxX - appKit.x < Self.edgeRestReach
    }

    /// Whether an AX-space point is within `edgeReach` of the bottom,
    /// left or right edge of the screen that holds it — where an
    /// auto-hidden Dock lives.
    private static func nearScreenEdge(_ axPoint: CGPoint) -> Bool {
        let height = DockDisplays.primaryHeight()
        let appKit = CGPoint(x: axPoint.x, y: height - axPoint.y)
        guard let screen = NSScreen.screens.first(where: { $0.frame.contains(appKit) }) else { return false }
        let f = screen.frame
        return appKit.y - f.minY < Self.edgeReach || appKit.x - f.minX < Self.edgeReach
            || f.maxX - appKit.x < Self.edgeReach
    }

    private func pointerInPanel() -> Bool {
        guard let panel, panel.isVisible else { return false }
        let pointer = NSEvent.mouseLocation
        if panel.frame.insetBy(dx: -4, dy: -4).contains(pointer) { return true }
        // The panel owns the screen's centre now — the road from the
        // tile to it crosses open desk, and a pointer on that road is
        // travelling, not leaving.
        guard let anchor else { return false }
        let itemFrame = anchorFrame(for: anchor.item, edge: anchor.edge, pointer: pointer)
        return DockEnhanceMath.inCorridor(item: itemFrame, panel: panel.frame,
                                          edge: anchor.edge, point: pointer, slop: 6)
    }

    // MARK: Show / hide

    /// A tile earned a preview. The half that runs now is cheap and never
    /// touches Accessibility: it bumps the generation, resolves the tile to
    /// its app and asks the preview lane for the app's windows. The cards,
    /// the panel and everything after them land in `land` once the list
    /// comes back (`windowsRead`), or at once where there is nothing to
    /// read. A hung app is asked for nothing while the backoff rests it.
    /// `keyboardOpened` is ⌥`: no pointer rests on the tile, and the walk
    /// starts on the app's next window when the list lands.
    func showPreview(for item: DockAXItem, keyboardOpened: Bool = false) {
        UtilityCost.dockPreviews.tick()
        frontAppRequest = nil
        generation += 1
        // A preview is at stake from here: the tick keeps its beat even
        // if the pointer never moves again.
        defer { wakeTick() }
        let generationAtShow = generation
        pendingShow = nil
        if keyboardOpened { keyboardPinned = true }
        let tile = resolveTile(for: item)
        var landing = PreviewLanding(item: item, tile: tile, generation: generationAtShow,
                                     keyboardOpened: keyboardOpened)
        switch plan(for: item, tile: tile) {
        case .none:
            land(landing, answer: .none)
        case .windows(let pid):
            guard !switcher.axSkips(pid, now: uptime()) else {
                land(landing, answer: .windows(.skipped))
                return
            }
            pendingShow = landing
            let read = ax.read
            let stamp = AppleDockReader.nextStamp()
            let lifetime = landing.readLifetime
            ax.lane.run({ [weak lifetime] () -> DockPreviewAX.Reading? in
                guard lifetime != nil else { return nil }
                return read(pid, stamp)
            }, then: { [weak self] reading in
                guard let reading else { return }
                self?.windowsRead(reading, pid: pid, generation: generationAtShow)
            })
        case .minimized(let title, let rows):
            let now = uptime()
            let resting = Set(rows.map(\.pid).filter { self.switcher.axSkips($0, now: now) })
            landing.rows = rows
            pendingShow = landing
            let read = ax.read
            let stamp = AppleDockReader.nextStamp()
            let lifetime = landing.readLifetime
            ax.lane.run({ [weak lifetime] () -> DockMinimizedRead? in
                guard lifetime != nil else { return nil }
                return DockMinimizedRead.read(title: title, rows: rows, resting: resting) { read($0, stamp) }
            }, then: { [weak self] found in
                guard let found else { return }
                self?.ownerRead(found, generation: generationAtShow)
            })
        }
    }

    /// A tile's app and whether it is excluded: workspace and bundle
    /// lookups, no Accessibility.
    private func resolveTile(for item: DockAXItem) -> PreviewTile {
        guard item.kind == .app else { return PreviewTile() }
        let bundleID = item.url.flatMap { ExternalFileMetadata.shared.bundleID($0) }
        if let bundleID, preferences.excludedBundleIDs.contains(bundleID) {
            return PreviewTile(bundleID: bundleID, excluded: true)
        }
        return PreviewTile(bundleID: bundleID, app: apps.forTile(item, bundleID))
    }

    /// What the tile needs read before it can land. Only a running app that
    /// is not excluded has windows to list, and only a titled
    /// minimized-window tile has an owner to find.
    private func plan(for item: DockAXItem, tile: PreviewTile) -> PreviewPlan {
        switch item.kind {
        case .folder:
            return .none
        case .minimizedWindow:
            guard let title = item.title, !title.isEmpty else { return .none }
            return .minimized(title: title, rows: minimizedRows())
        case .app:
            guard !tile.excluded, let app = tile.app else { return .none }
            return .windows(app.pid)
        }
    }

    /// An app's window list came back from the preview lane. The wait the
    /// lane paid is noted whether or not this show is still wanted; the
    /// cards land only if it is.
    private func windowsRead(_ reading: DockPreviewAX.Reading, pid: pid_t, generation g: Int) {
        noteAX(pid, unresponsive: reading.unresponsive)
        guard let landing = pendingShow, landing.generation == g, generation == g else { return }
        pendingShow = nil
        land(landing, answer: .windows(DockPreviewRead(reading)))
    }

    /// A minimized tile's owner check came back from the preview lane.
    private func ownerRead(_ found: DockMinimizedRead, generation g: Int) {
        for pid in found.answered { noteAX(pid, unresponsive: false) }
        for pid in found.unresponsive { noteAX(pid, unresponsive: true) }
        guard let landing = pendingShow, landing.generation == g, generation == g else { return }
        pendingShow = nil
        land(landing, answer: .minimized(found, rows: landing.rows))
    }

    /// Note whether `pid` answered AX in the backoff both surfaces share,
    /// and say so once when it did not.
    private func noteAX(_ pid: pid_t, unresponsive: Bool) {
        switcher.noteAX(pid, unresponsive: unresponsive, now: uptime())
        if unresponsive {
            Self.log.notice("preview: pid \(pid, privacy: .public) didn't answer AX — skipped for \(DockAXBackoff.backoff, privacy: .public) s")
        }
    }

    /// The show's second half, on main, once the cards are known: fill the
    /// content, decide whether there is a panel at all, and present it. A
    /// show that was superseded or hidden while its read was out lands
    /// nothing.
    private func land(_ landing: PreviewLanding, answer: PreviewAnswer) {
        guard generation == landing.generation else { return }
        let item = landing.item
        liveStill.stop()
        nativePreviews.stop()
        preview.hugWindows = preferences.cardsHugWindows
        fill(preview, for: item, tile: landing.tile, answer: answer)
        nativePreviews.seed(content: preview, settings: preferences.read())
        preview.previewSize = preferences.read().previewSize(for: preview.bundleID, isMedia: preview.media != nil)
        preview.nativeWindowsExpanded = landing.keyboardOpened

        guard previewHasContent else {
            hidePreview()
            return
        }
        preview.compact = DockEnhanceMath.compactList(
            windowCount: preview.windows.count, limit: preferences.compactListLimit)
        attachLastKnownStills()
        if let presenter {
            presenter(item, landing.generation)
        } else {
            presentLanded(item, generationAtShow: landing.generation)
        }
        previewUp = true
        landedHoverID = item.hoverID
        // ⌥`: the walk starts on the list that has landed.
        guard landing.keyboardOpened, keyboardPinned else { return }
        preview.selectedWindowID = DockEnhanceMath.frontWalkStart(preview.windows)
        mirrorPreviewChars()
    }

    /// Put each window's last-known still on its card before the panel is
    /// shown, so a repeat hover opens on pictures and not on icons. This
    /// reads only JR-Bar's own store: no window listing, no capture, no
    /// wait. A still that is no longer fresh is marked, and the capture
    /// pass that follows the show replaces it.
    private func attachLastKnownStills() {
        guard preferences.showThumbnails, !preview.compact, screenCaptureGranted,
              let pid = preview.processIdentifier else { return }
        for index in preview.windows.indices where preview.windows[index].thumbnail == nil {
            guard let windowID = preview.windows[index].windowID else { continue }
            let tag = preview.agents[preview.windows[index].id]?.stillTag
            guard let known = DockThumbnailer.lastKnown(pid: pid, windowID: windowID, tag: tag) else { continue }
            preview.windows[index].thumbnail = known.image
            preview.windows[index].thumbnailIsLastKnown = !known.fresh
        }
    }

    /// The panel's show for cards that have landed: place it, start the
    /// watchers and the live list, and begin the side reads (folder,
    /// media, calendar, thumbnails).
    private func presentLanded(_ item: DockAXItem, generationAtShow: Int) {
        // Hold an auto-hiding Dock out for the life of the panel —
        // without it the Dock slides away the moment the pointer steps
        // from an icon onto the cards.
        if preferences.holdDockOpen { autohideHold.hold() }

        let mainHeight = DockDisplays.primaryHeight()
        // The screen under the pointer: a sliding Dock's tiles report
        // below the screen, where no screen contains them.
        let pointer = NSEvent.mouseLocation
        let tile = DockEnhanceMath.appKitRect(item.frame, mainScreenHeight: mainHeight)
        // A keyboard-opened preview belongs to the tile's screen, not the
        // pointer's — an auto-hidden Dock's tile sits below it, so its
        // run along the screen's width decides.
        let tileScreen = keyboardPinned
            ? NSScreen.screens.first { $0.frame.contains(CGPoint(x: tile.midX, y: tile.midY)) }
                ?? NSScreen.screens.first { $0.frame.minX <= tile.midX && tile.midX < $0.frame.maxX }
            : nil
        let screen = tileScreen
            ?? NSScreen.screens.first { $0.frame.contains(pointer) }
            ?? NSScreen.screens.first { $0.frame.contains(tile.origin) }
            ?? NSScreen.main ?? NSScreen.screens.first
        let screenFrame = screen?.frame ?? .zero
        let listFrame = cachedList.map {
            DockEnhanceMath.appKitRect($0.frame, mainScreenHeight: mainHeight)
        } ?? tile
        let edge = DockEnhanceMath.dockEdge(listFrame: listFrame, screen: screenFrame)
        let itemFrame = anchorFrame(for: item, edge: edge, pointer: pointer)
        anchor = (item, edge, screenFrame)
        anchorRect = itemFrame

        let panel = ensurePanel()
        panel.apply(preview.metrics)
        let place = placement
        let target = targetFrame(item: itemFrame, edge: edge, screen: screenFrame,
                                 size: panel.fittingSize(maximumSize: place.availableSize(
                                    anchor: itemFrame, edge: edge, screen: screenFrame, title: preview.appName)),
                                 placement: place)
        panel.resetScrollPosition()
        panel.present(frame: target, dockedAt: edge, placement: place)
        watchers.start(escape: true, clickAway: true)
        switcher.setPreviewOpen(true)
        // An app tile's cards follow the app while the panel is up — a
        // window opened or closed elsewhere lands without a re-hover. A
        // minimized-window tile previews its one window, never the list.
        if item.kind == .app, let pid = preview.processIdentifier {
            windowObserver.observe(pid: pid, windows: preview.windows.compactMap(\.element))
        } else {
            windowObserver.stop()
        }

        // A folder's entries list on a background queue — one stall
        // inside the directory must never reach the main thread. The
        // generation check is the same stale-guard the thumbnails use.
        // The sleep races the read: a TCC consent that cannot prompt
        // (~5s auth pend) or a stuck vnode resolves to `failed` rather
        // than an eternal spinner; the abandoned read's write-back is
        // generation-guarded away.
        if let folderURL = preview.folderURL {
            // The tile's own Sort By — a read of the Dock's preferences,
            // never a write — so the pop leads where the stack does, and
            // so does every folder drilled into from it.
            folderSort = DockFolderSort.of(
                folder: folderURL,
                persistentOthers: UserDefaults(suiteName: AppleDockReader.dockBundleID)?
                    .array(forKey: "persistent-others"))
            loadFolder(folderURL, generation: generationAtShow)
        }

        startNativePreviews()

        if preferences.showThumbnails, !preview.compact, screenCaptureGranted,
           let pid = preview.processIdentifier {
            let bundleID = preview.bundleID
            // A minimized-window tile is one window the pointer chose —
            // its single still is taken even with "Capture every
            // window" off, so the card shows what's inside, not an icon.
            let offscreen = preferences.includeOffscreenWindows || item.kind == .minimizedWindow
            let captureEpoch = DockThumbnailer.captureEpoch
            Task { @MainActor [weak self] in
                guard let self else { return }
                await DockThumbnailer.attach(
                    to: preview, bundleID: bundleID, pid: pid,
                    includeOffscreen: offscreen,
                    isStale: { [weak self] in self?.captureIsCurrent(epoch: captureEpoch, generation: generationAtShow) != true })
            }
        }
    }

    func hidePreview() {
        frontAppRequest = nil
        generation += 1
        freshening.removeAll()
        // A show still waiting on its list is dropped with the rest; its
        // answer finds the generation moved on.
        pendingShow = nil
        previewUp = false
        landedHoverID = nil
        keyboardPinned = false
        liveStill.stop()
        anchor = nil
        anchorRect = nil
        windowObserver.stop()
        nativePreviews.stop()
        watchers.stop()
        switcher.setPreviewOpen(false)
        panel?.dismiss()
        autohideHold.release()
        // The panel is off screen; its cards let go of their pictures. The
        // store keeps the stills, inside its own size and age limits, so a
        // hidden preview holds no second copy of every window.
        for index in preview.windows.indices where preview.windows[index].thumbnail != nil {
            preview.windows[index].thumbnail = nil
            preview.windows[index].thumbnailIsLastKnown = false
        }
    }

    /// The open pop's sort — the tile's, read at show.
    @ObservationIgnored private var folderSort: DockFolderSort = .name
    @ObservationIgnored private var folderLoadGeneration = 0
    @ObservationIgnored var folderReader: @Sendable (URL, DockFolderSort) -> DockFolderListing = {
        DockEnhanceController.folderListing(of: $0, sort: $1)
    }

    /// List one folder into the pop. The generation check is the stale
    /// guard the thumbnails use, and the folder check drops a listing
    /// the pop has since drilled or backed away from. The sleep races
    /// the read: a TCC consent that cannot prompt (~5s auth pend) or a
    /// stuck vnode resolves to `failed` rather than an eternal spinner.
    @discardableResult
    private func loadFolder(_ url: URL, generation generationAtLoad: Int) -> Task<Void, Never> {
        folderLoadGeneration &+= 1
        let loadGeneration = folderLoadGeneration
        preview.folderState = .loading
        preview.folderEntries = []
        preview.folderLoadStarted = Date()
        let sort = folderSort
        let read = folderReader
        return DockFolderLoad.start(read: {
            let work = Task.detached(priority: .userInitiated) {
                read(url, sort)
            }
            return await work.value
        }, receive: { [weak self] listing in
            guard let self, self.generation == generationAtLoad,
                  self.folderLoadGeneration == loadGeneration,
                  self.preview.folderShown == url else { return }
            if let listing {
                self.preview.folderEntries = listing.entries
                if let icon = listing.folderIcon { self.preview.icon = icon }
                self.preview.folderState = listing.state
            } else {
                self.preview.folderState = .failed
            }
            // The pointer is on the grid, not the tile, so the tick's
            // re-anchor won't refit it — the new size lands here.
            self.reframe()
        })
    }

    @discardableResult
    func retryFolderListing() -> Task<Void, Never>? {
        guard previewUp, let folder = preview.folderShown, preview.folderState != .loading else { return nil }
        return loadFolder(folder, generation: generation)
    }

    /// A folder chip's click: browse into it in place — Apple's Grid
    /// stack, one level at a time, with the header's chevron back out.
    private func drillFolder(_ url: URL) {
        guard let root = preview.folderURL,
              let trail = DockEnhanceMath.drilledTrail(preview.folderTrail, root: root, into: url) else { return }
        preview.folderTrail = trail
        loadFolder(url, generation: generation)
        reframe()
    }

    /// The header's chevron: one folder back up the trail.
    private func folderBack() {
        guard !preview.folderTrail.isEmpty else { return }
        preview.folderTrail.removeLast()
        guard let shown = preview.folderShown else { return }
        loadFolder(shown, generation: generation)
        reframe()
    }

    /// The previewed app's windows changed under the open panel — a new
    /// one, a closed one, a retitle, a minimize. Re-list, keep every
    /// surviving card's id and still, and watch the newcomers. The panel
    /// moves only when its size changed, and stills are fetched only for
    /// newcomers and windows just back from the Dock: a retitle is a
    /// re-list and nothing more.
    ///
    /// The list is read on the preview lane, one read at a time: a burst
    /// that arrives while one is out is folded into a single re-run when
    /// it lands (`DockLiveRefreshGate`), so a terminal that spins its
    /// title cannot queue a read behind a read. An app resting after a
    /// hang is not asked at all.
    func refreshLiveWindows(force: Bool = false) {
        guard previewUp, pendingShow == nil, let pid = preview.processIdentifier,
              force || windowObserver.pid == pid, preview.folderURL == nil else { return }
        guard !switcher.axSkips(pid, now: uptime()) else { return }
        guard liveRefresh.request(force: force) else { return }
        let generationAtRefresh = generation
        let read = ax.read
        let stamp = AppleDockReader.nextStamp()
        ax.lane.run({ read(pid, stamp) }, then: { [weak self] reading in
            self?.liveRefreshRead(reading, pid: pid, generation: generationAtRefresh)
        })
    }

    /// A live refresh's list came back. The wait is noted whether or not
    /// the preview is still the one that asked; the cards change only if
    /// it is, and a burst that came in meanwhile reads once more.
    private func liveRefreshRead(_ reading: DockPreviewAX.Reading, pid: pid_t, generation g: Int) {
        let rerun = liveRefresh.finish()
        noteAX(pid, unresponsive: reading.unresponsive)
        guard generation == g else { return }
        applyLiveWindows(DockPreviewRead(reading), pid: pid)
        if let rerun { refreshLiveWindows(force: rerun.force) }
    }

    /// The landing half of a live refresh: merge the answer into the cards
    /// as they stand now.
    private func applyLiveWindows(_ reading: DockPreviewRead, pid: pid_t) {
        let old = preview.windows
        // An app that did not answer is no news: the old cards stay (an
        // empty list would close its own open preview).
        let merged = DockPreviewRead.refreshedCards(old: old, reading: reading) {
            self.narrowToDisplay($0)
        }
        guard DockEnhanceMath.cardsDiffer(old, merged) else { return }
        preview.windows = merged
        windowObserver.watch(merged.compactMap(\.element))
        if let selected = preview.selectedWindowID, !merged.contains(where: { $0.id == selected }) {
            preview.selectedWindowID = nil
        }
        applyAgents(to: preview)
        if !previewHasContent {
            // The app's last window closed elsewhere — nothing left to raise.
            tracker.reset()
            hidePreview()
            return
        }
        preview.compact = DockEnhanceMath.compactList(
            windowCount: merged.count, limit: preferences.compactListLimit)
        reframe(onlyIfResized: true)
        guard preferences.showThumbnails, !preview.compact, screenCaptureGranted,
              DockEnhanceMath.wantsStills(old: old, new: merged) else { return }
        let generationAtRefresh = generation
        let bundleID = preview.bundleID
        let offscreen = preferences.includeOffscreenWindows
        let captureEpoch = DockThumbnailer.captureEpoch
        Task { @MainActor [weak self] in
            guard let self else { return }
            await DockThumbnailer.attach(
                to: self.preview, bundleID: bundleID, pid: pid,
                includeOffscreen: offscreen,
                isStale: { [weak self] in self?.captureIsCurrent(epoch: captureEpoch, generation: generationAtRefresh) != true })
        }
    }

    /// The pointer landed on a card: with the live card on, that window
    /// streams while the pointer stays; otherwise its still is freshened
    /// if it has aged past a glance.
    private func hoverCard(_ window: DockPreviewWindow) {
        guard DockEnhanceMath.streamsLive(liveCard: preferences.liveCard,
                                          thumbnails: preferences.showThumbnails,
                                          granted: screenCaptureGranted, compact: preview.compact,
                                          minimized: window.minimized,
                                          offscreen: preferences.includeOffscreenWindows),
              let pid = preview.processIdentifier, let windowID = window.windowID else {
            freshenStill(window)
            return
        }
        liveStill.start(windowID: windowID, pid: pid)
    }

    /// The pointer left a card: its stream stops, the last frame stays.
    private func leaveCard(_ window: DockPreviewWindow) {
        guard let windowID = window.windowID, liveStill.windowID == windowID else { return }
        liveStill.stop()
    }

    /// A hovered card whose still has aged past a glance, or predates
    /// its agent's current state, re-takes that one window; the other
    /// cards keep the cache. Minimized and other-Space windows only when
    /// the card captures those at all.
    @discardableResult
    func freshenStill(_ window: DockPreviewWindow) -> Task<Void, Never>? {
        guard preferences.showThumbnails, screenCaptureGranted, !preview.compact,
              let pid = preview.processIdentifier, let windowID = window.windowID,
              !window.minimized || preferences.includeOffscreenWindows,
              freshening[windowID] == nil else { return nil }
        let tag = preview.agents[window.id]?.stillTag
        let cached = DockThumbnailer.cached(pid: pid, windowID: windowID)
        guard DockThumbnailer.wantsHoverRefresh(hasStill: window.thumbnail != nil, age: cached?.age,
                                                cachedTag: cached?.tag, tag: tag) else { return nil }
        let requestID = UUID()
        freshening[windowID] = requestID
        let generationAtHover = generation
        let captureEpoch = DockThumbnailer.captureEpoch
        let cardID = window.id
        return Task { @MainActor [weak self] in
            guard let self else { return }
            defer {
                if self.freshening[windowID] == requestID { self.freshening.removeValue(forKey: windowID) }
            }
            guard self.captureIsCurrent(epoch: captureEpoch, generation: generationAtHover) else { return }
            let reader = self.freshThumbnail
            let image = await reader(windowID, pid, tag)
            guard let image, self.captureIsCurrent(epoch: captureEpoch, generation: generationAtHover), self.preview.processIdentifier == pid,
                  let row = self.preview.windows.firstIndex(where: { $0.id == cardID }) else { return }
            self.preview.windows[row].thumbnail = image
        }
    }

    func captureIsCurrent(epoch: Int, generation: Int) -> Bool {
        screenCaptureGranted && DockThumbnailer.captureEpoch == epoch && self.generation == generation
    }

    /// Keep the visible panel on its tile: the tile's frame moves while
    /// an auto-hidden Dock slides in, and the content's fitting size
    /// settles a beat after it was first measured. Only a real change
    /// moves the frame, without animation — it is a correction, not a
    /// retarget.
    private func anchorPanel(to item: DockAXItem) {
        guard let panel, panel.isVisible, let anchor else { return }
        let itemFrame = anchorFrame(for: item, edge: anchor.edge, pointer: NSEvent.mouseLocation)
        let place = placement
        let target = targetFrame(item: itemFrame, edge: anchor.edge, screen: anchor.screen,
                                 size: panel.fittingSize(maximumSize: place.availableSize(
                                    anchor: itemFrame, edge: anchor.edge, screen: anchor.screen, title: preview.appName)),
                                 placement: place)
        panel.hold(place)
        self.anchor = (item, anchor.edge, anchor.screen)
        anchorRect = itemFrame
        if abs(target.minX - panel.frame.minX) > 1 || abs(target.minY - panel.frame.minY) > 1
            || abs(target.width - panel.frame.width) > 1 || abs(target.height - panel.frame.height) > 1 {
            panel.setFrame(target, display: true)
        }
    }

    /// How far off the Dock the panel opens, from the card as it stands:
    /// read at every show, re-anchor and refit, so a knob changed in
    /// Settings lands on the next move.
    private var placement: DockPlacement {
        DockPlacement(gap: CGFloat(preferences.dockGap), coversLabel: preferences.coverDockLabel,
                      magnifying: magnificationOn && !keyboardPinned, largesize: magnifiedSize)
    }

    /// The one frame the show, the re-anchor and the refit share: the
    /// panel of `size` off the tile `item` (the anchor — under
    /// magnification the icon at the pointer) toward the screen's middle.
    private func targetFrame(item itemFrame: CGRect, edge: DockEdge, screen: CGRect, size: CGSize,
                             placement place: DockPlacement) -> CGRect {
        place.frame(anchor: itemFrame, edge: edge, size: size, screen: screen, title: preview.appName)
    }

    /// The retained panel, built once with its actions wired — internal
    /// (not private) so a test can read the wiring without a hover.
    func ensurePanel() -> DockPreviewPanel {
        if let panel { return panel }
        let panel = DockPreviewPanel(content: preview)
        panel.actions.onPreviewSize = { [weak self] size in
            guard let self, let bundleID = self.preview.bundleID else { return }
            self.preferences.setPreviewSize(size, for: bundleID)
            self.syncPreviewSize()
        }
        panel.actions.onPick = { [weak self] window in self?.pick(window) }
        panel.actions.onPickKeepOpen = { [weak self] window in self?.pick(window, keepOpen: true) }
        panel.actions.onClose = { [weak self] window in self?.close(window) }
        panel.actions.onMinimize = { [weak self] window in self?.toggleMinimized(window) }
        panel.actions.onFullScreen = { [weak self] window in self?.toggleFullScreen(window) }
        panel.actions.onTile = { [weak self] window, tile in self?.tile(window, tile) }
        panel.actions.onNewWindow = { [weak self] in self?.newWindow() }
        panel.actions.onQuitApp = { [weak self] in self?.quitApp() }
        panel.actions.onHideApp = { [weak self] in self?.hideApp() }
        panel.actions.onMinimizeAll = { [weak self] in self?.minimizeAll() }
        panel.actions.onCloseAll = { [weak self] in self?.closeAll() }
        panel.actions.onOpen = { [weak self] url in self?.openItem(url) }
        panel.actions.onMediaCommand = { [weak self] in self?.nativePreviews.send($0) }
        panel.actions.onMusicAllow = { [weak self] in
            guard let self, let player = self.preview.music else { return }
            self.preferences.musicFullControls = true
            player.configure(fullControls: true)
            _ = Task { await player.allowFullControls(request: player.permissionRequest()) }
        }
        panel.actions.onMusicOpen = {
            if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: DockMusicSource.bundleID) {
                DesktopServices.automatic.open(url)
            }
        }
        panel.actions.onMediaSeek = { [weak self] in self?.nativePreviews.seek(to: $0) }
        panel.actions.lyrics = lyrics
        panel.actions.onReveal = { url in DesktopServices.automatic.reveal([url]) }
        panel.actions.onDrillFolder = { [weak self] url in self?.drillFolder(url) }
        panel.actions.onFolderBack = { [weak self] in self?.folderBack() }
        panel.actions.onRetryFolder = { [weak self] in _ = self?.retryFolderListing() }
        panel.actions.onShake = { [weak self] window in self?.shakeOthers(window) }
        panel.actions.onSwipeMinimize = { [weak self] window, minimize in
            self?.swipeMinimize(window, minimize)
        }
        panel.actions.onRemindersAuth = { [weak self] in
            _ = Task { @MainActor [weak self] in
                await SetupModel.requestReminders()
                self?.nativePreviews.reminders?.refresh()
            }
        }
        panel.actions.onReminderComplete = { [weak self] in self?.nativePreviews.reminders?.complete($0) }
        panel.actions.onReminderAdd = { [weak self] in self?.nativePreviews.reminders?.add($0) ?? false }
        panel.actions.onRemindersOpen = { Self.openNativeApp("com.apple.reminders") }
        panel.actions.onShortcutRun = { [weak self] in self?.nativePreviews.shortcuts?.run($0) }
        panel.actions.onShortcutOpen = { name in
            if let url = DockShortcutsPreview.openURL(name) { DesktopServices.automatic.open(url) }
        }
        panel.actions.onShortcutsOpen = { Self.openNativeApp("com.apple.shortcuts") }
        panel.actions.onShortcutNew = {
            if let url = URL(string: "shortcuts://create-shortcut") { DesktopServices.automatic.open(url) }
        }
        panel.actions.onCalendarAuth = { [weak self] in self?.authorizeCalendar() }
        panel.actions.onCalendarView = { [weak self] view in
            guard let self else { return }
            self.preview.calendarListDay = nil
            self.preview.calendarView = view
            self.preferences.calendarView = view
            self.reframe(onlyIfResized: true, animate: true)
        }
        panel.actions.onCalendarDay = { [weak self] day in self?.selectCalendarDay(day) }
        panel.actions.onCalendarDateOpen = { [weak self] day in
            _ = Task { @MainActor [weak self] in await self?.showCalendarDate(day) }
        }
        panel.actions.onCalendarMonth = { [weak self] in self?.nativePreviews.showMonth($0) }
        panel.actions.onCalendarEvent = { event in
            if let url = event.calendarURL() { DesktopServices.automatic.open(url) }
        }
        panel.actions.onCalendarOpen = {
            if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: DockEnhanceMath.calendarBundleID) {
                DesktopServices.automatic.open(url)
            }
        }
        panel.actions.onNativeWindowsChange = { [weak self] in
            self?.reframe()
            self?.mirrorPreviewChars()
        }
        panel.actions.onCalendarJoin = { url in
            guard let url else { return }
            DesktopServices.automatic.open(url)
        }
        panel.actions.onDocumentDrop = { [weak self] url in self?.openDocumentInPreview(url) ?? false }
        panel.actions.onAnswered = { [weak self] in self?.reframe(onlyIfResized: true) }
        panel.actions.onMoveToDisplay = { [weak self] window, display in
            self?.move(window, toDisplay: display)
        }
        panel.actions.onHoverCard = { [weak self] window in self?.hoverCard(window) }
        panel.actions.onHoverCardEnd = { [weak self] window in self?.leaveCard(window) }
        panel.actions.onExcludeApp = { [weak self] in self?.excludePreviewedApp() }
        self.panel = panel
        wireShelf()
        return panel
    }

    /// A document card dropped on this preview: the previewed app
    /// opens the file — the same verb as dropping the document on the
    /// app's Dock tile, one panel nearer.
    private func openDocumentInPreview(_ url: URL) -> Bool {
        guard url.isFileURL,
              let bundleID = preview.bundleID,
              let appURL = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundleID)
        else { return false }
        DesktopServices.automatic.open([url], withApplicationAt: appURL,
                                configuration: NSWorkspace.OpenConfiguration())
        Self.log.notice("document handoff: \(url.lastPathComponent, privacy: .public) → \(bundleID, privacy: .public)")
        return true
    }

    /// What a hovered tile resolves to: a running app via the tile's
    /// `AXURL`/bundle id or a title match, else a bare "open me" card.
    /// A folder tile skips all of it and pops the directory's entries.
    private func fill(_ content: DockPreviewContent, for item: DockAXItem,
                      tile: PreviewTile, answer: PreviewAnswer) {
        defer { applyAgents(to: content) }
        let appURL = item.url
        content.folderURL = nil
        content.folderTrail = []
        content.folderEntries = []
        content.media = nil
        content.mediaPending = false
        content.calendarState = nil
        content.remindersState = nil
        content.remindersWriteNotice = nil
        content.shortcutsState = nil
        content.shortcutRuns = [:]
        content.nativeWindowsExpanded = false
        content.badge = item.badge
        if let key = agentGuard.armedKey { content.clearGuardNote(key) }
        content.armedWindowID = nil
        content.armedNote = nil
        content.pulsedWindowIDs = []
        content.headerNote = nil
        content.actionFailure = nil
        content.stillRunning = false
        agentGuard.reset()
        if item.kind == .folder {
            content.folderURL = appURL
            content.appName = appURL?.lastPathComponent ?? item.title ?? "Folder"
            // The generic folder glyph comes from LaunchServices — no
            // file access. `icon(forFile:)` would open the folder and,
            // on a TCC-gated path like Downloads, stall the main
            // thread seconds while the consent check pends. The real
            // icon upgrades with the entries off-actor.
            content.icon = NSWorkspace.shared.icon(for: .folder)
            content.folderEntries = []
            content.folderState = .loading
            content.bundleID = nil
            content.appURL = appURL
            content.processIdentifier = nil
            content.isRunning = false
            content.windows = []
            return
        }
        if item.kind == .minimizedWindow {
            fillMinimizedWindow(content, for: item, answer: answer)
            return
        }
        // An excluded app rests and earns nothing — DockDoor's app
        // filter. The tile reads as shown so the tick never retries.
        if tile.excluded {
            content.appName = item.title
                ?? appURL?.deletingPathExtension().lastPathComponent ?? "Dock item"
            content.icon = nil
            content.bundleID = nil
            content.appURL = nil
            content.processIdentifier = nil
            content.isRunning = false
            content.windows = []
            return
        }
        let running = tile.app
        content.appName = running?.name ?? item.title
            ?? appURL?.deletingPathExtension().lastPathComponent ?? "Dock item"
        content.bundleID = running?.bundleID ?? tile.bundleID
        content.appURL = running?.bundleURL ?? appURL
        content.processIdentifier = running?.pid
        content.isRunning = running != nil && !(running?.isTerminated ?? true)
        content.icon = running?.icon
            ?? appURL.map { DockIconResolver.icon(appURL: $0, pointSize: 64, scale: 2) }
        content.windows = narrowToDisplay(answer.windows)
        content.selectedWindowID = nil
    }

    /// An app's cards narrowed to the Dock's display when the card asks —
    /// DockDoor's per-monitor filter; the Dock is on the pointer's screen,
    /// and so are the windows worth previewing from it. Runs on main, on
    /// the list the lane brought back.
    private func narrowToDisplay(_ windows: [DockPreviewWindow]) -> [DockPreviewWindow] {
        guard preferences.previewThisDisplay, let display = DockDisplays.pointerDisplayQuartz() else { return windows }
        return DockEnhanceMath.onDisplay(windows, display: display)
    }

    /// Mark the cards whose windows host an agent session, and collect
    /// every live session the previewed app hosts for the header count,
    /// the ask rows and Quit's guard. Re-run whenever the card list
    /// changes under the panel.
    private func applyAgents(to content: DockPreviewContent) {
        let marks = agentMarks()
        let mapped = DockEnhanceMath.agentMap(windows: content.windows,
                                              bundleID: content.bundleID,
                                              marks: marks,
                                              soleAppWindows: isSoleAppWindow(content, marks: marks))
        content.agents = mapped.cards
        content.appAgents = mapped.app
    }

    /// Whether the previewed app-hosted agent's one card is its only
    /// window anywhere — the sole-window rule weighed as ⌥⇥ weighs it,
    /// against every window the window server lists for the app: other
    /// displays, other Spaces and the Dock count, though the display
    /// filter, AX and a minimized tile's own card leave them out.
    /// Asked only when the answer could mark a card.
    private func isSoleAppWindow(_ content: DockPreviewContent, marks: [DockAgentMark]) -> Bool {
        guard content.windows.count == 1, let pid = content.processIdentifier,
              let bundleID = content.bundleID, DockAgentMatch.appHostedBundleIDs.contains(bundleID),
              marks.contains(where: { $0.hosts.contains(bundleID) }) else { return false }
        let listed = DockSwitcherList.onScreenRows(running: [pid]).count
            + DockSwitcherList.offScreenRows(running: [pid]).count
        return listed <= 1
    }

    /// A minimized-window tile: the Dock gives the tile the window's
    /// title and frame but no `AXURL`, so the owning app resolves
    /// through the off-screen window list — the same read the ⌥⇥
    /// switcher does for its minimized rows. The preview shows just
    /// that window: the AX row when it matches (the card's verbs then
    /// act on the real window), else the tile itself — its `AXPress`
    /// IS the system's restore.
    private func fillMinimizedWindow(_ content: DockPreviewContent, for item: DockAXItem,
                                     answer: PreviewAnswer) {
        let title = item.title ?? "Window"
        content.appName = title
        content.bundleID = nil
        content.appURL = nil
        content.processIdentifier = nil
        content.isRunning = false
        content.icon = nil
        content.selectedWindowID = nil
        var card = DockPreviewWindow(id: 0, title: title, minimized: true,
                                     fullScreen: nil, frame: nil, element: item.element)
        // A tile with no usable title can't be matched to an owner —
        // the tile-backed card still previews and restores.
        guard let itemTitle = item.title, !itemTitle.isEmpty else {
            content.windows = [card]
            return
        }
        // The owner and its window list were found on the preview lane
        // (`DockMinimizedRead`); what is left here is the match.
        guard case .minimized(let found, let offRows) = answer,
              let pid = found.owner, let app = apps.forPID(pid) else {
            content.windows = [card]
            return
        }
        if let bundleID = app.bundleID,
           preferences.excludedBundleIDs.contains(bundleID) {
            // An excluded app rests and earns nothing — same rule the
            // app tiles follow.
            content.windows = []
            return
        }
        content.appName = app.name ?? title
        content.bundleID = app.bundleID
        content.appURL = app.bundleURL
        content.processIdentifier = pid
        content.isRunning = true
        content.icon = app.icon
        let rows = offRows.filter { $0.pid == pid && $0.title == itemTitle }
        // A same-titled window parked on another Space shares the
        // off-screen list; only a minimized one can be this tile.
        let matched = rows.compactMap { DockSwitcherList.match(row: $0, in: found.windows) }
        let minimizedHits = matched.filter(\.minimized)
        let hits = minimizedHits.isEmpty ? matched : minimizedHits
        if hits.count == 1 {
            content.windows = [hits[0]]
        } else {
            // Zero or several AX claimants — the tile-backed card keeps
            // the CG id and bounds so its thumbnail can still land.
            card.frame = rows.first?.bounds
            card.windowID = rows.first?.windowID
            content.windows = [card]
        }
    }

    // MARK: Verbs

    /// A window card's click — raise it and bring the app forward. With
    /// `keepOpen` (⌥-click) the panel stays and the raised card becomes
    /// the walked one, so the next ⌥-click, arrow or W carries on from it.
    /// The raise's AX writes run on the preview lane — a hung app costs it
    /// half a second, not main — and the app comes forward from main once
    /// they have landed, whatever the panel did meanwhile.
    private func pick(_ window: DockPreviewWindow, keepOpen: Bool = false) {
        let pid = preview.processIdentifier
        let raise = ax.raise
        ax.lane.run({ raise(window) }, then: {
            // Plain activate: `.activateAllWindows` brought every window
            // of the app forward and buried the one that was picked.
            WindowPresenter.automatic.perform { pid.flatMap { NSRunningApplication(processIdentifier: $0) }?.activate() }
        })
        guard keepOpen else {
            tracker.reset()
            hidePreview()
            return
        }
        preview.selectedWindowID = window.id
        mirrorPreviewChars()
        if let index = preview.windows.firstIndex(where: { $0.id == window.id }) {
            preview.windows[index].minimized = false
        }
    }

    /// ⌥`: the front app's windows on its own Dock tile, the next window
    /// already walked — a visual ⌘` that needs no pointer. Return raises
    /// the walked card, the arrows walk, W/M/F act; ⌥` again closes it.
    func previewFrontApp() {
        guard running, accessibilityTrusted, let front = frontApp(),
              front.pid != ProcessInfo.processInfo.processIdentifier,
              let dock = dockPID() else { return }
        if frontAppRequest?.pid == front.pid {
            frontAppRequest = nil
            return
        }
        // The Dock's list and tiles are walked on the preview lane; the
        // keystroke returns at once and the card lands when the read does.
        let generationAtRequest = generation
        let requestID = UUID()
        frontAppRequest = (requestID, front.pid)
        let read = ax.dockTiles
        ax.lane.run({ read(dock) }, then: { [weak self] reading in
            guard let self, self.frontAppRequest?.id == requestID else { return }
            self.frontAppRequest = nil
            guard self.running, self.accessibilityTrusted,
                  self.generation == generationAtRequest else { return }
            guard let reading else {
                AppleDockReader.forgetDockPID()
                return
            }
            self.finishPreviewFrontApp(front, reading)
        })
    }

    /// ⌥`'s second half, once the Dock's tiles are in hand.
    private func finishPreviewFrontApp(_ front: (pid: pid_t, bundleURL: URL?, name: String?),
                                       _ reading: DockTileReading) {
        let now = mediaNow()
        cachedList = (reading.list.element, reading.frame, now)
        let items = reading.items
        cachedItems = (reading.frame, items, now)
        guard let index = DockEnhanceMath.frontTileIndex(
            bundleURL: front.bundleURL, name: front.name,
            tiles: items.map { ($0.url, $0.title, $0.kind == .app) }) else { return }
        let item = items[index]
        if keyboardPinned, tracker.shown == item.hoverID {
            tracker.reset()
            hidePreview()
            return
        }
        tracker.reset()
        tracker.summon(item.hoverID, now: now)
        // The walk starts once the app's list lands; a tile with nothing
        // to preview lands no walk.
        showPreview(for: item, keyboardOpened: true)
    }

    /// A key the switcher's tap ate for the floating preview — Esc
    /// closes it, the rest feed the same card walk the watchers'
    /// `onKey` runs. Unlike that path this needs no pointer on the
    /// panel: a preview resting open over the Dock still answers.
    private func previewTapKey(_ code: Int64) {
        if code == 53 {
            tracker.reset()
            hidePreview()
        } else {
            _ = panelKey(UInt16(code))
        }
    }

    /// An action key the tap ate for the preview: W closes the walked
    /// card (agent-guarded like ×), M minimizes or restores it, F flips
    /// full screen, ⌥←/⌥→ tile it into a half, Space plays or pauses
    /// the player row.
    private func previewAction(_ action: String) {
        if action == " " {
            nativePreviews.send(.togglePlayPause)
            return
        }
        guard let id = preview.selectedWindowID,
              let window = preview.windows.first(where: { $0.id == id }) else { return }
        switch action {
        case "w": close(window)
        case "m": toggleMinimized(window)
        case "f": toggleFullScreen(window)
        case "tile-left": tile(window, .leftHalf)
        case "tile-right": tile(window, .rightHalf)
        default: break
        }
    }

    /// The action keys to ask the tap for: the window verbs, tiling and
    /// Return only once a card is walked (the bare arrows are already
    /// the preview's), Space only while the pointer rests on a panel
    /// showing a player. Anything else keeps typing into the front app.
    static func previewChars(walked: Bool, media: Bool, pointerInPanel: Bool) -> Set<String> {
        var chars: Set<String> = walked ? ["w", "m", "f", SwitcherKeyTap.walkedMarker] : []
        if media && pointerInPanel { chars.insert(" ") }
        return chars
    }

    /// Hand the tap the keys the preview wants now — on every tick, and
    /// at once when a walk starts, so a Return pressed straight after
    /// the arrow is already the preview's.
    private func mirrorPreviewChars(pointerInPanel inPanel: Bool? = nil) {
        let chars = tracker.shown == nil ? [] : Self.previewChars(
            walked: preview.selectedWindowID != nil, media: preview.media != nil || preview.music?.canControl == true,
            pointerInPanel: inPanel ?? pointerInPanel())
        guard chars != mirroredChars else { return }
        mirroredChars = chars
        switcher.setPreviewChars(chars)
    }

    /// Arrows walk the window cards while the pointer rests on the
    /// panel — ←/→ between cards, ↓/↑ in the compact list — and Return
    /// raises the walked one. DockDoor's keyboard path over the same
    /// non-activating surface.
    private func panelKey(_ keyCode: UInt16) -> Bool {
        let windows = preview.windows
        guard !windows.isEmpty else { return false }
        switch keyCode {
        case 123, 124, 125, 126: // ← → ↓ ↑
            let current = windows.firstIndex { $0.id == preview.selectedWindowID }
            let delta = (keyCode == 123 || keyCode == 126) ? -1 : 1
            let next = current.map {
                ($0 + delta + windows.count) % windows.count
            } ?? (delta > 0 ? 0 : windows.count - 1)
            let wasCollapsed = !preview.showsWindows
            preview.selectedWindowID = windows[next].id
            if wasCollapsed { reframe() }
            mirrorPreviewChars()
            return true
        case 36, 76: // Return / keypad Enter
            guard let id = preview.selectedWindowID,
                  let window = windows.first(where: { $0.id == id }) else { return false }
            pick(window)
            return true
        default:
            return false
        }
    }

    /// The card's ×: close the window and drop its card; the panel
    /// stays so a person can close several in a row. A window hosting a
    /// working or waiting agent needs the press twice — a mis-click on a
    /// thumbnail must not end a mid-task session.
    private func close(_ window: DockPreviewWindow) {
        let live = preview.agents[window.id].flatMap { $0.isLive ? $0 : nil }
        let key = "close:\(window.id)"
        guard confirmGuard(key, guarded: live != nil) else {
            if let live {
                preview.armedWindowID = window.id
                preview.armedNote = DockAgentGuard.note(for: live, again: "× again to close")
                disarmLater(key)
            }
            return
        }
        preview.armedWindowID = nil
        preview.armedNote = nil
        // The close button's press runs on the preview lane. The card
        // leaves when the lane says it was made — by its id, and only if
        // the preview is still the one that asked.
        let generationAtPress = generation
        let closeWindow = ax.close
        ax.lane.run({ closeWindow(window) }, then: { [weak self] closed in
            guard let self, self.cardIndex(of: window.id, at: generationAtPress) != nil else { return }
            self.preview.actionFailure = closed ? nil : "Could not close this window. Try again."
            guard closed else { self.reframe(); return }
            self.preview.windows.removeAll { $0.id == window.id }
            if self.preview.windows.isEmpty {
                self.tracker.reset()
                self.hidePreview()
            } else {
                self.reframe()
            }
        })
    }

    /// Where a card stands now, for a verb whose write finished on the
    /// preview lane: nil when the preview has moved on since the press
    /// (hidden, or retargeted to another tile) or the card has left the
    /// list. A verb's result lands only where this answers.
    private func cardIndex(of id: Int, at generationAtPress: Int) -> Int? {
        guard generation == generationAtPress else { return nil }
        return preview.windows.firstIndex { $0.id == id }
    }

    /// The card's –: minimize, or bring a minimized window back.
    private func toggleMinimized(_ window: DockPreviewWindow) {
        let target = !window.minimized
        let generationAtPress = generation
        let setMinimized = ax.setMinimized
        ax.lane.run({ setMinimized(window, target) }, then: { [weak self] done in
            guard let self,
                  let index = self.cardIndex(of: window.id, at: generationAtPress) else { return }
            self.preview.actionFailure = done ? nil : (target
                ? "Could not minimize this window. Try again."
                : "Could not restore this window. Try again.")
            if done { self.preview.windows[index].minimized = target }
            self.reframe()
        })
    }

    /// The card's fullscreen verb — toggles the window's own
    /// `AXFullScreen` and keeps the panel up so several windows can
    /// be flipped in a row.
    private func toggleFullScreen(_ window: DockPreviewWindow) {
        // The state read and the write are both the lane's: the answer is
        // the state the window now has, nil where it offers none or
        // refused.
        let generationAtPress = generation
        let current = ax.fullScreen
        let setFullScreen = ax.setFullScreen
        ax.lane.run({ () -> Bool? in
            guard let now = current(window), setFullScreen(window, !now) else { return nil }
            return !now
        }, then: { [weak self] flipped in
            guard let self,
                  let index = self.cardIndex(of: window.id, at: generationAtPress) else { return }
            self.preview.actionFailure = flipped == nil ? "Could not change full screen. Try again." : nil
            if let flipped { self.preview.windows[index].fullScreen = flipped }
            self.reframe()
        })
    }

    /// The context menu's tile: snap the window into a half or quarter
    /// of the screen the preview is over — DockDoor's grid, minus the
    /// drag. A minimized window stands back up first, and the panel
    /// stays so the rest of the set can still be worked.
    private func tile(_ window: DockPreviewWindow, _ tile: DockTile) {
        // No screen (every display gone mid-hotplug): nowhere to tile to.
        guard let screen = NSScreen.screens.first(where: { $0.frame.contains(NSEvent.mouseLocation) })
                ?? NSScreen.main ?? NSScreen.screens.first else { return }
        let visible = screen.visibleFrame
        // visibleFrame is AppKit — flip it into the Quartz space the
        // AX writes expect before carving it.
        let quartz = CGRect(x: visible.minX,
                            y: DockDisplays.primaryHeight() - visible.maxY,
                            width: visible.width, height: visible.height)
        let frame = DockEnhanceMath.tileFrame(tile, in: quartz)
        position(window, failure: "Could not tile this window. Try again.") { _ in frame }
    }

    /// The context menu's Move To: the window keeps its size (clamped
    /// to fit) and lands centred on the other display's visible frame.
    private func move(_ window: DockPreviewWindow, toDisplay id: CGDirectDisplayID) {
        guard let display = DockDisplays.all().first(where: { $0.id == id }) else { return }
        let visible = DockEnhanceMath.appKitRect(display.screen.visibleFrame,
                                                 mainScreenHeight: DockDisplays.primaryHeight())
        // The window's own frame may need one AX read; it and the writes
        // are the lane's.
        let frameOf = ax.frame
        position(window, failure: "Could not move this window. Try again.") { window in
            let current = frameOf(window) ?? CGRect(origin: .zero, size: visible.size)
            return DockEnhanceMath.moveFrame(current, to: visible)
        }
    }

    /// Restore before positioning. A refused restore stops the move;
    /// a refused frame write still records a restore that succeeded.
    /// Read the resulting frame instead of assuming the app used it.
    func position(_ window: DockPreviewWindow, failure: String,
                  target: @escaping @Sendable (DockPreviewWindow) -> CGRect) {
        let generationAtPress = generation
        let setMinimized = ax.setMinimized
        let setFrame = ax.setFrame
        let frameOf = ax.frame
        ax.lane.run({ () -> (restored: Bool, positioned: Bool, frame: CGRect?) in
            let restored = !window.minimized || setMinimized(window, false)
            guard restored else { return (false, false, nil) }
            let positioned = setFrame(window, target(window))
            var updated = window
            updated.frame = nil
            return (true, positioned, frameOf(updated))
        }, then: { [weak self] result in
            guard let self, let index = self.cardIndex(of: window.id, at: generationAtPress) else { return }
            self.preview.actionFailure = result.positioned ? nil : failure
            if result.restored { self.preview.windows[index].minimized = false }
            if let frame = result.frame { self.preview.windows[index].frame = frame }
            self.reframe()
        })
    }

    /// The header's "New": the app's New Window. The live list usually lands
    /// the new card by itself; a beat later the same refresh runs once
    /// more for apps that post no window-created notification. An app
    /// with no New Window menu item gets a line saying so, and no refresh
    /// waits for a window that was never asked for.
    private func newWindow() {
        // The app comes forward from here; the menu walk and the press are
        // the preview lane's: up to half a second a menu item against a
        // busy app, and never ahead of or behind a ⌘⇥ commit.
        guard let pid = preview.processIdentifier else { return }
        WindowPresenter.automatic.perform { NSRunningApplication(processIdentifier: pid)?.activate() }
        let press = ax.newWindow
        let generationAtNew = generation
        ax.lane.run({ press(pid) }, then: { [weak self] result in
            self?.newWindowPressed(result, generation: generationAtNew)
        })
    }

    /// The wait after a New press before the list is read once more.
    @ObservationIgnored var newWindowSettle: Duration = .milliseconds(600)

    /// The press's answer, back on main: a note when nothing was pressed,
    /// else the one late refresh.
    private func newWindowPressed(_ result: AppleDockReader.NewWindowPress, generation generationAtNew: Int) {
        guard generation == generationAtNew else { return }
        preview.actionFailure = result.failureNote
        guard result == .pressed else {
            reframe()
            return
        }
        let settle = newWindowSettle
        _ = Task { @MainActor [weak self] in
            try? await Task.sleep(for: settle)
            guard let self, self.generation == generationAtNew else { return }
            self.refreshLiveWindows(force: true)
        }
    }

    /// The header's "Quit" — a plain terminate. An app still running a
    /// beat later turns the disc into Force Quit, and the next press
    /// force-terminates. An app hosting a working or waiting agent asks
    /// first: quitting Ghostty ends every session in it.
    private func quitApp() {
        let key = "quit:\(preview.processIdentifier ?? 0)"
        let live = preview.appAgents.first(where: \.isLive)
        guard confirmGuard(key, guarded: live != nil) else {
            if let live {
                preview.armQuitNote(DockAgentGuard.note(
                    for: live, again: "Quit again to quit \(preview.appName)"))
                disarmLater(key)
                reframe()
            }
            return
        }
        guard let app = preview.processIdentifier
            .flatMap({ NSRunningApplication(processIdentifier: $0) }) else { return }
        if preview.stillRunning {
            // The second Quit on an app that ignored the first is the
            // force the header now offers.
            app.forceTerminate()
            tracker.reset()
            hidePreview()
            return
        }
        app.terminate()
        // Quit is a request. The panel stays a beat: an app that goes
        // takes its cards with it (the live list hides the panel); one
        // that blocks the quit, or keeps running in the background —
        // macOS 27's gray dot — gets an honest "still running" and a
        // Force Quit instead of a panel that closed as if it worked.
        preview.headerNote = "Quitting…"
        reframe()
        let generationAtQuit = generation
        let name = preview.appName
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.quitFollowThrough) { [weak self] in
            guard let self, self.generation == generationAtQuit else { return }
            if app.isTerminated {
                self.tracker.reset()
                self.hidePreview()
            } else {
                self.preview.stillRunning = true
                self.preview.headerNote = "\(name) is still running — Quit again to force it"
                self.reframe()
            }
        }
    }

    private func confirmGuard(_ key: String, guarded: Bool) -> Bool {
        let previous = agentGuard.armedKey
        let confirmed = preview.confirmGuard(key, guarded: guarded, now: CACurrentMediaTime(),
                                             guardState: &agentGuard)
        if let previous, previous != agentGuard.armedKey {
            reframe()
        }
        return confirmed
    }

    /// A guarded verb's first press lapses with the guard's window —
    /// the ring and the note go with it unless the press was repeated.
    private func disarmLater(_ key: String) {
        let generationAtArm = generation
        Task { @MainActor [weak self] in
            try? await Task.sleep(for: .seconds(DockAgentGuard.window))
            guard let self, self.generation == generationAtArm,
                  self.agentGuard.expire(key, now: CACurrentMediaTime()) else { return }
            self.preview.clearGuardNote(key)
            self.reframe()
        }
    }

    /// DockDoor's minimise-all: every open window of the previewed app
    /// goes to the Dock in one verb. Minimized rows are left alone.
    private func minimizeAll() {
        let open = preview.windows.filter { !$0.minimized }
        guard !open.isEmpty else { return }
        // One lane job for the whole verb; the cards that took it are
        // marked by id when it lands.
        let generationAtPress = generation
        let setMinimized = ax.setMinimized
        ax.lane.run({ open.filter { setMinimized($0, true) }.map(\.id) }, then: { [weak self] done in
            guard let self, self.generation == generationAtPress else { return }
            let present = Set(self.preview.windows.map(\.id))
            let failed = Set(open.map(\.id)).subtracting(done).intersection(present)
            self.preview.actionFailure = Self.failureNote(count: failed.count, action: "minimize")
            for id in done {
                guard let index = self.cardIndex(of: id, at: generationAtPress) else { continue }
                self.preview.windows[index].minimized = true
            }
            self.reframe()
        })
    }

    /// Close-all: every window of the previewed app closes in one verb
    /// — quit's gentler sibling, the app stays running windowless.
    /// Closed cards drop; the panel stays while windows remain so a
    /// person can keep working the set. Windows hosting a working or
    /// waiting agent are skipped, and the header says so.
    private func closeAll() {
        // The split is made here, on main, at the press: a window that
        // hosts a live agent never goes to the lane. One lane job closes
        // the rest and answers with the ids that would not close.
        let split = DockEnhanceMath.closable(preview.windows, agents: preview.agents)
        let targets = split.close
        let keptCount = split.keep.count
        let generationAtPress = generation
        let closeWindow = ax.close
        ax.lane.run({ targets.filter { !closeWindow($0) }.map(\.id) }, then: { [weak self] failed in
            guard let self, self.generation == generationAtPress else { return }
            // Only what closed leaves, by id: a window a live refresh
            // added meanwhile was never asked to close and stays.
            let closed = Set(targets.map(\.id)).subtracting(failed)
            self.preview.windows.removeAll { closed.contains($0.id) }
            let remainingFailures = self.preview.windows.filter { failed.contains($0.id) }.count
            self.preview.actionFailure = Self.failureNote(count: remainingFailures, action: "close")
            if keptCount > 0 {
                self.preview.headerNote = keptCount == 1
                    ? "Kept the window an agent is running in"
                    : "Kept \(keptCount) windows agents are running in"
            }
            if self.preview.windows.isEmpty {
                self.tracker.reset()
                self.hidePreview()
            } else {
                self.reframe()
            }
        })
    }

    private static func failureNote(count: Int, action: String) -> String? {
        guard count > 0 else { return nil }
        let windows = count == 1 ? "1 window" : "\(count) windows"
        return "Could not \(action) \(windows). Try again."
    }

    /// Aero shake — minimise the rest of the app's windows, or bring
    /// them all back when the shaken card is the only one left up.
    private func shakeOthers(_ window: DockPreviewWindow) {
        guard let plan = DockEnhanceMath.shakePlan(preview.windows, shaken: window.id) else { return }
        let targets = plan.targets
        let minimize = plan.minimize
        let generationAtPress = generation
        let setMinimized = ax.setMinimized
        ax.lane.run({ targets.filter { setMinimized($0, minimize) }.map(\.id) }, then: { [weak self] done in
            guard let self, self.generation == generationAtPress else { return }
            let present = Set(self.preview.windows.map(\.id))
            let failed = Set(targets.map(\.id)).subtracting(done).intersection(present)
            self.preview.actionFailure = Self.failureNote(count: failed.count, action: minimize ? "minimize" : "restore")
            var changed = Set<Int>()
            for id in done {
                guard let index = self.cardIndex(of: id, at: generationAtPress) else { continue }
                self.preview.windows[index].minimized = minimize
                changed.insert(id)
            }
            self.acknowledge(changed)
            self.reframe()
        })
    }

    /// A vertical flick on a card — down minimises, up restores.
    private func swipeMinimize(_ window: DockPreviewWindow, _ minimize: Bool) {
        guard window.minimized != minimize else { return }
        let generationAtPress = generation
        let setMinimized = ax.setMinimized
        ax.lane.run({ setMinimized(window, minimize) }, then: { [weak self] done in
            guard let self,
                  let index = self.cardIndex(of: window.id, at: generationAtPress) else { return }
            self.preview.actionFailure = done ? nil : (minimize
                ? "Could not minimize this window. Try again."
                : "Could not restore this window. Try again.")
            if done {
                self.preview.windows[index].minimized = minimize
                self.acknowledge([window.id])
            }
            self.reframe()
        })
    }

    /// A shake or flick landed: a level-change tick under the trackpad
    /// and a brief dip on the cards it moved — a hidden gesture says it
    /// worked, and on which windows, without a word on screen.
    private func acknowledge(_ ids: Set<Int>) {
        guard !ids.isEmpty else { return }
        NSHapticFeedbackManager.defaultPerformer.perform(.levelChange, performanceTime: .now)
        pulseToken &+= 1
        let token = pulseToken
        preview.pulsedWindowIDs = ids
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.pulseLength) { [weak self] in
            guard let self, self.pulseToken == token else { return }
            self.preview.pulsedWindowIDs = []
        }
    }

    static let pulseLength: TimeInterval = 0.3
    @ObservationIgnored private var pulseToken = 0

    /// A folder pop click — the entry (or the folder itself) opens.
    private func openItem(_ url: URL) {
        DesktopServices.automatic.open(url)
        tracker.reset()
        hidePreview()
    }

    /// Start readers after the panel's first presentation. Tests inject synthetic sources.
    func startNativePreviews() {
        nativePreviews.onChange = { [weak self] in self?.nativePreviewChanged() }
        nativePreviews.start(content: preview, settings: preferences.read())
    }

    private var previewHasContent: Bool {
        !preview.windows.isEmpty || preview.folderURL != nil || preview.hasNativeCard || preview.mediaPending
    }

    private func nativePreviewChanged() {
        syncPreviewSize()
        reframe(onlyIfResized: true, animate: true)
        mirrorPreviewChars()
        guard !previewHasContent else { return }
        // Subscribe can deliver synchronously, before its token is stored. Close on the next turn.
        DispatchQueue.main.async { [weak self] in
            guard let self, self.previewUp, !self.previewHasContent else { return }
            // Keep the hover shown so an empty source is not retried until the pointer leaves.
            self.hidePreview()
        }
    }

    func syncNativePreviews() {
        guard previewUp else { return }
        syncPreviewSize()
        nativePreviews.update(settings: preferences.read())
    }

    func syncPreviewSize() {
        let size = preferences.read().previewSize(for: preview.bundleID, isMedia: preview.media != nil)
        guard size != preview.previewSize else { return }
        preview.previewSize = size
        panel?.apply(size.metrics)
        reframe(onlyIfResized: true, animate: true)
    }

    func selectCalendarDay(_ day: Date) {
        preview.calendarSelectedDay = day
        preview.calendarListDay = day
        let calendar = nativePreviews.calendar.calendar
        preview.calendarMonth = calendar.dateInterval(of: .month, for: day)?.start ?? day
        preview.calendarView = .list
        preferences.calendarView = .list
        reframe(onlyIfResized: true, animate: true)
    }

    func showCalendarDate(_ day: Date) async {
        let openedGeneration = generation
        do { try await openCalendarDate(day) }
        catch DockCalendarDateOpener.Failure.denied {
            guard generation == openedGeneration else { return }
            preview.actionFailure = "Allow JR-Bar to control Calendar in Privacy & Security › Automation."
            reframe(onlyIfResized: true, animate: true)
        } catch {
            guard generation == openedGeneration else { return }
            preview.actionFailure = "Couldn't show that date in Calendar. Try again."
            reframe(onlyIfResized: true, animate: true)
        }
    }

    private static func openNativeApp(_ bundleID: String) {
        if let url = NSWorkspace.shared.urlForApplication(withBundleIdentifier: bundleID) {
            DesktopServices.automatic.open(url)
        }
    }

    private func authorizeCalendar() {
        let generationAtAuth = generation
        Task { @MainActor [weak self] in
            await SetupModel.requestCalendar()
            guard let self, self.generation == generationAtAuth else { return }
            self.nativePreviews.calendar.refresh()
        }
    }

    /// A folder pop's contents: top-level entries in the tile's own
    /// arrangement (`DockFolderSort` — Name is directories first, then
    /// Finder's name order). Hidden files are skipped, like Finder's
    /// default view. A date or kind sort reads one attribute per entry
    /// (`getattrlist`, no file is opened) before the cap, so the newest
    /// file is never the one cut.
    ///
    /// Runs OFF the main actor (the pop shows Loading… until it
    /// lands). The listing uses `atPath:` — a bare readdir — because
    /// the URL variant's resource prefetch opens every file, and one
    /// Reads names via POSIX `opendir`/`readdir` rather than
    /// `contentsOfDirectory`: the Foundation enumerator's `DirEnumRead`
    /// holds a syscall open in a way an EndpointSecurity client (e.g.
    /// Defender) or a pending TCC consent can stall for seconds.
    /// `readdir` needs one `opendir` and `d_type` carries the
    /// directory flag for free — still one `open` per call, so this
    /// must stay off the caller's thread.
    ///
    /// Capped at 60: the pop is a quick-open surface, not Finder.
    nonisolated static func folderListing(of url: URL, sort: DockFolderSort = .name) -> DockFolderListing {
        let policy = ExternalFilePolicy(home: NSHomeDirectory(), dockFolders: [url.standardizedFileURL.path])
        guard policy.allows(url) else { return DockFolderListing(failed: true) }
        guard policy.available(url) else {
            let denied = errno == EACCES || errno == EPERM
            return DockFolderListing(denied: denied, failed: !denied)
        }
        guard let dir = opendir(url.path) else {
            // Downloads/Desktop/Documents gate behind Files-and-Folders
            // consent — the denial surfaces as EACCES/EPERM, or EINTR
            // when the auth upcall can't present its prompt.
            let e = errno
            let denied = e == EACCES || e == EPERM || e == EINTR
            return DockFolderListing(denied: denied, failed: !denied)
        }
        defer { closedir(dir) }
        var rows: [DockFolderSort.Row] = []
        while let ent = readdir(dir) {
            let name = withUnsafePointer(to: &ent.pointee.d_name) {
                $0.withMemoryRebound(to: CChar.self, capacity: 256) {
                    String(cString: $0)
                }
            }
            guard name != ".", name != "..", !name.hasPrefix("."),
                  policy.available(url.appendingPathComponent(name)) else { continue }
            rows.append(.init(name: name, url: url.appendingPathComponent(name),
                              isDir: ent.pointee.d_type == DT_DIR))
        }
        let key = sort.resourceKey
        func value(_ entry: URL) -> URLResourceValues? {
            guard let key else { return nil }
            return try? entry.resourceValues(forKeys: [key])
        }
        let capped = sort.arrange(
            rows,
            date: { entry in
                let values = value(entry)
                switch sort {
                case .dateAdded: return values?.addedToDirectoryDate
                case .dateModified: return values?.contentModificationDate
                case .dateCreated: return values?.creationDate
                default: return nil
                }
            },
            kind: { value($0)?.localizedTypeDescription }).prefix(60)
        return DockFolderListing(
            entries: capped.enumerated().map { index, row in
                DockFolderEntry(id: index, name: row.name, url: row.url,
                                icon: NSWorkspace.shared.icon(forFile: row.url.path),
                                isDirectory: row.isDir)
            },
            folderIcon: NSWorkspace.shared.icon(forFile: url.path))
    }

    /// The test seam — the entries half of `folderListing`.
    nonisolated static func folderEntries(of url: URL) -> [DockFolderEntry] {
        folderListing(of: url).entries
    }

    /// DockDoor's quick-quit: ⌘+right-click a Dock icon terminates the
    /// app, ⌘⌥+right-click force-quits it. The switcher's tap eats the
    /// click on a running app's tile so Apple's menu never pops over
    /// the quit; this global monitor path (AppKit point) is the
    /// fallback while the tap's mirrored tiles are stale.
    private func quickQuit(at point: NSPoint, force: Bool) {
        quickQuit(axPoint: DockEnhanceMath.axPoint(point, mainScreenHeight: DockDisplays.primaryHeight()),
                  force: force)
    }

    private func quickQuit(axPoint: CGPoint, force: Bool) {
        // The tap and the fallback monitor can both see one click; the
        // second report of the same press is the same press — never the
        // confirming second click an agent guard waits for.
        let now = CACurrentMediaTime()
        if let last = lastQuickQuit, now - last.at < 0.3,
           hypot(last.point.x - axPoint.x, last.point.y - axPoint.y) < 3 { return }
        lastQuickQuit = (axPoint, now)
        guard running, accessibilityTrusted, !presence.parked, !quickQuitReadPending,
              let pid = dockPID() else { return }
        quickQuitReadPending = true
        let read = ax.dockTiles
        ax.lane.run({ read(pid) }, then: { [weak self] reading in
            guard let self else { return }
            self.quickQuitReadPending = false
            guard self.running, self.accessibilityTrusted, !self.presence.parked,
                  self.dockPID() == pid, self.lastQuickQuit?.at == now else { return }
            self.landTileReading(reading, at: CACurrentMediaTime())
            guard let item = self.cachedTile(at: axPoint) else { return }
            self.quickQuit(item: item, force: force)
        })
    }

    private func quickQuit(item: DockAXItem, force: Bool) {
        guard item.kind == .app, let appURL = item.url,
              let bundleID = ExternalFileMetadata.shared.bundleID(appURL),
              let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).first
        else { return }
        // Never let the verb reach our own family — a ⌘-click on our
        // own tile would self-terminate.
        guard app.processIdentifier != ProcessInfo.processInfo.processIdentifier,
              !MenuBarUtility.isOwnFamily(bundleID) else { return }
        let name = app.localizedName ?? "the app"
        // A reflexive quit must not end a mid-task agent run: a terminal
        // or IDE hosting a working or waiting session asks for the same
        // click twice.
        let live = agentMarks().first { $0.hosts.contains(bundleID) && $0.isLive }
        let key = "quickquit:\(app.processIdentifier)"
        guard confirmGuard(key, guarded: live != nil) else {
            if let live {
                showToast(DockAgentGuard.note(for: live, again: "⌘-right-click again to quit"),
                          over: item, duration: DockAgentGuard.window)
            }
            return
        }
        Self.log.notice("quick quit: \(bundleID, privacy: .public) force=\(force, privacy: .public)")
        if force { app.forceTerminate() } else { app.terminate() }
        tracker.reset()
        hidePreview()
        showToast(force ? "Force quit \(name)" : "Quit \(name)", over: item)
        // Quit is a request: an app that blocks it, or keeps running in
        // the background (macOS 27's gray dot), says so rather than the
        // toast claiming a quit that never happened.
        guard !force else { return }
        DispatchQueue.main.asyncAfter(deadline: .now() + Self.quitFollowThrough) { [weak self] in
            guard let self, !app.isTerminated else { return }
            self.showToast("\(name) is still running — ⌘⌥-right-click to force quit", over: item,
                           duration: 2.4)
        }
    }

    /// The tile under an AppKit point, when it's over the Dock, handed to
    /// `then` — or `miss` when there is none. The gesture monitors call this
    /// for every click or scroll anywhere, so a point outside the cached
    /// reach answers at once and a tile read the tick just made (inside
    /// `itemsTTL`) answers from memory. Only a point over the Dock with no
    /// fresh read pays the AX walk, and that walk runs on the preview lane:
    /// `then` lands on main when it answers, never a main-thread wait on the
    /// Dock.
    func withTile(at point: NSPoint, miss: (@MainActor () -> Void)? = nil,
                  then: @escaping @MainActor (DockAXItem) -> Void) {
        let axPoint = DockEnhanceMath.axPoint(point, mainScreenHeight: DockDisplays.primaryHeight())
        guard accessibilityTrusted else { miss?(); return }
        if let cached = cachedList, !Self.listReach(of: cached.frame).contains(axPoint) { miss?(); return }
        let now = mediaNow()
        if let list = cachedList, let items = cachedItems, items.listFrame == list.frame,
           now >= list.at, now - list.at < Self.itemsTTL, now >= items.at, now - items.at < Self.itemsTTL {
            guard Self.listReach(of: list.frame).contains(axPoint),
                  let item = items.items.first(where: { $0.frame.contains(axPoint) }) else { miss?(); return }
            then(item)
            return
        }
        guard let dock = dockPID() else { miss?(); return }
        let read = ax.dockTiles
        ax.lane.run({ read(dock) }, then: { [weak self] reading in
            guard let self, self.running else { return }
            guard let reading else {
                // A Dock that relaunched unannounced answers nothing at the
                // pid kept for it — the next read asks the workspace again.
                AppleDockReader.forgetDockPID()
                self.cachedList = nil
                self.cachedItems = nil
                miss?()
                return
            }
            let landed = mediaNow()
            self.cachedList = (reading.list.element, reading.frame, landed)
            self.cachedItems = (reading.frame, reading.items, landed)
            guard Self.listReach(of: reading.frame).contains(axPoint),
                  let item = reading.items.first(where: { $0.frame.contains(axPoint) }) else { miss?(); return }
            then(item)
        })
    }

    /// The Middle Click trigger: a middle click on a tile opens its
    /// preview at once; the same click on the tile already shown closes it.
    func middleClick(at point: NSPoint) {
        guard running, preferences.previewTrigger == .middleClick else { return }
        withTile(at: point) { [weak self] item in
            guard let self, self.running, self.preferences.previewTrigger == .middleClick else { return }
            if self.tracker.shown == item.hoverID {
                self.tracker.reset()
                self.hidePreview()
                return
            }
            if case .show = self.tracker.summon(item.hoverID, now: CACurrentMediaTime()) {
                self.showPreview(for: item)
            }
        }
    }

    /// Scroll on a Dock icon — HyperDock's classic: a deliberate scroll
    /// up opens that app's preview without the rest, a scroll down hides
    /// the app. The flick threshold is the cards' own, so a brush of the
    /// wheel on the way past does nothing.
    func scroll(at point: NSPoint, deltaY: CGFloat, inverted: Bool, now: TimeInterval) {
        guard running, preferences.scrollGestures else {
            scrollTile = nil
            return
        }
        withTile(at: point, miss: { [weak self] in self?.scrollTile = nil }) { [weak self] item in
            self?.scroll(over: item, deltaY: deltaY, inverted: inverted, now: now)
        }
    }

    private func scroll(over item: DockAXItem, deltaY: CGFloat, inverted: Bool, now: TimeInterval) {
        guard running, preferences.scrollGestures, item.kind == .app else {
            scrollTile = nil
            return
        }
        if scrollTile != item.hoverID {
            scrollTile = item.hoverID
            scrollFlick = DockEnhanceMath.SwipeAccumulator()
        }
        switch scrollFlick.note(deltaY: deltaY, inverted: inverted, now: now) {
        case .up:
            if case .show = tracker.summon(item.hoverID, now: CACurrentMediaTime()) {
                showPreview(for: item)
            }
        case .down:
            guard let url = item.url, let bundleID = ExternalFileMetadata.shared.bundleID(url),
                  !MenuBarUtility.isOwnFamily(bundleID),
                  let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).first,
                  app.processIdentifier != ProcessInfo.processInfo.processIdentifier else { return }
            if tracker.shown == item.hoverID {
                tracker.reset()
                hidePreview()
            }
            WindowPresenter.automatic.perform { app.hide() }
        case nil:
            break
        }
    }

    /// Click the front app's own Dock icon: its visible windows minimize
    /// through AX — the Windows-taskbar habit, on the Dock you already
    /// use. A click on a background app is the Dock's own activation; an
    /// app with nothing visible left is the Dock's own restore; neither
    /// is touched. Only plain clicks — a modified click is the Dock's.
    func clickToMinimize(at point: NSPoint, clickAt: TimeInterval) {
        guard running, preferences.clickToMinimize else { return }
        // Who was in front when the click landed — read now, before the
        // Dock's own activation and before the tile read comes back.
        let frontmostPID = frontApp()?.pid
        withTile(at: point) { [weak self] item in
            self?.minimizeFrontWindows(of: item, frontmostPID: frontmostPID, clickAt: clickAt)
        }
    }

    private func minimizeFrontWindows(of item: DockAXItem, frontmostPID: pid_t?, clickAt: TimeInterval) {
        guard running, preferences.clickToMinimize, item.kind == .app,
              let url = item.url, let bundleID = ExternalFileMetadata.shared.bundleID(url),
              !MenuBarUtility.isOwnFamily(bundleID),
              let app = NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).first,
              DockEnhanceMath.clickMinimizes(
                appPID: app.processIdentifier,
                frontmostPID: frontmostPID,
                lastActivation: lastActivation, clickAt: clickAt) else { return }
        // The window read and the writes are the preview lane's; a hung
        // app is not asked while the backoff rests it.
        let pid = app.processIdentifier
        guard !switcher.axSkips(pid, now: uptime()) else { return }
        let hoverID = item.hoverID
        let read = ax.read
        let setMinimized = ax.setMinimized
        ax.lane.run({ () -> (unresponsive: Bool, minimized: Bool) in
            let reading = read(pid, 0)
            guard !reading.unresponsive else { return (true, false) }
            let visible = reading.windows.filter { !$0.minimized }
            for window in visible { _ = setMinimized(window, true) }
            return (false, !visible.isEmpty)
        }, then: { [weak self] result in
            guard let self else { return }
            self.noteAX(pid, unresponsive: result.unresponsive)
            guard result.minimized, self.tracker.shown == hoverID else { return }
            self.tracker.reset()
            self.hidePreview()
        })
    }

    /// How long a plain quit gets before "still running" is the truth.
    static let quitFollowThrough: TimeInterval = 1.2
    @ObservationIgnored private var lastQuickQuit: (point: CGPoint, at: TimeInterval)?

    /// The glass line above a tile — what a gesture did, or why it waited.
    @ObservationIgnored private var toast: DockToastPanel?

    private func showToast(_ text: String, over item: DockAXItem, duration: TimeInterval = 1.4) {
        let mainHeight = DockDisplays.primaryHeight()
        let tile = DockEnhanceMath.appKitRect(item.frame, mainScreenHeight: mainHeight)
        let pointer = NSEvent.mouseLocation
        guard let screen = NSScreen.screens.first(where: { $0.frame.contains(pointer) })
                ?? NSScreen.screens.first(where: { $0.frame.contains(tile.origin) }) ?? NSScreen.main
        else { return }
        let listFrame = cachedList.map { DockEnhanceMath.appKitRect($0.frame, mainScreenHeight: mainHeight) } ?? tile
        let edge = DockEnhanceMath.dockEdge(listFrame: listFrame, screen: screen.frame)
        let anchor = magnificationOn
            ? DockEnhanceMath.magnifiedAnchor(tile: tile, edge: edge, pointer: pointer) : tile
        let panel = toast ?? DockToastPanel()
        toast = panel
        // Every toast follows a gesture on a Dock icon, so the swollen
        // icon counts even while a ⌥`-pinned preview is up.
        let place = placement.onDock(magnifying: magnificationOn)
        panel.show(text, over: anchor, edge: edge, screen: screen.frame, placement: place,
                   title: item.title ?? "", duration: duration)
    }

    /// The header's "Never Preview <App>": the app joins the exclusion
    /// list and the panel goes. The tracker keeps the tile as shown, so
    /// the resting pointer doesn't reopen what was just excluded.
    private func excludePreviewedApp() {
        guard let bundleID = preview.bundleID else { return }
        preferences.excludedBundleIDs = DockEnhanceMath.excluding(bundleID, from: preferences.excludedBundleIDs)
        hidePreview()
    }

    /// The header's "Hide" — the app's own ⌘H.
    private func hideApp() {
        preview.processIdentifier
            .flatMap { NSRunningApplication(processIdentifier: $0) }?
            .hide()
        tracker.reset()
        hidePreview()
    }

    /// The panel's content changed size (a card left): re-fit on the
    /// same tile, from the same edge, clamped to the same screen.
    /// `onlyIfResized` leaves a panel whose content still fits its frame
    /// where it is — a live retitle usually changes nothing it sizes by.
    private func reframe(onlyIfResized: Bool = false, animate: Bool = false) {
        guard let panel, panel.isVisible else { return }
        let place = placement
        let maximumSize = anchor.map {
            let item = anchorRect ?? anchorFrame(for: $0.item, edge: $0.edge, pointer: NSEvent.mouseLocation)
            return place.availableSize(anchor: item, edge: $0.edge, screen: $0.screen, title: preview.appName)
        } ?? panel.frame.size
        let size = panel.fittingSize(maximumSize: maximumSize)
        if onlyIfResized, size == panel.frame.size { return }
        guard let anchor else {
            var frame = panel.frame
            frame.origin.x += (frame.width - size.width) / 2
            frame.size = size
            panel.resize(to: frame, animated: animate)
            return
        }
        if animate {
            var frame = DockPreviewPanel.resizedFrame(panel.frame, size: size, edge: anchor.edge)
            let bounds = anchor.screen.insetBy(dx: 20, dy: 20)
            frame.origin.x = min(max(frame.minX, bounds.minX), bounds.maxX - frame.width)
            frame.origin.y = min(max(frame.minY, bounds.minY), bounds.maxY - frame.height)
            panel.resize(to: frame, animated: true)
            return
        }
        // The same anchor the show/hover path uses — under magnification
        // the AX frame is the unmagnified layout and the tile sits at
        // the pointer, so refitting on it jumped the panel off the icon.
        let itemFrame = anchorRect ?? anchorFrame(for: anchor.item, edge: anchor.edge,
                                                  pointer: NSEvent.mouseLocation)
        panel.hold(place)
        let frame = targetFrame(item: itemFrame, edge: anchor.edge, screen: anchor.screen, size: size,
                                placement: place)
        panel.resize(to: frame, animated: animate)
    }
}
