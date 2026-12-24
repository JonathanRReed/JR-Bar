import JRBarUI
import AppKit
import JRBarCore
import JRBarLEDS
import QuartzCore
import SwiftUI

/// A program change gets one fade, unless Reduce Motion is on when it lands.
struct ScreenBarCrossfade {
    private(set) var duration: CFTimeInterval?

    mutating func arm(over seconds: CFTimeInterval, reduceMotion: Bool) {
        duration = reduceMotion ? nil : seconds
    }

    mutating func consume(reduceMotion: Bool) -> CFTimeInterval? {
        let seconds = duration
        duration = nil
        return reduceMotion ? nil : seconds
    }
}

/// The Screen Bar's drawing surface: four layers composited by the window
/// server and nothing rasterised in this process.
///
/// * `housingLayer` -- solid black, drawn only while our notch island is
///   up: the strip's seat. Square at the top where it runs into the
///   island's face, the notch profile's radius on its bottom corners, so
///   island and band read as one continuous black shape.
/// * `bandLayer`  -- the 4 pt rounded status band, one horizontal gradient;
/// * `haloLayer`  -- the same gradient, a little larger, softened by a
///   vertical alpha mask and drawn at `HALO_ALPHA` below the band so the
///   strip reads as light, not paint. (A Core Image blur would pull the
///   whole layer tree back into this process; a mask stays on the render
///   server.)
/// * `outlineLayer` -- the design's neutral 0.8 pt housing outline.
///
/// Two ways to paint it. `play(plan:anchor:)` hands a whole program to Core
/// Animation as keyframe animations on the gradient's `colors` (fixed stop
/// locations, one per 4 pt column) so the app idles while the band moves;
/// `display(colors:)` paints one frame, for the frame-clock fallback.
@MainActor
final class ScreenBarView: NSView {
    private var isRestingNotch: Bool {
        guard wingGeometry.notchDepth > 0, wingGeometry.menuRowStemWidth > 0,
              !wingGeometry.followsCapsule else { return false }
        let scale = NotchPixelGrid.sanitized(wingGeometry.backingScale)
        let restingDepth = (wingGeometry.notchDepth * scale - 1e-4).rounded(.up) / scale
        return (islandFrame?.height ?? 0) <= restingDepth + 1e-4
    }

    var earRecoveryReduceMotionOverride: Bool?
    /// A test's own answer for Reduce Motion where the light's plan is
    /// built; nil reads the Mac's setting.
    var lightReduceMotionOverride: Bool?
    private let lightLayer = CALayer()
    private var usesRestingLight = false
    private var restingOpacity: Float = 0
    private static let leadOpacityKey = "jrbar.resting-opacity.lead"
    private static let loopOpacityKey = "jrbar.resting-opacity.loop"
    private let bandLayer = CAGradientLayer()
    private let haloLayer = CAGradientLayer()
    private var playbackBand: ScreenBarGradientTiles?
    private var playbackHalo: ScreenBarGradientTiles?
    private let haloMask = CAGradientLayer()
    private let bandGeometryMask = CAShapeLayer()
    private let haloGeometryMask = CAShapeLayer()
    private let outlineLayer = CAShapeLayer()
    private let housingLayer = CAShapeLayer()
    private let shoulderLayer = CAShapeLayer()
    private let colorSpace = ScreenBarGradientFrames.colorSpace
    private var lastStops: [BandStop] = []
    private var lastBandWidth: CGFloat = -1
    private(set) var bandRect: NSRect = .zero {
        didSet { if bandRect != oldValue { lightFeed?.bandMoved() } }
    }
    /// Told what the light shows and where the strip is. Only the app's own
    /// Screen Bar has one.
    var lightFeed: ScreenBarLightFeed?
    /// The width the window would have without the content wings' claim —
    /// the band hugs the notch (plus the glow wings) rather than growing
    /// into the flanks the slots widened the window for.
    var bandSpan: CGFloat = 0
    /// The slots' content, pushed by the controller on each core change;
    var wings: ScreenBarWings = .empty {
        didSet { if wings != oldValue { relayout() } }
    }
    /// The claim `windowFrame` was built with — the ceiling on each
    /// side's ear. `updateWingChips` resolves it to the ears' drawn
    /// bounds, which are what hit regions and wing gestures answer to.
    private var updatingWingLayout = false
    private var updatingLayout = false
    /// Whether a wing update animated content; geometry is always immediate.
    var onWingLayout: ((Bool) -> Void)?

    func updateLayout(_ updates: () -> Void) {
        let wasUpdating = updatingLayout
        updatingLayout = true
        updates()
        updatingLayout = wasUpdating
        if !wasUpdating { relayout() }
    }
    var wingGeometry = ScreenBarWingGeometry() {
        didSet { if wingGeometry != oldValue && !updatingWingLayout { relayout() } }
    }
    /// The native menu and status-item limits in view coordinates.
    var rightEarLimit: CGFloat? {
        didSet { if rightEarLimit != oldValue && !updatingWingLayout { relayout() } }
    }
    var leftEarLimit: CGFloat? {
        didSet { if leftEarLimit != oldValue && !updatingWingLayout { relayout() } }
    }
    /// Apply both collision limits and their measured claims as one layout.
    func configureWingLayout(geometry: ScreenBarWingGeometry, leftLimit: CGFloat?, rightLimit: CGFloat?) {
        guard geometry != wingGeometry || leftLimit != leftEarLimit || rightLimit != rightEarLimit else { return }
        updatingWingLayout = true
        wingGeometry = geometry
        leftEarLimit = leftLimit
        rightEarLimit = rightLimit
        updatingWingLayout = false
        relayout()
    }

    static let markMinWidth: CGFloat = 22
    /// The bar's bottom corner — the notch profile's resolution
    /// (`screen_bar_notch_profile` + `screen_bar_notch_corner`), pushed
    /// by the controller so the wrap's silhouette is the bezel's own.
    var notchCornerRadius: CGFloat = NotchProfile.standardCornerRadius {
        didSet { if notchCornerRadius != oldValue { relayout() } }
    }
    /// The ear's drawn bounds in view coordinates — content-sized,
    /// hugging the bezel — not the claim that capped it.
    private(set) var leftWingRect: NSRect?
    private(set) var rightWingRect: NSRect?
    /// The wings' shared tray — ear to ear, flush with the bezel's
    /// bottom edge — in view coordinates; nil while no wing is drawn or
    /// the screen has no notch to wrap.
    private(set) var trayRect: NSRect?
    /// The notch island's frame in view coordinates while it is ours and
    /// on screen — pushed by the controller on every reposition. Non-nil
    /// couples the band: the strip runs the island's width under it and
    /// `housingLayer` continues its silhouette (`ScreenBarCoupling`).
    /// nil is the standalone band: Notch off, the island parked, an
    /// external provider rendering, or a screen with no notch.
    var islandFrame: CGRect?
    /// The housing's drawn bounds in view coordinates — ours, so it joins
    /// the hit region; nil while the band stands alone.
    private(set) var housingRect: NSRect?
    private(set) var shoulderPath: CGPath?
    private(set) var nativeShoulderPath: CGPath?
    /// The actual housing after removing native-menu space.
    private(set) var housingPaintPath: CGPath?
    private let wingsModel = ScreenBarWingsModel()
    private var wingsHosting: NSHostingView<ScreenBarWingsView>?
    private var lastWingDiagnostic: String?
    var onAccessibilityPress: @MainActor () -> Bool = { false }
    /// Somebody can see the band (`ScreenBarVisibility.live`): the ears'
    /// own timelines pause while it is false.
    var wingsLive: Bool {
        get { wingsModel.live }
        set {
            if wingsModel.live != newValue { wingsModel.live = newValue }
        }
    }
    /// The display floor for a lit color, stored as a linear-light fraction.
    var minGlow: CGFloat = ScreenBarDesign.minGlow {
        didSet {
            guard minGlow != oldValue else { return }
            if let playback = lastPlay {
                play(plan: playback.plan, anchor: playback.anchor, linked: playback.linked)
            } else {
                display(colors: lastDisplayedColors)
            }
        }
    }
    var displayFloor: Double { LEDSTransfer.linearToSRGB(Double(minGlow)) }
    private var lastDisplayedColors: [RGB] = []
    private var bandIsLit = false {
        didSet { if bandIsLit != oldValue { updateOutline() } }
    }
    /// CGColor objects are the per-frame allocation hot spot; the palette a
    /// program cycles through is small, so cache them by quantised value.
    private var colorCache: [UInt64: CGColor] = [:]
    /// What Core Animation was last handed; a re-`play` with the same plan
    /// at the same anchor and width changes nothing on screen.
    private var lastPlay: (plan: LEDSKeyframePlan, anchor: CFTimeInterval, width: CGFloat, displayFloor: Double, linked: Bool)?
    private static let haloEnabled = ProcessInfo.processInfo.environment["JRBAR_NO_HALO"] == nil
    private static let leadKey = "jrbar.lead"
    private static let loopKey = "jrbar.loop"
    /// Reduce Motion is a live setting; read it per call, never cached.
    private static var reduceMotion: Bool { NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }
    /// Which mode the layers are in, so a switch resets the other's state.
    private(set) var isPlayingKeyframes = false
    private(set) var keyframesInstalled = false
    var onKeyframesChanged: (() -> Void)?
    typealias GradientRenderer = @Sendable (LEDSKeyframePlan, CGFloat, Bool, Double, Bool) async -> ScreenBarGradientFrames
    static let defaultGradientRenderer: GradientRenderer = { plan, width, reduced, displayFloor, linked in
        await Task.detached(priority: .userInitiated) {
            ScreenBarGradientFrames.build(plan: plan, width: width, reduced: reduced, displayFloor: displayFloor,
                                          allowsSlowerCadence: !linked)
        }.value
    }
    var gradientRenderer: GradientRenderer = defaultGradientRenderer

    // Putting a keyframe plan on the layers is not free. Core Animation
    // copies every keyframe's colours when the animation is added, on the
    // main thread: about a fifth of a second for a long program on a wide
    // band. The band's width follows the notch island, so an island that
    // was hovered, opened or closed re-installed the plan on every step of
    // its move, and the notch stuttered under the pointer. So a plan is
    // only installed once the band has stopped changing size, and never
    // while the island is being used. The frame clock paints the band in
    // the meantime, sample for sample what the plan would have shown.

    /// The notch island is hovered, open or moving: no plan is installed
    /// until it is not. The controller wires this to the notch.
    var installsHeld: @MainActor () -> Bool = { false }
    /// How long the band's width must hold still before its plan goes on.
    var resizeSettle: TimeInterval = ScreenBarView.resizeSettle
    nonisolated static let resizeSettle: TimeInterval = 0.4
    /// How often a held install looks again.
    nonisolated static let holdRecheck: TimeInterval = 0.4
    /// The longest an island left open keeps the band on the frame clock.
    nonisolated static let longestHold: TimeInterval = 60
    /// The clock and the delayed second look; a test passes its own.
    var mediaNow: () -> CFTimeInterval = { CACurrentMediaTime() }
    var afterDelay: (TimeInterval, @escaping @MainActor () -> Void) -> Void = { delay, work in
        DispatchQueue.main.asyncAfter(deadline: .now() + delay) { MainActor.assumeIsolated { work() } }
    }
    private var lastPlayedWidth: CGFloat?
    private var resizedAt: CFTimeInterval = -.infinity
    private var heldSince: CFTimeInterval?
    /// Bumped whenever a waiting install is replaced or dropped, so an old
    /// delayed look finds it is no longer the one being waited on.
    private var installWaitToken: UInt64 = 0
    /// A plan is chosen but waiting for the band to settle or the island
    /// to be let go.
    private(set) var installWaiting = false

    /// How long to wait before installing a plan, or nil to install now.
    /// Held, the answer is "look again shortly", until the hold has run
    /// `longestHold`. Otherwise it is whatever is left of the settle since
    /// the band last changed width.
    nonisolated static func installWait(sinceResize: TimeInterval, settle: TimeInterval,
                                        held: Bool, heldFor: TimeInterval) -> TimeInterval? {
        if held, heldFor < longestHold { return holdRecheck }
        if sinceResize < settle { return max(0.01, settle - sinceResize) }
        return nil
    }

    /// Install the chosen plan now, or wait and look again.
    private func pendingInstallDelay() -> TimeInterval? {
        let now = mediaNow()
        let held = installsHeld()
        if held {
            if heldSince == nil { heldSince = now }
        } else {
            heldSince = nil
        }
        return Self.installWait(sinceResize: now - resizedAt, settle: resizeSettle,
                                held: held, heldFor: now - (heldSince ?? now))
    }

    private func scheduleInstall() {
        installWaitToken &+= 1
        guard let wait = pendingInstallDelay() else {
            installWaiting = false
            prepareGradient()
            return
        }
        installWaiting = true
        let token = installWaitToken
        afterDelay(wait) { [weak self] in
            guard let self, self.isPlayingKeyframes, self.installWaitToken == token else { return }
            self.scheduleInstall()
        }
    }

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        let root = CALayer()
        root.isOpaque = false
        root.backgroundColor = nil
        layer = root
        layerContentsRedrawPolicy = .never

        for gradient in [haloLayer, bandLayer] {
            gradient.startPoint = CGPoint(x: 0, y: 0.5)
            gradient.endPoint = CGPoint(x: 1, y: 0.5)
            gradient.type = .axial
            gradient.isOpaque = false
            gradient.actions = ["colors": NSNull(), "locations": NSNull(), "bounds": NSNull(), "position": NSNull(), "opacity": NSNull(), "hidden": NSNull()]
        }
        bandLayer.cornerRadius = ScreenBarDesign.cornerRadius
        bandLayer.masksToBounds = true
        bandLayer.cornerCurve = .continuous

        // The halo reads through the mask's dim edges, so the layer needs
        // more than the design constant to land at 0.16 perceived alpha —
        // 2.4 was tuned by eye against the band's dark floor.
        haloLayer.opacity = Float(ScreenBarDesign.haloAlpha) * 2.4
        haloMask.startPoint = CGPoint(x: 0.5, y: 0)
        haloMask.endPoint = CGPoint(x: 0.5, y: 1)
        haloMask.type = .axial
        haloMask.colors = [
            CGColor(colorSpace: colorSpace, components: [1, 1, 1, 0])!,
            CGColor(colorSpace: colorSpace, components: [1, 1, 1, 0.85])!,
            CGColor(colorSpace: colorSpace, components: [1, 1, 1, 1])!,
            CGColor(colorSpace: colorSpace, components: [1, 1, 1, 0.85])!,
            CGColor(colorSpace: colorSpace, components: [1, 1, 1, 0])!,
        ]
        haloMask.locations = [0, 0.3, 0.5, 0.7, 1]
        haloMask.cornerRadius = 5
        haloMask.cornerCurve = .continuous
        haloMask.actions = ["bounds": NSNull(), "position": NSNull()]
        haloLayer.mask = haloMask
        haloMask.mask = haloGeometryMask
        bandLayer.mask = bandGeometryMask
        for mask in [bandGeometryMask, haloGeometryMask] {
            mask.fillColor = CGColor(gray: 1, alpha: 1)
            mask.actions = ["path": NSNull(), "bounds": NSNull(), "position": NSNull()]
        }
        haloLayer.isHidden = !Self.haloEnabled

        outlineLayer.fillColor = nil
        outlineLayer.lineWidth = 0.8
        updateOutline()
        outlineLayer.actions = ["path": NSNull(), "strokeColor": NSNull()]

        // The island's own material: plain black, no stroke — the same
        // `.fill(.black)` the island's background wears.
        housingLayer.fillColor = CGColor(gray: 0, alpha: 1)
        housingLayer.isHidden = true
        housingLayer.actions = ["path": NSNull(), "position": NSNull(), "bounds": NSNull(), "hidden": NSNull()]

        shoulderLayer.fillColor = CGColor(gray: 0, alpha: 1)
        shoulderLayer.actions = ["path": NSNull(), "hidden": NSNull()]
        lightLayer.actions = [
            "bounds": NSNull(), "position": NSNull(), "opacity": CABasicAnimation(keyPath: "opacity")
        ]
        root.addSublayer(shoulderLayer)
        root.addSublayer(lightLayer)
        lightLayer.addSublayer(housingLayer)
        lightLayer.addSublayer(haloLayer)
        lightLayer.addSublayer(bandLayer)
        lightLayer.addSublayer(outlineLayer)

        // A status light, not a bare coloured rect: VoiceOver gets a name
        // for the band (the controller refines the label when a program
        // is refused).
        setAccessibilityElement(false)
        setAccessibilityRole(.button)
        setAccessibilityLabel("Screen Bar: agent status light")
        setAccessibilityHelp("Mirrors the agents' status; the same words are on the JR-Bar menu bar item")
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not supported") }

    override var isFlipped: Bool { false }

    override func accessibilityPerformPress() -> Bool {
        onAccessibilityPress()
    }

    override func accessibilityFrame() -> NSRect {
        guard let window, !bandRect.isEmpty else { return super.accessibilityFrame() }
        return window.convertToScreen(convert(bandRect, to: nil))
    }

    override func layout() {
        super.layout()
        relayout()
    }

    func relayout() {
        guard !updatingLayout else { return }
        let size = bounds.size
        // Resolve the wings before seating the light. Their lower edge
        // belongs to the same silhouette as the island.
        updateWingChips()
        // The wings own a silhouette even when the Notch utility is off.
        // Seat the light below whichever of those bodies is visible.
        var silhouette = trayRect
        var couplingRadius = notchCornerRadius
        var islandBody: CGRect?
        let resting = isRestingNotch
        let islandPaint = resting ? nil : islandFrame.flatMap { islandPaintPath($0) }
        shoulderPath = nil
        if !resting, let islandFrame, islandFrame.intersects(CGRect(origin: .zero, size: size)) {
            // The housing continues the island's body, which stands in
            // from the frame's edge by the shoulder's width: the frame
            // itself would step the housing's sides out past the island's.
            let body = NotchSilhouetteGeometry.body(of: islandFrame, notchWidth: wingGeometry.notchWidth,
                                                    notchDepth: wingGeometry.notchDepth)
            islandBody = body
            couplingRadius = NotchSilhouetteGeometry.radius(size: islandFrame.size,
                notchDepth: wingGeometry.notchDepth, restingRadius: notchCornerRadius)
            silhouette = trayRect.map { tray in
                let depth = max(0, tray.minY - body.minY)
                if depth >= ScreenBarGeometry.wingSeatHeight, body.maxY == tray.maxY {
                    shoulderPath = ScreenBarGeometry.shoulderConnector(tray: tray, body: body,
                        trayRadius: notchCornerRadius, bodyRadius: couplingRadius)
                    return body
                }
                let progress = min(1, depth / ScreenBarGeometry.wingSeatHeight)
                let blend = progress * progress * (3 - 2 * progress)
                // From the wings' own edges: they are seldom the same width,
                // so the foot is not centred on the notch until it leaves them.
                let wide = (left: min(body.minX, tray.minX), right: max(body.maxX, tray.maxX))
                let left = wide.left + (body.minX - wide.left) * blend
                let width = wide.right + (body.maxX - wide.right) * blend - left
                let bottom = min(body.minY, tray.minY)
                let top = max(body.maxY, tray.maxY)
                let foot = CGRect(x: left, y: bottom,
                                  width: width, height: top - bottom)
                let joiningBody = CGRect(x: foot.minX, y: body.minY, width: width, height: body.height)
                shoulderPath = ScreenBarGeometry.shoulderConnector(tray: tray, body: joiningBody,
                    trayRadius: notchCornerRadius, bodyRadius: couplingRadius)
                return foot
            } ?? body
        }
        let rect: NSRect
        // How far a folding island's light is into its resting seat, and the
        // light itself, curved up both sides of the notch, the wings or a
        // grown island; nil draws the straight strip.
        var settled: CGFloat = resting ? 1 : 0
        var ribbon: (path: CGPath, glow: CGPath, frame: CGRect)?
        if resting {
            let coupling = restingCoupling(in: size)
            rect = coupling.band
            housingRect = coupling.housing
            housingPaintPath = Self.housingPath(coupling.housing, radius: coupling.cornerRadius)
            housingLayer.path = housingPaintPath
            housingLayer.isHidden = false
            ribbon = Self.ribbon(under: coupling.housing.minX...coupling.housing.maxX, seat: coupling)
        } else if wingGeometry.notchDepth > 0, let silhouette {
            var coupling = ScreenBarGeometry.coupledBand(in: size, island: silhouette,
                cornerRadius: couplingRadius)
            if let islandFrame, islandBody != nil {
                var span = (left: silhouette.minX, right: silhouette.maxX)
                if wingGeometry.menuRowStemWidth > 0, !wingGeometry.followsCapsule {
                    settled = ScreenBarGeometry.restingBlend(depth: islandFrame.height - wingGeometry.notchDepth)
                    // The resting seat, carried down to where the foot is now:
                    // the foot keeps its own sides.
                    let rest = restingCoupling(in: size, under: silhouette)
                    coupling = coupling.blended(toward: rest, by: settled)
                    span.left += (rest.housing.minX - span.left) * settled
                    span.right += (rest.housing.maxX - span.right) * settled
                }
                ribbon = Self.ribbon(under: span.left...max(span.left, span.right), seat: coupling)
            }
            rect = coupling.band
            housingRect = coupling.housing
            housingPaintPath = menuSafePath(Self.housingPath(coupling.housing, radius: coupling.cornerRadius))
            if let islandPaint { housingPaintPath = housingPaintPath?.subtracting(islandPaint) }
            housingLayer.path = housingPaintPath
            housingLayer.isHidden = false
        } else {
            rect = ScreenBarGeometry.bandRect(in: size, preferredSpan: bandSpan > 0 ? bandSpan : nil,
                                              underBezel: wingGeometry.notchDepth)
            housingRect = nil
            housingPaintPath = nil
            housingLayer.isHidden = true
        }
        if resting {
            nativeShoulderPath = trayRect.map { trayPath($0) }
        } else if let tray = trayRect {
            // The native island owns input for the visible lower ledge too.
            // Otherwise a swipe on a wing reaches the application behind it.
            let trayPaint = trayPath(tray)
            let hull = silhouette == islandBody ? (islandPaint ?? CGMutablePath()) : ScreenBarGeometry.trayPath(silhouette ?? tray,
                stemWidth: wingGeometry.menuRowStemWidth,
                notchDepth: wingGeometry.notchDepth, radius: couplingRadius)
            var joined = hull.union(trayPaint)
            if let connector = shoulderPath { joined = joined.union(connector) }
            let safeHull = menuSafePath(joined)
            let outsideIsland = islandPaint.map { safeHull.subtracting($0) } ?? safeHull
            let skin = outsideIsland.subtracting(trayPaint)
            shoulderPath = skin.isEmpty ? nil : skin
            nativeShoulderPath = housingPaintPath.map { safeHull.union($0) } ?? safeHull
            if let islandPaint { nativeShoulderPath = nativeShoulderPath?.subtracting(islandPaint) }
        } else {
            nativeShoulderPath = shoulderPath
        }
        shoulderLayer.path = shoulderPath
        shoulderLayer.isHidden = shoulderPath == nil
        bandRect = rect
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        lightLayer.frame = bounds
        let paint = ribbon?.frame ?? rect
        bandLayer.frame = paint
        bandLayer.cornerRadius = ribbon == nil ? ScreenBarGeometry.bandCapRadius(rect) : 0
        haloLayer.opacity = Float(ScreenBarDesign.haloAlpha * (2.4 - 1.4 * settled))
        // The halo is the band, widened and bled a little past every edge:
        // the mask fades it out over the extra height the way the Python
        // bloom layers carry the light past the housing. A point and a
        // half, no more: under the notch that bleed lands on app content —
        // 3.5 pt of it smeared a warm fringe below the housing, and 3 pt
        // past the tucked end caps hazed the housing's corners.
        let haloBounds = paint.insetBy(dx: -1.5, dy: -1.5)
        let haloFrame = resting ? NotchPixelGrid.snapOut(haloBounds, scale: wingGeometry.backingScale) : haloBounds
        haloLayer.frame = haloFrame
        playbackBand?.layout(in: paint, scale: NotchPixelGrid.sanitized(wingGeometry.backingScale))
        playbackHalo?.layout(in: haloFrame, scale: NotchPixelGrid.sanitized(wingGeometry.backingScale))
        haloMask.frame = CGRect(origin: .zero, size: haloFrame.size)
        // The fade past the lower edge keeps its depth however far the light
        // climbs the corners.
        let share = Double((rect.height + 3) / haloFrame.height)
        haloMask.locations = [0, 0.3 * share, 0.5 * share, 1 - 0.3 * share, 1].map { NSNumber(value: $0) }
        // Neither climbs onto a menu title.
        let light = ribbon.map { (band: menuSafePath($0.path), halo: menuSafePath($0.glow)) }
        updateLightGeometryMasks(band: paint, halo: haloFrame, ribbon: light)
        let radius = ScreenBarGeometry.bandCapRadius(rect)
        outlineLayer.frame = bounds
        outlineLayer.path = light?.band ?? CGPath(roundedRect: rect, cornerWidth: radius, cornerHeight: radius, transform: nil)
        CATransaction.commit()
        if usesRestingLight != resting {
            usesRestingLight = resting
            if keyframesInstalled, let playback = lastPlay, let cached = preparedGradient {
                let anchor = lightLayer.convertTime(playback.anchor, from: nil)
                installLightOpacity(plan: playback.plan, anchor: anchor, frames: cached.frames, animated: false)
            } else {
                setLightOpacity(animated: false)
            }
        }
        if lastBandWidth != rect.width {
            lastBandWidth = rect.width
            lastStops = []
        }
    }

    /// The light and its glow along the foot of what they sit under, which
    /// spans `span` and has `seat`'s round corners. The glow ends where the
    /// black under the light does.
    private static func ribbon(under span: ClosedRange<CGFloat>, seat: ScreenBarCoupling) -> (path: CGPath, glow: CGPath, frame: CGRect) {
        let band = seat.band, climb = seat.cornerRadius
        let foot = CGRect(x: span.lowerBound, y: band.maxY, width: span.upperBound - span.lowerBound, height: climb)
        return (ScreenBarGeometry.footRibbon(foot: foot, height: band.height, radius: climb),
                ScreenBarGeometry.footRibbon(foot: foot, height: band.height + ScreenBarGeometry.coupledChin, radius: climb),
                CGRect(x: foot.minX, y: band.minY, width: foot.width, height: band.height + climb))
    }

    /// The light's seat in the resting notch: the tray's whole foot, out to the
    /// outer edge of an ear that is drawn.
    /// `foot` stands in for the tray while an island still hangs below it.
    private func restingCoupling(in size: CGSize, under foot: CGRect? = nil) -> ScreenBarCoupling {
        let notch = ScreenBarGeometry.restingNotchRect(in: size, geometry: wingGeometry)
        let reach = foot ?? ScreenBarGeometry.restingLightSpan(under: notch, left: leftWingRect, right: rightWingRect)
        return ScreenBarGeometry.restingBand(under: reach, scale: foot == nil ? wingGeometry.backingScale : nil,
                                             cornerRadius: min(notchCornerRadius, reach.width / 2))
    }

    /// The light's own outline, for tests: what of it is drawn.
    var lightPath: CGPath? {
        var transform = CGAffineTransform(translationX: bandLayer.frame.minX, y: bandLayer.frame.minY)
        return bandGeometryMask.path?.copy(using: &transform)
    }

    /// Clip the light to its curve, or to its backing where it has none.
    private func updateLightGeometryMasks(band: CGRect, halo: CGRect, ribbon: (band: CGPath, halo: CGPath)?) {
        for (mask, frame, curve) in [(bandGeometryMask, band, ribbon?.band), (haloGeometryMask, halo, ribbon?.halo)] {
            mask.frame = CGRect(origin: .zero, size: frame.size)
            if let shape = curve ?? housingPaintPath {
                var transform = CGAffineTransform(translationX: -frame.minX, y: -frame.minY)
                mask.path = shape.copy(using: &transform)
            } else {
                mask.path = CGPath(rect: CGRect(origin: .zero, size: frame.size), transform: nil)
            }
        }
    }

    private func trayPath(_ tray: CGRect) -> CGPath {
        ScreenBarTrayShape(radius: notchCornerRadius).appKitPath(in: tray)
    }

    /// Positions the slot chips: a side draws only where the geometry
    /// claimed room AND the store gave it something to say. The hosting
    /// view is created lazily so a bar that never shows wings never pays
    /// for a SwiftUI tree.
    private func updateWingChips() {
        let size = bounds.size
        let leftRect: CGRect?
        let rightRect: CGRect?
        if wingGeometry.notchDepth > 0 {
            func ear(_ side: ScreenBarWingSide, limit: CGFloat?) -> CGRect? {
                guard let slot = wings[side] else { return nil }
                return ScreenBarGeometry.restingEarRect(side, in: size, geometry: wingGeometry,
                    limit: limit, preferredWidth: slot.compactEarWidth, minimumWidth: slot.compactMinimumWidth)
            }
            leftRect = ear(.left, limit: leftEarLimit)
            rightRect = ear(.right, limit: rightEarLimit)
        } else {
            leftRect = wings.left == nil ? nil : ScreenBarGeometry.wingSlotRect(.left, in: size, geometry: wingGeometry)
            rightRect = wings.right == nil ? nil : ScreenBarGeometry.wingSlotRect(.right, in: size, geometry: wingGeometry)
        }
        let left = leftRect.flatMap { r in wings.left.map { (slot: $0, rect: r) } }
        let right = rightRect.flatMap { r in wings.right.map { (slot: $0, rect: r) } }
        leftWingRect = leftRect
        rightWingRect = rightRect
        if ScreenBarInteraction.diagnosticsEnabled {
            let provider = ScreenBarInteraction.diagnosticProvider(wings.left?.provider)
            let leftLimit = leftEarLimit.map { String(describing: $0) } ?? "none"
            let rightLimit = rightEarLimit.map { String(describing: $0) } ?? "none"
            let message = "wings layout provider=\(provider) left=\(leftRect?.width ?? 0) right=\(rightRect?.width ?? 0) leftLimit=\(leftLimit) rightLimit=\(rightLimit)"
            if message != lastWingDiagnostic {
                lastWingDiagnostic = message
                ScreenBarInteraction.diag(message)
            }
        }
        guard leftRect != nil || rightRect != nil else {
            if wingsModel.left != nil { wingsModel.left = nil }
            if wingsModel.right != nil { wingsModel.right = nil }
            if wingsModel.rightEar != nil { wingsModel.rightEar = nil }
            if wingsModel.tray != nil { wingsModel.tray = nil }
            trayRect = nil
            wingsHosting?.isHidden = true
            return
        }
        if wingsHosting == nil {
            let hosting = NSHostingView(rootView: ScreenBarWingsView(model: wingsModel))
            addSubview(hosting)
            wingsHosting = hosting
        }
        // The tray is the one continuous shape: from the left ear's outer
        // edge, under the bezel, to the right ear's outer edge, ending
        // where the bezel ends — the strip seated under it marks the
        // wing's reach. An unclaimed side ends the tray at its own bezel
        // edge; the bezel hides the middle.
        var tray: CGRect?
        if wingGeometry.notchDepth > 0 {
            tray = ScreenBarGeometry.restingTrayRect(in: size, geometry: wingGeometry,
                                                    left: leftRect, right: rightRect)
        }
        trayRect = tray
        // Geometry already follows the island's integrated spring. Only
        // content changing inside unchanged bounds may animate separately.
        let geometryChanged = wingsModel.tray != tray
            || wingsModel.notchCorner != notchCornerRadius
            || wingsModel.notchDepth != wingGeometry.notchDepth
            || wingsModel.viewHeight != size.height
            || wingsModel.left?.rect != left?.rect
            || wingsModel.right?.rect != right?.rect
            || wingsModel.rightEar != rightRect
        let contentChanged = wingsModel.left?.slot != left?.slot || wingsModel.right?.slot != right?.slot
        let reduced = earRecoveryReduceMotionOverride ?? Self.reduceMotion
        let animateContent = !reduced && !geometryChanged && contentChanged && islandFrame == nil
        let mutate = {
            if self.wingsModel.tray != tray { self.wingsModel.tray = tray }
            self.wingsModel.notchDepth = self.wingGeometry.notchDepth
            self.wingsModel.notchCorner = self.notchCornerRadius
            if self.wingsModel.viewHeight != size.height { self.wingsModel.viewHeight = size.height }
            if self.wingsModel.left?.rect != left?.rect || self.wingsModel.left?.slot != left?.slot {
                self.wingsModel.left = left
            }
            if self.wingsModel.right?.rect != right?.rect || self.wingsModel.right?.slot != right?.slot {
                self.wingsModel.right = right
            }
            if self.wingsModel.rightEar != rightRect { self.wingsModel.rightEar = rightRect }
        }
        if animateContent {
            withAnimation(JRBarTokens.Motion.rowChange.animation(reduceMotion: reduced), mutate)
        } else {
            var transaction = Transaction(animation: nil)
            transaction.disablesAnimations = true
            withTransaction(transaction, mutate)
        }
        onWingLayout?(animateContent)
        if wingsHosting?.frame != bounds { wingsHosting?.frame = bounds }
        wingsHosting?.isHidden = false
    }

    private var menuFloor: CGFloat { bounds.height - wingGeometry.notchDepth }

    private var menuStem: CGRect {
        if let trayRect { return trayRect }
        return ScreenBarGeometry.restingNotchRect(in: bounds.size, geometry: wingGeometry)
    }

    func isMenuSafePoint(_ point: CGPoint) -> Bool {
        guard wingGeometry.notchDepth > 0 else { return true }
        return point.y <= menuFloor || (point.x >= menuStem.minX && point.x <= menuStem.maxX)
    }

    func menuSafeRects(_ rect: CGRect) -> [CGRect] {
        guard wingGeometry.notchDepth > 0 else { return rect.isEmpty ? [] : [rect] }
        let below = CGRect(x: 0, y: 0, width: bounds.width, height: max(0, menuFloor))
        return [rect.intersection(below), rect.intersection(menuStem)].filter { !$0.isEmpty && !$0.isNull }
    }

    var interactionRects: [CGRect] {
        [bandRect, leftWingRect, rightWingRect, trayRect, housingRect]
            .compactMap { $0 }.flatMap { menuSafeRects($0) }
    }

    private func menuSafePath(_ path: CGPath) -> CGPath {
        let mask = CGMutablePath()
        for rect in menuSafeRects(bounds) { mask.addRect(rect) }
        return path.intersection(mask)
    }

    private func islandPaintPath(_ frame: CGRect) -> CGPath? {
        ScreenBarTrayShape.islandPath(frame, stemWidth: wingGeometry.menuRowStemWidth,
            notchDepth: wingGeometry.notchDepth, radius: notchCornerRadius)
    }

    /// Continue the combined island and wings down to the light strip.
    private static func housingPath(_ rect: CGRect, radius: CGFloat) -> CGPath {
        let r = max(0, min(radius, rect.height, rect.width / 2.0))
        let path = CGMutablePath()
        guard r > 0 else {
            path.addRect(rect)
            return path
        }
        path.move(to: CGPoint(x: rect.minX, y: rect.maxY))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.maxY))
        path.addLine(to: CGPoint(x: rect.maxX, y: rect.minY + r))
        path.addArc(center: CGPoint(x: rect.maxX - r, y: rect.minY + r),
                    radius: r, startAngle: 0, endAngle: -.pi / 2, clockwise: true)
        path.addLine(to: CGPoint(x: rect.minX + r, y: rect.minY))
        path.addArc(center: CGPoint(x: rect.minX + r, y: rect.minY + r),
                    radius: r, startAngle: -.pi / 2, endAngle: .pi, clockwise: true)
        path.closeSubpath()
        return path
    }

    /// An ear's drawn width — a wing of notch black on the bezel's
    /// flank, wide enough that the mark inside reads as the island's
    /// end cap rather than a floating menu-bar icon. The claim only
    /// ever caps it. Alcove's closed island stays compact: a 48 pt
    /// lobe read as a slab where the references keep slim caps.
    private static let earWidth: CGFloat = 36

    /// The content budget inside the fixed ear: the mark's width, plus
    /// the privacy dots' lead when
    /// they ride along — or, for a dots-only ear, the dots between two
    /// insets — plus the accessory's slice at the outer end.
    static func contentWidth(_ slot: ScreenBarWingSlot?) -> CGFloat {
        guard let slot else { return 0 }
        let accessory = slot.accessory == nil ? 0 : ScreenBarWingAccessory.width
        guard slot.showsSensors else { return earWidth + accessory }
        let lead = ScreenBarSensorDots.lead(slot.sensors)
        return (slot.hasMark ? lead + earWidth : lead + ScreenBarSensorDots.inset) + accessory
    }

    /// A dismiss-pull drags the ear off the bezel: outward travel only
    /// (inward pulls meet the notch), eased by `tanh` so it resists as
    /// it leaves. Direct writes while the finger moves — the ear keeps
    /// up — and a spring back to zero when the pull ends short of the
    /// flick threshold.
    func setWingPull(_ side: ScreenBarWingSide, to dx: CGFloat, springBack: Bool = false) {
        let outward = side == .left ? min(0, dx) : max(0, dx)
        let eased = CGFloat(36 * tanh(Double(outward) / 36))
        let write = { [wingsModel] in
            if side == .left { wingsModel.leftPull = eased } else { wingsModel.rightPull = eased }
        }
        if springBack, !Self.reduceMotion {
            withAnimation(JRBarTokens.Motion.notchClose.animation(reduceMotion: Self.reduceMotion), write)
        } else {
            write()
        }
    }

    // MARK: Keyframes (Core Animation owns the motion)

    /// Hands `plan` to Core Animation: the lead pass from `anchor` (a
    /// `CACurrentMediaTime` instant, possibly long past), then the loop
    /// forever from `anchor + loopStart`. Static plans set the colours once.
    /// A repeat call with the same plan at the same phase is a no-op:
    /// re-arming the same animations just re-renders every keyframe's
    /// colours on the main thread for a window move the band cannot see.
    /// A cross-fade the next program change plays instead of a cut —
    /// armed by the controller when a strip leaves, used once.
    private var pendingCrossfade = ScreenBarCrossfade()

    /// The next `play` or `display` that changes the colours fades from
    /// what is on the band to the new program over `seconds`. Reduce
    /// Motion keeps the cut, as every other band transition does; tests
    /// pin the setting instead of reading this Mac's.
    func crossfadeNextChange(over seconds: CFTimeInterval, reduceMotion: Bool? = nil) {
        pendingCrossfade.arm(over: seconds, reduceMotion: reduceMotion ?? Self.reduceMotion)
    }

    /// Inside the caller's transaction: fades from the current presentation
    /// to this transaction's colours. Recheck Reduce Motion after the queue.
    private func consumeCrossfade() {
        guard let seconds = pendingCrossfade.consume(reduceMotion: Self.reduceMotion) else { return }
        for layer in [bandLayer, haloLayer] {
            let fade = CATransition()
            fade.type = .fade
            fade.duration = seconds
            fade.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
            layer.add(fade, forKey: kCATransition)
        }
    }

    /// Whether a cross-fade is armed and not yet used (tests).
    var hasPendingCrossfade: Bool { pendingCrossfade.duration != nil }

    private var gradientWorker: Task<Void, Never>?
    private var gradientGeneration: UInt64 = 0
    private var preparedGradient: (plan: LEDSKeyframePlan, width: CGFloat, reduced: Bool, displayFloor: Double, linked: Bool,
                                   space: CGColorSpace?, frames: ScreenBarGradientFrames)?

    var nextInstallTurn: @MainActor () async -> Void = { await ScreenBarGradientTiles.nextTurn() }

    func waitForKeyframes() async { await gradientWorker?.value }

    func play(plan: LEDSKeyframePlan, anchor: CFTimeInterval, linked: Bool = false) {
        let width = bandRect.width
        guard width > 0 else { return }
        if isPlayingKeyframes, let last = lastPlay,
           last.plan == plan, last.anchor == anchor, last.width == width,
           last.displayFloor == displayFloor, last.linked == linked { return }
        if let last = lastPlayedWidth, last != width { resizedAt = mediaNow() }
        lastPlayedWidth = width
        stopKeyframes()
        lastPlay = (plan, anchor, width, displayFloor, linked)
        isPlayingKeyframes = true
        // Said now, not once installed: the frame clock paints this same
        // plan until then.
        lightFeed?.publish(.playing(plan, anchor: anchor))
        gradientGeneration &+= 1
        scheduleInstall()
    }

    /// One worker and one latest request. Geometry changes during planning
    /// replace the desired width without queuing another detached render.
    private func prepareGradient() {
        guard gradientWorker == nil else { return }
        gradientWorker = Task { @MainActor [weak self] in
            while let self, self.isPlayingKeyframes, let request = self.lastPlay {
                let generation = self.gradientGeneration
                let reduced = self.lightReduceMotionOverride ?? Self.reduceMotion
                let space = self.windowColorSpace
                let frames: ScreenBarGradientFrames
                if let cached = self.preparedGradient, cached.plan == request.plan,
                   cached.width == request.width, cached.reduced == reduced, cached.displayFloor == request.displayFloor,
                   cached.linked == request.linked, cached.space == space {
                    frames = cached.frames
                } else {
                    let built = await self.gradientRenderer(request.plan, request.width, reduced, request.displayFloor,
                                                            request.linked)
                    frames = await Self.converted(built, to: space)
                }
                guard !Task.isCancelled else { return }
                guard generation == self.gradientGeneration else { continue }
                self.preparedGradient = (request.plan, request.width, reduced, request.displayFloor, request.linked,
                                         space, frames)
                let visible = await self.install(plan: request.plan, anchor: request.anchor,
                                                 frames: frames, generation: generation)
                guard generation == self.gradientGeneration else { continue }
                if !visible {
                    self.gradientWorker = nil
                    if self.isPlayingKeyframes { self.scheduleInstall() }
                    return
                }
                self.keyframesInstalled = true
                self.onKeyframesChanged?()
                self.gradientWorker = nil
                return
            }
            self?.gradientWorker = nil
        }
    }

    /// The colour space Core Animation draws this window in; nil off a window.
    private var windowColorSpace: CGColorSpace? { window?.colorSpace?.cgColorSpace }
    /// The space the frame clock's cached colours are written in.
    private var colorCacheSpace: CGColorSpace?

    private nonisolated static func converted(_ frames: ScreenBarGradientFrames,
                                              to space: CGColorSpace?) async -> ScreenBarGradientFrames {
        guard let space else { return frames }
        return await Task.detached(priority: .userInitiated) { frames.converted(to: space) }.value
    }

    /// Another display, or a new colour profile on this one: the light is
    /// written again in the space it is drawn in now.
    override func viewDidChangeBackingProperties() {
        super.viewDidChangeBackingProperties()
        if let playback = lastPlay {
            guard let prepared = preparedGradient, prepared.space != windowColorSpace else { return }
            stopKeyframes()
            play(plan: playback.plan, anchor: playback.anchor, linked: playback.linked)
            onKeyframesChanged?()
        } else if !lastDisplayedColors.isEmpty, colorCacheSpace != windowColorSpace {
            lastStops = []
            display(colors: lastDisplayedColors)
        }
    }

    @MainActor
    private struct ColorTrack {
        let source: LEDSKeyframeTrack
        let frames: ScreenBarGradientFrames.Track
        let start: CFTimeInterval
        let loops: Bool
        var key: String { loops ? ScreenBarView.loopKey : ScreenBarView.leadKey }
    }

    private func install(plan: LEDSKeyframePlan, anchor: CFTimeInterval, frames: ScreenBarGradientFrames,
                         generation: UInt64) async -> Bool {
        guard pendingInstallDelay() == nil else { return false }
        let localAnchor = bandLayer.convertTime(anchor, from: nil)
        var tracks: [ColorTrack] = []
        let rest = plan.loop?.frames.first ?? plan.finalCodes
        if let source = plan.lead, let values = frames.lead,
           source.frames.contains(where: { $0 != rest }),
           localAnchor + Double(source.durationMs) / 1000 > CACurrentMediaTime() {
            tracks.append(ColorTrack(source: source, frames: values, start: localAnchor, loops: false))
        }
        if let source = plan.loop, let values = frames.loop, source.frames.contains(where: { $0 != rest }) {
            let start = localAnchor + Double(plan.loopStartMs) / 1000
            tracks.append(ColorTrack(source: source, frames: values, start: start, loops: true))
        }
        let targets = Self.haloEnabled ? 2 : 1
        let rows = tracks.reduce(0) { $0 + $1.frames.colors.count }
        if rows * frames.locations.count * targets <= ScreenBarGradientTile.valuesPerTurn {
            installDirect(plan: plan, anchor: localAnchor, frames: frames, tracks: tracks)
            return true
        }

        let slices = ScreenBarGradientTile.partition(locations: frames.locations,
                                                     frames: tracks.map { $0.frames.colors.count }.max() ?? 0)
        let setup = AppLatency.begin("Screen Bar install setup")
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        let scale = NotchPixelGrid.sanitized(wingGeometry.backingScale)
        let band = ScreenBarGradientTiles(slices: slices, locations: frames.locations, rest: frames.rest)
        band.layout(in: bandLayer.frame, scale: scale)
        playbackBand = band
        bandLayer.addSublayer(band.root)
        var stages = [band]
        if Self.haloEnabled {
            let halo = ScreenBarGradientTiles(slices: slices, locations: frames.locations, rest: frames.rest)
            halo.layout(in: haloLayer.frame, scale: scale)
            playbackHalo = halo
            haloLayer.addSublayer(halo.root)
            stages.append(halo)
        }
        CATransaction.commit()
        AppLatency.end("Screen Bar install setup", setup)

        for track in tracks {
            for stage in stages {
                for entry in stage.entries {
                    await nextInstallTurn()
                    guard generation == gradientGeneration, !Task.isCancelled else { return false }
                    let canInstall = pendingInstallDelay() == nil
                    guard canInstall else {
                        discardPlaybackTiles()
                        return false
                    }
                    addTileTrack(track, entry: entry)
                }
            }
        }

        await nextInstallTurn()
        guard generation == gradientGeneration, !Task.isCancelled else { return false }
        guard pendingInstallDelay() == nil else {
            discardPlaybackTiles()
            return false
        }
        let reveal = AppLatency.begin("Screen Bar install reveal")
        lastStops = []
        bandIsLit = planIsLit(plan)
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        consumeCrossfade()
        bandLayer.colors = nil
        haloLayer.colors = nil
        for stage in stages { stage.root.isHidden = false }
        CATransaction.commit()
        installLightOpacity(plan: plan, anchor: localAnchor, frames: frames, animated: true)
        AppLatency.end("Screen Bar install reveal", reveal)
        return true
    }

    private func addTileTrack(_ track: ColorTrack, entry: ScreenBarGradientTiles.Entry) {
        let interval = AppLatency.begin("Screen Bar install tile")
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        let animation = colorAnimation(track, stops: entry.slice.stops)
        entry.gradient.add(animation, forKey: track.key)
        CATransaction.commit()
        AppLatency.end("Screen Bar install tile", interval)
    }

    private func discardPlaybackTiles() {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        if playbackBand?.root.isHidden == false, let frames = preparedGradient?.frames {
            for layer in [bandLayer, haloLayer] {
                layer.locations = frames.locations
                layer.colors = frames.rest
            }
        }
        playbackBand?.root.removeFromSuperlayer()
        playbackHalo?.root.removeFromSuperlayer()
        playbackBand = nil
        playbackHalo = nil
        CATransaction.commit()
    }

    private func installDirect(plan: LEDSKeyframePlan, anchor layerAnchor: CFTimeInterval,
                               frames: ScreenBarGradientFrames, tracks: [ColorTrack]) {
        let interval = AppLatency.begin("Screen Bar install direct")
        defer { AppLatency.end("Screen Bar install direct", interval) }
        lastStops = []
        bandIsLit = planIsLit(plan)

        CATransaction.begin()
        CATransaction.setDisableActions(true)
        consumeCrossfade()
        for layer in [bandLayer, haloLayer] {
            layer.removeAnimation(forKey: Self.leadKey)
            layer.removeAnimation(forKey: Self.loopKey)
            layer.locations = frames.locations
            layer.colors = frames.rest
        }
        for track in tracks {
            let animation = colorAnimation(track)
            bandLayer.add(animation, forKey: track.key)
            if Self.haloEnabled { haloLayer.add(animation, forKey: track.key) }
        }
        CATransaction.commit()
        installLightOpacity(plan: plan, anchor: layerAnchor, frames: frames, animated: true)
    }

    private func setLightOpacity(animated: Bool) {
        let opacity: Float = usesRestingLight ? restingOpacity : 1
        guard opacity != lightLayer.opacity else { return }
        CATransaction.begin()
        CATransaction.setDisableActions(!animated || window == nil || Self.reduceMotion)
        CATransaction.setAnimationDuration(0.10)
        CATransaction.setAnimationTimingFunction(CAMediaTimingFunction(name: .easeInEaseOut))
        lightLayer.opacity = opacity
        CATransaction.commit()
    }

    private func installLightOpacity(plan: LEDSKeyframePlan, anchor: CFTimeInterval,
                                     frames: ScreenBarGradientFrames, animated: Bool) {
        lightLayer.removeAnimation(forKey: Self.leadOpacityKey)
        lightLayer.removeAnimation(forKey: Self.loopOpacityKey)
        restingOpacity = frames.restingOpacity
        setLightOpacity(animated: animated && frames.lead == nil && frames.loop == nil)
        guard usesRestingLight else { return }
        func add(_ prepared: ScreenBarGradientFrames.Track, durationMs: Int, start: CFTimeInterval,
                 loops: Bool, key: String) {
            guard prepared.opacities.contains(where: { $0.floatValue != restingOpacity }) else { return }
            let animation = CAKeyframeAnimation(keyPath: "opacity")
            animation.values = prepared.opacities
            animation.keyTimes = prepared.opacityTimes
            animation.beginTime = start
            animation.duration = Double(durationMs) / 1000
            animation.calculationMode = .linear
            animation.repeatCount = loops ? .infinity : 1
            animation.fillMode = loops ? .forwards : .removed
            animation.isRemovedOnCompletion = !loops
            animation.preferredFrameRateRange = CAFrameRateRange(minimum: 30, maximum: 60, preferred: 60)
            lightLayer.add(animation, forKey: key)
        }
        if let track = plan.lead, let prepared = frames.lead,
           anchor + Double(track.durationMs) / 1000 > CACurrentMediaTime() {
            add(prepared, durationMs: track.durationMs, start: anchor, loops: false, key: Self.leadOpacityKey)
        }
        if let track = plan.loop, let prepared = frames.loop {
            add(prepared, durationMs: track.durationMs,
                start: anchor + Double(plan.loopStartMs) / 1000, loops: true, key: Self.loopOpacityKey)
        }
    }

    /// True when the program ever lights an LED: the rim only shows while
    /// there is something for it to sit around.
    private func planIsLit(_ plan: LEDSKeyframePlan) -> Bool {
        let frames = (plan.lead?.frames ?? []) + (plan.loop?.frames ?? []) + [plan.finalCodes]
        return frames.contains { $0.contains { $0 != .black } }
    }

    /// The neutral rim appears with the light.
    private func updateOutline() {
        let alpha = bandIsLit ? ScreenBarDesign.outlineAlpha * 0.25 : 0
        outlineLayer.strokeColor = CGColor(colorSpace: colorSpace, components: [0.25, 0.25, 0.25, alpha])
    }

    /// Takes Core Animation's hands off the layers; the next `display` paints.
    func stopKeyframes() {
        guard isPlayingKeyframes else { return }
        isPlayingKeyframes = false
        keyframesInstalled = false
        installWaiting = false
        installWaitToken &+= 1
        gradientGeneration &+= 1
        lastPlay = nil
        lastStops = []
        discardPlaybackTiles()
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        lightLayer.removeAnimation(forKey: "opacity")
        lightLayer.removeAnimation(forKey: Self.leadOpacityKey)
        lightLayer.removeAnimation(forKey: Self.loopOpacityKey)
        for layer in [bandLayer, haloLayer] {
            layer.removeAnimation(forKey: Self.leadKey)
            layer.removeAnimation(forKey: Self.loopKey)
        }
        CATransaction.commit()
    }

    /// One track as a `colors` animation. The stops go through
    /// `ScreenBarBlend.keyframes` so a fade to or from black stays a
    /// straight line of light. Render-server playback caps at 60 Hz,
    /// the pipeline's `MAX_SAMPLE_RATE_HZ`: on a 120 Hz ProMotion
    /// panel an uncapped animation re-renders both ~70-stop gradients
    /// (the halo's through its mask, offscreen) twice as often, for
    /// programs the presentation compiler keeps under 2 Hz of flashing.
    private func colorAnimation(_ track: ColorTrack, stops: ClosedRange<Int>? = nil) -> CAKeyframeAnimation {
        let animation = CAKeyframeAnimation(keyPath: "colors")
        let colors = track.frames.colors
        animation.values = stops.map { range in colors.map { Array($0[range]) } } ?? colors
        animation.keyTimes = track.frames.times
        animation.duration = Double(track.source.durationMs) / 1000.0
        animation.beginTime = track.start
        animation.repeatCount = track.loops ? .infinity : 1
        animation.fillMode = track.loops ? .forwards : .removed
        animation.isRemovedOnCompletion = !track.loops
        animation.timingFunction = CAMediaTimingFunction(name: .linear)
        animation.isAdditive = false
        if let rate = track.frames.stepsPerSecond {
            animation.calculationMode = .discrete
            animation.preferredFrameRateRange = CAFrameRateRange(minimum: rate, maximum: rate, preferred: rate)
        } else {
            animation.calculationMode = .linear
            animation.preferredFrameRateRange = CAFrameRateRange(minimum: 30, maximum: 60, preferred: 60)
        }
        return animation
    }

    // MARK: One frame (the frame-clock fallback)

    /// Paint one sample of the eight LEDs. Cheap to call every frame: the stop
    /// list is compared first and Core Animation only re-composites on change.
    func display(colors: [RGB], preservingPendingKeyframes: Bool = false) {
        if isPlayingKeyframes, !preservingPendingKeyframes { stopKeyframes() }
        let width = bandRect.width
        guard width > 0 else { return }
        lastDisplayedColors = colors
        if !isPlayingKeyframes { lightFeed?.publish(.frame(colors)) }
        restingOpacity = Float(ScreenBarBlend.restingVisibility(peak: ScreenBarBlend.framePeak(colors)))
        setLightOpacity(animated: false)
        let stops = ScreenBarBlend.stops(colors: colors, bandWidth: width, alphaScale: ScreenBarBlend.coreAlpha,
                                         displayFloor: displayFloor)
        bandIsLit = stops.contains { $0.a > 0 }
        if stops == lastStops { return }
        lastStops = stops
        if colorCacheSpace != windowColorSpace {
            colorCacheSpace = windowColorSpace
            colorCache.removeAll(keepingCapacity: true)
        }
        let cgColors = stops.map(cgColor(for:))
        let locations = stops.map { NSNumber(value: Double($0.location)) }
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        consumeCrossfade()
        if stops.isEmpty {
            bandLayer.colors = nil
            haloLayer.colors = nil
        } else {
            bandLayer.colors = cgColors
            bandLayer.locations = locations
            if Self.haloEnabled {
                haloLayer.colors = cgColors
                haloLayer.locations = locations
            }
        }
        CATransaction.commit()
    }

    private func cgColor(for stop: BandStop) -> CGColor {
        cgColor(r: stop.r, g: stop.g, b: stop.b, a: stop.a)
    }

    private func cgColor(r: CGFloat, g: CGFloat, b: CGFloat, a: CGFloat) -> CGColor {
        let key = UInt64(r * 1024) << 33 | UInt64(g * 1024) << 22 | UInt64(b * 1024) << 11 | UInt64(a * 1024)
        if let cached = colorCache[key] { return cached }
        if colorCache.count > 4096 { colorCache.removeAll(keepingCapacity: true) }
        var color = CGColor(colorSpace: colorSpace, components: [r, g, b, a])!
        if let space = colorCacheSpace, let written = color.converted(to: space, intent: .defaultIntent, options: nil) {
            color = written
        }
        colorCache[key] = color
        return color
    }
}
