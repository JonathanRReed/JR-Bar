import AppKit
import CoreGraphics
import IOKit.pwr_mgt
import JRBarCore
import JRBarUI
import SwiftUI

/// The tank outside its window (docs/TOYS.md), in two opt-in forms:
///
/// - **Live wallpaper** — on a chosen display the tank sits just above
///   the desktop, behind every window and click-through, and stays up
///   when you switch apps. What SereneScreen is bought for, and what
///   Tiny Aquarium's desktop mode never managed on macOS.
/// - **Screensaver** — after N idle minutes the tank fills every free
///   screen until the next touch. The display often stays lit through
///   long agent runs (keep-display-awake), so the lit screen can show
///   the actual fleet working. Idle time is read, never faked: no
///   synthetic input, no permission.
@MainActor
final class AquariumAmbientController {
    private weak var toy: AquariumToy?
    private var wallpaper: AquariumAmbientPanel?
    private var wallpaperDisplay: AquariumAmbientDisplays.Display?
    private var savers: [AquariumAmbientPanel] = []
    /// When the screensaver went up — any input after this puts it away.
    private var idleBaseline: AquariumScreensaver.IdleBaseline?
    /// Armed once the idle clock has been seen under the threshold: a
    /// real touch since the last showing. A saver put away by a lock or
    /// a sleeping display stays away until someone is back, instead of
    /// popping up again five seconds later over the same idle stretch.
    private var armed = false
    private var idleTimer: Timer?
    private var inputMonitors: [Any] = []
    private let readIdle: () -> Double
    private var presence: DesktopPresence
    private let lockNotifications: NotificationCenter
    var hasIdleDeadline: Bool { idleTimer != nil }
    var watchingInput: Bool { watchTimer != nil }
    private var watchTimer: Timer?
    private var observers: [NSObjectProtocol] = []
    private var workspaceObservers: [NSObjectProtocol] = []
    private var distributedObservers: [NSObjectProtocol] = []

    init(toy: AquariumToy, readIdle: @escaping () -> Double = AquariumAmbientController.idleSeconds,
         readPresence: () -> DesktopPresence = DesktopPresence.current,
         lockNotifications: NotificationCenter = DistributedNotificationCenter.default()) {
        self.toy = toy
        self.readIdle = readIdle
        self.presence = readPresence()
        self.lockNotifications = lockNotifications
        let center = NotificationCenter.default
        observers.append(center.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.dismissSaver()
                self?.sync()
            }
        })
        let workspace = NSWorkspace.shared.notificationCenter
        workspaceObservers = observePresence(\.displaysAsleep, at: workspace,
            parked: NSWorkspace.screensDidSleepNotification, returned: NSWorkspace.screensDidWakeNotification)
        workspaceObservers += observePresence(\.sessionInactive, at: workspace,
            parked: NSWorkspace.sessionDidResignActiveNotification, returned: NSWorkspace.sessionDidBecomeActiveNotification)
        workspaceObservers.append(workspace.addObserver(
            forName: NSWorkspace.didActivateApplicationNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated { self?.scheduleIdleDeadline() }
        })
        distributedObservers = observePresence(\.locked, at: lockNotifications,
            parked: FoldSessionState.lockedNotification, returned: FoldSessionState.unlockedNotification)
    }

    private func observePresence(_ key: WritableKeyPath<DesktopPresence, Bool> & Sendable,
                                 at center: NotificationCenter, parked: Notification.Name,
                                 returned: Notification.Name) -> [NSObjectProtocol] {
        [(parked, true), (returned, false)].map { name, isParked in
            center.addObserver(forName: name, object: nil, queue: .main) { [weak self] _ in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    // A return notice can arrive before the system snapshot catches up.
                    self.presence[keyPath: key] = isParked
                    if isParked { self.suspendSaver() }
                    else if !self.presence.parked { self.scheduleIdleDeadline() }
                }
            }
        }
    }

    isolated deinit {
        for observer in observers { NotificationCenter.default.removeObserver(observer) }
        for observer in workspaceObservers { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
        for observer in distributedObservers { lockNotifications.removeObserver(observer) }
        idleTimer?.invalidate()
        watchTimer?.invalidate()
        for monitor in inputMonitors { NSEvent.removeMonitor(monitor) }
    }

    private var settings: AquariumSettings { toy?.store?.state.aquarium ?? AquariumSettings() }

    /// One deadline for the remaining idle interval, never a repeating poll.
    func sync() {
        guard toy?.isOn == true else { tearDown(); return }
        syncWallpaper()
        if settings.idleFillMinutes > 0 {
            scheduleIdleDeadline()
        } else {
            suspendSaver()
            stopInputObservation()
        }
    }

    private func startInputObservation() {
        guard inputMonitors.isEmpty, !WindowPresenter.suppressesDesktop else { return }
        let mask: NSEvent.EventTypeMask = [.keyDown, .flagsChanged, .mouseMoved,
            .leftMouseDown, .rightMouseDown, .otherMouseDown, .scrollWheel,
            .leftMouseDragged, .rightMouseDragged, .otherMouseDragged]
        if let global = NSEvent.addGlobalMonitorForEvents(matching: mask, handler: { [weak self] _ in
            MainActor.assumeIsolated { self?.inputReceived() }
        }) { inputMonitors.append(global) }
        if let local = NSEvent.addLocalMonitorForEvents(matching: mask, handler: { [weak self] event in
            MainActor.assumeIsolated { self?.inputReceived() }
            return event
        }) { inputMonitors.append(local) }
    }

    private func stopInputObservation() {
        for monitor in inputMonitors { NSEvent.removeMonitor(monitor) }
        inputMonitors.removeAll()
    }

    /// Input only re-arms a spent deadline; movement never creates a timer per event.
    func inputReceived() {
        guard toy?.isOn == true, settings.idleFillMinutes > 0, !presence.parked else { return }
        if !savers.isEmpty { dismissSaver() }
        armed = true
        if idleTimer == nil {
            scheduleIdleDeadline(idle: 0)
        }
    }

    func scheduleIdleDeadline(idle: Double? = nil) {
        idleTimer?.invalidate()
        idleTimer = nil
        stopInputObservation()
        guard toy?.isOn == true, settings.idleFillMinutes > 0, savers.isEmpty, !presence.parked else { return }
        guard let delay = AquariumScreensaver.deadlineDelay(
            enabled: toy?.isOn == true, showing: !savers.isEmpty,
            idleSeconds: idle ?? readIdle(), minutes: settings.idleFillMinutes) else {
            startInputObservation()
            return
        }
        armed = true
        let timer = Timer(timeInterval: delay, repeats: false) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.idleTimer = nil
                self?.checkIdle()
            }
        }
        RunLoop.main.add(timer, forMode: .common)
        idleTimer = timer
    }

    private func suspendSaver() {
        stopInputObservation()
        idleTimer?.invalidate()
        idleTimer = nil
        armed = false
        dismissSaver()
    }

    // MARK: Live wallpaper

    private func syncWallpaper() {
        let name = settings.ambientDisplay
        let screens = NSScreen.screens
        let displays = screens.map {
            AquariumAmbientDisplays.Display(id: ScreenBarGeometry.displayID(of: $0), name: $0.localizedName)
        }
        guard let toy, let name,
              let chosen = AquariumAmbientDisplays.wallpaper(named: name, among: displays),
              let screen = screens.first(where: { ScreenBarGeometry.displayID(of: $0) == chosen.id }) else {
            wallpaper?.orderOut(nil)
            wallpaper = nil
            wallpaperDisplay = nil
            return
        }
        if let wallpaper, wallpaperDisplay?.name == name {
            wallpaperDisplay = chosen
            wallpaper.setFrame(screen.frame, display: true)
            return
        }
        wallpaper?.orderOut(nil)
        let panel = AquariumAmbientPanel(screen: screen, toy: toy, mode: .wallpaper)
        WindowPresenter.automatic.order(panel)
        wallpaper = panel
        wallpaperDisplay = chosen
    }

    // MARK: Screensaver

    /// Seconds since the last real input of any kind, session-wide.
    nonisolated static func idleSeconds() -> Double {
        CGEventSource.secondsSinceLastEventType(.combinedSessionState,
                                                eventType: CGEventType(rawValue: ~0)!)
    }

    func checkIdle() {
        idleTimer?.invalidate()
        idleTimer = nil
        guard toy?.isOn == true, savers.isEmpty, !presence.parked, let toy else { return }
        defer {
            if savers.isEmpty && idleTimer == nil && settings.idleFillMinutes > 0 {
                startInputObservation()
            }
        }
        let minutes = settings.idleFillMinutes
        let idle = readIdle()
        guard AquariumScreensaver.isIdle(idleSeconds: idle, minutes: minutes) else {
            scheduleIdleDeadline(idle: idle)
            return
        }
        guard armed else { return }
        // The idle clock says yes; only now pay for the window list and
        // the power assertions.
        let screens = ConfettiToy.screensWithoutFullscreenApps().compactMap { $0 }
        let ok = AquariumScreensaver.shouldShow(
            idleSeconds: idle, minutes: minutes,
            locked: FoldSessionState.current().locked,
            someoneWatching: AquariumScreensaver.someoneIsWatching(),
            freeScreens: screens.count)
        guard ok else { return }
        // The live-wallpaper display keeps its wallpaper; every other
        // free screen gets the tank.
        let displays = screens.map {
            AquariumAmbientDisplays.Display(id: ScreenBarGeometry.displayID(of: $0), name: $0.localizedName)
        }
        let saverIDs = Set(AquariumAmbientDisplays.saverIDs(displays, wallpaper: wallpaperDisplay))
        savers = screens.filter { saverIDs.contains(ScreenBarGeometry.displayID(of: $0)) }.map {
            let panel = AquariumAmbientPanel(screen: $0, toy: toy, mode: .screensaver)
            panel.onTouch = { [weak self] in self?.inputReceived() }
            panel.alphaValue = 0
            WindowPresenter.automatic.order(panel)
            panel.animator().alphaValue = 1
            return panel
        }
        guard !savers.isEmpty else { return }
        stopInputObservation()
        // One tank takes the keyboard, so the key that wakes it lands on
        // the tank — not on a terminal hidden underneath, where Return
        // or 1 would answer an agent's prompt. A non-activating panel
        // takes key without bringing JR-Bar forward, and ordering it out
        // hands the keyboard back to the window that had it.
        WindowPresenter.automatic.perform { savers.first?.makeKey() }
        armed = false
        idleBaseline = AquariumScreensaver.IdleBaseline(idleSeconds: idle,
                                                       uptime: ProcessInfo.processInfo.systemUptime)
        let watch = Timer(timeInterval: 0.25, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.watchForInput() }
        }
        RunLoop.main.add(watch, forMode: .common)
        watchTimer = watch
    }

    /// Up: any key, click or move since it showed puts it away. The idle
    /// clock resets on input we never see — that is the whole trick.
    private func watchForInput() {
        guard let idleBaseline else { return }
        if idleBaseline.inputSinceShowing(idleSeconds: readIdle(),
                                          uptime: ProcessInfo.processInfo.systemUptime) {
            inputReceived()
        }
    }

    func dismissSaver() {
        watchTimer?.invalidate()
        watchTimer = nil
        idleBaseline = nil
        for panel in savers { panel.close() }
        savers = []
    }

    /// Everything down — the toy's owner is going away.
    func tearDown() {
        stopInputObservation()
        dismissSaver()
        idleTimer?.invalidate()
        idleTimer = nil
        wallpaper?.close()
        wallpaper = nil
        wallpaperDisplay = nil
        for observer in observers { NotificationCenter.default.removeObserver(observer) }
        for observer in workspaceObservers { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
        for observer in distributedObservers { lockNotifications.removeObserver(observer) }
        observers.removeAll()
        workspaceObservers.removeAll()
        distributedObservers.removeAll()
    }
}

enum AquariumAmbientDisplays {
    struct Display: Equatable {
        let id: CGDirectDisplayID
        let name: String
    }

    static func wallpaper(named name: String?, among displays: [Display]) -> Display? {
        guard let name else { return nil }
        return displays.first { $0.name == name }
    }

    static func saverIDs(_ displays: [Display], wallpaper: Display?) -> [CGDirectDisplayID] {
        displays.filter { $0.id != wallpaper?.id }.map(\.id)
    }
}

/// The screensaver's rules, pure so they can be pinned.
enum AquariumScreensaver {
    /// At the idle threshold the deadline is spent. A vetoed or dismissed
    /// saver waits for input or a workspace event instead of polling the room.
    static func deadlineDelay(enabled: Bool, showing: Bool, idleSeconds: Double,
                              minutes: Int) -> TimeInterval? {
        guard enabled, !showing, minutes > 0, idleSeconds.isFinite, idleSeconds >= 0 else { return nil }
        let remaining = Double(minutes) * 60 - idleSeconds
        return remaining > 0 ? remaining : nil
    }

    struct IdleBaseline {
        let idleSeconds: Double
        let uptime: TimeInterval

        func inputSinceShowing(idleSeconds: Double, uptime: TimeInterval) -> Bool {
            AquariumScreensaver.inputSinceShowing(idleSeconds: idleSeconds,
                                                   shownFor: uptime - self.uptime,
                                                   idleAtShow: self.idleSeconds)
        }
    }
    /// At or past the chosen minutes. Read the room only after this says yes.
    static func isIdle(idleSeconds: Double, minutes: Int) -> Bool {
        minutes > 0 && idleSeconds.isFinite && idleSeconds >= Double(minutes) * 60
    }

    /// Only the screensaver's own switch, the idle clock and the room
    /// decide: never over a lock screen, never while someone else holds
    /// the display awake to watch something, never on a screen a
    /// fullscreen app owns.
    static func shouldShow(idleSeconds: Double, minutes: Int, locked: Bool,
                           someoneWatching: Bool, freeScreens: Int) -> Bool {
        isIdle(idleSeconds: idleSeconds, minutes: minutes)
            && !locked && !someoneWatching && freeScreens > 0
    }

    /// Without input, idle time grows from its value when the tank showed.
    /// A reset falls below that baseline, even during the first poll.
    /// A quarter second of slack covers the poll's own timing.
    static func inputSinceShowing(idleSeconds: Double, shownFor: Double,
                                  idleAtShow: Double) -> Bool {
        guard idleSeconds.isFinite, idleSeconds >= 0,
              shownFor.isFinite, shownFor >= 0,
              idleAtShow.isFinite, idleAtShow >= 0 else { return false }
        let expectedIdle = idleAtShow + shownFor
        guard expectedIdle.isFinite else { return false }
        return idleSeconds + 0.25 < expectedIdle
    }

    /// One power assertion as the system lists it.
    struct Assertion: Equatable {
        var pid: Int32
        var process: String
        var type: String
    }

    /// Someone is watching something: another process holds the display
    /// awake on purpose (a video, a call, a presentation). `caffeinate`
    /// is not watching — it's JR-Bar's own keep-awake, the very reason
    /// the display is lit — and neither are we.
    static func isWatching(_ assertions: [Assertion], ownPID: Int32) -> Bool {
        assertions.contains {
            $0.pid != ownPID && $0.type == "PreventUserIdleDisplaySleep"
                && $0.process.lowercased() != "caffeinate"
        }
    }

    /// The live read of the system's assertions.
    static func someoneIsWatching() -> Bool {
        var raw: Unmanaged<CFDictionary>?
        guard IOPMCopyAssertionsByProcess(&raw) == kIOReturnSuccess,
              let byProcess = raw?.takeRetainedValue() as? [NSNumber: [[String: Any]]]
        else { return false }
        var list: [Assertion] = []
        for (pid, assertions) in byProcess {
            for assertion in assertions {
                list.append(Assertion(
                    pid: pid.int32Value,
                    process: assertion["Process Name"] as? String ?? "",
                    type: assertion[kIOPMAssertionTypeKey as String] as? String ?? ""))
            }
        }
        return isWatching(list, ownPID: ProcessInfo.processInfo.processIdentifier)
    }
}

/// The live wallpaper's picker, pure so it can be pinned.
enum AquariumWallpaper {
    /// Each connected display once — two of the same monitor share a
    /// name, and the picker's rows need distinct tags — plus the saved
    /// one while it's unplugged, so the picker never shows a blank
    /// selection and replugging brings the tank straight back.
    static func displayChoices(connected: [String], saved: String?) -> [String] {
        var seen = Set<String>()
        var names = connected.filter { seen.insert($0).inserted }
        if let saved, !seen.contains(saved) { names.append(saved) }
        return names
    }
}

/// The tank as scenery, plus the screensaver's quiet clock — the
/// SereneScreen touch: a lit screen you can still read the time off.
struct AquariumSceneryView: View {
    let toy: AquariumToy
    /// Screensaver panels may wear the clock; the wallpaper never does.
    let clock: Bool

    /// A screensaver panel, with the card's clock switch on.
    static func wearsClock(panel clock: Bool, settings: AquariumSettings?) -> Bool {
        clock && (settings?.saverClock ?? true)
    }

    var body: some View {
        AquariumView(toy: toy, ambient: true)
            .overlay(alignment: .bottomLeading) {
                if Self.wearsClock(panel: clock, settings: toy.store?.state.aquarium) {
                    TimelineView(.everyMinute) { context in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(context.date, format: .dateTime.hour().minute())
                                .font(.system(size: 46, weight: .ultraLight, design: .rounded))
                                .monospacedDigit()
                            Text(context.date, format: .dateTime.weekday(.wide).month(.wide).day())
                                .font(.system(size: 14, weight: .regular, design: .rounded))
                        }
                        .foregroundStyle(.white.opacity(0.58))
                        .shadow(color: .black.opacity(0.35), radius: 6, y: 2)
                        .padding(48)
                    }
                    .allowsHitTesting(false)
                }
            }
    }
}

/// One screen's worth of scenery tank: borderless, sharing nothing with
/// screen capture. The wallpaper sits a level above the desktop icons,
/// behind every window, click-through and never key. The screensaver
/// sits over everything and takes the first click, key or modifier
/// only to go away — it can become key (without activating JR-Bar) so
/// that waking input never lands on something you can't see.
@MainActor
final class AquariumAmbientPanel: NSPanel {
    enum Mode { case wallpaper, screensaver }

    let mode: Mode
    var onTouch: (@MainActor () -> Void)?

    convenience init(screen: NSScreen, toy: AquariumToy, mode: Mode) {
        self.init(frame: screen.frame, toy: toy, mode: mode)
    }

    init(frame: NSRect, toy: AquariumToy, mode: Mode) {
        self.mode = mode
        super.init(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel],
                   backing: .buffered, defer: false)
        let host = TouchView(frame: NSRect(origin: .zero, size: frame.size))
        let hosting = NSHostingView(rootView: AquariumSceneryView(
            toy: toy, clock: mode == .screensaver))
        hosting.frame = host.bounds
        hosting.autoresizingMask = [.width, .height]
        host.addSubview(hosting)
        host.onTouch = { [weak self] in self?.onTouch?() }
        contentView = host
        isOpaque = true
        backgroundColor = .black
        hasShadow = false
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        isExcludedFromWindowsMenu = true
        animationBehavior = .none
        sharingType = .none
        switch mode {
        case .wallpaper:
            level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopIconWindow)) + 1)
            ignoresMouseEvents = true
            collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]
        case .screensaver:
            level = .screenSaver
            ignoresMouseEvents = false
            collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle, .fullScreenAuxiliary]
        }
        setFrame(frame, display: false)
    }

    /// Only the screensaver takes the keyboard — while it's up, the key
    /// meant to wake it must not reach the app underneath.
    override var canBecomeKey: Bool { mode == .screensaver }
    override var canBecomeMain: Bool { false }
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }

    /// The keyboard never gets past the screensaver: a key, a key-up or
    /// a lone modifier wakes it and goes no further, whichever view the
    /// responder chain would have picked.
    override func sendEvent(_ event: NSEvent) {
        if mode == .screensaver, Self.wakingKeys.contains(event.type) {
            onTouch?()
            return
        }
        super.sendEvent(event)
    }

    /// A ⌘-chord comes here before the window and the app's menus: it
    /// wakes the tank instead of quitting or closing anything.
    override func performKeyEquivalent(with event: NSEvent) -> Bool {
        guard mode == .screensaver else { return super.performKeyEquivalent(with: event) }
        onTouch?()
        return true
    }

    private static let wakingKeys: Set<NSEvent.EventType> = [.keyDown, .keyUp, .flagsChanged]

    /// Swallows the click that wakes the screensaver.
    private final class TouchView: NSView {
        var onTouch: (() -> Void)?
        override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
        override func hitTest(_ point: NSPoint) -> NSView? {
            frame.contains(point) ? self : nil
        }
        override func mouseDown(with event: NSEvent) { onTouch?() }
        override func rightMouseDown(with event: NSEvent) { onTouch?() }
        override func otherMouseDown(with event: NSEvent) { onTouch?() }
        override func scrollWheel(with event: NSEvent) { onTouch?() }
    }
}
