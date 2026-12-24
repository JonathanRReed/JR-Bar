import JRBarCore
import AppKit
import CoreMedia
import CoreVideo
import OSLog
import QuartzCore
import ScreenCaptureKit

/// Screen Recording permission facts. `CGPreflightScreenCaptureAccess`
/// is a TCCAccessRequest round-trip, and readers on the card's render
/// path — the status chip, the fold-detail row, the armed gate — were
/// asking it every observation pass: ~125 calls a second in `log show`
/// while the sensor polls. So the answer is cached: a read older than
/// `recheckAfter` re-asks TCC, `request` caches the answer it just got,
/// and `invalidate` drops the cache — the toy calls that when a capture
/// dies (a revoked grant is one way streams fail) and on re-activate,
/// the moment a granted permission actually lands. The Dock's
/// thumbnail gate and the setup walkthrough share this one cache.
@MainActor
enum FoldCapturePermission {
    /// How long a cached preflight stays fresh.
    static let recheckAfter: TimeInterval = 30
    private static var cached = false
    private static var checkedAt: TimeInterval = -.infinity

    /// The cached grant — never a TCC call more often than
    /// `recheckAfter`, so it is safe to read on the per-frame path.
    static var granted: Bool {
        if CACurrentMediaTime() - checkedAt < recheckAfter { return cached }
        return recheck()
    }

    /// Asks TCC now and caches the answer — the one place the preflight
    /// runs. The setup walkthrough's probe uses this so a refresh
    /// reports the truth, not whatever the cache happens to hold.
    @discardableResult
    static func recheck() -> Bool {
        cached = CGPreflightScreenCaptureAccess()
        checkedAt = CACurrentMediaTime()
        return cached
    }

    /// Drops the cache so the next `granted` read asks TCC again.
    static func invalidate() { checkedAt = -.infinity }

    /// Request may prompt, so it runs only from a button or the Dock's
    /// `start` (once, to register JR-Bar in the pane while the answer
    /// is undecided) — and it caches the answer it just got, so the
    /// card flips at once.
    @discardableResult
    static func request() -> Bool {
        cached = CGRequestScreenCaptureAccess()
        checkedAt = CACurrentMediaTime()
        return cached
    }

    static let settingsURL = URL(
        string: "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture")!
}

/// When a failed capture start may try again: not before the wait for the
/// failures in a row has passed on the sensor's clock. The toy asks on
/// every sensor sample, up to 120 a second, and each attempt costs a
/// window-server enumeration and a permission round trip, so a start
/// that keeps failing must not be retried back to back. Pure, with the
/// clock passed in, so the pace can be pinned.
///
/// The first failure waits for nothing: a one-off error, or a revoked
/// grant that hands the fold to the wallpaper, retries at once. Later
/// ones wait 1, 2, 4, 8, 16 and then 30 seconds. Time decays the count
/// (a failure over a minute after the last starts it again), not a
/// delivered frame, so a stream that gives one frame and dies stays
/// throttled. A different source than the one that failed may always
/// start, and so may a clock that ran backwards.
struct FoldCaptureRetry {
    enum Source: Equatable {
        case capture
        case wallpaper
    }

    /// The wait after the 1st, 2nd, ... consecutive failure; the last
    /// holds from then on.
    static let waits: [TimeInterval] = [0, 1, 2, 4, 8, 16, 30]
    static let decayAfter: TimeInterval = 60

    private var failures = 0
    private var failedAt: TimeInterval?
    private var failedSource: Source?

    static func wait(afterFailures count: Int) -> TimeInterval {
        guard count > 0 else { return 0 }
        return waits[min(count, waits.count) - 1]
    }

    func mayStart(_ source: Source, at t: TimeInterval) -> Bool {
        guard let failedAt, source == failedSource else { return true }
        if t < failedAt { return true }
        return t - failedAt >= Self.wait(afterFailures: failures)
    }

    mutating func noteFailure(_ source: Source, at t: TimeInterval) {
        let sameStreak = source == failedSource
        let recent = failedAt.map { t >= $0 && t - $0 <= Self.decayAfter } ?? false
        failures = sameStreak && recent ? failures + 1 : 1
        failedSource = source
        failedAt = t
    }

    /// A fresh ask — a new grant, a display change, the toy switched
    /// back on: forget the failures.
    mutating func reset() {
        failures = 0
        failedAt = nil
        failedSource = nil
    }
}

/// Which way the Duo gets its picture. The live stream is the default and
/// stays so: a hidden defaults key (`jrbar.foldStillCapture`, off) asks
/// for one still taken when the fold arms instead, which the renderer
/// uploads and blurs once rather than on every captured frame. Whether a
/// one-shot still lights the Screen Recording indicator on macOS 27 is
/// unverified, and a frozen picture stops live video behind the fold, so
/// nothing turns it on but the person who sets the key. The Room needs the
/// stream (window cards, the far wall) and ignores it.
enum FoldCaptureMode {
    static let stillKey = "jrbar.foldStillCapture"

    static func stillWanted(defaults: UserDefaults = .standard, dual: Bool) -> Bool {
        !dual && defaults.bool(forKey: stillKey)
    }
}

/// The fold's one colour space: the built-in panel's gamut. The capture
/// films in it, the wallpaper stand-in draws in it and the overlay's
/// layer is tagged with it, so the window server shows the picture
/// exactly as it showed the desktop and nothing shifts when the overlay
/// comes in. Display P3 on a wide-gamut panel, which every recent
/// built-in display is, and sRGB otherwise. Both use the sRGB transfer
/// curve, which the renderer's linear-light read relies on.
enum FoldColour {
    nonisolated static func spaceName(wideGamut: Bool) -> CFString {
        wideGamut ? CGColorSpace.displayP3 : CGColorSpace.sRGB
    }

    @MainActor static func spaceName(for screen: NSScreen?) -> CFString {
        spaceName(wideGamut: screen?.canRepresent(.p3) ?? false)
    }

    @MainActor static func space(for screen: NSScreen?) -> CGColorSpace? {
        CGColorSpace(name: spaceName(for: screen))
    }
}

enum FoldCaptureError: LocalizedError {
    case noStillImage
    case noBuiltinDisplay
    /// ScreenCaptureKit lists no application entry for JR-Bar itself, as
    /// happens while it has no listable windows: the fold keeps its own
    /// pieces out of the picture through that entry.
    case ownAppMissing

    var errorDescription: String? {
        switch self {
        case .noStillImage: return "ScreenCaptureKit returned no image for the still"
        case .noBuiltinDisplay: return "no built-in display to capture"
        case .ownAppMissing: return "JR-Bar is not in the list of apps ScreenCaptureKit can capture"
        }
    }
}

/// The fold's ScreenCaptureKit streams on the built-in display
/// (`CGDisplayIsBuiltin`).
///
/// The Duo look (`dual: false`) needs one picture and nothing else: a
/// single **full** stream, no far wall and no window-list poll. It
/// keeps JR-Bar's own menu-bar pieces — the Screen Bar and the covers —
/// through `exceptingWindows`, so the whole bar folds together the way
/// the Duo's status bar does.
///
/// The Room look (`dual: true`) runs two:
///
/// - **full** — the desktop as it is, minus JR-Bar itself: the source
///   the window cards are cut from and the Reduce-Motion fallback.
/// - **far** — the room's back wall: the display with every
///   application's windows excluded, so the wallpaper (and any
///   unowned system surface) is what shows behind the cards.
///
/// Every stream runs at 60 fps, BGRA in the panel's own colour space
/// (`FoldColour`), no audio, no cursor (cursor motion would mint frames
/// nobody asked for), complete frames only. The Duo films the display's
/// real backing pixels, so the first degrees of a fold are the desktop
/// pixel for pixel; the Room keeps the display in points capped at
/// 2560 px (`streamSize`). In the Room a timer polls the on-screen window list into
/// `PortalDepth` cards at 4 Hz; the card layout only changes when a
/// window does.
///
/// Lifecycle belongs to `FoldArming`: `FoldToy` starts this object when
/// the lid enters the arming band and stops it on cooldown expiry or a
/// full close, so the Screen Recording indicator only shows while a
/// fold can actually be on screen.
@MainActor
final class FoldCapture {
    /// Two streams and the card poll (the Room), or one stream (the Duo).
    let dual: Bool
    /// The Duo's picture as one still taken at `start` instead of a
    /// stream (`FoldCaptureMode`). Never with `dual`.
    let still: Bool
    private var stillTaken = false
    private let fullSink = Sink()
    private let farSink = Sink()
    private var fullDelivery: FoldFrameDelivery?
    private var farDelivery: FoldFrameDelivery?
    private var fullStream: SCStream?
    private var farStream: SCStream?
    private var isStarting = false
    private var startGeneration: UInt64 = 0

    isolated deinit {
        layoutTimer?.invalidate()
    }
    /// Set by `stop` while `start` is still suspended inside an await —
    /// the start re-checks it before keeping the streams it just opened,
    /// so a pause can't orphan a live capture on a dropped FoldCapture.
    private var stopRequested = false
    /// Called once per accepted full-frame so the overlay can push + redraw.
    var onFullFrame: (@MainActor (CVPixelBuffer) -> Void)?
    /// Called once per accepted far-wall frame.
    var onFarFrame: (@MainActor (CVPixelBuffer) -> Void)?
    var onFarFrameInvalidated: (@MainActor () -> Void)?
    /// Called when the card layout changes — windows open, close, move
    /// or reorder. Never per frame: the rects only matter while frames
    /// flow, and unchanged layouts don't re-emit.
    var onCards: (@MainActor ([PortalDepth.Card]) -> Void)?
    /// Called when the full stream dies on its own — SCK reports a
    /// stopped stream through its delegate, and without one a dead
    /// capture is silent: frames simply stop arriving with `hasFrame`
    /// left true. A dead far stream invalidates its picture so the
    /// renderer uses the current full frame as the far wall.
    var onError: (@MainActor (String) -> Void)?
    /// True once the full stream has delivered a complete frame — the
    /// overlay's gate.
    private(set) var hasFrame = false
    /// True once the far wall has delivered — until then the renderer
    /// stands the full texture in for it.
    private(set) var hasFarFrame = false
    private var farStreamFailed = false
    /// The last stream-death reason, for the card's diagnostic line.
    private(set) var lastError: String?

    /// The window-layout poll: windows move rarely, and the poll is a
    /// sub-millisecond CGWindowList read.
    private var layoutTimer: Timer?
    /// The built-in display's Quartz frame (points, top-left origin) —
    /// the space `CGWindowListCopyWindowInfo` reports bounds in.
    private var displayFrameQuartz = CGRect.zero
    private var lastCardRects: [CGRect] = []

    init(dual: Bool = true, still: Bool = false) {
        self.dual = dual
        self.still = still && !dual
        let fullDelivery = FoldFrameDelivery { [weak self] buffer in
            guard let self, !self.stopRequested else { return }
            if !self.hasFrame {
                FoldLog.log.notice("capture: first full frame delivered")
            }
            self.hasFrame = true
            self.onFullFrame?(buffer)
        }
        self.fullDelivery = fullDelivery
        fullSink.onFrame = { [weak fullDelivery] in fullDelivery?.submit($0) }
        fullSink.onError = { [weak self] message in
            Task { @MainActor [weak self] in
                guard let self, !self.stopRequested else { return }
                FoldLog.log.error("capture: full stream stopped: \(message, privacy: .public)")
                self.lastError = message
                self.onError?(message)
            }
        }
        let farDelivery = FoldFrameDelivery { [weak self] buffer in
            self?.noteFarFrame(buffer)
        }
        self.farDelivery = farDelivery
        farSink.onFrame = { [weak farDelivery] in farDelivery?.submit($0) }
        farSink.onError = { [weak self] message in
            Task { @MainActor [weak self] in
                guard let self, !self.stopRequested else { return }
                self.noteFarStreamFailure(message)
            }
        }
    }

    func noteFarStreamFailure(_ message: String) {
        guard !stopRequested, !farStreamFailed else { return }
        farStreamFailed = true
        hasFarFrame = false
        farDelivery?.discard()
        FoldLog.log.error("capture: far stream stopped: \(message, privacy: .public)")
        onFarFrameInvalidated?()
    }

    func noteFarFrame(_ buffer: CVPixelBuffer) {
        guard !stopRequested, !farStreamFailed else { return }
        if !hasFarFrame {
            FoldLog.log.notice("capture: first far-wall frame delivered")
        }
        hasFarFrame = true
        onFarFrame?(buffer)
    }

    func noteFarStartFailure(_ error: Error) {
        noteFarStreamFailure(error.localizedDescription)
    }

    /// Starts both streams. Safe to call again while running.
    func start() async throws {
        guard !isStarting, fullStream == nil, !stillTaken else { return }
        isStarting = true
        startGeneration &+= 1
        let generation = startGeneration
        defer { isStarting = false }
        stopRequested = false
        farStreamFailed = false
        lastError = nil
        let content = try await SCShareableContent.excludingDesktopWindows(
            false, onScreenWindowsOnly: false)
        guard !stopRequested, startGeneration == generation else { return }
        guard let display = content.displays.first(where: { CGDisplayIsBuiltin($0.displayID) != 0 })
        else { throw FoldCaptureError.noBuiltinDisplay }
        let ownPID = ProcessInfo.processInfo.processIdentifier
        guard let ownApp = content.applications.first(where: { $0.processID == ownPID })
        else { throw FoldCaptureError.ownAppMissing }
        displayFrameQuartz = CGDisplayBounds(display.displayID)

        // The Duo's one picture keeps our own menu-bar pieces; the
        // Room's near stream is everything minus ourselves, and its far
        // wall the display with every application's windows excluded,
        // which is the wallpaper and any unowned system surface.
        let barWindows = dual ? [] : Self.ownBarWindows(in: content, display: display)
        let fullFilter = SCContentFilter(
            display: display, excludingApplications: [ownApp], exceptingWindows: barWindows)

        let config = SCStreamConfiguration()
        let size = Self.streamSize(points: fullFilter.contentRect.size,
                                   pointPixelScale: Double(fullFilter.pointPixelScale), dual: dual)
        config.width = Int(size.width)
        config.height = Int(size.height)
        if !dual { config.captureResolution = .best }
        config.minimumFrameInterval = CMTime(value: 1, timescale: 60)
        config.queueDepth = 4
        config.showsCursor = false
        config.capturesAudio = false
        config.pixelFormat = kCVPixelFormatType_32BGRA
        let colour = FoldColour.spaceName(for: FoldOverlayWindow.builtinScreen())
        config.colorSpaceName = colour
        FoldLog.log.notice("capture: \(config.width, privacy: .public)x\(config.height, privacy: .public) px in \(colour as String, privacy: .public)")
        if still {
            // One picture now, no stream: the renderer builds its blur
            // pyramid from it once, and the fold folds a held picture.
            let sample = try await SCScreenshotManager.captureSampleBuffer(
                contentFilter: fullFilter, configuration: config)
            guard !stopRequested, startGeneration == generation else { return }
            guard let image = CMSampleBufferGetImageBuffer(sample) else {
                throw FoldCaptureError.noStillImage
            }
            stillTaken = true
            hasFrame = true
            FoldLog.log.notice("capture: one still taken, no stream (\(barWindows.count, privacy: .public) bar windows kept)")
            onFullFrame?(image)
            return
        }
        let outputQueue = DispatchQueue(label: "jrbar.fold.capture")
        let full = SCStream(filter: fullFilter, configuration: config, delegate: fullSink)
        try full.addStreamOutput(fullSink, type: .screen, sampleHandlerQueue: outputQueue)
        var far: SCStream?
        if dual {
            let farFilter = SCContentFilter(
                display: display, excludingApplications: content.applications,
                exceptingWindows: [])
            let stream = SCStream(filter: farFilter, configuration: config, delegate: farSink)
            try stream.addStreamOutput(farSink, type: .screen, sampleHandlerQueue: outputQueue)
            far = stream
        }
        try await full.startCapture()
        guard !stopRequested, startGeneration == generation else {
            try? await full.stopCapture()
            return
        }
        if let farStreamCandidate = far {
            do {
                try await farStreamCandidate.startCapture()
            } catch {
                // The far wall is the nice-to-have half: if its stream
                // refuses (some systems balk at an empty application set)
                // the full texture stands in and the fold still runs.
                far = nil
                noteFarStartFailure(error)
            }
        }
        if dual {
            FoldLog.log.notice("capture: streams started (60fps, dual)")
        } else {
            FoldLog.log.notice("capture: stream started (60fps, one picture, \(barWindows.count, privacy: .public) bar windows kept)")
        }
        if stopRequested || startGeneration != generation {
            // A stop landed while start was suspended: close what just
            // opened instead of storing it where nobody can reach it.
            try? await full.stopCapture()
            if let far { try? await far.stopCapture() }
            return
        }
        fullStream = full
        farStream = far
        if dual { startLayoutPolling() }
    }

    /// The size a stream films at, from the filter's content size in
    /// points and its point-to-pixel scale. The Duo takes the display's
    /// backing pixels exactly, the same size as the overlay's drawable,
    /// so the resting frame is the desktop pixel for pixel and the hinge
    /// row stays as sharp as the desktop was. The Room keeps its earlier
    /// size, the display in points capped at 2560 px on the long edge: it
    /// holds two streams and five full-size textures, and it defocuses
    /// everything it draws.
    nonisolated static func streamSize(points: CGSize, pointPixelScale: Double, dual: Bool) -> CGSize {
        if dual {
            let cap = min(1, 2560 / max(1, max(points.width, points.height)))
            return CGSize(width: max(2, (points.width * cap).rounded(.down)),
                          height: max(2, (points.height * cap).rounded(.down)))
        }
        let scale = pointPixelScale.isFinite && pointPixelScale > 0 ? pointPixelScale : 1
        return CGSize(width: max(2, (points.width * scale).rounded()),
                      height: max(2, (points.height * scale).rounded()))
    }

    /// JR-Bar's own windows that live in the menu bar — the Screen Bar and
    /// the covers — so the Duo's picture keeps the whole bar. The
    /// fold's own overlay never qualifies: it sits far above the bar
    /// levels, and `sharingType = .none` keeps it out regardless. The notch
    /// island is left out by name: at rest it fits the bar's band, and the
    /// notch the fold draws over is the real one.
    private static func ownBarWindows(in content: SCShareableContent,
                                      display: SCDisplay) -> [SCWindow] {
        let pid = ProcessInfo.processInfo.processIdentifier
        let notch = notchWindowIDs(NSApp?.windows ?? [])
        let own = content.windows.filter { $0.owningApplication?.processID == pid && !notch.contains($0.windowID) }
        let facts = own.map {
            BarWindowFacts(id: $0.windowID, frame: $0.frame, layer: $0.windowLayer)
        }
        let keep = Set(barWindowIDs(facts, displayFrame: CGDisplayBounds(display.displayID),
                                    barHeight: menuBarHeight()))
        return own.filter { keep.contains($0.windowID) }
    }

    /// The notch's own windows: the island, its shadow, the glass card and
    /// the peek. Screenshots show them; the fold's picture does not.
    static func notchWindowIDs(_ windows: [NSWindow]) -> Set<CGWindowID> {
        Set(windows.filter {
            $0 is NotchIslandWindow || $0 is NotchShadowPanel || $0 is NotchCardPanel || $0 is ScreenBarPeekPanel
        }.map { CGWindowID(max(0, $0.windowNumber)) })
    }

    /// One window as the bar rule sees it: its id, its frame in global
    /// top-left points, its window level.
    struct BarWindowFacts: Equatable, Sendable {
        var id: CGWindowID
        var frame: CGRect
        var layer: Int
    }

    /// The bar rule, pure: a window at a menu-bar level (the main menu
    /// through two above the status bar) that sits inside the top band
    /// of the display, `barHeight` tall plus a couple of points.
    nonisolated static func barWindowIDs(_ windows: [BarWindowFacts], displayFrame: CGRect,
                                         barHeight: Double) -> [CGWindowID] {
        let lowest = Int(CGWindowLevelForKey(.mainMenuWindow))
        let highest = Int(CGWindowLevelForKey(.statusWindow)) + 2
        let band = CGRect(x: displayFrame.minX, y: displayFrame.minY - 1,
                          width: displayFrame.width, height: barHeight + 3)
        return windows.filter { w in
            (lowest...highest).contains(w.layer) && !w.frame.isEmpty
                && band.contains(w.frame) && w.frame.intersects(displayFrame)
        }.map(\.id)
    }

    /// The built-in screen's menu-bar height in points, with a floor for
    /// an auto-hidden bar.
    private static func menuBarHeight() -> Double {
        let screen = FoldOverlayWindow.builtinScreen()
        let inset = screen.map { $0.frame.maxY - $0.visibleFrame.maxY } ?? 0
        return max(Double(inset), Double(NSStatusBar.system.thickness), 24)
    }

    func stop() async {
        stopRequested = true
        startGeneration &+= 1
        fullDelivery?.discard()
        farDelivery?.discard()
        layoutTimer?.invalidate()
        layoutTimer = nil
        let full = fullStream, far = farStream
        fullStream = nil
        farStream = nil
        hasFrame = false
        hasFarFrame = false
        stillTaken = false
        lastCardRects = []
        if let full { try? await full.stopCapture() }
        if let far { try? await far.stopCapture() }
    }

    // MARK: Window cards

    /// Polls the on-screen window list on the main actor — a
    /// sub-millisecond CGWindowList read — and emits only on change.
    private func startLayoutPolling() {
        layoutTimer?.invalidate()
        layoutTimer = nil
        pollWindowLayout()
        let timer = Timer(timeInterval: 0.25, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.pollWindowLayout() }
        }
        RunLoop.main.add(timer, forMode: .common)
        layoutTimer = timer
    }

    private func pollWindowLayout() {
        let frame = displayFrameQuartz
        guard !stopRequested, frame.width > 0 else { return }
        let entries = CGWindowListCopyWindowInfo(
            [.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID
        ) as? [[String: Any]] ?? []
        var infos: [PortalDepth.WindowInfo] = []
        infos.reserveCapacity(min(entries.count, 24))
        for entry in entries {
            guard let bounds = entry[kCGWindowBounds as String] as? [String: Any],
                  let rect = CGRect(dictionaryRepresentation: bounds as CFDictionary)
            else { continue }
            infos.append(PortalDepth.WindowInfo(
                rect: rect,
                layer: entry[kCGWindowLayer as String] as? Int ?? 0,
                ownerPID: (entry[kCGWindowOwnerPID as String] as? Int).flatMap { Int32(processID: $0) } ?? 0,
                alpha: entry[kCGWindowAlpha as String] as? Double ?? 1))
        }
        let rects = PortalDepth.cardRects(
            from: infos, displayFrame: frame,
            ownPID: ProcessInfo.processInfo.processIdentifier)
        guard rects != lastCardRects else { return }
        lastCardRects = rects
        onCards?(PortalDepth.cards(for: rects))
    }
}

/// Receives frames on the stream's own queue and keeps only the newest
/// complete one; a partial frame would tear under the projection. It is
/// also the stream's delegate, because the only place SCK reports a dead
/// stream is `didStopWithError` — a nil delegate makes a silent capture.
private final class Sink: NSObject, SCStreamOutput, SCStreamDelegate, @unchecked Sendable {
    var onFrame: (@Sendable (CVPixelBuffer) -> Void)?
    var onError: (@Sendable (String) -> Void)?

    func stream(_ stream: SCStream, didOutputSampleBuffer sampleBuffer: CMSampleBuffer,
                of type: SCStreamOutputType) {
        guard type == .screen, sampleBuffer.isValid,
              let attachments = CMSampleBufferGetSampleAttachmentsArray(
                  sampleBuffer, createIfNecessary: false) as? [[SCStreamFrameInfo: Any]],
              let status = attachments.first?[.status] as? Int,
              status == SCFrameStatus.complete.rawValue,
              let image = CMSampleBufferGetImageBuffer(sampleBuffer) else { return }
        onFrame?(image)
    }

    func stream(_ stream: SCStream, didStopWithError error: any Error) {
        onError?(error.localizedDescription)
    }
}
