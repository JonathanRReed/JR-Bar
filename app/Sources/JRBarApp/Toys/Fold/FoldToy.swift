import JRBarUI
import AppKit
import CoreVideo
import JRBarCore
import Observation
import OSLog
import QuartzCore
import SwiftUI

/// Fold's decision chain lands in unified logging under
/// `devin.jrbar / fold` — `log stream --predicate 'subsystem ==
/// "devin.jrbar" && category == "fold"'` shows live state during a real
/// lid close: sensor edge → gate → armed/busy → delta → frame → texture
/// → visible. Every emission is a state transition, not a per-poll or
/// per-frame line, so the log stays quiet at rest.
enum FoldLog {
    static let log = Logger(subsystem: "devin.jrbar", category: "fold")
    private static let handle = OSLog(subsystem: "devin.jrbar", category: "fold")
    /// Someone is streaming debug lines (`log stream --level debug`):
    /// only then is a debug line worth writing out.
    static var debugEnabled: Bool { handle.isEnabled(type: .debug) }
}

/// Fold (docs/TOYS.md): closing the lid folds the desktop. The Duo look
/// (the default) is the iPhone Duo's fold: the picture holds still in
/// space while the glass swings through it, softening and going dark
/// away from the hinge; the Room look is the older lit room seen
/// through the screen. The pieces stay small: `LidAngleSensor` reads
/// the hinge, `FoldArming` decides when the ScreenCaptureKit streams
/// may exist (from the first real move, or inside the arming band, plus
/// a short cooldown, so the purple indicator only shows while a fold
/// can be on screen), `FoldCapture` grabs the built-in display — one
/// picture for the Duo, the desktop plus the wallpaper-only far wall
/// and the window cards for the Room — `FoldMotion` turns the 10 Hz
/// whole-degree sensor into one steady, overshoot-free angle,
/// `FoldGateEase` eases the displayed delta out when the gate snaps it
/// to 0 mid-motion, `FoldEntryFade` brings a fold that is already under
/// way into view, and `FoldRenderer` draws the look into the click-through
/// `FoldOverlayWindow`. Render can also be handed to Bendy or Lid Plane;
/// then all of this stays parked.
@MainActor
@Observable
final class FoldToy: Toy {
    struct Runtime {
        var now: @MainActor () -> TimeInterval = { CACurrentMediaTime() }
        var screen: @MainActor () -> NSScreen? = FoldOverlayWindow.builtinScreen
        var displayFacts: @MainActor () -> (builtIn: Bool, mirrored: Bool) = {
            (FoldOverlayWindow.builtinDisplayID() != nil, FoldOverlayWindow.builtinIsMirrored())
        }
        var reduceMotion: @MainActor () -> Bool = { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }
        var displaysAreAsleep: @MainActor () -> Bool = DesktopPresence.displaysAreAsleep
        var initialSessionState: @MainActor () -> (locked: Bool, onConsole: Bool) = FoldSessionState.current
        var receivesSystemNotifications = true
        var easesPower: @MainActor () -> Bool = { PowerConditions.shared.policy.budget != .full }
        var hasCapturePermission: @MainActor () -> Bool = { FoldCapturePermission.granted }
        var makeShaderCache: @MainActor () -> FoldShaderCache = { FoldShaderCache() }
        var makeCapture: @MainActor (_ kind: FoldCaptureRetry.Source, _ dual: Bool) -> any FoldFrameSource = { kind, dual in
            kind == .capture ? FoldCapture(dual: dual, still: FoldCaptureMode.stillWanted(dual: dual))
                : FoldWallpaperSource()
        }
    }

    let core: CoreModel
    @ObservationIgnored private let runtime: Runtime
    @ObservationIgnored private let hotkeyCenter: HotkeyCenter
    @ObservationIgnored private var dismissal = FoldDismissal()
    private(set) var dismissalKeyUnavailable = false
    @ObservationIgnored private var shaderReadinessPending = false
    /// The owning store; weak, the store keeps the toy.
    weak var store: ToysStore?
    @ObservationIgnored private(set) var isShutdown = false

    /// The hinge. Polls only while the toy is on and JR-Bar is rendering.
    let sensor: LidAngleSensor

    /// The Simulate slider owns the angle while it is held, so the toy
    /// works on a Mac with no lid sensor at all. Not observed: it moves
    /// 60 times a second under a drag or Try it; the slider's own write
    /// schedules the reconcile, and the card reads `cardAngle`.
    @ObservationIgnored private(set) var simulatedAngle: Double?
    /// True while the slider or Try it drives the angle.
    private(set) var simulating = false
    /// The newest raw sensor reading, jitter unfiltered — the activation
    /// gate checks this so a predicted lead can never open the overlay
    /// early, and a filtered straggler can never hold it open above the
    /// limit. Not observed: the engine reads it where it needs it, and
    /// the card reads `cardAngle`.
    @ObservationIgnored private(set) var rawAngle: Double?
    /// When the sensor last delivered anything (`Sample.at`, host
    /// seconds). A fold that is up while this goes stale lets go of its
    /// last reading — see `FoldSensorSilence`.
    @ObservationIgnored private var lastSampleAt: TimeInterval?
    /// What the card shows: the lid in whole degrees (the simulation
    /// while one plays), the fold's state line, and why it is paused —
    /// each changed at most ten times a second (`FoldCardFeed`), and only
    /// when it changed, so a lid at rest redraws nothing.
    private(set) var cardAngle: Double?
    /// Whether the card has an angle to show — the label's size follows
    /// it, and it changes only when the sensor starts or stops reading.
    private(set) var cardHasAngle = false
    private(set) var cardDetail = ""
    private(set) var cardPause: String?
    @ObservationIgnored private var cardFeed = FoldCardFeed()
    @ObservationIgnored private var cardFlush: DispatchWorkItem?
    /// The resting lid's flicker stops here (`FoldRestGate`).
    @ObservationIgnored private var restGate = FoldRestGate()
    /// A reconcile asked for by the slider, not yet run.
    @ObservationIgnored private var reconcileQueued = false
    /// Metal or the shader failed, so the fold is parked — but not for
    /// the app's lifetime: re-enabling the toy clears the flag at once,
    /// and past `rendererRetryCooldown` the next arm attempt tries the
    /// init again, so a transient Metal failure can't bench the fold
    /// forever. While it stands the chip keeps saying why.
    private(set) var rendererFailed = false
    /// When the last renderer init failed (host seconds) — the retry
    /// cooldown counts from here.
    @ObservationIgnored private var rendererFailedAt: TimeInterval = 0
    /// Seconds a renderer failure holds before the next arm attempt may
    /// retry: long enough that a still-broken renderer can't spam a
    /// Metal compile every sensor beat, short enough that a transient
    /// hiccup clears itself inside a minute.
    private static let rendererRetryCooldown: TimeInterval = 30
    /// Notification-fed state, kept as observed vars so one observation
    /// pass sees every change.
    private(set) var screenAsleep = false
    /// The login window is up over this session (`com.apple.screenIsLocked`).
    private(set) var screenLocked: Bool
    /// Another user switched in over this session (fast user switching).
    private(set) var sessionInactive: Bool
    private(set) var displayVersion = 0
    private(set) var motionVersion = 0
    private(set) var workspaceVersion = 0
    /// Bumped when the app re-activates, the moment a granted Screen
    /// Recording permission actually lands.
    private(set) var permissionVersion = 0

    /// The one motion path: every raw sensor reading in, the angle to
    /// draw out. A steady close is followed with no lag, a stop settles
    /// without overshoot, and a parked lid's flicker never reaches the
    /// picture. Fed on readings, ticked on every vsync; the simulate
    /// slider and Try it go straight to its spring.
    @ObservationIgnored private var motion = FoldMotion()
    /// The Duo's black hold across the closed-lid pause.
    @ObservationIgnored private var blackout = FoldBlackout()
    @ObservationIgnored private var blackoutWork: DispatchWorkItem?
    /// How a fold already under way comes into view when its first frame
    /// lands late: opacity on the lid's travel, never a rush to catch up.
    @ObservationIgnored private var entryFade = FoldEntryFade()
    /// The reference the Duo draws this gesture from: taken as the
    /// overlay orders in and kept until it orders out, so an unwind that
    /// outlives its anchor (the dwell re-seat, a reopen that settles
    /// short of the old rest, a reset) still draws from the same lid,
    /// and a reopen from the black hold unfolds from the lid it closed
    /// from.
    @ObservationIgnored private var heldReference: Double?
    /// The displayed delta: exactly the lid's while the fold deepens or
    /// the lid opens, and a quarter-second ease when the gate snaps the
    /// target to 0 under a fold in flight, so it never cuts to black
    /// mid-swing.
    @ObservationIgnored private var gateEase = FoldGateEase()
    /// The capture-lifecycle machine: the streams exist only inside the
    /// arming band and through its cooldown, and it owns the fold gate's
    /// hysteresis at the activation edge.
    @ObservationIgnored private var arming = FoldArming()
    /// The movement-anchored reference (`FoldAnchor.movement`): where
    /// the lid was resting when the gesture began. Fed every raw sample
    /// — stillness IS its signal — while the motion's rest guard still
    /// keeps a parked lid's flicker off the picture.
    @ObservationIgnored private var moveAnchor = MoveAnchor()
    /// The latest window-card layout, kept so an overlay created after
    /// the poll still gets it.
    @ObservationIgnored private var lastCards: [PortalDepth.Card] = []
    /// Fires when a cooling arming phase expires — the stream shutdown
    /// is scheduled, not polled.
    @ObservationIgnored private var cooldownWork: DispatchWorkItem?
    /// What the renderer is currently showing — diagnostics only.
    @ObservationIgnored private var displayedDelta = 0.0
    @ObservationIgnored private let lifecycleHandles = FeatureLifecycleHandles()
    @ObservationIgnored private(set) var overlay: FoldOverlayWindow?
    @ObservationIgnored private(set) var renderer: FoldRenderer?
    @ObservationIgnored private var shaders: FoldShaderCache?

    /// True while the fold plane is on screen — overlay guests like the
    /// island use it to let clicks fall through glass they can't see.
    var overlayOnScreen: Bool { overlay?.isVisible == true }
    /// The frames: the ScreenCaptureKit streams, or — without Screen
    /// Recording — the wallpaper alone (`FoldWallpaperSource`).
    @ObservationIgnored private var capture: (any FoldFrameSource)?
    @ObservationIgnored private var captureStartTask: Task<Void, Never>?
    @ObservationIgnored private var captureDisplayVersion = -1
    @ObservationIgnored private var captureFailure: String?
    /// When the capture source last failed to start or died, and so when
    /// it may try again — the sensor asks on every sample, and each
    /// attempt is a window-server enumeration and a permission round trip.
    @ObservationIgnored private var captureRetry = FoldCaptureRetry()
    @ObservationIgnored private var observers: [NSObjectProtocol] = []
    /// The lock and unlock broadcasts arrive on the distributed centre.
    @ObservationIgnored private var distributedObservers: [NSObjectProtocol] = []
    @ObservationIgnored private var frameClock = FoldFrameClock()
    /// Safety facts, cached instead of queried per frame: the clamshell
    /// truth rides in on the sensor's 1 Hz beat, and display topology
    /// only re-reads when the screen-parameters notification bumps
    /// `displayVersion` (plus a 2 s staleness backstop while armed).
    /// IOKit and CoreGraphics queries at vsync rate were the jitter.
    @ObservationIgnored private var cachedClamshell: Bool?
    @ObservationIgnored private var cachedBuiltinPresent = true
    @ObservationIgnored private var cachedMirrored = false
    @ObservationIgnored private var cachedFactsVersion = -1
    @ObservationIgnored private var cachedFactsAt: TimeInterval = 0
    /// The vsync heartbeat while the fold is armed: the one clock that
    /// moves the motion, writes the uniforms and draws.
    @ObservationIgnored private let ticker: FoldTickDriver
    /// A hung start recovers even while the parked lid needs no draw clock.
    @ObservationIgnored private let captureWatchdog = FoldCaptureWatchdog()
    /// The displayParameters version the overlay was last framed for.
    @ObservationIgnored private var reframedVersion = -1
    /// Set when a safety input parked us; only a resume from here waits
    /// the half-second quiet — a first fold starts right away.
    @ObservationIgnored private var paused = false
    /// The half-second "all clear" before a paused fold resumes.
    @ObservationIgnored private var resumeWork: DispatchWorkItem?
    /// The dwell pause — a lid parked mid-fold past `dwellTimeout`
    /// hands the desktop back until the hinge moves again. Unlike the
    /// safety `paused`, the capture streams stay armed so the return
    /// is instant.
    @ObservationIgnored private var dwellPaused = false
    /// The angle the dwell timer parked on — a move past the jitter
    /// deadband from here wakes the fold.
    @ObservationIgnored private var dwellAnchor: Double?
    @ObservationIgnored private var dwellWork: DispatchWorkItem?
    /// Tracks whether the fold was ever up this run, so the restore
    /// click only sounds on a real unwind, not on every at-rest tick.
    @ObservationIgnored private var foldWasUp = false
    /// The last diagnostic line logged, as numbers — the log only speaks
    /// when the machine's state actually changes, so a parked fold stays
    /// silent, and no text is built for a pass that changed nothing.
    @ObservationIgnored private var lastDiag: (state: FoldDiagState, angles: FoldDiagAngles)?
    /// The last notice line's dedup key, angles left out — see
    /// `noteDiag`.
    @ObservationIgnored private var lastNoticeDiag: FoldDiagState?

    init(core: CoreModel, store: ToysStore,
         makeTickLink: @escaping FoldTickDriver.Factory = FoldTickDriver.displayLink,
         hotkeyCenter: HotkeyCenter = .shared,
         sensor: LidAngleSensor? = nil, runtime: Runtime = Runtime()) {
        self.core = core
        self.runtime = runtime
        self.sensor = sensor ?? LidAngleSensor()
        self.hotkeyCenter = hotkeyCenter
        self.store = store
        screenAsleep = runtime.displaysAreAsleep()
        let session = runtime.initialSessionState()
        self.screenLocked = session.locked
        self.sessionInactive = !session.onConsole
        ticker = FoldTickDriver(makeLink: makeTickLink)
        motion.tolerance = store.state.fold.jitterTolerance

        self.sensor.onSample = { [weak self] angle in self?.noteSensorSample(angle) }
        ticker.onTick = { [weak self] time in self?.tickFrame(now: time) }
        observe()
        reconcile()
    }

    private func installObservers() {
        guard runtime.receivesSystemNotifications, observers.isEmpty, distributedObservers.isEmpty else { return }
        screenAsleep = runtime.displaysAreAsleep()
        let session = runtime.initialSessionState()
        screenLocked = session.locked
        sessionInactive = !session.onConsole
        let workspace = NSWorkspace.shared.notificationCenter
        observers.append(workspace.addObserver(
            forName: NSWorkspace.screensDidSleepNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                if self.overlayOnScreen || self.tryingIt { self.dismissEffect() }
                self.screenAsleep = true
            }
        })
        observers.append(workspace.addObserver(
            forName: NSWorkspace.screensDidWakeNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                self.screenAsleep = false
            }
        })
        observers.append(workspace.addObserver(
            forName: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification,
            object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                self.motionVersion += 1
            }
        })
        for name in [NSWorkspace.didLaunchApplicationNotification,
                     NSWorkspace.didTerminateApplicationNotification] {
            observers.append(workspace.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self, !self.isShutdown else { return }
                    self.workspaceVersion += 1
                }
            })
        }
        // The lock and a fast-user switch both hand the screen to
        // someone who is not looking at this desktop: the fold stands
        // down and its capture streams stop, so the Screen Recording
        // indicator never sits behind a lock screen.
        observers.append(workspace.addObserver(
            forName: NSWorkspace.sessionDidResignActiveNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                if self.overlayOnScreen || self.tryingIt { self.dismissEffect() }
                self.sessionInactive = true
            }
        })
        observers.append(workspace.addObserver(
            forName: NSWorkspace.sessionDidBecomeActiveNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                self.sessionInactive = false
            }
        })
        let distributed = DistributedNotificationCenter.default()
        distributedObservers.append(distributed.addObserver(
            forName: FoldSessionState.lockedNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                if self.overlayOnScreen || self.tryingIt { self.dismissEffect() }
                self.screenLocked = true
            }
        })
        distributedObservers.append(distributed.addObserver(
            forName: FoldSessionState.unlockedNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                self.screenLocked = false
            }
        })
        let center = NotificationCenter.default
        observers.append(center.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                if self.overlayOnScreen || self.tryingIt { self.dismissEffect() }
                self.displayVersion += 1
                // A changed display set is a fresh ask.
                self.captureRetry.reset()
            }
        })
        observers.append(center.addObserver(
            forName: NSApplication.didBecomeActiveNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                // Re-activating is the moment a granted Screen
                // Recording permission lands — drop the cached
                // preflight so the next read asks TCC once, here,
                // instead of waiting out the 30 s freshness.
                guard let self, !self.isShutdown else { return }
                FoldCapturePermission.invalidate()
                self.captureRetry.reset()
                self.permissionVersion += 1
            }
        })

    }

    var lifecycleResources: [String: Int] {
        ["windows": lifecycleHandles.liveWindows, "observers": notificationObserverCount,
         "renderer": renderer == nil ? 0 : 1, "shader cache": shaders == nil ? 0 : 1,
         "display links": ticker.isRunning ? 1 : 0, "sensor": sensor.isPolling ? 1 : 0,
         "capture": capture == nil ? 0 : 1, "demo timer": lifecycleHandles.liveTimers,
         "tasks": [cardFlush, blackoutWork, cooldownWork, resumeWork, dwellWork].compactMap { $0 }.count]
    }

    var notificationObserverCount: Int { observers.count + distributedObservers.count }

    /// Terminal owner retirement, separate from the reopenable off state.
    func shutdown() {
        guard !isShutdown else { return }
        isShutdown = true
        cancelTryIt()
        tryGeneration &+= 1
        tryTimer?.invalidate()
        tryTimer = nil
        for work in [cardFlush, blackoutWork, cooldownWork, resumeWork, dwellWork] { work?.cancel() }
        cardFlush = nil
        blackoutWork = nil
        cooldownWork = nil
        resumeWork = nil
        dwellWork = nil
        reconcileQueued = false
        stopCapture()
        sensor.onSample = nil
        sensor.setPolling(false)
        ticker.onTick = { _ in }
        ticker.stop()
        retireOverlay(discardRenderer: true)
        hotkeyCenter.releaseFoldEscape()
        removeObservers()
    }

    private func removeObservers() {
        let workspace = NSWorkspace.shared.notificationCenter
        for observer in observers {
            workspace.removeObserver(observer)
            NotificationCenter.default.removeObserver(observer)
        }
        observers.removeAll()
        for observer in distributedObservers { DistributedNotificationCenter.default().removeObserver(observer) }
        distributedObservers.removeAll()
    }

    isolated deinit {
        overlay?.retire()
        hotkeyCenter.releaseFoldEscape()
        removeObservers()
        tryTimer?.invalidate()
        for work in [cardFlush, blackoutWork, cooldownWork, resumeWork, dwellWork] { work?.cancel() }
        captureStartTask?.cancel()
    }

    let id = "fold"
    let name = "Fold"
    let blurb = "Folds the desktop as the MacBook lid moves."
    let symbol = "laptopcomputer"

    var isOn: Bool {
        get { !isShutdown && (store?.state.fold.enabled ?? false) }
        set {
            guard !isShutdown else { return }
            store?.state.fold.enabled = newValue
            store?.save()
            if newValue {
                dismissal = FoldDismissal()
                dismissalKeyUnavailable = false
                rendererFailed = false
                shaders?.clearFailures()
                captureRetry.reset()
            }
            reconcile()
        }
    }

    // MARK: Status

    var settings: FoldSettings { store?.state.fold ?? FoldSettings() }

    /// What the chip says — always a fact, never a promise.
    var status: ToyStatus {
        let settings = settings
        _ = workspaceVersion
        _ = permissionVersion
        switch settings.provider {
        case .bendy:
            guard bendyURL != nil else { return .unavailable("Bendy isn't installed") }
            return settings.enabled ? .external("Bendy is rendering it") : .off
        case .lidPlane:
            guard lidPlaneURL != nil else { return .unavailable("Lid Plane isn't installed") }
            return settings.enabled ? .external("Lid Plane is rendering it") : .off
        case .jrbar:
            break
        }
        if !settings.enabled {
            return LidAngleSensor.isPresent ? .off : .unavailable("No lid-angle sensor on this Mac")
        }
        if rendererFailed { return .unavailable("Fold can't start its renderer") }
        if !sensor.available && !simulating {
            return .unavailable("No lid-angle sensor on this Mac")
        }
        if !runtime.hasCapturePermission() && !settings.wallpaperFallback {
            return .needsPermission("Needs Screen Recording")
        }
        // The pause as the card last heard it: reading the live one here
        // would redraw the chip on every sensor reading.
        if let reason = cardPause { return .paused(reason) }
        if !runtime.hasCapturePermission() { return .limited("Wallpaper only") }
        return .on
    }


    /// The optional creak (`FoldHingeVoice`): it only listens to the
    /// readings the fold already takes.
    @ObservationIgnored private let hingeVoice = FoldHingeVoice()

    /// One reading to the voice. It plays only while the fold is on,
    /// JR-Bar renders it, and the room isn't hushed; otherwise any
    /// running engine stands down.
    private func voice(_ angle: Double, at t: TimeInterval) {
        let settings = settings
        let allowed = settings.enabled && settings.provider == .jrbar
            && settings.hingeVoice != .off && store?.hushReason() == nil
        guard allowed || hingeVoice.isRunning else { return }
        if !allowed { hingeVoice.stop(); return }
        hingeVoice.feed(angle: angle, at: t, voice: settings.hingeVoice, allowed: true)
    }

    /// The sensor's measured pace and whether capture is live. Bendy or
    /// Lid Plane rendering it costs them, not us — no line.
    func cost(at now: TimeInterval) -> String? {
        guard settings.provider == .jrbar else { return nil }
        // Counted on the sensor's queue: a lid at rest keeps its flicker
        // off the main thread, but every read still counts.
        let reads = sensor.readRate(at: now)
        return [
            reads < 0.5 ? "Lid sensor idle" : "Lid sensor \(Int(reads.rounded())) reads/s",
            "10 at rest, 120 near the fold",
            capture != nil ? "capturing now" : "capture only while folding",
        ].joined(separator: " · ")
    }

    /// A picture the GPU can sample is in the renderer: a captured frame
    /// that has landed, or the one held across the closed-lid hold.
    private var pictureReady: Bool { overlay?.renderer.hasTexture == true }

    /// Frames can come from somewhere: the capture with Screen Recording,
    /// or the wallpaper without it when the card allows.
    private var canFold: Bool {
        runtime.hasCapturePermission() || settings.wallpaperFallback
    }

    /// Paused by the screen rather than the lid. Each of these ends with a
    /// notification, so no reading is waited for.
    private var screenCannotFold: Bool {
        refreshDisplayFactsIfStale()
        return screenAsleep || screenLocked || sessionInactive || !cachedBuiltinPresent || cachedMirrored
    }

    /// Why the fold is parked right now, per the safety contract: closed
    /// lid (sensor ≤ 5° or real clamshell state), no built-in display,
    /// a mirrored one, a sleeping screen, a locked one, or another user
    /// switched in. Every input is a cached fact — IOKit and CoreGraphics
    /// queries on the per-frame path were the jitter the old engine
    /// could never ease away.
    private var pauseReason: String? {
        refreshDisplayFactsIfStale()
        return FoldPause.reason(
            angle: gateAngle,
            closedLid: cachedClamshell == true,
            builtInPresent: cachedBuiltinPresent,
            mirrored: cachedMirrored,
            screenAsleep: screenAsleep,
            screenLocked: screenLocked,
            sessionInactive: sessionInactive)
    }

    /// Re-reads the display-topology facts when the screen-parameters
    /// notification bumped `displayVersion`, or when the cache is more
    /// than two seconds old while something still wants it — a cheap
    /// query a few times a minute, never once a frame.
    private func refreshDisplayFactsIfStale() {
        let now = CACurrentMediaTime()
        guard displayVersion != cachedFactsVersion || now - cachedFactsAt > 2 else { return }
        let facts = runtime.displayFacts()
        cachedBuiltinPresent = facts.builtIn
        cachedMirrored = facts.mirrored
        cachedFactsVersion = displayVersion
        cachedFactsAt = now
    }

    /// The freshest truth for the activation gate: the simulation while
    /// held, else the raw sensor reading — never the predicted one, so a
    /// lead cannot open the overlay a hair early.
    private var gateAngle: Double? { simulatedAngle ?? rawAngle }

    /// What the fold amount reads: the motion's angle (the simulation
    /// feeds it while held, so the slider glides too). Before the first
    /// reading there is no estimate — fall back to the raw truth.
    private var renderAngle: Double? {
        motion.angle ?? simulatedAngle ?? rawAngle
    }

    /// The number the "Lid angle" row prints — the measured truth.
    private var measuredAngle: Double? { simulatedAngle ?? rawAngle }

    // MARK: Engine

    /// One place that reads every input and makes the machine match:
    /// sensor polling while on and ours to render, `FoldArming` owning
    /// the streams (they exist only inside the arming band and through
    /// its cooldown, so the Screen Recording indicator only shows while
    /// a fold can be on screen), a half-second quiet before a paused
    /// fold comes back.
    private func reconcile() {
        guard !isShutdown else { return }
        let settings = settings
        selectAnchorMode(at: CACurrentMediaTime())
        motion.tolerance = settings.jitterTolerance
        moveAnchor.tolerance = settings.jitterTolerance
        moveAnchor.parkAfter = settings.anchor == .movement ? max(1, settings.dwellTimeout) : nil
        // Both looks arm on the first move down that cannot be flicker:
        // the capture takes a quarter second to land its first frame, so
        // every degree it starts sooner is a degree less to catch up. A
        // parked lid's one-degree flicker is absorbed by the anchor and
        // never arms; the second whole degree of a close does, about two
        // degrees of travel. Tilting the screen back arms nothing:
        // neither look folds on the way up. A wider Jitter setting waits
        // for as much more.
        moveAnchor.armThreshold = max(0.5, settings.jitterTolerance - 1)
        overlay?.renderer.look = settings.look
        // Every path — off, parked, paused — leaves the vsync link
        // matching the machine; a parked fold runs no timer. The card
        // hears the outcome.
        defer {
            refreshTick()
            publishCard()
        }
        guard settings.enabled, settings.provider == .jrbar else {
            removeObservers()
            cancelTryIt()
            endBlackout(hide: true)
            entryFade.reset()
            paused = false
            resumeWork?.cancel()
            resumeWork = nil
            dwellWork?.cancel()
            dwellWork = nil
            dwellPaused = false
            dwellAnchor = nil
            arming.reset()
            scheduleCooldown(nil)
            motion.reset()
            gateEase.reset()
            moveAnchor.reset()
            restGate.reset()
            displayedDelta = 0
            standDown()
            sensor.setPolling(false)
            retireOverlay(discardRenderer: true)
            return
        }
        installObservers()
        sensor.pace = screenCannotFold ? .parked : runtime.easesPower() ? .eased : .normal
        if dismissal.suppressed {
            standDown()
            sensor.setPolling(true)
            return
        }
        // Inside this band the sensor polls at 120 Hz so a 10 Hz sensor
        // edge is timestamped to ±8 ms. Above it the pump uses the
        // slower open-lid rates. Movement mode steps up when arming
        // starts. A pause parks the band the same way: a
        // sleeping or mirrored screen, or no built-in one, cannot show
        // a fold wherever the lid sits, and the pass that lifts the
        // pause restores the band as the resume quiet starts. A shut
        // lid the pump parks by itself, beat by beat, without waiting
        // for a pass here.
        sensor.armingAngle = pauseReason != nil ? -.infinity
            : settings.anchor == .angle ? settings.activationAngle + FoldArming.bandMargin
            : arming.phase != .idle ? .infinity : -.infinity
        // The sensor keeps polling while paused — its next reading is the
        // thing that tells us the lid reopened.
        sensor.setPolling(true)
        // The shaders compile once, off the main thread, now — not on the
        // first gesture, where the compile would stall the first frame.
        let shaders = self.shaders ?? runtime.makeShaderCache()
        self.shaders = shaders
        if !rendererFailed, !shaderReadinessPending,
           !shaders.isReady(pixelFormat: .bgra8Unorm) {
            shaderReadinessPending = true
            shaders.prewarm(pixelFormat: .bgra8Unorm) { [weak self, weak shaders] in
                Task { @MainActor [weak self, weak shaders] in
                    guard let self, let shaders, self.shaders === shaders else { return }
                    self.shaderReadinessPending = false
                    guard !self.isShutdown, self.settings.enabled,
                          self.settings.provider == .jrbar else { return }
                    if shaders.isReady(pixelFormat: .bgra8Unorm) {
                        self.reconcile()
                    } else {
                        self.rendererFailed = true
                        self.rendererFailedAt = CACurrentMediaTime()
                    }
                }
            }
        }
        // A failed renderer re-arms past its cooldown rather than
        // staying benched for the app's lifetime: the flag lifts here
        // and the next arm attempt retries the init — if Metal is
        // still broken the attempt stamps the failure again and the
        // gate re-shuts for another cooldown.
        if rendererFailed,
           CACurrentMediaTime() - rendererFailedAt >= Self.rendererRetryCooldown {
            FoldLog.log.notice("renderer: retrying after cooldown")
            rendererFailed = false
        }
        guard !rendererFailed, canFold else {
            if overlayOnScreen || tryingIt { dismissEffect() }
            endBlackout(hide: true)
            arming.reset()
            scheduleCooldown(nil)
            standDown()
            noteDiag(stage: "armed-gate")
            return
        }
        if pauseReason != nil {
            // The Duo holds black across a close instead of flashing the
            // desktop on its way out; anything else lets go of it.
            if blackoutAllowed {
                holdBlackout()
                return
            }
            endBlackout(hide: true)
            // Pausing is immediate; only resuming debounces.
            paused = true
            resumeWork?.cancel()
            resumeWork = nil
            dwellWork?.cancel()
            dwellWork = nil
            dwellPaused = false
            dwellAnchor = nil
            arming.reset()
            scheduleCooldown(nil)
            entryFade.reset()
            gateEase.reset()
            moveAnchor.reset()
            displayedDelta = 0
            standDown()
            noteDiag(stage: "paused")
            return
        }
        if blackout.active && !isDuo {
            // The look changed under the hold: the Room has no blackout.
            endBlackout(hide: true)
        } else if blackout.active {
            // The lid is back above the closed line: the reopen gets its
            // own watchdog to land a frame and cross the release angle.
            blackout.note(angle: gateAngle, at: CACurrentMediaTime())
            scheduleBlackoutWatchdog()
        }
        if paused && blackout.active && pictureReady {
            // A reopen from the black hold has its picture in hand and
            // is only following the lid: there is nothing to debounce,
            // and half a second of quiet would put the fold half a
            // second behind the lid.
            paused = false
            resumeWork?.cancel()
            resumeWork = nil
        }
        if paused {
            // All clear: half a second of quiet before the fold comes
            // back, so a lid bouncing between reasons cannot flap the
            // overlay.
            guard resumeWork == nil else { return }
            let work = DispatchWorkItem { [weak self] in
                MainActor.assumeIsolated {
                    guard let self, !self.isShutdown else { return }
                    self.resumeWork = nil
                    self.paused = false
                    self.reconcile()
                }
            }
            resumeWork = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5, execute: work)
            return
        }
        // The arming machine decides whether the streams may exist —
        // inside the band, or lingering through its cooldown — and owns
        // the fold gate's hysteresis at the activation edge. Movement
        // mode arms on the first real move off the anchor instead: the
        // streams come up with the gesture's start, which is the warm-up
        // that keeps the first painted frame from being black. A reopen
        // from the black hold films at once, wherever the lid is and
        // whatever the fold measures from: a fresh frame is what lets it
        // unfold from black, and after it lets go the cooldown carries
        // the unwind.
        let outcome: FoldArming.Outcome
        if settings.anchor == .movement || blackout.active {
            let moving = blackout.active || (gateAngle.map { moveAnchor.moving($0) } ?? false)
            let lidShut = cachedClamshell == true
                || (gateAngle.map { $0 <= FoldPause.closedAngle } ?? false)
            outcome = arming.updateMovement(
                moving: moving, closed: lidShut, now: runtime.now())
        } else {
            outcome = arming.update(
                angle: gateAngle,
                activation: settings.activationAngle,
                closed: cachedClamshell == true,
                now: runtime.now())
        }
        if settings.anchor == .movement {
            sensor.armingAngle = outcome.capture ? .infinity : -.infinity
        }
        scheduleCooldown(outcome.cooldownEndsAt)
        if outcome.capture {
            ensureCaptureRunning()
        } else {
            standDown()
        }
        // Dwell pause: parked mid-fold past `dwellTimeout`, the desktop
        // comes back until the hinge moves past the deadband. The gate
        // closing or any real move clears it — `dwellAnchor` keeps the
        // ±1° sensor wobble from counting as a move.
        if dwellPaused {
            let moved = gateAngle.flatMap { angle in
                dwellAnchor.map { abs(angle - $0) > max(settings.jitterTolerance, 2) }
            } ?? true
            if !outcome.capture || !arming.foldGateOpen || moved {
                dwellPaused = false
                dwellAnchor = nil
            }
        } else {
            let dwellSeconds = settings.dwellTimeout
            let dwellArmed = settings.anchor == .angle && dwellSeconds > 0 && outcome.capture
                && arming.foldGateOpen && motionAtRest && gateEase.atRest
                && targetDelta > 0.002
            if dwellArmed {
                // One pending timer per rest stretch — reconcile runs
                // per sensor sample inside the band, so re-arming every
                // pass would push the deadline out forever.
                if dwellWork == nil {
                    dwellAnchor = gateAngle
                    let work = DispatchWorkItem { [weak self] in
                        MainActor.assumeIsolated {
                            guard let self, !self.isShutdown else { return }
                            self.dwellWork = nil
                            self.dwellPaused = true
                            // Movement mode: the parked angle re-seats
                            // the anchor — the desktop came back, and
                            // the next close folds from here.
                            if let parked = self.dwellAnchor {
                                self.moveAnchor.reseat(
                                    parked, at: CACurrentMediaTime())
                            }
                            self.reconcile()
                        }
                    }
                    dwellWork = work
                    DispatchQueue.main.asyncAfter(
                        deadline: .now() + dwellSeconds, execute: work)
                }
            } else {
                dwellWork?.cancel()
                dwellWork = nil
                dwellAnchor = nil
            }
        }
        if displayVersion != reframedVersion {
            overlay?.reframe()
            reframedVersion = displayVersion
        }
        noteDiag(stage: "reconcile")
    }

    /// The whole decision chain on one line, logged only on change —
    /// `arm` is the capture-lifecycle phase, `raw/render` the angles,
    /// then the delta chain, then frame/texture/overlay. A lid close
    /// should read armed→gate→delta growing→frame→tex→vis. The tick
    /// pass speaks at debug: `render` moves every display-link frame
    /// of a glide, so at notice it was ~30 persisted lines a second
    /// (2026-09-22: 655 of them in 30 min, gate shut, nothing on
    /// screen). `log stream --level debug` still shows every frame;
    /// the notice lines dedup against each other, so a change a tick
    /// saw first still reaches them on the next reconcile. They also
    /// leave the angles out of that dedup: an angle that moves while
    /// nothing else does is a wobble the filter held back, or a glide
    /// with the delta at 0 and nothing on screen — and a lid parked in
    /// the band reconciles on every 120 Hz sample. The reconcile pass
    /// speaks at debug too: it ran for every flicker of a resting lid,
    /// and its notice lines were 2.3 persisted lines a second
    /// (2026-09-25). The other stages — paused, blackout, the gate —
    /// are rare and stay at notice.
    ///
    /// The comparison is on numbers (`FoldDiagState`); the line is only
    /// written out when the log takes it.
    private func noteDiag(stage: String) {
        let state = FoldDiagState(
            enabled: settings.enabled, provider: settings.provider.rawValue, paused: paused,
            pause: pauseReason, target: Self.milli(targetDelta), shown: Self.milli(displayedDelta),
            phase: arming.phase, gate: arming.foldGateOpen,
            capture: capture == nil ? 0 : capture!.hasFrame ? 2 : 1,
            texture: overlay?.renderer.hasTexture ?? false, visible: overlay?.isVisible ?? false,
            link: ticker.isRunning, blackout: blackout.active)
        let angles = diagAngles
        if stage == "tick" {
            if let last = lastDiag, last.state == state, last.angles == angles { return }
            lastDiag = (state, angles)
            guard FoldLog.debugEnabled else { return }
            let line = diagLine(state)
            FoldLog.log.debug("\(stage, privacy: .public) \(line, privacy: .public)")
        } else {
            guard state != lastNoticeDiag else { return }
            lastDiag = (state, angles)
            lastNoticeDiag = state
            if stage == "reconcile" {
                guard FoldLog.debugEnabled else { return }
                let line = diagLine(state)
                FoldLog.log.debug("\(stage, privacy: .public) \(line, privacy: .public)")
            } else {
                let line = diagLine(state)
                FoldLog.log.notice("\(stage, privacy: .public) \(line, privacy: .public)")
            }
        }
    }

    private static func milli(_ value: Double) -> Int {
        Int(clampingFinite: (value * 1000).rounded()) ?? Int.max
    }

    private static func tenths(_ value: Double?) -> Int? {
        value.flatMap { Int(clampingFinite: ($0 * 10).rounded()) }
    }

    /// The angles and the Duo's numbers, as the line prints them.
    private var diagAngles: FoldDiagAngles {
        let p = isDuo ? overlay?.renderer.params : nil
        return FoldDiagAngles(
            raw: gateAngle.flatMap { Int(clampingFinite: $0.rounded()) },
            render: Self.tenths(renderAngle),
            duo: isDuo,
            reference: isDuo ? Self.tenths(duoReference) : nil,
            motion: Int(((p?.motion ?? 0) * 100).rounded()),
            endFade: Int(((p?.endFade ?? 0) * 100).rounded()))
    }

    /// The line itself — built only when the log keeps it.
    private func diagLine(_ state: FoldDiagState) -> String {
        let raw = gateAngle.map { String(format: "%.0f", $0) } ?? "nil"
        let render = renderAngle.map { String(format: "%.1f", $0) } ?? "nil"
        let head = "en=\(state.enabled) prv=\(state.provider) "
            + "paused=\(state.paused) pause=\(state.pause ?? "-") "
        let angles = "raw=\(raw) render=\(render) " + duoDiag
        let cap = state.capture == 0 ? "nil" : state.capture == 2 ? "frame" : "wait"
        let tail = "target=\(String(format: "%.3f", targetDelta)) "
            + "disp=\(String(format: "%.3f", displayedDelta)) "
            + "arm=\(state.phase) gate=\(state.gate) "
            + "cap=\(cap) "
            + "tex=\(state.texture) vis=\(state.visible) "
            + "link=\(state.link) black=\(state.blackout)"
        return head + angles + tail
    }

    /// The Duo's numbers for the log: the look, the reference the fold
    /// measures from, the eased motion and the end fade — `m`, `θref`
    /// and `endFade` in the hand check. They ride with the angles, so
    /// they print on every notice line without deduping one on its own.
    private var duoDiag: String {
        guard isDuo else { return "look=room " }
        let p = overlay?.renderer.params
        let ref = duoReference.map { String(format: "%.1f", $0) } ?? "nil"
        let m = String(format: "%.2f", p?.motion ?? 0)
        let end = String(format: "%.2f", p?.endFade ?? 0)
        return "look=duo θref=\(ref) m=\(m) endFade=\(end) "
    }

    /// True while the Duo look is the one drawing.
    private var isDuo: Bool { settings.look == .duo }

    /// Nothing left to move in the angle path: the lid parked and the
    /// spring on it.
    private var motionAtRest: Bool { motion.atRest(at: CACurrentMediaTime()) }

    /// Where the Duo's picture stays put: the resting angle the gesture
    /// started from, or the set angle.
    private var duoReference: Double? {
        settings.anchor == .movement ? moveAnchor.anchor : settings.activationAngle
    }

    /// The fold's travel in radians. The Room clamps at 1.25 rad, the arc
    /// its room is stable over; the Duo's geometry goes to black by
    /// itself, so its travel runs all the way to the deck.
    private func foldDelta(angle: Double, reference: Double) -> Double {
        guard isDuo else { return FoldMath.deltaRadians(angle: angle, reference: reference) }
        guard angle.isFinite, reference.isFinite, angle < reference else { return 0 }
        // A lid resting at or below the eye's edge-on angle shows the
        // glass edge-on already: every pixel would be black, so the Duo
        // has nothing to fold from there.
        guard FoldDuoModel.foldsFrom(reference: reference, perspective: settings.perspective,
                                     classic: FoldDuoModel.classicWanted())
        else { return 0 }
        return (reference - max(0, angle)) * .pi / 180
    }

    /// The delta the fold wants right now — 0 when the gate is closed.
    /// The gate is `FoldArming`'s, fed the raw angle in `reconcile` with
    /// a degree of hysteresis so a sensor wobble on the line can never
    /// flick the fold; the delta itself rides the motion's angle, so the
    /// room counter-rotates by the hinge's own arc — and when the gate
    /// shuts mid-motion the gate ease unwinds the displayed delta home
    /// instead of snapping it.
    private var targetDelta: Double {
        guard !dismissal.suppressed, arming.foldGateOpen, pauseReason == nil, !dwellPaused else { return 0 }
        if settings.anchor == .movement {
            // The streams arm on the first move; until the first
            // complete frame lands the delta holds at 0 — the capture
            // warm-up, so the room never opens black. A picture held
            // across the closed-lid hold counts, so a reopen needs no
            // new capture. The delta itself is positive only: opening
            // back through the anchor reads 0.
            guard pictureReady,
                  let reference = moveAnchor.anchor,
                  let angle = renderAngle ?? gateAngle else { return 0 }
            return foldDelta(angle: angle, reference: reference)
        }
        guard let angle = renderAngle ?? gateAngle else { return 0 }
        return foldDelta(angle: angle, reference: settings.activationAngle)
    }

    /// Starts or stops the vsync heartbeat to match the machine: armed
    /// means the fold could be or become visible — enabled, ours to
    /// render, permissioned, unpaused. The link exists only to move and
    /// draw pixels: a parked fold — gate shut, motion settled, nothing on
    /// screen — runs no timer at all. A link that has just started ticks
    /// once at once, so a new sample is never a frame late; a running one
    /// ticks on its own vsync.
    private func refreshTick() {
        guard !isShutdown else { ticker.stop(); return }
        let armed = settings.enabled && settings.provider == .jrbar && !paused
            && !rendererFailed && canFold && pauseReason == nil
        let wanted = FoldTickPolicy.wantsTick(
            armed: armed, targetDelta: targetDelta, displayedDelta: displayedDelta,
            motionAtRest: motionAtRest, easeAtRest: gateEase.atRest,
            blackout: blackout.active, entryFading: entryFade.active)
        switch ticker.update(wanted: wanted) {
        case .started:
            frameClock.reset()
            tickFrame()
        case .stopped:
            frameClock.reset()
            // The blackout outlives the link: it is a flat clear with no
            // motion to tick, and it lets go on its own terms.
            if !blackout.active { hideOverlay() }
        case .unchanged:
            break
        }
    }

    /// One heartbeat: advance the motion, read the delta off it, push the
    /// uniforms, and show or hide the overlay to match. Runs at the
    /// display's refresh while armed, so the fold's motion is the
    /// screen's own cadence — the sensor only moves the target.
    private func tickFrame(now: TimeInterval = CACurrentMediaTime()) {
        guard !isShutdown else { return }
        defer { publishCard(now: now) }
        if simulatedAngle == nil, rawAngle != nil,
           FoldSensorSilence.isSilent(lastSampleAt: lastSampleAt, now: now) {
            letGoOfSilentSensor()
        }
        let dt = frameClock.tick(at: now)
        motion.tick(at: now, dt: dt)
        refreshDisplayFactsIfStale()
        if blackout.active {
            // The reopen takes over from black once the lid is past the
            // release angle with a frame captured after the close.
            guard blackout.releases(angle: gateAngle, pictureReady: pictureReady) else {
                showBlackout()
                noteDiag(stage: "tick")
                return
            }
            // The held picture is up: the fold takes over from the black
            // at the lid's real angle and follows it to full open. Under
            // edge-on it draws as black as the hold did, so nothing jumps.
            FoldLog.log.notice("blackout: reopened, following the lid up from black")
            endBlackout(hide: false)
        }
        // The motion's glide IS the easing while the lid moves; the gate
        // ease owns the rest — exactly the lid's delta while it deepens or
        // opens, a quarter-second ease when the gate snaps it to 0 mid-
        // motion, so a fold in flight never cuts out.
        displayedDelta = gateEase.tick(target: targetDelta, dt: dt)
        // Bendy's return click: the fold fully unwound after being up.
        if displayedDelta > 0.05 {
            foldWasUp = true
        } else if foldWasUp, displayedDelta <= 0.002 {
            foldWasUp = false
            if settings.restoreSound { NotchSounds.tick() }
        }
        let wantVisible = FoldMath.showsOverlay(
            delta: displayedDelta, hasFrame: pictureReady)
        noteDiag(stage: "tick")
        guard wantVisible else {
            hideOverlay()
            // The link's only job is motion; fully at rest — gate shut,
            // the motion settled and the unwind landed — it stands down
            // until the next reconcile arms it again.
            if targetDelta == 0 && motionAtRest && gateEase.atRest && !entryFade.active,
               ticker.stop() {
                frameClock.reset()
            }
            return
        }
        let settings = settings
        let reduceMotion = runtime.reduceMotion()
        if let overlay {
            overlay.renderer.look = settings.look
            // A fold that comes into view with the lid already well down
            // fades in on the lid's travel instead of popping.
            if !overlay.isVisible {
                entryFade.begin(delta: displayedDelta, at: now)
            }
            let entry = entryFade.opacity(delta: displayedDelta, at: now)
            // `apply` writes only the animatable fields, so the upload's
            // imageSize/texAspect survive the per-tick pass.
            if isDuo {
                // The Duo: the picture held where the resting lid showed
                // it, the glass drawn at the reference minus the delta —
                // one reference per gesture, however the anchor moves.
                heldReference = FoldDuoModel.drawnReference(
                    held: heldReference, current: duoReference, overlayVisible: overlay.isVisible)
                // With no reference ever seen, a lid's usual rest.
                let reference = heldReference ?? 110
                FoldDuoModel.apply(to: &overlay.renderer.params, reference: reference,
                                   theta: reference - displayedDelta * 180 / .pi,
                                   hold: settings.holdStrength, perspective: settings.perspective,
                                   blur: settings.blur, shade: settings.shade,
                                   fadeLength: settings.fadeLength, reduceMotion: reduceMotion,
                                   classic: FoldDuoModel.classicWanted())
                // The first degrees fade the overlay in, and so does the
                // lid's next stretch of travel when a late first frame
                // lands on a fold already under way.
                overlay.alphaValue = CGFloat(Double(overlay.renderer.params.opacity) * entry)
            } else {
                // The Room: Perspective, Blur, Shade and Frost are the
                // knobs. A switch back to the Duo takes a fresh reference.
                heldReference = nil
                FoldPortalModel.apply(to: &overlay.renderer.params,
                                      delta: displayedDelta,
                                      perspective: settings.perspective,
                                      blur: reduceMotion ? 0 : settings.blur,
                                      shade: settings.shade,
                                      frost: settings.frost,
                                      hold: settings.holdStrength,
                                      usedBuckets: overlay.renderer.usedBucketCount,
                                      reduceMotion: reduceMotion)
                // The activation-edge fade is the window's own alpha — a
                // crossfade under Reduce Motion, a materialize otherwise.
                overlay.alphaValue = CGFloat(Double(overlay.renderer.params.opacity) * entry)
            }
            guard ensureDismissalKey() else { return }
            overlay.setVisible(true)
            // The uniforms and the pixels are one frame: drawn here, in
            // the tick that wrote them, never on a clock of the view's own.
            overlay.drawFrame()
        }
    }

    private func ensureDismissalKey() -> Bool {
        guard !dismissal.suppressed else { return false }
        guard hotkeyCenter.acquireFoldEscape(action: { [weak self] in
            self?.dismissEffect()
        }, lost: { [weak self] in
            self?.dismissEffect(keyUnavailable: true)
        }) else {
            dismissEffect(keyUnavailable: true)
            return false
        }
        dismissalKeyUnavailable = false
        return true
    }

    func dismissEffect(keyUnavailable: Bool = false) {
        dismissal.dismiss()
        dismissalKeyUnavailable = keyUnavailable
        tryGeneration &+= 1
        tryTimer?.invalidate()
        tryTimer = nil
        tryingIt = false
        simulatedAngle = nil
        simulating = false
        for work in [cooldownWork, resumeWork, dwellWork, blackoutWork] { work?.cancel() }
        cooldownWork = nil
        resumeWork = nil
        dwellWork = nil
        blackoutWork = nil
        blackout.end()
        paused = false
        dwellPaused = false
        dwellAnchor = nil
        arming.reset()
        motion.reset()
        gateEase.reset()
        entryFade.reset()
        heldReference = nil
        displayedDelta = 0
        standDown()
        ticker.stop()
        frameClock.reset()
        publishCard()
    }

    /// Orders the overlay out and forgets when it came in.
    private func hideOverlay() {
        overlay?.setVisible(false)
        if !tryingIt { hotkeyCenter.releaseFoldEscape() }
        entryFade.reset()
    }

    // MARK: Blackout

    /// The Duo holds black across a close when the fold was on screen as
    /// the lid reached the closed line, and nothing says the person has
    /// stopped looking at this desktop: not asleep, locked or switched
    /// away, the built-in screen present and not mirrored.
    private var blackoutAllowed: Bool {
        guard isDuo, settings.enabled, settings.provider == .jrbar else { return false }
        let lidShut = cachedClamshell == true
            || (gateAngle.map { $0 <= FoldPause.closedAngle } ?? false)
        guard lidShut, !screenAsleep, !screenLocked, !sessionInactive,
              cachedBuiltinPresent, !cachedMirrored else { return false }
        return blackout.active || (overlay?.isVisible == true && displayedDelta > 0.002)
    }

    /// Hold black: capture stopped, the anchor kept (the reopen unfolds
    /// from the same resting lid), the overlay up as a flat clear.
    private func holdBlackout() {
        let now = CACurrentMediaTime()
        if !blackout.active {
            FoldLog.log.notice("blackout: holding black across the close")
            blackout.hold(at: now)
        }
        paused = true
        resumeWork?.cancel()
        resumeWork = nil
        dwellWork?.cancel()
        dwellWork = nil
        dwellPaused = false
        dwellAnchor = nil
        arming.reset()
        scheduleCooldown(nil)
        entryFade.reset()
        gateEase.reset()
        displayedDelta = 0
        stopCapture()
        showBlackout()
        scheduleBlackoutWatchdog()
        noteDiag(stage: "blackout")
    }

    /// The flat black frame, fully opaque.
    private func showBlackout() {
        guard let overlay, ensureDismissalKey() else { return }
        FoldDuoModel.applyBlackout(to: &overlay.renderer.params)
        overlay.alphaValue = 1
        overlay.setVisible(true)
        overlay.drawFrame()
    }

    /// Let go of the black hold: ordered out (`hide`), or handed to the
    /// fold that takes over from black.
    private func endBlackout(hide: Bool) {
        guard blackout.active else { return }
        blackout.end()
        blackoutWork?.cancel()
        blackoutWork = nil
        overlay?.renderer.params.blackout = 0
        if hide { hideOverlay() }
    }

    /// The watchdog: a full-screen black window never outlives its
    /// deadline, whatever else happens.
    private func scheduleBlackoutWatchdog() {
        blackoutWork?.cancel()
        blackoutWork = nil
        guard blackout.active else { return }
        let delay = max(0, blackout.deadline - CACurrentMediaTime())
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                self.blackoutWork = nil
                guard self.blackout.expired(at: CACurrentMediaTime()) else {
                    self.scheduleBlackoutWatchdog()
                    return
                }
                FoldLog.log.notice("blackout: watchdog let go")
                self.expireBlackout()
                self.reconcile()
            }
        }
        blackoutWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    /// The watchdog's let-go: handed to the live fold with the overlay
    /// kept up when the lid is open again with a frame in hand (the fold
    /// draws black there too), ordered out otherwise.
    private func expireBlackout() {
        let handsOver = FoldBlackout.watchdogHandsOver(
            angle: gateAngle, drawing: !paused && pauseReason == nil,
            pictureReady: pictureReady)
        guard handsOver else {
            endBlackout(hide: true)
            return
        }
        FoldLog.log.notice("blackout: watchdog handed over to the fold")
        endBlackout(hide: false)
    }

    private func ensureOverlay() -> FoldOverlayWindow? {
        guard !isShutdown else { return nil }
        if let overlay { return overlay }
        if rendererFailed {
            guard CACurrentMediaTime() - rendererFailedAt >= Self.rendererRetryCooldown else { return nil }
            rendererFailed = false
        }
        guard let screen = runtime.screen(), let shaders else { return nil }
        do {
            let renderer = try self.renderer ?? FoldRenderer(pixelFormat: .bgra8Unorm, cache: shaders)
            self.renderer = renderer
            let overlay = FoldOverlayWindow(screen: screen, renderer: renderer)
            overlay.renderer.look = settings.look
            overlay.renderer.setCards(lastCards)
            lifecycleHandles.track(window: overlay)
            self.overlay = overlay
            reframedVersion = -1
            return overlay
        } catch FoldRendererError.notReady {
            return nil
        } catch {
            rendererFailed = true
            rendererFailedAt = CACurrentMediaTime()
            core.appendLocalLog(level: "error", "Fold can't start its renderer: \(error.localizedDescription)")
            return nil
        }
    }

    /// The streams run only while `FoldArming` says they may — inside
    /// the band or its cooldown — so the purple indicator never outlives
    /// a fold that could be on screen.
    private func ensureCaptureRunning() {
        // A still capture may deliver just once. Start it only once
        // the renderer can accept that first buffer.
        guard ensureOverlay() != nil else { return }
        // A display change retires the source even before the next frame.
        if capture != nil && captureDisplayVersion != displayVersion { stopCapture() }
        // A wallpaper stand-in yields to the real capture the moment the
        // permission lands — the next arm films the windows too.
        if let current = capture, current is FoldWallpaperSource, runtime.hasCapturePermission() {
            stopCapture()
        }
        // The Duo runs one stream and the Room two: a look change swaps
        // the capture for the right shape.
        let dual = settings.look == .room
        if let current = capture as? FoldCapture,
           current.dual != dual || current.still != FoldCaptureMode.stillWanted(dual: dual) {
            stopCapture()
        }
        guard capture == nil else { return }
        // A start that keeps failing waits out its backoff instead of
        // being retried on every sensor sample. The failure text stays up
        // meanwhile (`captureFailure` clears only on a real attempt).
        let kind: FoldCaptureRetry.Source = runtime.hasCapturePermission() ? .capture : .wallpaper
        guard captureRetry.mayStart(kind, at: CACurrentMediaTime()) else { return }
        let capture = runtime.makeCapture(kind, dual)
        self.capture = capture
        captureDisplayVersion = displayVersion
        captureFailure = nil
        let sourceDisplayVersion = displayVersion
        let isCurrent: @MainActor () -> Bool = { [weak self, weak capture] in
            guard let self, let capture else { return false }
            return self.capture === capture && self.displayVersion == sourceDisplayVersion
                && self.isOn && self.settings.provider == .jrbar
                && !self.screenAsleep && !self.screenLocked && !self.sessionInactive
        }
        FoldCaptureCallbacks.install(on: capture, isCurrent: isCurrent, full: { [weak self] buffer in
            guard let self, !self.isShutdown else { return }
            self.captureWatchdog.cancel()
            guard let overlay = self.overlay else { return }
            // Push once per delivered frame; a draw then costs one
            // triangle, not a texture conversion.
            overlay.renderer.look = self.settings.look
            guard overlay.renderer.setFullFrame(buffer) else { return }
            // The new picture is drawn by the next tick; if nothing is
            // ticking yet, this is what starts it.
            self.refreshTick()
        }, far: { [weak self] buffer in
            // The wallpaper-only far wall is the Room's nice-to-have half —
            // the renderer stands the full texture in until it lands. The
            // Duo has no far wall.
            guard let self, self.settings.look == .room else { return }
            _ = self.overlay?.renderer.setFarFrame(buffer)
        }, farInvalidated: { [weak self] in
            guard let self, !self.isShutdown else { return }
            self.overlay?.renderer.invalidateFarFrame()
            self.refreshTick()
        }, cards: { [weak self] cards in
            guard let self, !self.isShutdown else { return }
            self.lastCards = cards
            self.overlay?.renderer.setCards(cards)
        }, failed: { [weak self] message in
            // The stream died mid-run: drop it so the next reconcile
            // builds a fresh one rather than trusting a dead hasFrame.
            // A revoked grant kills streams this way, so the cached
            // preflight goes stale here — re-ask on the next read.
            guard let self, !self.isShutdown else { return }
            FoldCapturePermission.invalidate()
            self.captureRetry.noteFailure(kind, at: CACurrentMediaTime())
            self.captureFailure = message
            self.dismissEffect()
            self.core.appendLocalLog(level: "error", "Fold capture stopped: \(message)")
            self.noteDiag(stage: "capture-error")
            self.publishCard()
        })
        captureWatchdog.arm(isCurrent: isCurrent, hasFrame: { [weak capture] in
            capture?.hasFrame == true
        }, expired: { [weak self] in
            guard let self, !self.isShutdown else { return }
            self.dismissEffect()
            FoldLog.log.warning("capture: no frame in 5s — restarting stream")
            self.ensureCaptureRunning()
        })
        FoldLog.log.notice("capture: starting stream")
        captureStartTask = Task { [weak self, weak capture] in
            guard let capture, isCurrent() else { return }
            do {
                try await capture.start()
                // start() may resume after stop/replacement. The retired
                // source is still ours to close, never the replacement.
                if !isCurrent() { await capture.stop() }
            } catch {
                guard isCurrent(), let self else {
                    await capture.stop()
                    return
                }
                FoldCapturePermission.invalidate()
                self.captureRetry.noteFailure(kind, at: CACurrentMediaTime())
                self.captureFailure = error.localizedDescription
                self.dismissEffect()
                FoldLog.log.error("capture: start failed: \(error.localizedDescription, privacy: .public)")
                self.core.appendLocalLog(level: "error", "Fold capture failed: \(error.localizedDescription)")
                self.publishCard()
            }
        }
    }

    /// A cooling arming phase ends on a schedule, not a poll: the work
    /// item re-runs `reconcile` the moment the streams should die, and
    /// each pass replaces whatever was pending (nil just cancels).
    private func scheduleCooldown(_ until: TimeInterval?) {
        cooldownWork?.cancel()
        cooldownWork = nil
        guard let until else { return }
        let delay = max(0, until - runtime.now())
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                self.cooldownWork = nil
                self.reconcile()
            }
        }
        cooldownWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    /// Overlay off, capture stopped. The sensor is the caller's choice —
    /// a pause keeps it, off/external stops it.
    /// The sensor stopped delivering while its last reading still holds
    /// the fold up. That reading is no longer a fact: the angle is
    /// forgotten, the fold eases home and the pass that follows re-arms
    /// from whatever the sensor says next.
    private func letGoOfSilentSensor() {
        if overlayOnScreen || tryingIt { dismissEffect() }
        FoldLog.log.notice("sensor: silent, letting go of the last angle")
        rawAngle = nil
        lastSampleAt = nil
        store?.noteHinge(nil)
        motion.reset()
        moveAnchor.reset()
        restGate.reset()
        reconcile()
    }

    private func standDown() {
        hideOverlay()
        stopCapture()
        if !blackout.active { retireOverlay() }
    }

    private func retireOverlay(discardRenderer: Bool = false) {
        overlay?.retire()
        overlay = nil
        if discardRenderer {
            renderer = nil
            shaders = nil
            shaderReadinessPending = false
        }
    }

    /// Capture stopped, the overlay left as it is — the blackout keeps
    /// its black frame up with nothing being recorded.
    private func stopCapture() {
        captureStartTask?.cancel()
        captureStartTask = nil
        captureWatchdog.cancel()
        lastCards = []
        overlay?.renderer.setCards([])
        let capture = self.capture
        self.capture = nil
        FoldCaptureCallbacks.retire(capture) { self.overlay?.renderer.invalidateFarFrame() }
        guard let capture else { return }
        Task { await capture.stop() }
    }

    /// The raw reading always lands — `targetDelta` gates on it every
    /// tick, so a suppressed or extrapolated reading above the limit
    /// still drives the delta to zero and the overlay eases home on the
    /// same glide the simulate slider gets — then the rest guard and the
    /// motion decide what the fold does with it.
    private func noteSensorSample(_ sample: LidAngleSensor.Sample) {
        guard !isShutdown else { return }
        lastSampleAt = sample.at
        if dismissal.suppressed { refreshDisplayFactsIfStale() }
        let closed = sample.clamshell ?? cachedClamshell ?? false
        let safetyClear = FoldDismissal.safetyClear(
            angle: sample.angle, closed: closed, builtInPresent: cachedBuiltinPresent,
            mirrored: cachedMirrored, screenAsleep: screenAsleep,
            screenLocked: screenLocked, sessionInactive: sessionInactive)
        if dismissal.note(angle: sample.angle, closed: closed, safetyClear: safetyClear,
                          mode: settings.anchor, activation: settings.activationAngle,
                          tolerance: settings.jitterTolerance, at: sample.at) {
            dismissalKeyUnavailable = false
            if let angle = sample.angle { moveAnchor.reseat(angle, at: sample.at) }
            rawAngle = sample.angle
            motion.reset()
            publishCard()
            return
        }
        // A sample may beat the settings observation to the main actor.
        // Seat a changed mode before replacing the parked raw reading.
        selectAnchorMode(at: sample.at)
        // The clamshell flag is the one pause input that changes on
        // this path with no trigger of its own — the angle reconciles
        // on accepted samples, the display facts through observed
        // versions — so a flip must reach reconcile whatever the
        // filter says of the reading it rode in on. A paused machine
        // is idle, so a rejected sample would otherwise drop the flip
        // and leave the fold paused under a chip that reads on.
        let clamshellChanged = sample.clamshell != nil && sample.clamshell != cachedClamshell
        // A lid at rest: its whole-degree flicker stops here, and the
        // sensor is told it may keep the next ones on its own queue.
        // Nothing in the machine could use them — see `FoldRestGate`.
        if let angle = sample.angle, simulatedAngle == nil, !clamshellChanged,
           !restGate.admits(angle, at: sample.at, idle: restingQuietly(at: sample.at),
                            insideArmingBand: angle <= sensor.armingAngle) {
            // The shared hinge signal stays fresh on the resting reading.
            store?.noteHinge(rawAngle ?? angle)
            sensor.quiet(around: restGate.center)
            return
        }
        sensor.quiet(around: nil)
        rawAngle = sample.angle
        // The shared hinge signal: published, never read back here.
        store?.noteHinge(sample.angle)
        if let angle = sample.angle, simulatedAngle == nil { voice(angle, at: sample.at) }
        if let clamshell = sample.clamshell { cachedClamshell = clamshell }
        guard let angle = sample.angle, simulatedAngle == nil else {
            if clamshellChanged { reconcile() }
            publishCard()
            return
        }
        if settings.anchor == .movement {
            // Stillness is the anchor's signal, so it sees every raw
            // sample — held ones included — while the rest guard still
            // keeps a parked lid's flicker off the motion. Reconcile runs
            // on every sample too: the 400 ms stillness boundary and the
            // first-move arm can't wait for an accepted edge.
            feedMovementAnchor(angle, at: sample.at)
            motion.feed(angle, at: sample.at)
            reconcile()
            return
        }
        guard motion.feed(angle, at: sample.at) else {
            // Inside the band the machine still reads every raw sample:
            // the gate edge, the band exit and the dwell clock ride
            // reconcile, and a parked lid's deadband would otherwise
            // starve them a third of a second after it stops — before
            // the motion lands, so the dwell never arms. Only the
            // motion is spared the wobble. Parked above the band
            // (idle) the reading stops here, unless it carried a
            // clamshell flip.
            if arming.phase != .idle || angle <= sensor.armingAngle || clamshellChanged {
                reconcile()
            } else {
                publishCard()
            }
            return
        }
        reconcile()
    }

    private func selectAnchorMode(at now: TimeInterval) {
        guard moveAnchor.select(settings.anchor, angle: measuredAngle, at: now) else { return }
        restGate.reset()
        sensor.quiet(around: nil)
    }

    private func feedMovementAnchor(_ angle: Double, at now: TimeInterval) {
        if moveAnchor.feed(angle, at: now) {
            dwellPaused = true
            dwellAnchor = angle
            FoldLog.log.debug("rest: lid settled at \(angle, privacy: .public), returning to flat")
        }
    }

    /// Nothing a reading could change is live: ours to render and on,
    /// no simulation, no capture and nothing armed, the fold gate shut
    /// and nothing on screen, no pause, resume, dwell or blackout under
    /// way, and the hinge voice quiet. Only then may the rest gate hold
    /// readings back. The motion may still be settling on the last
    /// reading that got through: it draws nothing with the gate shut, and
    /// the link stands down once it lands. (A flicker the motion lets
    /// through keeps it from ever settling, which is why settled cannot
    /// be the test.)
    private func restingQuietly(at now: TimeInterval) -> Bool {
        let settings = settings
        guard settings.enabled, settings.provider == .jrbar, simulatedAngle == nil, !tryingIt else { return false }
        guard !paused, resumeWork == nil, !blackout.active, !dwellPaused, dwellWork == nil else { return false }
        guard arming.phase == .idle, !arming.foldGateOpen, capture == nil,
              overlay?.isVisible != true, displayedDelta <= 0.002 else { return false }
        return !hingeVoice.isRunning
    }

    // MARK: The card

    /// Offers the card what it shows now: it lands at once, or when the
    /// last change's tenth of a second is up (`FoldCardFeed`), and only
    /// the fields that changed are written. Cheap to call on every pass:
    /// inside the tenth it only makes sure one flush is waiting.
    private func publishCard(now: TimeInterval = CACurrentMediaTime()) {
        guard !isShutdown else { return }
        let active = settings.enabled || tryingIt || simulating
        if !active { cardFlush?.cancel(); cardFlush = nil }
        let due = active ? cardFeed.due(at: now) : now
        guard due <= now else {
            scheduleCardFlush(after: due - now)
            return
        }
        let pause = dismissalKeyUnavailable ? "Escape is unavailable"
            : dismissal.suppressed ? "Dismissed, waiting for a new gesture" : pauseReason
        let reading = FoldCardFeed.Reading(angle: measuredAngle, detail: foldDetail, pause: pause)
        guard let shown = cardFeed.land(reading, at: now) else { return }
        if shown.angle != cardAngle { cardAngle = shown.angle }
        if (shown.angle != nil) != cardHasAngle { cardHasAngle = shown.angle != nil }
        if shown.detail != cardDetail { cardDetail = shown.detail }
        if shown.pause != cardPause { cardPause = shown.pause }
    }

    private func scheduleCardFlush(after delay: TimeInterval) {
        guard cardFlush == nil else { return }
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                self.cardFlush = nil
                self.publishCard()
            }
        }
        cardFlush = work
        DispatchQueue.main.asyncAfter(deadline: .now() + max(0, delay), execute: work)
    }

    /// The slider's and Try it's writes run the machine on the next turn,
    /// once however many landed — as the observation of the angle did.
    private func scheduleReconcile() {
        guard !isShutdown, !reconcileQueued else { return }
        reconcileQueued = true
        Task { @MainActor [weak self] in
            guard let self, !self.isShutdown else { return }
            self.reconcileQueued = false
            self.reconcile()
        }
    }

    /// One observation pass over every input, re-armed on each change —
    /// the same pattern `observeSessions` uses for the buddy.
    private func observe() {
        guard !isShutdown else { return }
        withObservationTracking {
            _ = store?.state.fold
            _ = sensor.available
            // rawAngle is deliberately NOT tracked: every suppressed poll
            // rewrites it, and a second, async reconcile per sample is
            // churn the machine does not need — the sample path calls
            // reconcile itself whenever a reading can matter (accepted,
            // or inside the band). The simulated angle's writes schedule
            // their own reconcile, and the card reads `cardAngle`.
            _ = screenAsleep
            _ = screenLocked
            _ = sessionInactive
            _ = displayVersion
            _ = motionVersion
            _ = workspaceVersion
            _ = permissionVersion
            _ = rendererFailed
            _ = runtime.easesPower()
        } onChange: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, !self.isShutdown else { return }
                self.reconcile()
                self.observe()
            }
        }
    }

    // MARK: Simulate

    /// While the slider is held its value is the lid angle; letting go
    /// hands the fold back to the sensor.
    var simulateBinding: Binding<Double> {
        Binding(
            get: { self.simulatedAngle ?? self.measuredAngle ?? 90 },
            set: {
                guard !self.isShutdown else { return }
                self.selectAnchorMode(at: CACurrentMediaTime())
                self.simulatedAngle = $0
                if !self.simulating { self.simulating = true }
                // The card's demo and the slider preview the voice too.
                self.voice($0, at: CACurrentMediaTime())
                // The spring turns the slider's jumps into the same
                // glide the hinge gets.
                self.motion.feedDirect($0)
                if self.settings.anchor == .movement {
                    // The slider exercises the movement path too — a
                    // still drag end re-seats the anchor on its own.
                    self.feedMovementAnchor($0, at: CACurrentMediaTime())
                }
                self.scheduleReconcile()
                self.publishCard()
            })
    }

    /// A slider drag takes ownership without handing the angle back to the sensor.
    func beginSimulate() {
        guard !isShutdown else { return }
        dismissal = FoldDismissal()
        dismissalKeyUnavailable = false
        tryTimer?.invalidate()
        tryTimer = nil
        tryingIt = false
        tryGeneration += 1
    }

    // MARK: Try it

    /// True while the card's "Try it" demo plays.
    private(set) var tryingIt = false
    @ObservationIgnored private var tryTimer: Timer?
    @ObservationIgnored private(set) var tryGeneration = 0

    /// Foldy's one-click demo: a scripted close and reopen fed through
    /// the simulate path at 60 Hz — the same spring and ease the hinge
    /// drives — then the fold goes back to the sensor. A drag on the
    /// Simulate slider takes over from it.
    func tryIt() {
        guard !isShutdown, !tryingIt else { return }
        dismissal = FoldDismissal()
        guard ensureDismissalKey() else { return }
        // The demo folds from the fold's own reference: where the lid
        // rests, or the set angle.
        let resting = settings.anchor == .movement
        let reference = resting ? (moveAnchor.anchor ?? measuredAngle ?? 110) : settings.activationAngle
        let start = FoldTryIt.startAngle(current: measuredAngle, reference: reference,
                                         lead: resting ? 0 : FoldTryIt.setAngleLead)
        let began = CACurrentMediaTime()
        tryingIt = true
        tryGeneration += 1
        let generation = tryGeneration
        simulateBinding.wrappedValue = start
        let timer = Timer(timeInterval: 1.0 / 60.0, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, !self.isShutdown else { return }
                self.advanceTryIt(elapsed: CACurrentMediaTime() - began, start: start,
                                  reference: reference, generation: generation)
            }
        }
        lifecycleHandles.track(timer: timer)
        RunLoop.main.add(timer, forMode: .common)
        tryTimer = timer
    }

    /// A retired demo cannot overwrite a manual drag or a newer demo.
    func advanceTryIt(elapsed: TimeInterval, start: Double, reference: Double, generation: Int) {
        guard tryingIt, tryGeneration == generation else { return }
        if let angle = FoldTryIt.angle(at: elapsed, start: start, reference: reference) {
            simulateBinding.wrappedValue = angle
        } else {
            stopTrying()
        }
    }

    /// The toy went off (or is not ours to render) mid-demo: the timer
    /// stops now rather than running out its three seconds, and the
    /// simulated angle is handed back. No reconcile — the caller is one.
    private func cancelTryIt() {
        guard tryingIt else { return }
        tryTimer?.invalidate()
        tryTimer = nil
        tryingIt = false
        simulatedAngle = nil
        if simulating { simulating = false }
    }

    private func stopTrying() {
        tryTimer?.invalidate()
        tryTimer = nil
        guard tryingIt else { return }
        tryingIt = false
        endSimulate()
    }

    func endSimulate() {
        if tryingIt {
            // A hand on the slider ends the demo; the slider's own
            // release lands here again and hands the lid back.
            tryTimer?.invalidate()
            tryTimer = nil
            tryingIt = false
        }
        simulatedAngle = nil
        if simulating { simulating = false }
        restGate.reset()
        // The motion belongs to the real lid — a drag that just jumped
        // the angle 40° must not carry over.
        motion.reset()
        entryFade.reset()
        moveAnchor.reset()
        if let raw = rawAngle { motion.seat(raw, at: CACurrentMediaTime()) }
        reconcile()
    }

    /// "104°" while anything is driving the angle, "no sensor" on a Mac
    /// without the hinge, "—" for a sensor that has not read yet (the
    /// poll only runs while the toy is on). The card shows it for
    /// `cardAngle`.
    nonisolated static func angleText(_ angle: Double?, sensorAvailable: Bool) -> String {
        if let angle { return "\(Int(angle.rounded()))°" }
        return sensorAvailable ? "—" : "no sensor"
    }

    /// What the fold is doing right now, or the first link in the chain
    /// that is missing — the card's truth row for "nothing is
    /// happening". Reads unobserved engine state; the card refreshes on
    /// the sensor cadence, which is plenty.
    var foldDetail: String {
        _ = workspaceVersion
        _ = permissionVersion
        guard settings.provider == .jrbar else { return "Handed off" }
        // The black hold rides out the closed-lid pause, so it speaks first.
        if blackout.active { return "Holding black across the close" }
        if let reason = pauseReason { return "Paused: \(reason)" }
        guard canFold else { return "Waiting for Screen Recording" }
        if rendererFailed { return "Renderer failed to start" }
        if let lastError = capture?.lastError { return "Capture stopped: \(lastError)" }
        if let captureFailure { return "Capture stopped: \(captureFailure)" }
        return FoldReadiness.detail(
            tilted: displayedDelta * 180 / .pi, movement: settings.anchor == .movement,
            activationAngle: settings.activationAngle, captureStarted: capture != nil,
            hasFrame: capture?.hasFrame == true, hasTexture: overlay?.renderer.hasTexture == true,
            visible: overlay?.isVisible == true)
    }

    // MARK: External providers

    /// Bendy ships no published bundle id, so it is read from the app's
    /// own Info.plist when the app is in /Applications — honest, and a
    /// renamed install still resolves.
    var bendyURL: URL? {
        ExternalProviders.bendy.url
    }

    /// Lid Plane's bundle id, from its repo's Info.plist.
    var lidPlaneURL: URL? {
        ExternalProviders.lidPlane.url
    }

    /// The picker's write path: choosing an external renderer parks ours
    /// and opens that app; JR-Bar just hands the fold back to `reconcile`.
    func setProvider(_ provider: FoldProvider) {
        guard provider == .jrbar || (provider == .bendy ? bendyURL : lidPlaneURL) != nil else { return }
        store?.state.fold.provider = provider
        store?.save()
        guard provider != .jrbar else {
            rendererFailed = false
            FoldShaderCache.shared.clearFailures()
            captureRetry.reset()
            reconcile()
            return
        }
        paused = false
        resumeWork?.cancel()
        resumeWork = nil
        arming.reset()
        scheduleCooldown(nil)
        endBlackout(hide: true)
        motion.reset()
        entryFade.reset()
        gateEase.reset()
        moveAnchor.reset()
        restGate.reset()
        displayedDelta = 0
        standDown()
        sensor.setPolling(false)
        refreshTick()
        let url = provider == .bendy ? bendyURL : lidPlaneURL
        if let url {
            DesktopServices.automatic.openApplication(at: url, configuration: NSWorkspace.OpenConfiguration()) { _, _ in }
        }
    }

    func openScreenRecordingSettings() {
        DesktopServices.automatic.open(FoldCapturePermission.settingsURL)
    }

    /// The "Allow Screen Recording" button: the system prompt, then a
    /// re-check on the next activate.
    func requestScreenRecording() {
        FoldCapturePermission.request()
        reconcile()
    }

    // MARK: Controls

    /// A binding into `store.state.fold`; the store's `didSet` debounces
    /// the write so a dragged slider does not stream file saves.
    func bind<T>(_ keyPath: WritableKeyPath<FoldSettings, T>) -> Binding<T> {
        Binding(
            get: { self.store?.state.fold[keyPath: keyPath] ?? FoldSettings()[keyPath: keyPath] },
            set: { self.store?.state.fold[keyPath: keyPath] = $0 })
    }

    var providerBinding: Binding<FoldProvider> {
        Binding(
            get: { self.store?.state.fold.provider ?? .jrbar },
            set: { self.setProvider($0) })
    }

    var controls: AnyView {
        AnyView(FoldControlsView(toy: self))
    }
}

/// The lid seen from the side: the deck, the hinge, the lid at the
/// measured angle with its screen lit along the inside face, and — in
/// "Set angle" mode — the fold's zone swept out from the deck up to
/// where the fold starts, so where the fold begins reads at a glance.
/// The glyph tilts along while the sensor or a demo moves it; with no
/// reading the lid stands as a faint dashed ghost. Drawn in whatever
/// frame it is given.
struct FoldLidGlyph: View {
    let angle: Double?
    let activation: Double?

    /// The lid's far end for an opening `degrees` (0 shut on the deck,
    /// 90 upright, past that leaning back), from a hinge at `hinge`.
    nonisolated static func lidEnd(hinge: CGPoint, length: Double, degrees: Double) -> CGPoint {
        let radians = min(180, max(0, degrees)) * .pi / 180
        return CGPoint(x: hinge.x + length * cos(radians), y: hinge.y - length * sin(radians))
    }

    var body: some View {
        Canvas { context, size in
            for mark in Self.marks(in: size, angle: angle, activation: activation) {
                let base = mark.ink == .accent ? Color.accentColor : Color.primary
                let shading = GraphicsContext.Shading.color(base.opacity(mark.opacity))
                if let stroke = mark.stroke {
                    context.stroke(Path(mark.path), with: shading, style: stroke)
                } else {
                    context.fill(Path(mark.path), with: shading)
                }
            }
        }
        .accessibilityHidden(true)
    }

    /// One stroke or fill of the glyph, in the frame's own points (y
    /// down): the Canvas above and the Settings card's layers
    /// (`FoldLidLayerView`) draw the same list.
    struct Mark {
        enum Ink { case primary, accent }
        let path: CGPath
        let ink: Ink
        let opacity: Double
        /// nil fills the path.
        let stroke: StrokeStyle?
    }

    /// The glyph for a frame of `size`: the fold zone in "Set angle"
    /// mode, the deck, then the lid (or its dashed ghost with no
    /// reading) with its lit screen and the hinge.
    nonisolated static func marks(in size: CGSize, angle: Double?, activation: Double?) -> [Mark] {
        var marks: [Mark] = []
        let unit = min(size.width / 44, size.height / 26)
        let hinge = CGPoint(x: size.width * 0.36, y: size.height - 3 * unit)
        let lidLength = Double(size.height) - 7 * unit
        if let activation {
            let radius = lidLength + 3 * unit
            let sweep = Angle.degrees(-min(180, max(0, activation)))
            var wedge = Path()
            wedge.move(to: hinge)
            wedge.addArc(center: hinge, radius: radius, startAngle: .degrees(0), endAngle: sweep, clockwise: true)
            wedge.closeSubpath()
            marks.append(Mark(path: wedge.cgPath, ink: .accent, opacity: 0.1, stroke: nil))
            var rim = Path()
            rim.addArc(center: hinge, radius: radius, startAngle: .degrees(0), endAngle: sweep, clockwise: true)
            marks.append(Mark(path: rim.cgPath, ink: .accent, opacity: 0.45,
                              stroke: StrokeStyle(lineWidth: max(0.8, unit * 0.6), dash: [2 * unit, 1.6 * unit])))
            let tick = lidEnd(hinge: hinge, length: radius, degrees: activation)
            let dot = 1.6 * unit
            let knob = CGRect(x: tick.x - dot, y: tick.y - dot, width: dot * 2, height: dot * 2)
            marks.append(Mark(path: CGPath(ellipseIn: knob, transform: nil), ink: .accent, opacity: 1, stroke: nil))
        }
        // The deck: the keyboard half, with a lit top edge.
        let deck = CGMutablePath()
        deck.move(to: hinge)
        deck.addLine(to: CGPoint(x: size.width - 2 * unit, y: hinge.y))
        marks.append(Mark(path: deck, ink: .primary, opacity: 0.4,
                          stroke: StrokeStyle(lineWidth: 2.6 * unit, lineCap: .round)))
        marks.append(Mark(path: deck, ink: .primary, opacity: 0.18,
                          stroke: StrokeStyle(lineWidth: 0.7 * unit, lineCap: .round)))
        // The lid, or its ghost while there is no reading.
        let degrees = angle ?? 105
        let end = lidEnd(hinge: hinge, length: lidLength, degrees: degrees)
        let lid = CGMutablePath()
        lid.move(to: hinge)
        lid.addLine(to: end)
        guard angle != nil else {
            marks.append(Mark(path: lid, ink: .primary, opacity: 0.25,
                              stroke: StrokeStyle(lineWidth: 1.4 * unit, lineCap: .round, dash: [2.4 * unit, 2 * unit])))
            return marks
        }
        marks.append(Mark(path: lid, ink: .primary, opacity: 0.85,
                          stroke: StrokeStyle(lineWidth: 2.2 * unit, lineCap: .round)))
        // The screen along the lid's inside face, glowing faintly.
        let radians = min(180, max(0, degrees)) * .pi / 180
        let inset = CGSize(width: sin(radians) * 1.9 * unit, height: cos(radians) * 1.9 * unit)
        let screen = CGMutablePath()
        screen.move(to: CGPoint(x: hinge.x + inset.width + (end.x - hinge.x) * 0.12,
                                y: hinge.y + inset.height + (end.y - hinge.y) * 0.12))
        screen.addLine(to: CGPoint(x: end.x + inset.width - (end.x - hinge.x) * 0.06,
                                   y: end.y + inset.height - (end.y - hinge.y) * 0.06))
        marks.append(Mark(path: screen, ink: .accent, opacity: 0.25,
                          stroke: StrokeStyle(lineWidth: 3 * unit, lineCap: .round)))
        marks.append(Mark(path: screen, ink: .accent, opacity: 1,
                          stroke: StrokeStyle(lineWidth: 0.9 * unit, lineCap: .round)))
        let knuckle = 1.5 * unit
        let pin = CGRect(x: hinge.x - knuckle, y: hinge.y - knuckle, width: knuckle * 2, height: knuckle * 2)
        marks.append(Mark(path: CGPath(ellipseIn: pin, transform: nil), ink: .primary, opacity: 0.7, stroke: nil))
        return marks
    }
}

/// The login session's two facts the fold pauses on, read once at
/// launch from the window server's session dictionary (no permission
/// needed); after that the lock broadcasts and the workspace's session
/// notifications keep them current.
enum FoldSessionState {
    static let lockedNotification = Notification.Name("com.apple.screenIsLocked")
    static let unlockedNotification = Notification.Name("com.apple.screenIsUnlocked")

    static func current() -> (locked: Bool, onConsole: Bool) {
        guard let info = CGSessionCopyCurrentDictionary() as? [String: Any] else {
            return (false, true)
        }
        return parse(info)
    }

    /// Pure, for the tests: a missing key reads as the unlocked,
    /// on-console session — a guess that pauses would bench the fold for
    /// the life of the app.
    static func parse(_ info: [String: Any]) -> (locked: Bool, onConsole: Bool) {
        let locked = (info["CGSSessionScreenIsLocked"] as? Bool)
            ?? ((info["CGSSessionScreenIsLocked"] as? NSNumber)?.boolValue ?? false)
        let onConsole = (info[kCGSessionOnConsoleKey as String] as? Bool)
            ?? ((info[kCGSessionOnConsoleKey as String] as? NSNumber)?.boolValue ?? true)
        return (locked, onConsole)
    }
}

/// The card's disclosure body: the lid at the top, live — its angle,
/// what the fold is doing, and Try it — then the rows in runs: the look
/// and where it folds from, how it looks, how it sounds, the simulator,
/// and who renders it. Rows that only one look uses show for that look
/// alone (Frost is the Room's, "Goes dark over" the Duo's). Every row
/// writes `store.state.fold` (which persists itself) except the
/// provider picker, which goes through `setProvider` so the swap can
/// stop our renderer and open theirs.
private struct FoldControlsView: View {
    let toy: FoldToy
    @Environment(SettingsStore.self) private var settingsStore: SettingsStore?

    private var duo: Bool { toy.settings.look == .duo }

    /// The row a Settings search just landed on in this card. A row the
    /// other look owns is drawn for it, switched off and saying which
    /// look has it, so the search never lands on nothing.
    private var searchedRow: String? {
        guard let hit = settingsStore?.searchHit, hit.card == "fold" else { return nil }
        return hit.title
    }

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
            SettingGroup("Preview") { hero }
            SettingGroup("Folding") { foldingRows }
                .disabled(toy.settings.provider != .jrbar)
            SettingsFeatureMoreOptions(id: toy.id) {
                VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
                    SettingGroup("Appearance") { appearanceRows }
                    SettingGroup("Timing") { timingRows }
                    SettingGroup("Sound and simulation") {
                        soundRows
                        simulationRow
                    }
                }.disabled(toy.settings.provider != .jrbar)
                SettingGroup("Renderer") { rendererRows }
            }
        }
    }

    @ViewBuilder
    private var foldingRows: some View {
        Picker(selection: toy.bind(\.look)) {
            Text("Duo").tag(FoldLook.duo)
            Text("Room").tag(FoldLook.room)
        } label: {
            SettingLabel(title: "Look", subtitle: lookSubtitle)
        }
        .pickerStyle(.segmented)

        Picker(selection: toy.bind(\.anchor)) {
            Text("Set angle").tag(FoldAnchor.angle)
            Text("Resting angle").tag(FoldAnchor.movement)
        } label: {
            SettingLabel(title: "Fold from", subtitle: "A fixed angle, or wherever the lid was parked when it started to move.")
        }
        .pickerStyle(.segmented)

        sliderRow(
            SettingLabel(title: "Starts folding at",
                subtitle: startSubtitle),
            value: toy.bind(\.activationAngle), range: FoldSettings.activationAngleRange,
            readout: "\(Int(clampingFinite: toy.settings.activationAngle.rounded()) ?? 0)°"
        )
        .disabled(toy.settings.anchor == .movement)
    }

    @ViewBuilder
    private var timingRows: some View {
        sliderRow(
            SettingLabel(title: "Release when parked",
                subtitle: "Return to the desktop after the lid settles. Resting angle uses one second automatically."),
            value: toy.bind(\.dwellTimeout), range: FoldSettings.dwellTimeoutRange, step: 1,
            readout: toy.settings.dwellTimeout == 0
                ? (toy.settings.anchor == .movement ? "Auto" : "Off")
                : "\(Int(clampingFinite: toy.settings.dwellTimeout) ?? 0) s")

        sliderRow(
            SettingLabel(title: "Jitter",
                subtitle: "Ignore angle wobbles smaller than this."),
            value: toy.bind(\.jitterTolerance), range: FoldSettings.jitterToleranceRange, step: 0.5,
            readout: degrees(toy.settings.jitterTolerance))
    }

    @ViewBuilder
    private var appearanceRows: some View {
        sliderRow(
            SettingLabel(title: "Perspective", subtitle: perspectiveSubtitle),
            value: toy.bind(\.perspective), range: 0...1, readout: percent(toy.settings.perspective))
        sliderRow(
            SettingLabel(title: "Shade", subtitle: shadeSubtitle),
            value: toy.bind(\.shade), range: 0...1, readout: percent(toy.settings.shade))
        sliderRow(
            SettingLabel(title: "Blur", subtitle: blurSubtitle),
            value: toy.bind(\.blur), range: 0...1, readout: percent(toy.settings.blur))
        if duo {
            fadeLengthRow(owned: true)
            if searchedRow == "Frost" { frostRow(owned: false) }
        } else {
            frostRow(owned: true)
            if searchedRow == "Goes dark over" { fadeLengthRow(owned: false) }
        }

        sliderRow(
            SettingLabel(title: "Hold picture in place",
                subtitle:
                    "How still the desktop stays while the lid tilts over it: 100% keeps it where you saw it, 0% glues it to the glass."),
            value: toy.bind(\.holdStrength), range: 0...1,
            readout: percent(toy.settings.holdStrength))
    }

    @ViewBuilder
    private var soundRows: some View {
        Toggle(isOn: toy.bind(\.restoreSound)) {
            SettingLabel(title: "Click on return", subtitle: "A quiet Tink when the fold unwinds all the way.")
        }

        Picker(selection: toy.bind(\.hingeVoice)) {
            Text("Off").tag(HingeVoice.off)
            Text("Creak").tag(HingeVoice.creak)
            Text("Rustle").tag(HingeVoice.rustle)
        } label: {
            SettingLabel(title: "Hinge voice",
                subtitle: "The lid's own speed plays it: a slow close creaks, a quick one stays quiet. Silent while JR-Bar is quiet.")
        }
        .pickerStyle(.segmented)
    }

    @ViewBuilder
    private var simulationRow: some View {
        LabeledContent {
            HStack(spacing: 10) {
                Slider(value: toy.simulateBinding, in: 0...160) { editing in
                    if editing { toy.beginSimulate() } else { toy.endSimulate() }
                }
                .frame(width: 180)
                // Read only while a simulation plays: the lid's own
                // readings never redraw the card.
                ValueText(text: toy.simulating ? degrees(toy.cardAngle ?? 0) : "—")
            }
        } label: {
            SettingLabel(title: "Simulate a fold", subtitle: "Pretends the lid is moving while you drag.")
        }
    }

    @ViewBuilder
    private var rendererRows: some View {
        Picker(selection: toy.providerBinding) {
            Text("JR-Bar").tag(FoldProvider.jrbar)
            ExternalProviderOption(name: "Bendy", value: FoldProvider.bendy, installed: toy.bendyURL != nil)
            ExternalProviderOption(name: "Lid Plane", value: FoldProvider.lidPlane, installed: toy.lidPlaneURL != nil)
        } label: {
            SettingLabel(title: "Render with", subtitle: "Let Bendy or Lid Plane draw the fold instead.")
        }
        .pickerStyle(.menu)

        providerNote

        Toggle(isOn: toy.bind(\.wallpaperFallback)) {
            SettingLabel(title: "Wallpaper without Screen Recording",
                subtitle: "Fold the wallpaper when Screen Recording is off. Windows stay unchanged.")
        }
        .disabled(toy.settings.provider != .jrbar)

        if toy.isOn && !FoldCapturePermission.granted {
            HStack(spacing: 8) {
                Button("Allow Screen Recording") { toy.requestScreenRecording() }
                Button("Open \(SurfaceWords.settings)") { toy.openScreenRecordingSettings() }
            }
            .padding(.top, 4)
        }
    }
    /// The Duo's "Goes dark over"; drawn off in the Room only for a
    /// search that landed on it.
    private func fadeLengthRow(owned: Bool) -> some View {
        let subtitle =
            owned
            ? "How much of the close the picture takes to go soft and dark. 55% is the iPhone Duo's own: done by half-closed."
            : "Only the Duo look goes dark over the close. Set Look to Duo to use it."
        return sliderRow(
            SettingLabel(title: "Goes dark over", subtitle: subtitle),
            value: toy.bind(\.fadeLength), range: FoldSettings.fadeLengthRange,
            readout: percent(toy.settings.fadeLength), live: owned)
    }

    /// The Room's Frost; drawn off in the Duo only for a search that
    /// landed on it.
    private func frostRow(owned: Bool) -> some View {
        let subtitle =
            owned
            ? "How milky the cover is. 0 is a black room, higher reads as frosted plastic."
            : "Only the Room look has a cover to frost. Set Look to Room to use it."
        return sliderRow(
            SettingLabel(title: "Frost", subtitle: subtitle),
            value: toy.bind(\.frost), range: 0...1,
            readout: percent(toy.settings.frost), live: owned)
    }

    private var lookSubtitle: String {
        "Duo folds the desktop around the hinge. Room tilts it into a room of windows."
    }

    private var startSubtitle: String {
        duo
            ? "The lid angle the picture holds at. Set it near where your lid rests."
            : "The lid angle where the tilt begins."
    }

    private var perspectiveSubtitle: String {
        duo
            ? "Where your eyes are: lower sits further back and keeps the fold flatter, higher leans in."
            : "How much the far edge tapers, like a real tilted plane."
    }

    private var shadeSubtitle: String {
        duo
            ? "How dark the picture goes away from the hinge. The hinge side always stays bright."
            : "How dark the room goes toward the hinge and the far wall."
    }

    private var blurSubtitle: String {
        duo
            ? "How soft the picture goes away from the hinge; the hinge stays sharp. Never under Reduce Motion."
            : "Soften deeper layers and the far edge. Held still under Reduce Motion."
    }

    /// The card's head: the lid drawn large on its own tile, live, beside
    /// its angle, what the fold is doing right now, and the one-click
    /// demo. The lid and the angle follow the sensor in AppKit
    /// (`FoldLiveLid`, `FoldLiveAngle`), so a moving lid redraws them and
    /// not the Toys page; the state line changes with the fold's state.
    private var hero: some View {
        HStack(alignment: .center, spacing: 16) {
            FoldLiveLid(
                toy: toy,
                activation: toy.settings.anchor == .angle ? toy.settings.activationAngle : nil
            )
            .frame(width: 118, height: 70)
            .padding(.horizontal, 14)
            .padding(.vertical, 10)
            .background(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .fill(Color.primary.opacity(0.045))
            )
            .overlay(
                RoundedRectangle(cornerRadius: 12, style: .continuous)
                    .strokeBorder(Color.primary.opacity(0.07), lineWidth: 0.5))
            VStack(alignment: .leading, spacing: 6) {
                SettingLabel(title: "Lid angle",
                             subtitle: toy.isOn ? "Live from the hinge sensor." : "Turn on Fold to read the hinge or try the effect.")
                if toy.isOn {
                    FoldLiveAngle(toy: toy)
                    Text(toy.cardDetail.replacingOccurrences(of: " \u{2014} ", with: ". "))
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                        .accessibilityLabel("Fold state: \(toy.cardDetail)")
                }
                Button(toy.tryingIt ? "Folding…" : "Try it") { toy.tryIt() }
                    .controlSize(.regular)
                    .disabled(toy.tryingIt || !toy.isOn || toy.settings.provider != .jrbar)
                    .help("Plays one close and reopen through the fold, no lid needed.")
            }
            Spacer(minLength: 0)
        }
        .padding(.vertical, 4)
    }

    /// One slider row: the label, the slider and its readout. A row
    /// that is not `live` greys its slider and keeps its words readable,
    /// since they say why.
    private func sliderRow(
        _ label: SettingLabel, value: Binding<Double>,
        range: ClosedRange<Double>, step: Double? = nil,
        readout: String, live: Bool = true
    ) -> some View {
        LabeledContent {
            HStack(spacing: 10) {
                if let step {
                    Slider(value: value, in: range, step: step)
                        .frame(width: 180)
                } else {
                    Slider(value: value, in: range)
                        .frame(width: 180)
                }
                ValueText(text: readout)
            }
            .disabled(!live)
        } label: {
            label
        }
    }

    /// What the chosen external renderer is doing — installed and
    /// launched, or a link to get it.
    @ViewBuilder
    private var providerNote: some View {
        switch toy.settings.provider {
        case .jrbar:
            EmptyView()
        case .bendy:
            externalNote(
                installed: toy.bendyURL != nil, name: "Bendy",
                link: URL(string: "https://trybendy.app/")!)
        case .lidPlane:
            externalNote(
                installed: toy.lidPlaneURL != nil, name: "Lid Plane",
                link: URL(string: "https://github.com/jh3y/lid-plane")!)
        }
    }

    private func externalNote(installed: Bool, name: String, link: URL) -> some View {
        HStack(spacing: 8) {
            Text(installed ? "\(name) is installed" : "\(name) isn't installed")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.callout)
            if !installed {
                Link("Get \(name)", destination: link)
                    .jrbarType(.callout)
            }
        }
    }

    private func percent(_ value: Double) -> String {
        "\(Int((value * 100).rounded()))%"
    }

    private func degrees(_ value: Double) -> String {
        value == value.rounded() ? "\(Int(value))°" : String(format: "%.1f°", value)
    }
}

/// The machine's state as `noteDiag` compares it: the notice line's
/// fields, with the deltas in thousandths as the line prints them.
struct FoldDiagState: Equatable {
    var enabled: Bool
    var provider: String
    var paused: Bool
    var pause: String?
    var target: Int
    var shown: Int
    var phase: FoldArming.Phase
    var gate: Bool
    /// 0 no capture, 1 waiting for a frame, 2 has one.
    var capture: Int
    var texture: Bool
    var visible: Bool
    var link: Bool
    var blackout: Bool
}

/// The angles a tick line adds, rounded as the line prints them.
struct FoldDiagAngles: Equatable {
    var raw: Int?
    var render: Int?
    var duo: Bool
    var reference: Int?
    var motion: Int
    var endFade: Int
}
