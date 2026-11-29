import AppKit
import JRBarCore
import JRBarLEDS
import JRBarUI
import QuartzCore
import SwiftUI

/// Parsed programs for the previews, keyed by text and LED count, so a view
/// that re-renders thirty times a second never re-parses.
@MainActor
enum LEDPreviewSamplers {
    private static let limit = 96
    private static var samplers = PreviewRetentionCache<String, LEDSSampler>(countLimit: limit, byteLimit: 512 << 10)
    private static var plans = PreviewRetentionCache<String, LEDSKeyframePlan?>(countLimit: limit, byteLimit: 4 << 20)
    private static var pending: [String: Task<LEDSKeyframePlan?, Never>] = [:]
    private static var generation: UInt64 = 0
    static var retainedBytes: Int { samplers.bytes + plans.bytes }

    static func plan(for program: String, ledCount: Int) async -> LEDSKeyframePlan? {
        let key = "\(ledCount)|\(program)"
        if let hit = plans.value(for: key) { return hit }
        if let work = pending[key] { return await work.value }
        guard pending.count < limit, let sampler = sampler(for: program, ledCount: ledCount),
              sampler.cycleDuration != nil else { return nil }
        let stamp = generation
        let task = Task.detached(priority: .utility) { LEDSKeyframePlan.render(sampler: sampler) }
        pending[key] = task
        let plan = await task.value
        pending[key] = nil
        if generation == stamp {
            plans.insert(plan, for: key, bytes: key.utf8.count + planBytes(plan))
        }
        return plan
    }

    static func sampler(for program: String, ledCount: Int) -> LEDSSampler? {
        let key = "\(ledCount)|\(program)"
        if let hit = samplers.value(for: key) { return hit }
        guard let (parsed, _) = LEDSPresentationCompiler.compileProgram(program, ledCount: ledCount) else { return nil }
        let sampler = LEDSSampler(program: parsed, ledCount: ledCount)
        // Account for source, parsed instructions and the per-step LED state
        // the sampler keeps. The interpreter's own objects have overhead.
        let stepBytes = MemoryLayout<LEDSStep>.stride + sampler.ledCount * MemoryLayout<RGB8>.stride * 2
        let bytes = key.utf8.count + parsed.source.utf8.count + parsed.steps.count * stepBytes
        samplers.insert(sampler, for: key, bytes: bytes)
        return sampler
    }

    private static func planBytes(_ plan: LEDSKeyframePlan?) -> Int {
        guard let plan else { return 0 }
        let rgb = MemoryLayout<RGB8>.stride
        let frameBytes = MemoryLayout<Int>.stride + MemoryLayout<[RGB8]>.stride
        let tracks = [plan.lead, plan.loop].compactMap { $0 }
        return tracks.reduce(plan.finalCodes.count * rgb) { bytes, track in
            bytes + track.frames.reduce(0) { $0 + frameBytes + $1.count * rgb }
        }
    }

    /// In-flight callers still get their result. A pre-trim task cannot
    /// repopulate the completed cache once it lands.
    static func trim() {
        samplers.trim()
        plans.trim()
        generation &+= 1
    }
}

private struct LEDPreviewsHeldKey: EnvironmentKey {
    static let defaultValue = false
}

extension EnvironmentValues {
    /// Every LED preview below holds the frame it shows: the window they
    /// sit in is covered, minimised or on another Space.
    var ledPreviewsHeld: Bool {
        get { self[LEDPreviewsHeldKey.self] }
        set { self[LEDPreviewsHeldKey.self] = newValue }
    }
}

/// A live rendering of a LEDS program: a row of glowing dots (the strip)
/// or one blended band (the Screen Bar).
///
/// The dots are Core Animation layers the strip recolours itself, from
/// its own 30 Hz display link, so SwiftUI sees a still view: a moving
/// preview never lays the Settings form out again. The link runs only
/// while the strip is in a window on a screen and that window is
/// visible — not while it is covered, minimised or on another Space —
/// and never for a static program, a `paused` preview, while the window
/// holds its previews (`ledPreviewsHeld`) or under Reduce Motion. A
/// paused preview and Reduce Motion show the program's brightest moment
/// instead of a black start. A render proof's still (`renderSnapshot`,
/// for `ImageRenderer`) draws the same frame in SwiftUI.
struct LEDStripPreview: View {
    enum Style { case dots, band }

    let program: String
    var ledCount: Int = 8
    var style: Style = .dots
    var dotSize: CGFloat = 14
    var spacing: CGFloat = 8
    /// Finite programs start over after they end (plus a short rest).
    var loops: Bool = true
    var paused: Bool = false
    var showsBackground: Bool = true
    var cornerRadius: CGFloat = 9
    /// Seconds into the program at which this preview starts, so a grid of
    /// previews does not breathe in lockstep.
    var phase: TimeInterval = 0
    var displayLEDCount: Int? = nil

    @Environment(\.accessibilityReduceMotion) private var systemReduceMotion
    @Environment(\.jrbarReduceMotion) private var motionOverride
    private var reduceMotion: Bool { motionOverride ?? systemReduceMotion }
    @Environment(\.ledPreviewsHeld) private var held
    @Environment(\.renderSnapshot) private var snapshot

    private var sampler: LEDSSampler? { LEDPreviewSamplers.sampler(for: program, ledCount: ledCount) }

    /// The (dotSize, spacing) a dots-style strip needs to show `ledCount`
    /// LEDs inside `width` points: the asked sizes when the row already
    /// fits, shrunk in proportion when it would overflow — a wide
    /// device's preview keeps every LED on screen instead of clipping
    /// its ends or spilling over the neighbour column.
    static func dotMetrics(ledCount: Int, width: CGFloat, dotSize: CGFloat, spacing: CGFloat, padded: Bool) -> (dotSize: CGFloat, spacing: CGFloat) {
        let n = max(1, CGFloat(ledCount))
        guard dotSize > 0, width > 0 else { return (dotSize, spacing) }
        // The dots card pads each side by dotSize × 0.9 when it shows.
        let units = n + (n - 1) * (spacing / dotSize) + (padded ? 1.8 : 0)
        let fitted = width / units
        guard fitted < dotSize else { return (dotSize, spacing) }
        return (max(2, fitted), max(1, spacing * fitted / dotSize))
    }

    /// What the layers draw, and what a change to redraws.
    private var layerConfig: LEDStripLayerView.Config {
        LEDStripLayerView.Config(program: program, ledCount: ledCount, style: style, dotSize: dotSize,
                                 spacing: spacing, loops: loops, paused: paused, phase: phase, displayLEDCount: displayLEDCount)
    }

    var body: some View {
        let sampler = self.sampler
        staged
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(sampler == nil ? "Program refused" : "LED preview")
    }

    /// The strip on its stage: the same padding and plate for the
    /// layers and for a still.
    @ViewBuilder
    private var staged: some View {
        switch style {
        case .dots:
            strip
                .padding(.horizontal, showsBackground ? dotSize * 0.9 : 0)
                .padding(.vertical, showsBackground ? dotSize * 0.7 : 0)
                .frame(maxWidth: showsBackground ? .infinity : nil)
                .background {
                    if showsBackground { LEDStage(cornerRadius: cornerRadius) }
                }
        case .band:
            strip
                .frame(height: dotSize)
                .padding(showsBackground ? dotSize * 0.6 : 0)
                .background {
                    if showsBackground { LEDStage(cornerRadius: cornerRadius) }
                }
        }
    }

    @ViewBuilder
    private var strip: some View {
        if snapshot {
            // `ImageRenderer` draws no AppKit view: the still is the
            // program's first frame (or its brightest, when still), in
            // SwiftUI.
            let colors = LEDStripFrames.colors(sampler: sampler, ledCount: ledCount, elapsed: phase,
                                               still: paused || reduceMotion, loops: loops, displayLEDCount: displayLEDCount)
            LEDStripStill(colors: colors, style: style, dotSize: dotSize, spacing: spacing)
        } else {
            // The layers ride over a clear stand-in of the shapes' size:
            // an AppKit view brings text baselines of its own, and a row
            // aligned on baselines would line the strip up by them.
            let count = displayLEDCount ?? sampler?.ledCount ?? max(0, ledCount)
            let row = LEDStripLayerView.Config.dotsSize(count: count, dotSize: dotSize, spacing: spacing)
            Color.clear
                .frame(width: style == .dots ? row.width : nil, height: style == .dots ? row.height : nil)
                .overlay {
                    LEDStripLayers(config: layerConfig, held: held, reduceMotion: reduceMotion)
                }
        }
    }
}

/// The colours a preview shows, shared by the layers and the SwiftUI
/// still.
enum LEDStripFrames {
    /// The colours `elapsed` seconds into the program (its phase
    /// included). A still preview shows the brightest instant of the
    /// first cycle, so a breathe is not shown at its floor; a finite
    /// program that `loops` starts over after it ends, plus a short
    /// rest. A refused program is a row of dull red.
    static func colors(sampler: LEDSSampler?, ledCount: Int, elapsed: TimeInterval, still: Bool, loops: Bool, displayLEDCount: Int? = nil) -> [RGB] {
        guard let sampler else { return Array(repeating: RGB(r: 0.35, g: 0.05, b: 0.05), count: max(0, displayLEDCount ?? ledCount)) }
        var t = elapsed
        if still {
            t = brightestInstant(sampler)
        } else if loops, sampler.cycleDuration == nil, let ends = sampler.motionEndsAt, ends > 0 {
            t = t.truncatingRemainder(dividingBy: ends + 0.8)
        }
        return resampled(sampler.colors(at: t), count: displayLEDCount)
    }

    /// Each mirror light averages one portion of the full strip.
    static func resampled(_ colors: [RGB], count: Int?) -> [RGB] {
        guard let count, count > 0, !colors.isEmpty, count != colors.count else { return colors }
        return (0..<count).map { index in
            let start = index * colors.count / count
            let end = max(start + 1, (index + 1) * colors.count / count)
            let bin = colors[start..<min(end, colors.count)]
            let divisor = Double(bin.count)
            return RGB(r: bin.reduce(0) { $0 + $1.r } / divisor,
                       g: bin.reduce(0) { $0 + $1.g } / divisor,
                       b: bin.reduce(0) { $0 + $1.b } / divisor)
        }
    }

    /// The brightest of twelve instants across the first cycle.
    static func brightestInstant(_ sampler: LEDSSampler) -> TimeInterval {
        let span = sampler.cycleDuration ?? sampler.motionEndsAt ?? 0
        guard span > 0 else { return 0 }
        var best = 0.0, bestLevel = -1.0
        for k in 0..<12 {
            let probe = span * Double(k) / 12
            let level = sampler.colors(at: probe).map(\.maxChannel).reduce(0, +)
            if level > bestLevel { bestLevel = level; best = probe }
        }
        return best
    }
}

/// One frame of the strip drawn by SwiftUI: the still a render proof
/// takes, where `ImageRenderer` cannot draw the layers. The same glow,
/// rim and band the layers draw.
private struct LEDStripStill: View {
    let colors: [RGB]
    let style: LEDStripPreview.Style
    let dotSize: CGFloat
    let spacing: CGFloat

    var body: some View {
        switch style {
        case .dots:
            HStack(spacing: spacing) {
                ForEach(Array(colors.enumerated()), id: \.offset) { _, rgb in
                    let color = Color(red: rgb.r, green: rgb.g, blue: rgb.b)
                    Circle()
                        .fill(color)
                        .overlay(Circle().strokeBorder(.white.opacity(0.10), lineWidth: 0.5))
                        .shadow(color: color.opacity(0.75 * rgb.maxChannel), radius: dotSize * 0.45)
                        .frame(width: dotSize, height: dotSize)
                }
            }
        case .band:
            let stops = colors.enumerated().map { index, rgb in
                Gradient.Stop(color: Color(red: rgb.r, green: rgb.g, blue: rgb.b),
                              location: colors.count > 1 ? CGFloat(index) / CGFloat(colors.count - 1) : 0.5)
            }
            let glow = colors.map(\.maxChannel).max() ?? 0
            let middle = colors.isEmpty ? RGB.black : colors[colors.count / 2]
            Capsule()
                .fill(LinearGradient(stops: stops, startPoint: .leading, endPoint: .trailing))
                .overlay(Capsule().strokeBorder(.white.opacity(0.12), lineWidth: 0.5))
                .shadow(color: Color(red: middle.r, green: middle.g, blue: middle.b).opacity(0.6 * glow),
                        radius: dotSize * 0.4)
        }
    }
}

/// The strip's layers in the SwiftUI tree: a fixed-size row of dots, or
/// a band as wide as it is offered (a capsule's sizing).
private struct LEDStripLayers: NSViewRepresentable {
    let config: LEDStripLayerView.Config
    let held: Bool
    let reduceMotion: Bool

    func makeNSView(context: Context) -> LEDStripLayerView {
        LEDStripLayerView(config: config, held: held, reduceMotion: reduceMotion)
    }

    func updateNSView(_ view: LEDStripLayerView, context: Context) {
        view.update(config: config, held: held, reduceMotion: reduceMotion)
    }

    static func dismantleNSView(_ view: LEDStripLayerView, coordinator: ()) {
        view.stopAnimating()
    }

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: LEDStripLayerView, context: Context) -> CGSize? {
        switch config.style {
        case .dots:
            return LEDStripLayerView.Config.dotsSize(count: nsView.drawnCount, dotSize: config.dotSize,
                                                     spacing: config.spacing)
        case .band:
            return CGSize(width: proposal.width ?? 10, height: proposal.height ?? config.dotSize)
        }
    }
}

/// The strip itself: one layer per LED — a dot with its rim and its own
/// glow — or, for the band, one gradient capsule over a layer that
/// casts the middle LED's glow. SwiftUI lays it out once; the view
/// recolours its layers from its own display link at 30 Hz and asks
/// SwiftUI for nothing.
///
/// The link runs only while it has work that someone can see (see
/// `animates`), and `renderFrame(at:)` takes the time, so tests and
/// the performance harness step it by hand.
@MainActor
final class LEDStripLayerView: NSView {
    struct Config: Equatable {
        var program: String
        var ledCount: Int
        var style: LEDStripPreview.Style
        var dotSize: CGFloat
        var spacing: CGFloat
        var loops: Bool
        var paused: Bool
        var phase: TimeInterval
        var displayLEDCount: Int? = nil

        /// The dots' row: `count` LEDs at `dotSize`, `spacing` apart.
        static func dotsSize(count: Int, dotSize: CGFloat, spacing: CGFloat) -> CGSize {
            let n = CGFloat(max(0, count))
            return CGSize(width: max(0, n * dotSize + (n - 1) * spacing), height: dotSize)
        }
    }

    /// The frame rate the previews play at: plenty for a preview, a
    /// quarter of a ProMotion display's.
    static let framesPerSecond: Float = 30

    /// Whether the link should run. Pure, for the tests.
    static func animates(inWindow: Bool, onScreen: Bool, windowVisible: Bool, held: Bool,
                         reduceMotion: Bool, paused: Bool, moving: Bool, visibleInViewport: Bool = true) -> Bool {
        visibleInViewport && inWindow && onScreen && windowVisible && !held && !reduceMotion && !paused && moving
    }

    private(set) var config: Config
    private(set) var held: Bool
    private(set) var reduceMotion: Bool
    private var sampler: LEDSSampler?
    private var plan: LEDSKeyframePlan?
    private var planTask: Task<Void, Never>?
    private(set) var playingKeyframes = false
    /// The cost proof compares the shipped frame sampler with the cached tracks.
    var usesKeyframes = true {
        didSet { stopKeyframes(); refreshAnimating() }
    }
    /// When the program started, in `CACurrentMediaTime` seconds; a new
    /// program starts from its beginning.
    private var origin: TimeInterval
    private var link: CADisplayLink?
    private let linkTarget = LEDStripLinkTarget()
    private var windowObservers: [NSObjectProtocol] = []
    private var dotLayers: [CALayer] = []
    private let bandGlow = CALayer()
    private let bandLayer = CAGradientLayer()
    /// The colours on the layers now.
    private(set) var shownColors: [RGB] = []
    /// Frames drawn since the view was made.
    private(set) var framesDrawn = 0

    /// True while the display link is running.
    var isAnimating: Bool { link != nil || playingKeyframes }

    /// How many LEDs the strip draws: the sampler's count — a count the
    /// firmware has no layout for plays as eight — or one dull red dot
    /// per LED for a refused program.
    var drawnCount: Int { config.displayLEDCount ?? sampler?.ledCount ?? max(0, config.ledCount) }

    init(config: Config, held: Bool, reduceMotion: Bool, now: TimeInterval = CACurrentMediaTime()) {
        self.config = config
        self.held = held
        self.reduceMotion = reduceMotion
        self.origin = now
        super.init(frame: CGRect(x: 0, y: 0, width: 10, height: config.dotSize))
        wantsLayer = true
        layerContentsRedrawPolicy = .never
        setAccessibilityElement(false)
        linkTarget.view = self
        sampler = LEDPreviewSamplers.sampler(for: config.program, ledCount: config.ledCount)
        buildLayers()
        renderFrame(at: now)
        prepareKeyframes()
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is not used") }

    override var isFlipped: Bool { true }
    override var wantsUpdateLayer: Bool { true }
    override func updateLayer() {}
    /// Clicks go to whatever the strip sits in (a picker row, a library
    /// row): the dots are a picture.
    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    /// SwiftUI's side changed: a new program starts from its beginning,
    /// a new shape rebuilds the layers, and the link follows.
    func update(config newConfig: Config, held newHeld: Bool, reduceMotion newReduceMotion: Bool,
                now: TimeInterval = CACurrentMediaTime()) {
        let old = config
        let wasStill = old.paused || reduceMotion
        config = newConfig
        held = newHeld
        reduceMotion = newReduceMotion
        if old.program != newConfig.program || old.ledCount != newConfig.ledCount {
            sampler = LEDPreviewSamplers.sampler(for: newConfig.program, ledCount: newConfig.ledCount)
            origin = now
            stopKeyframes()
            plan = nil
            prepareKeyframes()
        }
        if old.phase != newConfig.phase { stopKeyframes(); origin = now }
        if old.style != newConfig.style || old.displayLEDCount != newConfig.displayLEDCount || old.ledCount != newConfig.ledCount
            || old.dotSize != newConfig.dotSize || old.spacing != newConfig.spacing {
            stopKeyframes()
            buildLayers()
            needsLayout = true
        }
        // A held strip keeps the frame it shows; only a new program or
        // shape, or a change between moving and still, redraws it here.
        if old != newConfig || wasStill != (newConfig.paused || newReduceMotion) { renderFrame(at: now) }
        refreshAnimating()
    }

    // MARK: Frames

    /// Recolours the layers for host time `time` (`CACurrentMediaTime`
    /// seconds): the program `time - origin + phase` seconds in.
    func advanceFrame(at time: TimeInterval) {
        if !playingKeyframes { renderFrame(at: time) }
    }

    func renderFrame(at time: TimeInterval) {
        let colors = LEDStripFrames.colors(sampler: sampler, ledCount: config.ledCount,
                                           elapsed: time - origin + config.phase,
                                           still: config.paused || reduceMotion, loops: config.loops, displayLEDCount: config.displayLEDCount)
        apply(colors)
    }

    /// The layers' animatable properties the strip sets every frame, and
    /// their geometry: set straight, never eased — a preview frame is a
    /// frame, and an implicit animation per dot per frame is work.
    private static let stillActions: [String: any CAAction] = [
        "backgroundColor": NSNull(), "shadowColor": NSNull(), "shadowOpacity": NSNull(),
        "colors": NSNull(), "locations": NSNull(), "bounds": NSNull(), "position": NSNull(),
        "frame": NSNull(), "shadowPath": NSNull(), "cornerRadius": NSNull(), "contentsScale": NSNull(),
    ]

    private func apply(_ colors: [RGB]) {
        framesDrawn += 1
        guard colors != shownColors else { return }
        let previous = shownColors
        shownColors = colors
        switch config.style {
        case .dots:
            if dotLayers.count != colors.count { buildLayers() }
            let compare = previous.count == colors.count
            for (index, rgb) in colors.enumerated() where index < dotLayers.count {
                // Most frames move a few LEDs; the rest keep their layer.
                if compare && previous[index] == rgb { continue }
                let dot = dotLayers[index]
                dot.backgroundColor = Self.cgColor(rgb)
                // The glow's strength rides in its colour's alpha: one
                // property a frame, not two.
                dot.shadowColor = Self.cgColor(rgb, alpha: 0.75 * Self.clamped(rgb.maxChannel))
            }
        case .band:
            let stops = colors.isEmpty ? [RGB.black] : colors
            // A gradient needs two stops; one colour is a flat band.
            let shown = stops.count == 1 ? [stops[0], stops[0]] : stops
            bandLayer.colors = shown.map { Self.cgColor($0) }
            bandLayer.locations = shown.indices.map { NSNumber(value: Double($0) / Double(shown.count - 1)) }
            let middle = stops[stops.count / 2]
            let glow = stops.map(\.maxChannel).max() ?? 0
            let middleColor = Self.cgColor(middle)
            bandGlow.shadowColor = middleColor
            bandGlow.backgroundColor = middleColor
            bandGlow.shadowOpacity = Float(0.6 * Self.clamped(glow))
        }
    }

    private static func clamped(_ value: Double) -> Double { min(1, max(0, value.isFinite ? value : 0)) }

    private static func cgColor(_ rgb: RGB, alpha: Double = 1) -> CGColor {
        CGColor(srgbRed: clamped(rgb.r), green: clamped(rgb.g), blue: clamped(rgb.b), alpha: alpha)
    }

    // MARK: Layers

    private func buildLayers() {
        guard let root = layer else { return }
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        dotLayers.forEach { $0.removeFromSuperlayer() }
        dotLayers = []
        bandGlow.removeFromSuperlayer()
        bandLayer.removeFromSuperlayer()
        shownColors = []
        let rim = CGColor(gray: 1, alpha: 0.10)
        switch config.style {
        case .dots:
            for _ in 0..<drawnCount {
                let dot = CALayer()
                dot.actions = Self.stillActions
                dot.borderColor = rim
                dot.borderWidth = 0.5
                dot.shadowOffset = .zero
                dot.shadowOpacity = 1
                dot.shadowRadius = config.dotSize * 0.45
                root.addSublayer(dot)
                dotLayers.append(dot)
            }
        case .band:
            bandGlow.actions = Self.stillActions
            bandLayer.actions = Self.stillActions
            bandGlow.shadowOffset = .zero
            bandGlow.shadowRadius = config.dotSize * 0.4
            bandLayer.startPoint = CGPoint(x: 0, y: 0.5)
            bandLayer.endPoint = CGPoint(x: 1, y: 0.5)
            bandLayer.borderColor = CGColor(gray: 1, alpha: 0.12)
            bandLayer.borderWidth = 0.5
            bandLayer.masksToBounds = true
            root.addSublayer(bandGlow)
            root.addSublayer(bandLayer)
        }
        CATransaction.commit()
        needsLayout = true
    }

    override func layout() {
        super.layout()
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        let scale = window?.backingScaleFactor ?? 2
        switch config.style {
        case .dots:
            let size = config.dotSize
            let y = (bounds.height - size) / 2
            for (index, dot) in dotLayers.enumerated() {
                dot.frame = CGRect(x: CGFloat(index) * (size + config.spacing), y: y, width: size, height: size)
                dot.cornerRadius = size / 2
                dot.shadowPath = CGPath(ellipseIn: dot.bounds, transform: nil)
                dot.contentsScale = scale
            }
        case .band:
            // The glow layer sits a point inside the band, so its fill
            // never shows past the gradient; its shadow is the band's
            // whole capsule. (A layer with a shadow path and no fill
            // draws no shadow in an offscreen still.)
            let radius = bounds.height / 2
            let inset = min(1, bounds.height / 4)
            bandGlow.frame = bounds.insetBy(dx: inset, dy: inset)
            bandGlow.cornerRadius = max(0, radius - inset)
            let capsule = CGRect(origin: .zero, size: bounds.size).offsetBy(dx: -inset, dy: -inset)
            bandGlow.shadowPath = CGPath(roundedRect: capsule, cornerWidth: radius, cornerHeight: radius, transform: nil)
            bandLayer.frame = bounds
            bandLayer.cornerRadius = radius
            bandLayer.contentsScale = scale
        }
        CATransaction.commit()
        refreshAnimating()
    }

    // MARK: The link

    override func viewDidMoveToWindow() {
        super.viewDidMoveToWindow()
        removeWindowObservers()
        if let window {
            let center = NotificationCenter.default
            for name in [NSWindow.didChangeOcclusionStateNotification, NSWindow.didChangeScreenNotification,
                         NSWindow.willCloseNotification] {
                windowObservers.append(center.addObserver(forName: name, object: window, queue: .main) { [weak self] _ in
                    MainActor.assumeIsolated { self?.refreshAnimating() }
                })
            }
            if let clip = enclosingScrollView?.contentView {
                windowObservers.append(center.addObserver(forName: NSView.boundsDidChangeNotification,
                                                          object: clip, queue: .main) { [weak self] _ in
                    MainActor.assumeIsolated { self?.refreshAnimating() }
                })
            }
        }
        needsLayout = true
        refreshAnimating()
    }

    override func viewDidHide() { super.viewDidHide(); refreshAnimating() }
    override func viewDidUnhide() { super.viewDidUnhide(); refreshAnimating() }

    /// Starts or stops the link to match `animates`. In a window with no
    /// screen — a still taken off screen — the strip shows its brightest
    /// instant, a fair picture of what it plays, rather than the black
    /// first frame many programs start from.
    func refreshAnimating() {
        let window = self.window
        if let window, window.screen == nil, !held {
            let still = LEDStripFrames.colors(sampler: sampler, ledCount: config.ledCount, elapsed: 0,
                                              still: true, loops: config.loops)
            apply(still)
        }
        let wanted = Self.animates(inWindow: window != nil, onScreen: window?.screen != nil,
                                   windowVisible: window?.occlusionState.contains(.visible) ?? false,
                                   held: held, reduceMotion: reduceMotion, paused: config.paused,
                                   moving: !(sampler?.isStatic ?? true),
                                   visibleInViewport: !visibleRect.isEmpty && !isHiddenOrHasHiddenAncestor)
        if wanted, usesKeyframes, let plan, config.displayLEDCount == nil {
            link?.invalidate()
            link = nil
            if !playingKeyframes { installKeyframes(plan) }
            return
        }
        if !wanted { stopKeyframes() }
        if wanted, link == nil {
            let link = displayLink(target: linkTarget, selector: #selector(LEDStripLinkTarget.tick(_:)))
            let fps = Self.framesPerSecond
            link.preferredFrameRateRange = CAFrameRateRange(minimum: fps / 2, maximum: fps, preferred: fps)
            link.add(to: .main, forMode: .common)
            self.link = link
        } else if !wanted, let link {
            link.invalidate()
            self.link = nil
        }
    }

    /// Stops the link for good: the view is leaving the tree.
    func stopAnimating() {
        planTask?.cancel()
        planTask = nil
        stopKeyframes()
        link?.invalidate()
        link = nil
        removeWindowObservers()
    }

    /// Compile once off the main thread; views of the same program share the work.
    private func prepareKeyframes() {
        planTask?.cancel()
        let program = config.program
        let count = config.ledCount
        planTask = Task { [weak self] in
            let plan = await LEDPreviewSamplers.plan(for: program, ledCount: count)
            guard !Task.isCancelled, let self, self.config.program == program, self.config.ledCount == count else { return }
            self.plan = plan
            self.refreshAnimating()
        }
    }

    /// Internal for the cost harness: wait for the same cached compilation the view uses.
    func preparedKeyframes() async -> LEDSKeyframePlan? {
        await planTask?.value
        return plan
    }

    func installKeyframes(_ plan: LEDSKeyframePlan) {
        guard !playingKeyframes, config.displayLEDCount == nil else { return }
        playingKeyframes = true
        let anchor = origin - config.phase
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        for (track, start, repeating) in [(plan.lead, 0, false), (plan.loop, plan.loopStartMs, true)] {
            guard let track else { continue }
            let begin = anchor + Double(start) / 1000
            if !repeating, begin + Double(track.durationMs) / 1000 < CACurrentMediaTime() { continue }
            let frames = track.frames.map { $0.map { RGB(r: Double($0.r) / 255, g: Double($0.g) / 255, b: Double($0.b) / 255) } }
            func animate(_ layer: CALayer, _ path: String, _ values: [Any]) {
                let animation = CAKeyframeAnimation(keyPath: path)
                animation.values = values
                animation.keyTimes = track.keyTimes.map(NSNumber.init(value:))
                animation.duration = Double(track.durationMs) / 1000
                animation.beginTime = begin
                animation.repeatCount = repeating ? .infinity : 1
                animation.calculationMode = .linear
                animation.preferredFrameRateRange = CAFrameRateRange(minimum: 15, maximum: 30, preferred: 30)
                layer.add(animation, forKey: "preview-\(repeating ? "loop" : "lead")-\(path)")
            }
            switch config.style {
            case .dots:
                for (index, dot) in dotLayers.enumerated() {
                    animate(dot, "backgroundColor", frames.map { Self.cgColor($0[index]) })
                    animate(dot, "shadowColor", frames.map { Self.cgColor($0[index], alpha: 0.75 * Self.clamped($0[index].maxChannel)) })
                }
            case .band:
                let stops = frames.map { $0.count == 1 ? [$0[0], $0[0]] : $0 }
                bandLayer.locations = (0..<(stops.first?.count ?? 0)).map { NSNumber(value: Double($0) / Double(max(1, (stops.first?.count ?? 0) - 1))) }
                animate(bandLayer, "colors", stops.map { $0.map { Self.cgColor($0) } })
                let middle = frames.map { $0[$0.count / 2] }
                animate(bandGlow, "backgroundColor", middle.map { Self.cgColor($0) })
                animate(bandGlow, "shadowColor", middle.map { Self.cgColor($0) })
                animate(bandGlow, "shadowOpacity", frames.map { NSNumber(value: 0.6 * ($0.map(\.maxChannel).max() ?? 0)) })
            }
        }
        CATransaction.commit()
    }

    private func stopKeyframes() {
        guard playingKeyframes else { return }
        playingKeyframes = false
        for layer in dotLayers + [bandLayer, bandGlow] { layer.removeAllAnimations() }
        renderFrame(at: CACurrentMediaTime())
    }

    private func removeWindowObservers() {
        for observer in windowObservers { NotificationCenter.default.removeObserver(observer) }
        windowObservers = []
    }

    fileprivate func linkFired(_ link: CADisplayLink) {
        // Scrolled out of its window's view: nothing to recolour.
        guard !visibleRect.isEmpty else { return }
        advanceFrame(at: CACurrentMediaTime())
    }
}

/// The display link's target: it holds the view weakly, so a link the
/// view forgot to stop cannot keep it alive.
@MainActor
private final class LEDStripLinkTarget: NSObject {
    weak var view: LEDStripLayerView?

    @objc func tick(_ link: CADisplayLink) {
        guard let view else {
            link.invalidate()
            return
        }
        view.linkFired(link)
    }
}

/// The dark plate an LED preview plays on, in either appearance: near
/// black, a touch lighter at the top edge like a lit room over a strip,
/// with a faint rim so it keeps its shape on a dark window.
struct LEDStage: View {
    var cornerRadius: CGFloat = 9

    var body: some View {
        let shape = RoundedRectangle(cornerRadius: cornerRadius, style: .continuous)
        shape
            .fill(LinearGradient(colors: [Color(white: 0.13), Color(white: 0.05)], startPoint: .top, endPoint: .bottom))
            .overlay(shape.strokeBorder(LinearGradient(colors: [Color.white.opacity(0.14), Color.white.opacity(0.04)],
                                                       startPoint: .top, endPoint: .bottom),
                                        lineWidth: 0.75))
    }
}

/// The daemon's solo working program. Unavailable until it answers.
struct ProviderMotionPreview: View {
    let core: CoreModel
    let provider: String
    var phase: TimeInterval = 0
    @ViewState private var rendered: (key: String, program: String)?

    struct Reply: Decodable {
        let program: String
    }

    /// What the render depends on: the provider and every setting.
    private var key: String { "\(core.isLive)|\(core.settings?.generation ?? 0)|\(provider)" }

    var body: some View {
        let live = rendered.flatMap { $0.key == key ? $0.program : nil }
        Group {
            if let live {
                LEDStripPreview(program: live, style: .band, dotSize: 6, showsBackground: true,
                                cornerRadius: JRBarTokens.Radius.tile, phase: phase)
            } else {
                Text("Preview unavailable")
                    .jrbarType(.caption)
                    .foregroundStyle(.secondary)
            }
        }
            .task(id: key) {
                let key = self.key
                guard core.isLive,
                      let reply = try? await core.request("preview_provider_motion",
                                                          args: ["provider": .string(provider), "led_count": .number(8)],
                                                          as: Reply.self),
                      !reply.program.isEmpty else { rendered = nil; return }
                rendered = (key, reply.program)
            }
    }
}

/// The daemon's selected finish. Unavailable until it answers.
struct FinishLookPreview: View {
    let core: CoreModel
    @ViewState private var rendered: (key: String, program: String)?

    private var key: String { "\(core.isLive)|\(core.settings?.generation ?? 0)" }

    var body: some View {
        let live = rendered.flatMap { $0.key == key ? $0.program : nil }
        Group {
            if let live {
                LEDStripPreview(program: live, style: .dots, dotSize: 9, spacing: 6)
            } else {
                Text("Preview unavailable")
                    .jrbarType(.caption)
                    .foregroundStyle(.secondary)
            }
        }
            .task(id: key) {
                let key = self.key
                guard core.isLive,
                      let list = try? await core.request("list_finish_looks", as: FinishLookList.self),
                      let look = list.looks.first(where: { $0.style == list.current }) else { rendered = nil; return }
                rendered = (key, look.program)
            }
    }
}

/// Local state and demonstration programs. Provider and fleet previews
/// always come from the daemon.
enum LightingPreviewPrograms {
    /// One STATE's own rhythm in its own colour: the light language's five
    /// motions (`colors.STATE_MOTION`), so the Lighting page's state rows
    /// preview what the strip actually plays rather than a flat swatch.
    ///
    /// Ask and Error are the pair this exists for. They are different
    /// colours now, and they are also different rhythms -- a beat that
    /// eases versus a hard square that does not -- so the row shows both
    /// channels of the distinction at once.
    static func state(_ mode: String, colorHex: String, cycleSeconds: Double = 1.6, ledCount: Int = 8) -> String {
        let hex = normalized(colorHex)
        let ms = max(500, Int(cycleSeconds * 1000))
        let n = max(2, ledCount)
        switch mode {
        case "working":
            let step = max(40, ms / n)
            let segments = (0..<n).map { "\($0):\(hex) \(ms)ms pulse \($0 * step)ms" }.joined(separator: "; ")
            return "\(scaled(hex, 0.10))\n\(segments)\nrepeat"
        case "ask":
            // A beat: one short sharp swell, resting lifted rather than dark.
            let beat = max(480, ms / 3)
            return "\(scaled(hex, 0.5))\n\(hex) \(beat)ms pulse\nrepeat"
        case "error":
            // A blink: a hard square, no easing at all, at 1 Hz.
            return "\(scaled(hex, 0.5)) \(ms / 2)ms none\n\(hex) \(ms / 2)ms none\nrepeat"
        case "done":
            return hex
        default:
            // Idle: one slow swell, every LED together.
            return "\(scaled(hex, 0.02))\n\(hex) \(ms * 3)ms pulse\nrepeat"
        }
    }

    /// The celebration: a fast ripple, a bloom, a hold, then off (the
    /// reference program in Tests/JRBarLEDSTests/Fixtures/programs).
    static func celebration(colorHex: String = "#00FF66", ledCount: Int = 8) -> String {
        let hex = normalized(colorHex)
        let n = max(2, ledCount)
        let ripple = (0..<n).map { "\($0):\(hex) 70ms none \($0 * 45)ms" }.joined(separator: "; ")
        return "off 90ms cosine\n\(ripple)\noff 70ms none\n\(hex) 280ms cosine\n\(mixed(hex, "#FFFFFF", 0.18)) 240ms cosine\n\(hex) 200ms cosine\n\(hex) 1400ms none\noff 900ms cosine"
    }

    /// Rainstick idle, sped up so it can be seen: the daemon's drip is
    /// one pixel of the idle grey at 4 % luminance stepping every thirty
    /// seconds (`rainstick_idle.py`); the preview steps every 1.2 s at a
    /// brightness a settings row can show, walking the whole strip.
    static func rainstick(ledCount: Int = 8, stepMs: Int = 1200) -> String {
        let pixel = scaled("#8B93A7", 0.45)
        let n = max(2, ledCount)
        var lines = ["off"]
        for index in 0..<n {
            let previous = index == 0 ? "" : "\(index - 1):#000000 "
            lines.append("\(previous)\(index):\(pixel) \(stepMs)ms none")
        }
        lines.append("repeat")
        return lines.joined(separator: "\n")
    }

    static func normalized(_ hex: String) -> String {
        RGB8(hex: hex)?.hex ?? "#8E8E93"
    }

    static func scaled(_ hex: String, _ factor: Double) -> String {
        guard let rgb = RGB8(hex: hex) else { return hex }
        return RGB8(r: UInt8(Double(rgb.r) * factor), g: UInt8(Double(rgb.g) * factor), b: UInt8(Double(rgb.b) * factor)).hex
    }

    static func mixed(_ a: String, _ b: String, _ t: Double) -> String {
        guard let x = RGB8(hex: a), let y = RGB8(hex: b) else { return a }
        func lerp(_ p: UInt8, _ q: UInt8) -> UInt8 { UInt8(max(0, min(255, Double(p) + (Double(q) - Double(p)) * t))) }
        return RGB8(r: lerp(x.r, y.r), g: lerp(x.g, y.g), b: lerp(x.b, y.b)).hex
    }
}
