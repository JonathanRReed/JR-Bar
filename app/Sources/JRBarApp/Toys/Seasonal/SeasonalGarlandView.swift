import AppKit
import JRBarCore
import JRBarLEDS
import JRBarUI
import QuartzCore
import SwiftUI

/// The garland that moves with the Screen Bar.
///
/// Every drawing is made once, out and lit, and laid on layers. The bar's
/// programme then becomes three kinds of keyframe: each lamp's brightness,
/// each piece's swing, and the bar's own colour falling on the tops of the
/// pieces. Core Animation plays them from the programme's own start, so they
/// keep the bar's time and nothing here ticks.
///
/// It holds still under Reduce Motion, in Low Power Mode, while nobody can
/// see it and while the bar's light is steady.
@MainActor
final class SeasonalGarlandView: CompositorMotionView, ScreenBarLightFollower {
    struct Config: Equatable {
        var occasion: SeasonalOccasion
        /// The strip's ends in this view, and the string's.
        var band: ClosedRange<Double>
        var span: SeasonalGarlandSpan
        var y: Double
        var sag: Double
        var size: Double
        var keepClear: ClosedRange<Double>?
        /// The card's centrepiece: where it stands and how tall it is.
        var centerpiece: Centerpiece?
        struct Centerpiece: Equatable { var base: CGPoint; var size: Double }
    }

    private(set) var config: Config?
    private(set) var light = ScreenBarLight.dark
    private(set) var rhythm: SeasonalRhythm?
    /// Tests pin these; the app reads the Mac.
    var stillOverride: Bool?
    var visibleOverride: Bool?

    private let cordLayer = CALayer()
    private var pieces: [Piece] = []
    private let fall = CAGradientLayer()
    private let fallMask = CALayer()
    private var laidOutSize = CGSize.zero
    private var art: Art?
    private var drawnBand = 0.0...1.0
    private var settling: DispatchWorkItem?
    private var work: Task<Void, Never>?
    private var generation = 0
    private var steadyAt: CFTimeInterval = 0
    private var steadyWork: DispatchWorkItem?

    private struct Piece {
        var hanging: SeasonLook.Hanging
        var motion: SeasonLook.Motion?
        var body: CALayer
        var lamp: CALayer
        var mask: CALayer
        /// From the hanging point to the piece's middle.
        var reach: CGFloat
    }

    override init(frame: NSRect) {
        super.init(frame: frame)
        layerContentsRedrawPolicy = .never
        setAccessibilityElement(false)
        fall.startPoint = CGPoint(x: 0, y: 0.5)
        fall.endPoint = CGPoint(x: 1, y: 0.5)
        fall.mask = fallMask
        layer?.addSublayer(cordLayer)
        layer?.addSublayer(fall)
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(restChanged), name: .NSProcessInfoPowerStateDidChange, object: nil)
        NSWorkspace.shared.notificationCenter.addObserver(
            self, selector: #selector(restChanged), name: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification, object: nil)
    }

    override func hitTest(_ point: NSPoint) -> NSView? { nil }

    @objc private nonisolated func restChanged() {
        DispatchQueue.main.async { MainActor.assumeIsolated { self.updateMotion() } }
    }

    func update(_ config: Config) {
        guard config != self.config else { return }
        self.config = config
        rebuild()
    }

    override func layout() {
        super.layout()
        if bounds.size != laidOutSize { rebuild() }
    }

    override func viewDidChangeBackingProperties() {
        super.viewDidChangeBackingProperties()
        if scale != art?.scale { rebuild() }
    }

    private var scale: CGFloat { max(1, window?.backingScaleFactor ?? 2) }

    // MARK: Light

    func screenBarLightChanged(_ light: ScreenBarLight) {
        guard light != self.light else { return }
        self.light = light
        guard case .frame = light, rhythm?.loop == nil, rhythm?.lead == nil else { return play() }
        // The bar's frame clock can report sixty times a second. Ten are
        // plenty, with Core Animation easing between them.
        guard steadyWork == nil else { return }
        let wait = max(0, steadyAt + 0.1 - CACurrentMediaTime())
        guard wait > 0 else { return play() }
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                self?.steadyWork = nil
                self?.play()
            }
        }
        steadyWork = work
        DispatchQueue.main.asyncAfter(deadline: .now() + wait, execute: work)
    }

    func screenBarBandMoved() {}

    override func updateMotion() { play() }

    private var visible: Bool { visibleOverride ?? motionVisible }
    private var holdsStill: Bool {
        stillOverride ?? (NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
            || ProcessInfo.processInfo.isLowPowerModeEnabled)
    }

    /// Whether anything is playing: false whenever the garland costs nothing.
    var isMoving: Bool { pieces.contains { $0.lamp.animationKeys()?.isEmpty == false } }

    /// Where each piece hangs, for tests.
    var places: [CGPoint] { pieces.map(\.body.position) }

    /// The pieces' drawings, for tests.
    var pictures: [CGImage?] { pieces.map { layer in layer.body.contents.map { $0 as! CGImage } } }

    private func play() {
        guard let config, !pieces.isEmpty else { return }
        generation += 1
        work?.cancel()
        work = nil
        let width = max(1, config.band.upperBound - config.band.lowerBound)
        let places = pieces.map { (Double($0.hanging.top.x) - config.band.lowerBound) / width }
        switch light {
        case .frame(let colors):
            show(.steady(colors, places: places), anchor: 0)
        case .playing(let plan, let anchor):
            guard visible, !holdsStill, !plan.isStatic else {
                return show(.steady(plan.isStatic ? plan.finalCodes.map(\.rgb) : [], places: places), anchor: 0)
            }
            let leans = pieces.map { $0.hanging.slot.isMultiple(of: 2) ? $0.hanging.side : -$0.hanging.side }
            let mine = generation
            work = Task { [weak self] in
                let rhythm = await Task.detached(priority: .utility) {
                    SeasonalRhythm.render(plan, places: places, leans: leans)
                }.value
                guard let self, !Task.isCancelled, self.generation == mine else { return }
                self.show(rhythm, anchor: anchor)
            }
        }
    }

    /// For tests: the newest rhythm is showing, whatever replaced the one asked about.
    func waitForRhythm() async {
        while let current = work {
            await current.value
            if work == current { return }
        }
    }

    private static let keys = ["jrbar.garland.lead", "jrbar.garland.loop"]

    private func show(_ rhythm: SeasonalRhythm, anchor: CFTimeInterval) {
        self.rhythm = rhythm
        steadyAt = CACurrentMediaTime()
        let start = (layer ?? cordLayer).convertTime(anchor, from: nil)
        CATransaction.begin()
        CATransaction.setAnimationDuration(0.18)
        CATransaction.setDisableActions(rhythm.loop != nil || rhythm.lead != nil || window == nil)
        fall.colors = Self.fallColors(rhythm.restColors)
        fall.locations = Self.fallLocations(rhythm.restColors.count)
        for (i, piece) in pieces.enumerated() {
            piece.lamp.opacity = Float(rhythm.restLevels[i])
        }
        for key in Self.keys {
            fall.removeAnimation(forKey: key)
            for piece in pieces { for layer in [piece.lamp, piece.body, piece.mask] { layer.removeAnimation(forKey: key) } }
        }
        for (key, passage) in zip(Self.keys, [rhythm.lead, rhythm.loop]) {
            guard let passage else { continue }
            guard passage.repeats || start + passage.start + passage.duration > CACurrentMediaTime() else { continue }
            func add(_ path: String, _ values: [Any], to layers: [CALayer]) {
                let animation = CAKeyframeAnimation(keyPath: path)
                animation.values = values
                animation.keyTimes = passage.keyTimes.map { NSNumber(value: $0) }
                animation.beginTime = start + passage.start
                animation.duration = passage.duration
                animation.repeatCount = passage.repeats ? .infinity : 1
                animation.isRemovedOnCompletion = !passage.repeats
                animation.fillMode = passage.repeats ? .forwards : .removed
                animation.preferredFrameRateRange = CAFrameRateRange(minimum: 15, maximum: 30, preferred: 30)
                for layer in layers { layer.add(animation, forKey: key) }
            }
            for (i, piece) in pieces.enumerated() {
                add("opacity", passage.levels.map { NSNumber(value: $0[i]) }, to: [piece.lamp])
                guard let motion = piece.motion else { continue }
                let times = passage.keyTimes
                let transforms = passage.levels.indices.map { row in
                    NSValue(caTransform3D: Self.transform(motion, swing: passage.swings[row][i], level: passage.levels[row][i],
                                                          time: times[row] * passage.duration, of: passage.duration, reach: piece.reach))
                }
                add("transform", transforms, to: [piece.body, piece.mask])
            }
            if passage.colors.first?.isEmpty == false {
                add("colors", passage.colors.map(Self.fallColors), to: [fall])
            }
        }
        CATransaction.commit()
    }

    /// Where a piece stands at one moment, about the point it hangs from.
    static func transform(_ motion: SeasonLook.Motion, swing: Double, level: Double, time: Double, of duration: Double,
                          reach: CGFloat) -> CATransform3D {
        let turn = CATransform3DMakeRotation(CGFloat(swing), 0, 0, 1)
        switch motion {
        case .swing:
            return turn
        case .sway:
            var shear = CATransform3DIdentity
            shear.m21 = CGFloat(tan(swing * 1.3))
            return shear
        case .flap:
            // Whole beats in the loop, so the wings do not jump at its end.
            let beats = max(1, (duration * 2.2).rounded())
            let open = 1 - 0.4 * level * (0.5 - 0.5 * cos(2 * .pi * beats * time / duration))
            return CATransform3DScale(turn, CGFloat(open), 1, 1)
        case .beat, .turn:
            // Around its own middle, not the string.
            let middle = CATransform3DTranslate(turn, 0, -reach, 0)
            let moved = motion == .beat
                ? CATransform3DScale(middle, CGFloat(0.94 + 0.16 * level), CGFloat(0.94 + 0.16 * level), 1)
                : CATransform3DRotate(middle, CGFloat(level * .pi / 3), 0, 0, 1)
            return CATransform3DTranslate(moved, 0, reach, 0)
        }
    }

    private static let space = CGColorSpace(name: CGColorSpace.sRGB)!

    private static func fallColors(_ colors: [RGB]) -> [CGColor] {
        guard !colors.isEmpty else { return [CGColor(colorSpace: space, components: [0, 0, 0, 0])!, CGColor(colorSpace: space, components: [0, 0, 0, 0])!] }
        return colors.map { rgb in
            let peak = max(0.001, rgb.maxChannel)
            // The light's hue at full, as strong as the light is.
            return CGColor(colorSpace: space, components: [rgb.r / peak, rgb.g / peak, rgb.b / peak, min(1, rgb.maxChannel * 1.6)])!
        }
    }

    private static func fallLocations(_ count: Int) -> [NSNumber]? {
        guard count > 1 else { return nil }
        return (0..<count).map { NSNumber(value: (Double($0) + 0.5) / Double(count)) }
    }

    // MARK: Drawing

    /// What the pieces' pictures were drawn from. The same art on a strip
    /// of another width stretches with it, and is laid out once it settles.
    private struct Art: Equatable {
        var occasion: SeasonalOccasion
        var size: Double
        var scale: CGFloat
        var centerpiece: Double?
    }

    private func rebuild() {
        guard let config, bounds.width > 1, bounds.height > 1 else { return }
        laidOutSize = bounds.size
        let new = Art(occasion: config.occasion, size: config.size, scale: scale, centerpiece: config.centerpiece?.size)
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        defer { CATransaction.commit() }
        guard new == art, !pieces.isEmpty else {
            art = new
            return draw(config)
        }
        settling?.cancel()
        settling = nil
        // As many pieces as before: they are where they belong already, and
        // nothing is left to move once the strip stands still.
        if refit(config) { return }
        stretch(to: config)
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated {
                guard let self, let config = self.config else { return }
                CATransaction.begin()
                CATransaction.setDisableActions(true)
                self.draw(config)
                CATransaction.commit()
            }
        }
        settling = work
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.15, execute: work)
    }

    /// The same pieces at their exact places on a strip of another width,
    /// under a string drawn for it. False when that strip wants another
    /// number of pieces.
    private func refit(_ config: Config) -> Bool {
        let garland = SeasonLook.Garland(config.occasion.holiday, span: config.span, y: config.y, sag: config.sag,
                                         size: config.size, keepClear: config.keepClear)
        let hung = pieces.count - (config.centerpiece == nil ? 0 : 1)
        guard garland.hangings.count == hung else { return false }
        for (i, hanging) in garland.hangings.enumerated() { pieces[i].hanging = hanging }
        drawnBand = config.band
        stretch(to: config)
        cordLayer.contents = image(bounds.size) { c in SeasonLook.drawCord(&c, config.occasion.holiday, garland) }
        return true
    }

    /// Every piece keeps its picture, its light and its swing, and moves
    /// with the strip. An ear or the notch can change width every frame.
    private func stretch(to config: Config) {
        let width = max(1, config.band.upperBound - config.band.lowerBound)
        let share = width / max(1, drawnBand.upperBound - drawnBand.lowerBound)
        layStrip(config.band)
        for piece in pieces {
            let place = CGPoint(x: (piece.hanging.top.x - drawnBand.lowerBound) * share, y: bounds.height - piece.hanging.top.y)
            piece.mask.position = place
            piece.body.position = CGPoint(x: config.band.lowerBound + place.x, y: place.y)
        }
        if let stand = config.centerpiece, let last = pieces.last {
            last.body.frame.origin = Self.centerpieceFrame(stand, height: bounds.height).origin
        }
    }

    private func layStrip(_ band: ClosedRange<Double>) {
        cordLayer.frame = bounds
        fall.frame = CGRect(x: band.lowerBound, y: 0, width: band.upperBound - band.lowerBound, height: bounds.height)
        fallMask.frame = CGRect(origin: .zero, size: fall.frame.size)
    }

    private func draw(_ config: Config) {
        settling?.cancel()
        settling = nil
        drawnBand = config.band
        let before = rhythm?.restLevels.first ?? SeasonalRhythm.idleLevel
        for piece in pieces { piece.body.removeFromSuperlayer(); piece.mask.removeFromSuperlayer() }
        pieces.removeAll()
        rhythm = nil
        let holiday = config.occasion.holiday
        let garland = SeasonLook.Garland(holiday, span: config.span, y: config.y, sag: config.sag, size: config.size,
                                         keepClear: config.keepClear)
        layStrip(config.band)
        cordLayer.contents = image(bounds.size) { c in SeasonLook.drawCord(&c, holiday, garland) }

        // Each piece gets a cell wide enough for its glow. All the cells are
        // drawn in one picture: the piece with its lamp out, lit, and the
        // part of it the bar's light can reach.
        let cell = CGSize(width: ceil(config.size * 2.8), height: ceil(config.size * 2.8))
        let top = config.size * 0.7
        let hangings = garland.hangings
        guard !hangings.isEmpty || config.centerpiece != nil else { return }
        let sheet = CGSize(width: cell.width * CGFloat(max(1, hangings.count)), height: cell.height)
        func cells(_ lit: Double) -> CGImage? {
            image(sheet) { c in
                if lit == 0 {
                    c.addFilter(.brightness(-0.13))
                    c.addFilter(.saturation(0.8))
                }
                for (i, hanging) in hangings.enumerated() {
                    var piece = hanging
                    piece.top = CGPoint(x: (CGFloat(i) + 0.5) * cell.width, y: top)
                    SeasonLook.draw(&c, config.occasion, piece, size: config.size, lit: lit)
                }
            }
        }
        let out = cells(0)
        let lit = cells(1)
        let reached = image(sheet, mask: Self.reachOfTheBar(top: top / cell.height, depth: config.size / cell.height)) { c in
            for (i, hanging) in hangings.enumerated() where hanging.role != .light {
                var piece = hanging
                piece.top = CGPoint(x: (CGFloat(i) + 0.5) * cell.width, y: top)
                SeasonLook.draw(&c, config.occasion, piece, size: config.size, lit: 0)
            }
        }
        for (i, hanging) in hangings.enumerated() {
            let part = CGRect(x: CGFloat(i) / CGFloat(hangings.count), y: 0, width: 1 / CGFloat(hangings.count), height: 1)
            func place(_ layer: CALayer, _ picture: CGImage?, x: CGFloat) {
                layer.bounds = CGRect(origin: .zero, size: cell)
                layer.anchorPoint = CGPoint(x: 0.5, y: 1 - top / cell.height)
                layer.position = CGPoint(x: x, y: bounds.height - hanging.top.y)
                layer.contents = picture
                layer.contentsRect = part
                layer.contentsScale = scale
            }
            let body = CALayer(), lamp = CALayer(), mask = CALayer()
            place(body, out, x: hanging.top.x)
            place(mask, hanging.role == .light ? nil : reached, x: hanging.top.x - fall.frame.minX)
            lamp.frame = body.bounds
            lamp.contents = lit
            lamp.contentsRect = part
            lamp.contentsScale = scale
            body.addSublayer(lamp)
            layer?.insertSublayer(body, below: fall)
            fallMask.addSublayer(mask)
            let hero = hanging.role == .hero ? SeasonLook.heroScale : 1
            pieces.append(Piece(hanging: hanging, motion: hanging.role == .light ? nil : SeasonLook.motion(holiday, hanging),
                                body: body, lamp: lamp, mask: mask, reach: config.size * 0.56 * hero))
        }
        if let stand = config.centerpiece { addCenterpiece(stand, config.occasion) }
        // As bright as the row before it until its own timing is ready.
        for piece in pieces { piece.lamp.opacity = Float(before) }
        play()
    }

    /// The centrepiece's layer: its base sits 0.3 of its size above the
    /// layer's foot.
    private static func centerpieceFrame(_ stand: Config.Centerpiece, height: CGFloat) -> CGRect {
        let cell = CGSize(width: ceil(stand.size * 2.2), height: ceil(stand.size * 1.7))
        return CGRect(x: stand.base.x - cell.width / 2, y: height - stand.base.y - stand.size * 0.3,
                      width: cell.width, height: cell.height)
    }

    /// The card's centrepiece brightens with the light and stands still.
    private func addCenterpiece(_ stand: Config.Centerpiece, _ occasion: SeasonalOccasion) {
        let frame = Self.centerpieceFrame(stand, height: bounds.height), cell = frame.size
        let base = CGPoint(x: cell.width / 2, y: cell.height - stand.size * 0.3)
        func picture(_ shade: Double) -> CGImage? {
            image(cell) { c in
                if shade > 0 { c.addFilter(.brightness(-shade)) }
                SeasonLook.centerpiece(&c, occasion, base: base, size: stand.size, phase: 0.4)
            }
        }
        let body = CALayer(), lamp = CALayer()
        body.frame = frame
        body.contents = picture(0.12)
        lamp.frame = body.bounds
        lamp.contents = picture(0)
        for layer in [body, lamp] { layer.contentsScale = scale }
        body.addSublayer(lamp)
        layer?.insertSublayer(body, below: fall)
        let hanging = SeasonLook.Hanging(role: .light, slot: 0, side: 1, top: CGPoint(x: stand.base.x, y: 0))
        pieces.append(Piece(hanging: hanging, motion: nil, body: body, lamp: lamp, mask: CALayer(), reach: 0))
    }

    /// The bar's light falls from above: strong at the string, gone two
    /// thirds of the way down a piece.
    private static func reachOfTheBar(top: Double, depth: Double) -> LinearGradient {
        LinearGradient(stops: [.init(color: .black.opacity(0.62), location: top),
                               .init(color: .black.opacity(0), location: min(1, top + depth * 0.85))],
                       startPoint: .top, endPoint: .bottom)
    }

    private func image(_ size: CGSize, mask: LinearGradient? = nil,
                       _ draw: @escaping (inout GraphicsContext) -> Void) -> CGImage? {
        let canvas = Canvas { context, _ in
            var c = context
            draw(&c)
        }.frame(width: size.width, height: size.height)
        let renderer = ImageRenderer(content: Group {
            if let mask { canvas.mask(mask) } else { canvas }
        })
        renderer.scale = scale
        return renderer.cgImage
    }
}

/// The moving garland in a SwiftUI tree. A render proof's still draws the
/// same garland on a `Canvas`.
struct SeasonalMovingGarland: NSViewRepresentable {
    /// The app's Screen Bar, or a little show of its own for a preview.
    enum Source { case screenBar, preview }
    let config: SeasonalGarlandView.Config
    var source = Source.screenBar
    @Environment(\.ledPreviewsHeld) private var held

    func makeNSView(context: Context) -> SeasonalGarlandView { SeasonalGarlandView(frame: .zero) }

    func updateNSView(_ view: SeasonalGarlandView, context: Context) {
        view.update(config)
        switch source {
        case .screenBar: ScreenBarLightFeed.shared.follow(view)
        case .preview: view.screenBarLightChanged(held ? .dark : SeasonLook.previewLight(config.occasion.holiday))
        }
    }

    static func dismantleNSView(_ view: SeasonalGarlandView, coordinator: ()) {
        ScreenBarLightFeed.shared.leave(view)
        view.screenBarLightChanged(.dark)
    }
}

extension SeasonLook {
    /// A light that runs along the strip and back in the holiday's colours,
    /// for the preview in Settings.
    static func previewLight(_ holiday: SeasonalHoliday) -> ScreenBarLight {
        .playing(previewPlan(holiday), anchor: previewAnchor)
    }

    private static let previewAnchor = CACurrentMediaTime()

    /// The preview's strip at `time`; a still shows its light half way along.
    static func previewColors(_ holiday: SeasonalHoliday, at time: CFTimeInterval?) -> [RGB] {
        let elapsed = time.map { Int((($0 - previewAnchor) * 1000).rounded()) } ?? 1_200
        return previewPlan(holiday).codes(atMilliseconds: elapsed).map(\.rgb)
    }

    static func previewPlan(_ holiday: SeasonalHoliday) -> LEDSKeyframePlan {
        let (first, second) = previewPair(holiday)
        let steps = 48, period = 4_800
        let frames = (0...steps).map { step -> [RGB8] in
            let t = Double(step % steps) / Double(steps)
            let there = t < 0.5
            let head = -1.5 + 10 * (0.5 - 0.5 * cos(t * 2 * .pi))
            return (0..<8).map { led in
                let near = exp(-pow((Double(led) - head) / 1.5, 2))
                let color = there ? first : second
                func code(_ value: Double) -> UInt8 { UInt8(max(0, min(255, value * (0.08 + 0.92 * near) * 255))) }
                return RGB8(r: code(color.r), g: code(color.g), b: code(color.b))
            }
        }
        let track = LEDSKeyframeTrack(offsetsMs: (0...steps).map { $0 * period / steps }, frames: frames)
        return LEDSKeyframePlan(lead: nil, loop: track, loopStartMs: 0, finalCodes: frames[0])
    }

    /// The two colours the preview's light runs out and back in.
    private static func previewPair(_ holiday: SeasonalHoliday) -> (RGB, RGB) {
        let red = RGB(r: 0.95, g: 0.16, b: 0.18), green = RGB(r: 0.12, g: 0.8, b: 0.34), gold = RGB(r: 1, g: 0.7, b: 0.22)
        let blue = RGB(r: 0.22, g: 0.5, b: 1), white = RGB(r: 0.9, g: 0.92, b: 1), pink = RGB(r: 1, g: 0.36, b: 0.58)
        let orange = RGB(r: 1, g: 0.45, b: 0.08), violet = RGB(r: 0.6, g: 0.34, b: 1)
        switch holiday {
        case .christmas: return (red, green)
        case .newYear: return (gold, white)
        case .lunarNewYear: return (red, gold)
        case .groundhogDay: return (gold, blue)
        case .valentines: return (pink, red)
        case .stPatricks: return (green, gold)
        case .ramadanEid: return (gold, blue)
        case .easter: return (pink, blue)
        case .earthDay: return (green, blue)
        case .pride: return (pink, violet)
        case .independenceDay: return (red, blue)
        case .halloween: return (orange, violet)
        case .diaDeMuertos: return (orange, pink)
        case .thanksgiving: return (orange, gold)
        case .hanukkah: return (blue, white)
        case .kwanzaa: return (red, green)
        case .birthday: return (pink, gold)
        }
    }
}
