import AppKit
import ApplicationServices
import CoreImage
import JRBarCore
import ScreenCaptureKit

/// Esc and click-away for the preview panel — it can't become key, so
/// watchers listen instead: local monitors cover our own windows,
/// global ones every other app. Secure input can starve the global
/// key monitor; the local one still covers clicks and keys aimed at
/// our panels.
@MainActor
final class DockPanelWatchers {
    var onEscape: (@MainActor () -> Void)?
    var onOutside: (@MainActor () -> Void)?
    /// Non-Esc keys while the pointer is over the panel — arrows walk
    /// the window cards, Return raises. Return true when consumed.
    var onKey: (@MainActor (UInt16) -> Bool)?
    /// The click-away hit test — the caller reads the panel's live
    /// frame so a mid-animation frame can't misjudge a click.
    var isInside: (@MainActor () -> Bool) = { false }

    private var monitors: [Any] = []

    func start(escape: Bool = true, clickAway: Bool = false) {
        stop()
        if escape {
            if let monitor = NSEvent.addLocalMonitorForEvents(
                matching: .keyDown,
                handler: { [weak self] event in
                    let consumed = MainActor.assumeIsolated {
                        self?.handleKey(event.keyCode, modifiers: event.modifierFlags) ?? false
                    }
                    return consumed ? nil : event
                }) { monitors.append(monitor) }
            if let monitor = NSEvent.addGlobalMonitorForEvents(
                matching: .keyDown,
                handler: { [weak self] event in
                    MainActor.assumeIsolated {
                        _ = self?.handleKey(event.keyCode, modifiers: event.modifierFlags)
                    }
                }) { monitors.append(monitor) }
        }
        if clickAway {
            let mask: NSEvent.EventTypeMask = [.leftMouseDown, .rightMouseDown, .otherMouseDown]
            if let monitor = NSEvent.addLocalMonitorForEvents(
                matching: mask,
                handler: { [weak self] event in
                    MainActor.assumeIsolated {
                        if self?.isInside() == false { self?.onOutside?() }
                    }
                    return event
                }) { monitors.append(monitor) }
            if let monitor = NSEvent.addGlobalMonitorForEvents(
                matching: mask,
                handler: { [weak self] _ in
                    MainActor.assumeIsolated {
                        if self?.isInside() == false { self?.onOutside?() }
                    }
                }) { monitors.append(monitor) }
        }
    }

    func stop() {
        for monitor in monitors { NSEvent.removeMonitor(monitor) }
        monitors = []
    }

    /// A preview handles bare navigation keys. Modified keys belong to
    /// the focused app, as they do in the preview's event tap.
    func handleKey(_ code: UInt16, modifiers: NSEvent.ModifierFlags = []) -> Bool {
        guard modifiers.intersection([.command, .control, .option, .shift]).isEmpty else { return false }
        if code == 53, let onEscape {
            onEscape()
            return true
        }
        guard isInside() else { return false }
        return onKey?(code) ?? false
    }

    isolated deinit { stop() }
}

/// Keeps an open preview's card list live: an `AXObserver` on the
/// previewed app for new windows, and on each listed window for its
/// close, retitle, minimize and restore. Bursts coalesce into one
/// `onChange` a beat later (a new window posts created, titled and
/// focused in a row). DockDoor 1.40's live list — the cards follow the
/// app instead of only our own verbs.
///
/// A burst never outlasts `maxWait`: a terminal whose agent spins its
/// title ("⠂ Claude" → "⠐ Claude") retitles faster than the debounce,
/// and a trailing-only settle would never fire while the agent works —
/// the one window the preview most needs to follow.
@MainActor
final class DockWindowObserver {
    var onChange: (@MainActor () -> Void)?
    /// A burst's settle time before one refresh runs.
    nonisolated static let debounce: TimeInterval = 0.15
    /// The longest a burst can hold its refresh back.
    nonisolated static let maxWait: TimeInterval = 0.5

    private struct Registration: @unchecked Sendable {
        let observer: AXObserver
    }

    private var registration: Registration?
    private(set) var pid: pid_t?
    private var watched = Set<AXUIElement>()
    private var pendingWindows: [DockAXElement] = []
    private var generation: UInt64 = 0
    private var registering = false
    private var pending: DispatchWorkItem?
    /// When the pending burst's first notification landed.
    private var burstStart: TimeInterval?
    /// Where the settle is armed, and the clock a burst is timed by —
    /// the main queue and the system's uptime. The tests step both by
    /// hand, so a burst proof never waits on a crowded main queue.
    var timer: (TimeInterval, DispatchWorkItem) -> Void = { delay, work in
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }
    var uptime: () -> TimeInterval = { ProcessInfo.processInfo.systemUptime }

    nonisolated static let appNotifications = [kAXWindowCreatedNotification]
    nonisolated static let windowNotifications = [
        kAXUIElementDestroyedNotification, kAXTitleChangedNotification,
        kAXWindowMiniaturizedNotification, kAXWindowDeminiaturizedNotification,
    ]

    func observe(pid: pid_t, windows: [AXUIElement]) {
        stop()
        self.pid = pid
        watch(windows)
    }

    func watch(_ windows: [AXUIElement]) {
        guard pid != nil else { return }
        for window in windows where watched.insert(window).inserted {
            pendingWindows.append(DockAXElement(element: window))
        }
        registerPending()
    }

    private func registerPending() {
        guard !registering, let pid, registration == nil || !pendingWindows.isEmpty else { return }
        registering = true
        let stamp = generation
        let current = registration
        let windows = pendingWindows
        pendingWindows = []
        let context = UInt(bitPattern: Unmanaged.passUnretained(self).toOpaque())
        DockAXWorker.run(on: .preview, {
            Self.register(pid: pid, current: current, windows: windows, context: context)
        }, then: { [weak self] result in
            guard let self else { return }
            self.registering = false
            if self.generation == stamp {
                if let result, self.registration == nil {
                    self.registration = result
                    CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(result.observer), .commonModes)
                } else if result == nil {
                    self.stop()
                }
            }
            self.registerPending()
        })
    }

    private nonisolated static func register(pid: pid_t, current: Registration?,
                                             windows: [DockAXElement], context: UInt) -> Registration? {
        let refcon = UnsafeMutableRawPointer(bitPattern: context)
        let observer: AXObserver
        if let current {
            observer = current.observer
        } else {
            var created: AXObserver?
            let callback: AXObserverCallback = { observer, _, _, refcon in
                guard let refcon else { return }
                let owner = Unmanaged<DockWindowObserver>.fromOpaque(refcon).takeUnretainedValue()
                let callback = Registration(observer: observer)
                MainActor.assumeIsolated {
                    guard owner.registration?.observer === callback.observer else { return }
                    owner.fire()
                }
            }
            guard AXObserverCreate(pid, callback, &created) == .success, let created else { return nil }
            observer = created
            let app = AXUIElementCreateApplication(pid)
            AXUIElementSetMessagingTimeout(app, 0.5)
            for name in appNotifications {
                AXObserverAddNotification(observer, app, name as CFString, refcon)
            }
        }
        for window in windows {
            for name in windowNotifications {
                AXObserverAddNotification(observer, window.element, name as CFString, refcon)
            }
        }
        return Registration(observer: observer)
    }

    func stop() {
        generation &+= 1
        pending?.cancel()
        pending = nil
        burstStart = nil
        if let registration {
            CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(registration.observer), .commonModes)
        }
        registration = nil
        pid = nil
        watched = []
        pendingWindows = []
    }

    /// One notification: re-arm the settle, but never past the burst's
    /// `maxWait`. Internal for the tests, which fire bursts directly.
    func fire() {
        let now = uptime()
        let start = burstStart ?? now
        burstStart = start
        pending?.cancel()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self else { return }
                self.pending = nil
                self.burstStart = nil
                self.onChange?()
            }
        }
        pending = work
        timer(Self.delay(now: now, burstStart: start), work)
    }

    /// Seconds from `now` until the refresh runs: the settle, cut short
    /// so the burst that began at `burstStart` refreshes by `maxWait`.
    nonisolated static func delay(now: TimeInterval, burstStart: TimeInterval) -> TimeInterval {
        max(0, min(debounce, burstStart + maxWait - now))
    }

    isolated deinit { stop() }
}

/// One-shot `SCScreenshotManager` captures matched to preview cards by
/// frame (title as the fallback). No stream, so no purple indicator;
/// every step fails soft to the icon + title card.
@MainActor
enum DockThumbnailer {
    /// Longest edge in points — a thumbnail never needs more.
    nonisolated static let pointLimit: CGFloat = 480
    /// Windows narrower or shorter than this are helper surfaces
    /// (tooltips, status windows), not something to preview.
    nonisolated static let minimumWindowEdge: CGFloat = 48

    /// The shareable windows worth a card for `pid`: normal-layer,
    /// big enough to be a window, owned by the app.
    nonisolated static func candidates(_ windows: [SCWindow], bundleID: String?,
                                       pid: pid_t) -> [SCWindow] {
        windows.filter { window in
            let mine = (bundleID != nil && window.owningApplication?.bundleIdentifier == bundleID)
                || window.owningApplication?.processID == pid
            return mine && window.windowLayer == 0
                && window.frame.width >= minimumWindowEdge
                && window.frame.height >= minimumWindowEdge
        }
    }

    /// Fill `content.windows`' thumbnails for `pid`'s windows.
    /// `includeOffscreen` also captures windows on other Spaces and
    /// minimized ones — the window server still holds their pixels.
    /// `isStale` lets the caller bail mid-flight when the preview
    /// retargeted or hid while a capture was in flight.
    /// Captures kept per window for `captureLifetime`: every capture
    /// makes macOS flash its recording indicator beside the clock (and
    /// shift the menu bar under it), so a window hovered twice in half
    /// a minute shows the same still. DockDoor's answer to the same
    /// complaint, at the same lifetime.
    /// Keyed by owner pid + window id: a bare CGWindowID can be
    /// recycled by the window server after a window dies, and a stale
    /// entry under a recycled id once served another app's pixels.
    /// Each entry also carries the tag of the agent state the window
    /// showed when it was taken (`DockAgentMark.stillTag`): an agent
    /// that asked or moved on since makes the still stale early.
    private static let captureCache = DockCaptureCache()
    private(set) static var captureEpoch = 0

    static func invalidateCaptures() {
        captureEpoch += 1
        captureCache.removeAll()
    }

    static func cacheCapture(_ image: NSImage, pid: pid_t, windowID: CGWindowID,
                             tag: String?, epoch: Int, cost: Int? = nil, now: Date = Date()) -> NSImage? {
        guard epoch == captureEpoch else { return nil }
        captureCache.store(image, key: DockCaptureStore.key(pid: pid, windowID: windowID),
                           tag: tag, at: now, cost: cost)
        return image
    }

    /// The window's last-known still, for the first frame of a show: any
    /// still the store kept, with whether it is `fresh` enough to stand
    /// in for a new capture (young, and taken under the agent state the
    /// window is in now). A still that is not fresh is shown and then
    /// replaced.
    static func lastKnown(pid: pid_t, windowID: CGWindowID, tag: String?,
                          now: Date = Date()) -> (image: NSImage, fresh: Bool)? {
        guard let entry = captureCache.entry(DockCaptureStore.key(pid: pid, windowID: windowID), now: now)
        else { return nil }
        let fresh = cacheServes(age: now.timeIntervalSince(entry.at), maxAge: captureLifetime,
                                cachedTag: entry.tag, tag: tag)
        return (entry.image, fresh)
    }

    /// How many decoded bytes the stills hold, for the tests and Doctor.
    static var cachedBytes: Int { captureCache.bytes }
    nonisolated static let captureLifetime: TimeInterval = 30
    /// The card under the pointer never shows a still older than this:
    /// a hover on a card whose still has aged past it re-takes that one
    /// window. The rest keep the half-minute cache, and the recording
    /// dot still only blinks when a card is deliberately looked at.
    nonisolated static let hoverFreshness: TimeInterval = 5

    /// Whether a cached still may stand in for a fresh capture: young
    /// enough for the caller's bound and taken under the agent state
    /// the window is in now.
    nonisolated static func cacheServes(age: TimeInterval, maxAge: TimeInterval,
                                        cachedTag: String?, tag: String?) -> Bool {
        age >= 0 && age < maxAge && cachedTag == tag
    }

    /// Whether a hover should re-take a card's still: only a card that
    /// already shows one (a missing still is the first pass's job, and
    /// may still be in flight), when the cached copy is past
    /// `hoverFreshness`, gone, or taken under another agent state.
    nonisolated static func wantsHoverRefresh(hasStill: Bool, age: TimeInterval?,
                                              cachedTag: String?, tag: String?) -> Bool {
        guard hasStill else { return false }
        guard let age else { return true }
        return !cacheServes(age: age, maxAge: hoverFreshness, cachedTag: cachedTag, tag: tag)
    }

    /// The cached still's age and tag for one window, if any.
    static func cached(pid: pid_t, windowID: CGWindowID, now: Date = Date()) -> (age: TimeInterval, tag: String?)? {
        captureCache.peek(DockCaptureStore.key(pid: pid, windowID: windowID), now: now)
    }

    /// Downsamples the capture to 8×8 and sums the alpha channel —
    /// a purged backing store yields a `CGImage` of nothing.
    nonisolated static func fullyTransparent(_ image: CGImage) -> Bool {
        var pixels = [UInt8](repeating: 0, count: 8 * 8 * 4)
        let drawn = pixels.withUnsafeMutableBytes { ptr -> Bool in
            guard let context = CGContext(data: ptr.baseAddress, width: 8, height: 8,
                                          bitsPerComponent: 8, bytesPerRow: 32,
                                          space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: 8, height: 8))
            return true
        }
        guard drawn else { return false }
        return stride(from: 3, to: pixels.count, by: 4).reduce(0) { $0 + Int(pixels[$1]) } < 8
    }

    /// Crops the transparent margins a capture can carry — a purged
    /// sub-region or the window's shadow inset leaves the real content
    /// drifting off-centre inside the frame. The probe is the same
    /// 32×32 downsample as `fullyTransparent`: columns and rows that
    /// hold no alpha are not content. A degenerate crop keeps the
    /// original; one cell of margin keeps soft edges unclipped.
    nonisolated static func trimmed(_ image: CGImage) -> CGImage {
        let probe = 32
        var pixels = [UInt8](repeating: 0, count: probe * probe * 4)
        let drawn = pixels.withUnsafeMutableBytes { ptr -> Bool in
            guard let context = CGContext(data: ptr.baseAddress, width: probe, height: probe,
                                          bitsPerComponent: 8, bytesPerRow: probe * 4,
                                          space: CGColorSpace(name: CGColorSpace.sRGB)!,
                                          bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue) else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: probe, height: probe))
            return true
        }
        guard drawn else { return image }
        func opaque(_ x: Int, _ y: Int) -> Bool {
            // A shadow or a half-purged margin still carries some alpha —
            // at 16 it kept the dead band at the top of the card, and the
            // averaged probe reads a real edge well past 64 while a soft
            // shadow cell stays under it.
            pixels[(y * probe + x) * 4 + 3] > 64
        }
        var minX = probe, maxX = -1, minY = probe, maxY = -1
        for y in 0..<probe { for x in 0..<probe where opaque(x, y) {
            minX = min(minX, x); maxX = max(maxX, x)
            minY = min(minY, y); maxY = max(maxY, y)
        } }
        guard maxX >= minX, maxY >= minY else { return image }
        minX = max(0, minX - 1); maxX = min(probe - 1, maxX + 1)
        minY = max(0, minY - 1); maxY = min(probe - 1, maxY + 1)
        let unitW = CGFloat(image.width) / CGFloat(probe)
        let unitH = CGFloat(image.height) / CGFloat(probe)
        let rect = CGRect(x: CGFloat(minX) * unitW, y: CGFloat(minY) * unitH,
                          width: CGFloat(maxX - minX + 1) * unitW,
                          height: CGFloat(maxY - minY + 1) * unitH)
        guard rect.width >= unitW * 4, rect.height >= unitH * 4 else { return image }
        return image.cropping(to: rect) ?? image
    }

    static func attach(to content: DockPreviewContent,
                       bundleID: String?, pid: pid_t,
                       includeOffscreen: Bool,
                       isStale: @MainActor () -> Bool) async {
        let epoch = captureEpoch
        guard !isStale() else { return }
        guard let shareable = try? await SCShareableContent.excludingDesktopWindows(
            false, onScreenWindowsOnly: !includeOffscreen) else { return }
        guard !isStale(), epoch == captureEpoch else { return }
        // Retina sharpness: `SCStreamConfiguration` sizes are PIXELS,
        // not points — multiply the point-space cap by the backing
        // scale or thumbnails stay 1×-soft on a Retina display.
        let scale = NSScreen.main?.backingScaleFactor ?? 2
        let cands = candidates(shareable.windows, bundleID: bundleID, pid: pid)
        for scWindow in cands {
            guard !isStale(), epoch == captureEpoch else { return }
            let rows = content.windows.map { (frame: $0.frame, title: $0.title) }
            guard let index = DockEnhanceMath.matchRow(
                scFrame: scWindow.frame, scTitle: scWindow.title, rows: rows,
                scWindowID: scWindow.windowID, rowWindowIDs: content.windows.map(\.windowID)),
                  content.windows[index].thumbnail == nil || content.windows[index].thumbnailIsLastKnown
            else { continue }
            // The row's identity, not its index: a card closed while
            // this capture was in flight would shift the rows under it.
            let rowID = content.windows[index].id
            let tag = content.agents[rowID]?.stillTag
            guard let image = await capture(scWindow: scWindow, pid: pid, scale: scale, tag: tag) else { continue }
            // Re-check the preview still belongs to this app — a
            // same-generation refill (New window) rewrites the rows
            // without tripping `isStale`.
            guard !isStale(), epoch == captureEpoch, content.processIdentifier == pid,
                  let row = content.windows.firstIndex(where: { $0.id == rowID }) else { continue }
            content.windows[row].thumbnail = image
            content.windows[row].thumbnailIsLastKnown = false
        }
    }

    /// One window's still, sized to `pointLimit` at the screen's
    /// backing scale — the capture the previews and the ⌥⇥ switcher
    /// share, cached per window for `captureLifetime`. Purged backing
    /// stores come back as a fully transparent "success" and are
    /// refused: a dark window keeps alpha 255, so the probe reads the
    /// channel, not colour. `tag` is the window's agent state now
    /// (`DockAgentMark.stillTag`); `maxAge` tightens the cache for a
    /// hovered card.
    static func capture(scWindow: SCWindow, pid: pid_t, scale: CGFloat,
                        tag: String? = nil, maxAge: TimeInterval = captureLifetime) async -> NSImage? {
        let epoch = captureEpoch
        let cacheKey = DockCaptureStore.key(pid: pid, windowID: scWindow.windowID)
        let now = Date()
        if let cached = captureCache.entry(cacheKey, now: now),
           cacheServes(age: now.timeIntervalSince(cached.at), maxAge: min(maxAge, captureLifetime),
                       cachedTag: cached.tag, tag: tag) { return cached.image }
        let configuration = SCStreamConfiguration()
        let bounds = scWindow.frame
        let factor = min(1, Self.pointLimit / max(bounds.width, bounds.height, 1)) * scale
        configuration.width = max(1, Int(bounds.width * factor))
        configuration.height = max(1, Int(bounds.height * factor))
        configuration.scalesToFit = true
        configuration.showsCursor = false
        guard let cgImage = try? await SCScreenshotManager.captureImage(
            contentFilter: SCContentFilter(desktopIndependentWindow: scWindow),
            configuration: configuration) else { return nil }
        UtilityCost.dockCaptures.tick()
        guard !Self.fullyTransparent(cgImage) else { return nil }
        let trimmed = Self.trimmed(cgImage)
        let image = NSImage(
            cgImage: trimmed,
            size: NSSize(width: CGFloat(trimmed.width) / scale,
                         height: CGFloat(trimmed.height) / scale))
        return cacheCapture(image, pid: pid, windowID: scWindow.windowID, tag: tag, epoch: epoch,
                            cost: cgImage.bytesPerRow * cgImage.height)
    }

    /// One window's still re-taken for a hovered card — found by its
    /// native id among every shareable window (a minimized or other-
    /// Space window still holds its pixels), captured under the hover's
    /// tighter bound. nil when the window is gone or the capture fails;
    /// the card keeps the still it has.
    static func fresh(windowID: CGWindowID, pid: pid_t, tag: String?) async -> NSImage? {
        let epoch = captureEpoch
        guard let shareable = try? await SCShareableContent.excludingDesktopWindows(
            false, onScreenWindowsOnly: false),
              let scWindow = shareable.windows.first(where: { $0.windowID == windowID }),
              scWindow.owningApplication?.processID == pid else { return nil }
        guard epoch == captureEpoch else { return nil }
        let scale = NSScreen.main?.backingScaleFactor ?? 2
        return await capture(scWindow: scWindow, pid: pid, scale: scale, tag: tag, maxAge: hoverFreshness)
    }
}

/// The opt-in live card: one `SCStream` on the one window the pointer
/// rests on, at a thumbnail's size and `framesPerSecond`, torn down the
/// moment the pointer leaves the card or the panel goes. Unlike the
/// one-shot stills it keeps macOS's recording dot lit while it plays —
/// the card's copy says so, and the setting is off by default. Every
/// step fails soft: a window that won't stream keeps its still.
@MainActor
final class DockLiveStill {
    static let framesPerSecond: Int32 = 8

    /// A frame for `windowID`, already sized for the card.
    var onFrame: (@MainActor (CGWindowID, NSImage) -> Void)?
    /// The window streaming now (or starting to).
    private(set) var windowID: CGWindowID?
    private var stream: SCStream?
    private var sink: DockLiveSink?
    /// Bumped on every start and stop — a start still resolving when
    /// the pointer moved on closes what it opened instead of keeping it.
    private var token = 0
    /// The window server's handle for `windowID` owned by `pid`, or nil.
    /// Internal so the tests can stand in for ScreenCaptureKit.
    var lookup: @MainActor (CGWindowID, pid_t) async -> SCWindow? = { windowID, pid in
        guard let shareable = try? await SCShareableContent.excludingDesktopWindows(
            false, onScreenWindowsOnly: false) else { return nil }
        return shareable.windows.first { $0.windowID == windowID && $0.owningApplication?.processID == pid }
    }

    func start(windowID: CGWindowID, pid: pid_t) {
        guard self.windowID != windowID else { return }
        stop()
        token &+= 1
        let started = token
        self.windowID = windowID
        Task { @MainActor [weak self] in
            guard let lookup = self?.lookup else { return }
            let found = await lookup(windowID, pid)
            guard let self, self.token == started else { return }
            guard let scWindow = found else {
                self.forget(started)
                return
            }
            let scale = NSScreen.main?.backingScaleFactor ?? 2
            let bounds = scWindow.frame
            let factor = min(1, DockThumbnailer.pointLimit / max(bounds.width, bounds.height, 1)) * scale
            let configuration = SCStreamConfiguration()
            configuration.width = max(2, Int(bounds.width * factor))
            configuration.height = max(2, Int(bounds.height * factor))
            configuration.scalesToFit = true
            configuration.showsCursor = false
            configuration.capturesAudio = false
            configuration.queueDepth = 3
            configuration.minimumFrameInterval = CMTime(value: 1, timescale: Self.framesPerSecond)
            configuration.pixelFormat = kCVPixelFormatType_32BGRA
            configuration.colorSpaceName = CGColorSpace.sRGB
            let sink = DockLiveSink()
            sink.onImage = { [weak self] frame in
                Task { @MainActor [weak self] in
                    guard let self, self.token == started else { return }
                    self.onFrame?(windowID, NSImage(
                        cgImage: frame.image,
                        size: NSSize(width: CGFloat(frame.image.width) / scale,
                                     height: CGFloat(frame.image.height) / scale)))
                }
            }
            sink.onStop = { [weak self] in
                Task { @MainActor [weak self] in self?.forget(started) }
            }
            let stream = SCStream(filter: SCContentFilter(desktopIndependentWindow: scWindow),
                                  configuration: configuration, delegate: sink)
            do {
                try stream.addStreamOutput(sink, type: .screen,
                                           sampleHandlerQueue: DispatchQueue(label: "jrbar.dock.live"))
                try await stream.startCapture()
            } catch {
                self.forget(started)
                return
            }
            guard self.token == started else {
                try? await stream.stopCapture()
                return
            }
            self.stream = stream
            self.sink = sink
        }
    }

    func stop() {
        token &+= 1
        windowID = nil
        sink = nil
        guard let stream else { return }
        self.stream = nil
        Task { try? await stream.stopCapture() }
    }

    /// A start that came to nothing — no such window, no grant, a stream
    /// that wouldn't open or that the system stopped — forgets its
    /// window, so the next hover on that card tries again instead of
    /// finding it "already streaming". A later start owns the state.
    private func forget(_ started: Int) {
        guard token == started else { return }
        windowID = nil
        sink = nil
        stream = nil
    }

    isolated deinit { stop() }
}

/// A finished frame crossing from the stream's queue to the main actor.
struct DockLiveFrame: @unchecked Sendable {
    let image: CGImage
}

/// Receives the live card's frames on the stream's queue, keeps only
/// complete ones and turns each into a `CGImage` there, off the main
/// thread. Also the stream's delegate — SCK only reports a dead stream
/// through `didStopWithError`.
final class DockLiveSink: NSObject, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    var onImage: (@Sendable (DockLiveFrame) -> Void)?
    private let context = CIContext(options: [.cacheIntermediates: false])

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer,
                of type: SCStreamOutputType) {
        guard type == .screen, sampleBuffer.isValid,
              let attachments = CMSampleBufferGetSampleAttachmentsArray(
                  sampleBuffer, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
              let status = attachments.first?[.status] as? Int,
              status == SCFrameStatus.complete.rawValue,
              let buffer = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        let image = CIImage(cvPixelBuffer: buffer)
        guard let cgImage = context.createCGImage(image, from: image.extent) else { return }
        onImage?(DockLiveFrame(image: cgImage))
    }

    /// The system ended the stream (the window closed, the grant was
    /// pulled) — the owner forgets it.
    var onStop: (@Sendable () -> Void)?

    func stream(_ stream: SCStream, didStopWithError error: any Error) {
        onImage = nil
        onStop?()
    }
}
