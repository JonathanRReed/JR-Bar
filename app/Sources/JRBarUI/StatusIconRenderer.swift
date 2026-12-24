import AppKit

/// Current styles and the saved spellings from older versions.
public enum StatusIconStyle: String, CaseIterable, Sendable {
    case mark
    case markNumbers = "mark_numbers"
    case agents
    case meters

    public init(setting: String?) {
        self = Self(knownSetting: setting) ?? .mark
    }

    public init?(knownSetting setting: String?) {
        switch setting?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() {
        case "agents": self = .agents
        case "meters", "meter", "bars", "columns": self = .meters
        case "mark_numbers", "meters_percent", "meters+percent", "percent", "meters_pct",
             "compact_percent", "compact", "percent_left", "remaining",
             "glyph_label", "label", "text", "counts": self = .markNumbers
        case "mark", "glyph", "icon", "plain", "glyph_ring", "ring", "usage_ring",
             "orbit", "orbital", "fold", "unified", "device", "hidden", "none", "invisible", "off": self = .mark
        default: return nil
        }
    }

    public var isMeters: Bool { self == .meters }

    public var title: String {
        switch self {
        case .mark: return "Mark"
        case .markNumbers: return "Mark and numbers"
        case .agents: return "Session dots"
        case .meters: return "Usage meters"
        }
    }

    public var subtitle: String {
        switch self {
        case .mark: return "The JR-Bar mark, with a label when something needs you."
        case .markNumbers: return "The mark, session counts and the tightest quota."
        case .agents: return "Up to six session dots, coloured by what each session is doing."
        case .meters: return "A column per provider selected under Providers > Menu bar, plus a state dot."
        }
    }
}

/// One provider's column in the menu bar: how full its primary usage
/// window is, plus the name for its tooltip.
public struct StatusMeter: Hashable, Sendable {
    public var id: String
    public var name: String
    /// 0…1 of the provider's primary window — nil when the provider reports
    /// the window without a number. A column drawn at zero for that would
    /// say "plenty left" about something nobody measured, so an unmeasured
    /// column gets its own mark instead.
    public var fraction: Double?
    /// The figure is derived rather than official.
    public var approximate: Bool
    /// The provider's configured accent (`#RRGGBB`), when the settings
    /// document carries a usable `colors.agent_colors.<id>`. A coloured
    /// column cannot be a template image, so one accent renders the whole
    /// strip in colours.
    public var accentHex: String?
    /// What the window is heading for, collapsed for the tint decision:
    /// `comfortable` (reset comes first), `runsOut` (pace hits 100 %
    /// first), `exhausted` (nothing left), `guarded` (the daemon refused
    /// a pace), `unknown` (no verdict worth a colour).
    public enum PaceVerdict: String, Hashable, Sendable {
        case comfortable, runsOut, exhausted, guarded, unknown
    }
    public var paceVerdict: PaceVerdict
    /// The figure is old: the provider's last refresh did not land, so
    /// this is how full the window was then, not how full it is now. The
    /// column draws it faint and never warns with it.
    public var stale: Bool

    public init(id: String, name: String, fraction: Double?, approximate: Bool = false,
                accentHex: String? = nil, paceVerdict: PaceVerdict = .unknown,
                stale: Bool = false) {
        self.id = id
        self.name = name
        self.fraction = fraction.map { max(0, min(1, $0)) }
        self.approximate = approximate
        self.accentHex = accentHex
        self.paceVerdict = paceVerdict
        self.stale = stale
    }

    /// The window exists and nobody said how full it is.
    public var isUnknown: Bool { fraction == nil }

    /// A spent window is known state, not an approaching-limit warning.
    public var isExhausted: Bool { paceVerdict == .exhausted || (fraction ?? 0) >= 1 }

    public var warning: StatusIconSpec.Warning {
        guard let fraction, !stale, !isExhausted else { return .none }
        if fraction >= 0.95 { return .red }
        if fraction >= 0.80 { return .amber }
        return .none
    }

    /// "Claude 82%" for the tooltip, "Claude no reading" for a window the
    /// provider reports without a number, and "(stale)" after either when
    /// the reading is old.
    public var readout: String {
        let staleNote = stale ? " (stale)" : ""
        guard let fraction else { return "\(name) no reading\(staleNote)" }
        let percent = UsageNumber.used(fraction * 100)
        return "\(name) \(approximate ? "~" : "")\(percent)\(staleNote)"
    }
}

/// One session's dot in the `agents` style, in the panel's order (asks,
/// waiting, failed, working, done). Kept small — the spec is `Hashable`
/// and compared on every redraw.
public struct SessionDot: Hashable, Sendable {
    public var id: String
    public var state: StatusDotState
    /// The provider's configured accent (`#RRGGBB`), for a working dot;
    /// the other states carry their own colour.
    public var accentHex: String?
    /// A snoozed session's ask draws dim and holds still: the family
    /// mailbox is muted, so the strip must not pulse amber about it.
    public var dimmed: Bool

    public init(id: String, state: StatusDotState, accentHex: String? = nil, dimmed: Bool = false) {
        self.id = id
        self.state = state
        self.accentHex = accentHex
        self.dimmed = dimmed
    }
}

/// The dot at the left of the meters: what the agents are doing right now,
/// independent of how full anybody's quota is.
public enum StatusDotState: String, Hashable, Sendable, CaseIterable {
    /// Nothing running: a quiet hollow dot.
    case idle
    /// Something is working: the dot breathes at 2 Hz.
    case working
    /// An ask is open: the dot pulses amber.
    case ask
    /// Something failed: the dot holds red. Its own state since
    /// 2026-09-10 -- a failed session used to show as whatever else was
    /// running, or as nothing at all.
    case error
    /// A run finished in the last few seconds: the dot holds green.
    case done

    /// Working and open asks move; standing failures hold still.
    public var animates: Bool { self == .working || self == .ask }

    /// In the `agents` strip only open asks move.
    public var breathes: Bool { self == .ask }

    /// What the dot at the left is saying, in one line, so its meaning is
    /// somewhere other than this file. The tooltip's second line.
    public var meaning: String {
        switch self {
        case .idle: return "Hollow dot: nothing is running."
        case .working: return "Breathing dot: something is running."
        case .ask: return "Amber dot: something needs you."
        case .error: return "Red dot: something failed."
        case .done: return "Green dot: a run just finished."
        }
    }
}

/// Everything that changes the picture. Equatable so the status item only
/// redraws when something moved.
public struct StatusIconSpec: Hashable, Sendable {
    public var style: StatusIconStyle
    public enum MarkCap: Hashable, Sendable {
        case neutral, attention, failure

        var color: NSColor? {
            switch self {
            case .neutral: return nil
            case .attention: return .systemOrange
            case .failure: return .systemRed
            }
        }
    }

    public var markCap: MarkCap
    public var markBarVisible: Bool
    /// The aggregate tint (working cyan, ask orange, ...); nil keeps the
    /// menu bar's own colour through a template image.
    public var tintHex: String?
    /// One column per tracked provider selected for the menu bar, in the
    /// saved provider order, capped by `StatusIconRenderer.maxMeters`.
    public var meters: [StatusMeter]
    /// Providers past the cap: drawn as "+2".
    public var overflow: Int
    public var dot: StatusDotState
    /// The `agents` style: one dot per live session, in the panel's order,
    /// capped by `StatusIconRenderer.maxSessionDots`.
    public var sessions: [SessionDot]
    /// 0…1 breathing phase for the moving dots; steady dots ignore it.
    public var phase: Double
    /// Draw each dot state as its own shape (ring, circle, bullseye, square,
    /// tick) so no state depends on colour or on motion to be told apart:
    /// for Reduce Motion and Differentiate Without Color.
    public var shapes: Bool
    /// The meters in the width of the mark, for a bar with no room for the
    /// full strip.
    public var narrow = false

    public init(style: StatusIconStyle, tintHex: String? = nil,
                markCap: MarkCap = .neutral, markBarVisible: Bool = true,
                meters: [StatusMeter] = [], overflow: Int = 0, dot: StatusDotState = .idle,
                sessions: [SessionDot] = [], phase: Double = 0, shapes: Bool = false) {
        self.shapes = shapes
        self.style = style
        self.markCap = markCap
        self.markBarVisible = markBarVisible
        self.tintHex = tintHex
        self.meters = meters
        self.overflow = max(0, overflow)
        self.dot = dot
        self.sessions = sessions
        self.phase = max(0, min(1, phase))
    }

    /// Fractions are bucketed to 2 % so a slowly moving window does not
    /// rebuild the image every state message; the breathing phase to a
    /// quarter, so 2 Hz costs three cached images rather than a stream.
    public var cacheKey: StatusIconSpec {
        var key = self
        key.meters = meters.map { meter in
            var bucketed = meter
            bucketed.fraction = meter.fraction.map { ($0 * 50).rounded() / 50 }
            return bucketed
        }
        let animating = (style.isMeters && dot.animates)
            || (style == .agents && sessions.contains { $0.state.breathes && !$0.dimmed })
        key.phase = animating ? (phase * 4).rounded() / 4 : 0
        // Session ids route actions and tooltips outside the image. A
        // swapped session with the same dot can keep the same pixels.
        key.sessions = sessions.map {
            SessionDot(id: "", state: $0.state, accentHex: $0.accentHex, dimmed: $0.dimmed)
        }
        return key
    }

    /// The worst warning any meter is in; `.none` when every window is calm.
    public var meterWarning: Warning {
        if meters.contains(where: { $0.warning == .red }) { return .red }
        if meters.contains(where: { $0.warning == .amber }) { return .amber }
        return .none
    }

    public enum Warning: Sendable { case none, amber, red }
}

/// Draws and caches the 17-point Mark and the variable-width strips.
public final class StatusIconRenderer: @unchecked Sendable {
    public static let shared = StatusIconRenderer()
    public static let size = NSSize(width: 18, height: 18)
    public static let markSize = NSSize(width: 17, height: 18)

    // The meter strip, in points. The menu bar is 22 pt tall on every Mac
    // this app runs on, so the strip is drawn at that height and centred.
    //
    // Width is the scarce thing, not height: on a notched MacBook with a
    // busy menu bar, an item much past 80 pt is given no slot at all and
    // macOS hides it behind the "«" — measured on the owner's Mac, where a
    // glyph-and-bar cell per provider (115 pt for three) never appeared.
    // So a provider costs one 3.5 pt column: six of them, the dot and the
    // insets come to about 48 pt, narrower than the clock.
    public static let barHeight: CGFloat = 22
    /// Providers past this many become "+n".
    public static let maxMeters = 6
    /// Sessions past this many are counted in "+n".
    public static let maxSessionDots = 6
    static let edgeInset: CGFloat = 2
    static let dotDiameter: CGFloat = 5
    static let dotGap: CGFloat = 6
    static let glyphBox: CGFloat = 11
    /// The `agents` strip: the mark in a 14 pt box, then 6 pt session dots
    /// 3 pt apart.
    static let agentsMark: CGFloat = 14
    static let agentsGap: CGFloat = 4
    static let sessionDot: CGFloat = 6
    static let sessionDotGap: CGFloat = 3
    /// One provider's column: a track with the used fraction filled from
    /// the bottom.
    static let meterBarWidth: CGFloat = 3.5
    static let meterBarHeight: CGFloat = 12
    static let meterBarGap: CGFloat = 2.5
    static let minimumFill: CGFloat = 1.5
    static let unknownMarkHeight: CGFloat = 1.5
    static let staleAlpha: CGFloat = 0.45
    static let cellGap: CGFloat = 4

    static var overflowFont: NSFont { .systemFont(ofSize: 9.5, weight: .semibold) }

    private var cache: [StatusIconSpec: NSImage] = [:]
    private let lock = NSLock()

    public init() {}

    public var cachedCount: Int {
        lock.lock(); defer { lock.unlock() }
        return cache.count
    }

    public static func size(for spec: StatusIconSpec) -> NSSize {
        if spec.style == .agents {
            // No sessions: the mark alone, square like the glyph styles.
            guard !spec.sessions.isEmpty else { return size }
            let over = spec.sessions.count > maxSessionDots
            let shown = min(maxSessionDots, spec.sessions.count)
            var width = edgeInset + agentsMark + agentsGap
                + CGFloat(shown) * sessionDot + CGFloat(max(0, shown - 1)) * sessionDotGap
            if over { width += agentsGap + overflowWidth(spec.sessions.count - shown) }
            return NSSize(width: (width + edgeInset).rounded(.up), height: barHeight)
        }
        guard spec.style.isMeters else { return markSize }
        if spec.narrow, !spec.meters.isEmpty { return NSSize(width: markSize.width, height: barHeight) }
        var width = edgeInset + dotDiameter + dotGap
        if spec.meters.isEmpty {
            width += glyphBox                                  // the bare mark, so the item is never a gap
        } else {
            width += CGFloat(spec.meters.count) * meterBarWidth + CGFloat(spec.meters.count - 1) * meterBarGap
        }
        if spec.overflow > 0 { width += cellGap + overflowWidth(spec.overflow) }
        return NSSize(width: (width + edgeInset).rounded(.up), height: barHeight)
    }

    static func overflowWidth(_ overflow: Int) -> CGFloat {
        ("+\(overflow)" as NSString).size(withAttributes: [.font: overflowFont]).width.rounded(.up)
    }

    /// The same `NSImage` instance for the same spec (the status item can
    /// compare identity to skip a redraw).
    public func image(for spec: StatusIconSpec) -> NSImage {
        let key = spec.cacheKey
        lock.lock()
        if let hit = cache[key] { lock.unlock(); return hit }
        lock.unlock()
        let image = Self.draw(key)
        lock.lock()
        cache[key] = image
        if cache.count > 64 { cache.removeAll() ; cache[key] = image }
        lock.unlock()
        return image
    }

    static func draw(_ spec: StatusIconSpec) -> NSImage {
        switch spec.style {
        case .agents: return drawAgents(spec)
        case .meters: return drawMeters(spec)
        case .mark, .markNumbers:
            let cap = spec.markCap.color
            let image = NSImage(size: markSize, flipped: false) { rect in
                let ink: NSColor = cap == nil ? .black : .labelColor
                drawMark(cap: cap ?? ink, bar: spec.markBarVisible ? ink : .clear,
                         center: NSPoint(x: rect.midX, y: rect.midY), scale: 1)
                return true
            }
            image.isTemplate = cap == nil
            image.accessibilityDescription = accessibilityLabel(spec)
            return image
        }
    }

    /// Used by the status button's opacity animation and by render proofs.
    public static func markBar(ink: NSColor) -> NSImage {
        NSImage(size: markSize, flipped: false) { rect in
            drawMark(cap: .clear, bar: ink, center: NSPoint(x: rect.midX, y: rect.midY), scale: 1)
            return true
        }
    }

    // MARK: Meters

    /// The at-a-glance strip: a state dot, then one column per provider —
    /// its primary window filled from the bottom, amber from 80 % and red
    /// from 95 %, with "+n" for the providers past the cap.
    ///
    /// The strip is a template image while every window is calm and the
    /// dot is quiet, so it takes the menu bar's own colour; a warning or a
    /// live state dot needs its own colours, and then the neutral parts
    /// are drawn in `labelColor`, which the drawing handler re-resolves
    /// for the current appearance.
    static func drawMeters(_ spec: StatusIconSpec) -> NSImage {
        let warning = spec.meterWarning
        let dotColor = dotColor(spec)
        // A configured provider colour is the reason the column exists, so
        // it shows even while everything is calm -- which costs the strip
        // its template colouring, the same trade a warning makes.
        let coloured = spec.meters.contains { $0.accentHex != nil && !$0.stale }
        let template = warning == .none && dotColor == nil && !coloured
        let imageSize = Self.size(for: spec)
        let image = NSImage(size: imageSize, flipped: false) { _ in
            let ink: NSColor = template ? .black : .labelColor
            if spec.narrow, !spec.meters.isEmpty {
                drawNarrowMeters(spec, dotColor: dotColor, ink: ink, template: template, width: imageSize.width)
                return true
            }
            let midY = imageSize.height / 2
            var x = edgeInset
            let dot = NSRect(x: x, y: midY - dotDiameter / 2, width: dotDiameter, height: dotDiameter)
            drawDot(spec, rect: dot, color: dotColor, ink: ink)
            x += dotDiameter + dotGap
            if spec.meters.isEmpty {
                // Nothing to meter yet: keep the mark so the item is never blank.
                drawEmptyMeter(in: NSRect(x: x, y: midY - glyphBox / 2, width: glyphBox, height: glyphBox),
                          color: ink.withAlphaComponent(0.45))
                x += glyphBox
            }
            for (index, meter) in spec.meters.enumerated() {
                if index > 0 { x += meterBarGap }
                let bar = NSRect(x: x, y: midY - meterBarHeight / 2, width: meterBarWidth, height: meterBarHeight)
                drawMeter(meter, in: bar, ink: ink, template: template)
                x += meterBarWidth
            }
            if spec.overflow > 0 {
                x += cellGap
                let text = "+\(spec.overflow)" as NSString
                let attributes: [NSAttributedString.Key: Any] = [.font: overflowFont, .foregroundColor: ink.withAlphaComponent(0.55)]
                let height = text.size(withAttributes: attributes).height
                text.draw(at: NSPoint(x: x, y: midY - height / 2), withAttributes: attributes)
            }
            return true
        }
        image.isTemplate = template
        image.accessibilityDescription = accessibilityLabel(spec)
        return image
    }

    /// The same columns, slimmer and closer, with the state dot above them
    /// instead of beside them. The "+n" is left to the tooltip.
    private static func drawNarrowMeters(_ spec: StatusIconSpec, dotColor: NSColor?, ink: NSColor,
                                         template: Bool, width: CGFloat) {
        let count = CGFloat(spec.meters.count)
        let gap: CGFloat = count > 4 ? 1 : 1.5
        // Whole pixels on a 2x display.
        let fitted = ((width - 2 - (count - 1) * gap) / count * 2).rounded(.down) / 2
        let bar = min(3, fitted)
        var x = ((width - count * bar - (count - 1) * gap)).rounded(.down) / 2
        drawDot(spec, rect: NSRect(x: (width - 4) / 2, y: 16.5, width: 4, height: 4), color: dotColor, ink: ink)
        for meter in spec.meters {
            drawMeter(meter, in: NSRect(x: x, y: 3, width: bar, height: meterBarHeight), ink: ink, template: template)
            x += bar + gap
        }
    }

    /// The dot's own colour, or nil while it is quiet (then the strip can
    /// stay a template image and follow the menu bar).
    static func dotColor(_ spec: StatusIconSpec) -> NSColor? {
        switch spec.dot {
        case .idle: return nil
        case .working: return spec.tintHex.flatMap(NSColor.init(hex:)) ?? .systemTeal
        case .ask: return .systemOrange
        case .error: return .systemRed
        case .done: return .systemGreen
        }
    }

    /// Working breathes between a third and full opacity; an ask pulses the
    /// same way with a halo; done and idle hold still.
    static func drawDot(_ spec: StatusIconSpec, rect: NSRect, color: NSColor?, ink: NSColor) {
        let breath = 0.5 - 0.5 * cos(spec.phase * 2 * .pi)      // 0 → 1 → 0
        if spec.shapes {
            drawShapedDot(spec.dot, rect: rect, color: color, ink: ink, breath: breath, phase: spec.phase)
            return
        }
        switch spec.dot {
        case .idle:
            ink.withAlphaComponent(0.28).setFill()
            NSBezierPath(ovalIn: rect).fill()
        case .working:
            let alpha = 0.35 + 0.65 * breath
            (color ?? ink).withAlphaComponent(alpha).setFill()
            NSBezierPath(ovalIn: rect).fill()
        case .ask:
            let halo = rect.insetBy(dx: -1.6 * breath, dy: -1.6 * breath)
            (color ?? ink).withAlphaComponent(0.30 * (1 - breath)).setFill()
            NSBezierPath(ovalIn: halo).fill()
            (color ?? ink).setFill()
            NSBezierPath(ovalIn: rect).fill()
        case .error:
            // A known failure stays visible without replaying an alarm.
            (color ?? ink).setFill()
            NSBezierPath(ovalIn: rect).fill()
        case .done:
            (color ?? ink).setFill()
            NSBezierPath(ovalIn: rect).fill()
        }
    }

    /// A dot told apart by its outline alone: idle a thin ring, working a
    /// solid circle, an ask a ring with a centre (a target), a failure a
    /// square, done a tick. Colour and breathing still ride on top, but
    /// nothing needs them.
    static func drawShapedDot(_ state: StatusDotState, rect: NSRect, color: NSColor?, ink: NSColor,
                              breath: Double, phase: Double, alpha: CGFloat = 1) {
        let fill = color ?? ink
        switch state {
        case .idle:
            ink.withAlphaComponent(0.55 * alpha).setStroke()
            let ring = NSBezierPath(ovalIn: rect.insetBy(dx: 0.7, dy: 0.7))
            ring.lineWidth = 1.2
            ring.stroke()
        case .working:
            fill.withAlphaComponent((0.35 + 0.65 * breath) * alpha).setFill()
            NSBezierPath(ovalIn: rect).fill()
        case .ask:
            fill.withAlphaComponent(alpha).setStroke()
            let ring = NSBezierPath(ovalIn: rect.insetBy(dx: 0.7, dy: 0.7))
            ring.lineWidth = 1.4
            ring.stroke()
            fill.withAlphaComponent(alpha).setFill()
            NSBezierPath(ovalIn: rect.insetBy(dx: rect.width * 0.3, dy: rect.height * 0.3)).fill()
        case .error:
            fill.withAlphaComponent(alpha).setFill()
            NSBezierPath(rect: rect.insetBy(dx: 0.5, dy: 0.5)).fill()
        case .done:
            fill.withAlphaComponent(alpha).setStroke()
            let tick = NSBezierPath()
            tick.lineWidth = 1.8
            tick.lineCapStyle = .round
            tick.lineJoinStyle = .round
            tick.move(to: NSPoint(x: rect.minX + rect.width * 0.1, y: rect.minY + rect.height * 0.5))
            tick.line(to: NSPoint(x: rect.minX + rect.width * 0.4, y: rect.minY + rect.height * 0.15))
            tick.line(to: NSPoint(x: rect.minX + rect.width * 0.95, y: rect.minY + rect.height * 0.9))
            tick.stroke()
        }
    }

    // MARK: Session dots

    /// The `agents` strip: the JR-Bar mark at the left, then one dot per
    /// live session in the panel's order — ask amber, error red, done
    /// green, working in the provider's accent, idle hollow — and "+n"
    /// past the cap. With no sessions it is the mark alone, tinted the way
    /// the glyph styles tint it.
    ///
    /// The image stays a template while every session is quiet (or there
    /// are none) so it follows the menu bar's own colour; any coloured dot
    /// — or a tint — makes it full colour, and the neutral parts are drawn
    /// in `labelColor`, which the drawing handler re-resolves for the
    /// current appearance.
    static func drawAgents(_ spec: StatusIconSpec) -> NSImage {
        let tint = spec.tintHex.flatMap(NSColor.init(hex:))
        let coloured = spec.sessions.contains { $0.state != .idle }
        let template = !coloured && tint == nil
        let imageSize = Self.size(for: spec)
        let image = NSImage(size: imageSize, flipped: false) { _ in
            let ink: NSColor = template ? .black : .labelColor
            let midY = imageSize.height / 2
            var x = edgeInset
            let markColor = tint ?? ink
            drawMark(cap: markColor.withAlphaComponent(0.38), bar: markColor,
                     center: NSPoint(x: x + agentsMark / 2, y: midY), scale: agentsMark / 18)
            x += agentsMark
            if !spec.sessions.isEmpty {
                x += agentsGap
                let over = spec.sessions.count > maxSessionDots
                let shown = min(maxSessionDots, spec.sessions.count)
                for session in spec.sessions.prefix(shown) {
                    let rect = NSRect(x: x, y: midY - sessionDot / 2, width: sessionDot, height: sessionDot)
                    drawSessionDot(session, phase: spec.phase, rect: rect, ink: ink, shapes: spec.shapes)
                    x += sessionDot + sessionDotGap
                }
                if over {
                    x += agentsGap - sessionDotGap
                    let text = "+\(spec.sessions.count - shown)" as NSString
                    let attributes: [NSAttributedString.Key: Any] = [.font: overflowFont, .foregroundColor: ink.withAlphaComponent(0.55)]
                    let height = text.size(withAttributes: attributes).height
                    text.draw(at: NSPoint(x: x, y: midY - height / 2), withAttributes: attributes)
                }
            }
            return true
        }
        image.isTemplate = template
        image.accessibilityDescription = accessibilityLabel(spec)
        return image
    }

    /// One session's dot, drawn by the same routine as the meters' state
    /// dot: asks and failures breathe with the strip's phase, everything
    /// else holds still (a working dot is steady — the accent, not the
    /// motion, is what says it is running).
    static func drawSessionDot(_ session: SessionDot, phase: Double, rect: NSRect, ink: NSColor,
                               shapes: Bool = false) {
        let color: NSColor?
        switch session.state {
        case .idle: color = nil
        case .working: color = session.accentHex.flatMap(NSColor.init(hex:)) ?? .systemTeal
        case .ask: color = .systemOrange
        case .error: color = .systemRed
        case .done: color = .systemGreen
        }
        if session.dimmed {
            if shapes {
                drawShapedDot(session.state, rect: rect, color: color, ink: ink, breath: 1, phase: 0, alpha: 0.38)
                return
            }
            // Snoozed: the state colour at a murmur, no halo, no clock.
            (color ?? ink).withAlphaComponent(0.38).setFill()
            NSBezierPath(ovalIn: rect).fill()
            return
        }
        let phase = session.state.breathes ? phase : 0.5
        drawDot(StatusIconSpec(style: .agents, dot: session.state, phase: phase, shapes: shapes),
                rect: rect, color: color, ink: ink)
    }

    static func meterColor(_ meter: StatusMeter, ink: NSColor, template: Bool) -> NSColor {
        // A stale figure is drawn faint in the strip's own ink: not the
        // accent, and not a warning colour, since it is not what the
        // window holds now.
        if meter.stale { return ink.withAlphaComponent(staleAlpha) }
        switch meter.warning {
        case .red: return template ? ink : .systemRed
        case .amber: return template ? ink : .systemOrange
        case .none:
            // The configured accent wins over the neutral fill; a warning
            // wins over the accent, because a near-full window outranks a
            // brand colour.
            if !template, let accent = meter.accentHex.flatMap({ NSColor(hex: $0) }) {
                return accent
            }
            return ink.withAlphaComponent(template ? 1 : 0.85)
        }
    }

    /// One provider's column: a faint full-height track with the used
    /// fraction filled from the bottom. A provider that has barely started
    /// still shows a sliver, so an empty column always means "nothing
    /// reported" rather than "nothing used". A stale figure fills the
    /// same continuous column, only faint.
    static func drawMeter(_ meter: StatusMeter, in rect: NSRect, ink: NSColor, template: Bool) {
        let radius = rect.width / 2
        let track = NSBezierPath(roundedRect: rect, xRadius: radius, yRadius: radius)
        ink.withAlphaComponent(0.22).setFill()
        track.fill()
        guard let fraction = meter.fraction else {
            // No reading: a bar across the middle of the track. An empty
            // column would read as a window that is barely touched, which
            // is exactly the thing nobody knows.
            let bar = NSRect(x: rect.minX, y: rect.midY - unknownMarkHeight / 2,
                             width: rect.width, height: unknownMarkHeight)
            ink.withAlphaComponent(0.75).setFill()
            NSBezierPath(rect: bar).fill()
            return
        }
        guard fraction > 0.001 else { return }
        // The fill is the track's own shape cut off at the level, not a
        // capsule of its own. A capsule cannot be shorter than it is wide,
        // so every figure under 29 % used to draw the same 3.5 pt blob and
        // 1 % was indistinguishable from 36 % on the real menu bar.
        let height = max(minimumFill, rect.height * CGFloat(fraction))
        NSGraphicsContext.saveGraphicsState()
        track.addClip()
        meterColor(meter, ink: ink, template: template).setFill()
        NSRect(x: rect.minX, y: rect.minY, width: rect.width, height: height).fill()
        NSGraphicsContext.restoreGraphicsState()
    }

    static func drawEmptyMeter(in box: NSRect, color: NSColor) {
        let configuration = NSImage.SymbolConfiguration(pointSize: box.height * 0.82, weight: .semibold)
        guard let symbol = NSImage(systemSymbolName: "chart.bar.fill", accessibilityDescription: nil)?
            .withSymbolConfiguration(configuration) else { return }
        let scale = min(box.width / max(symbol.size.width, 1), box.height / max(symbol.size.height, 1), 1)
        let size = NSSize(width: symbol.size.width * scale, height: symbol.size.height * scale)
        let rect = NSRect(x: box.midX - size.width / 2, y: box.midY - size.height / 2,
                          width: size.width, height: size.height)
        symbol.draw(in: rect)
        color.setFill()
        rect.fill(using: .sourceAtop)
    }

    /// "Working · Claude 82%, Codex 41% · 2 more" — what VoiceOver reads
    /// and what the button's tooltip says.
    public static func accessibilityLabel(_ spec: StatusIconSpec, markStatus: String? = nil) -> String {
        if let markStatus { return "JR-Bar. " + markStatus }
        if spec.style == .agents {
            var parts: [String] = ["JR-Bar"]
            let words: [(StatusDotState, String, String)] = [
                (.ask, "needs you", "need you"),
                (.error, "failed", "failed"),
                (.working, "working", "working"),
                (.done, "finished", "finished"),
                (.idle, "idle", "idle"),
            ]
            for (state, one, many) in words {
                let count = spec.sessions.filter { $0.state == state && !$0.dimmed }.count
                guard count > 0 else { continue }
                parts.append(count == 1 ? "1 \(one)" : "\(count) \(many)")
            }
            // A dimmed dot is a snoozed session: still listed, but not
            // read as "needs you" while its mailbox is muted.
            let snoozed = spec.sessions.filter(\.dimmed).count
            if snoozed > 0 { parts.append(snoozed == 1 ? "1 snoozed" : "\(snoozed) snoozed") }
            return parts.joined(separator: " · ")
        }
        guard spec.style.isMeters else { return "JR-Bar" }
        var parts: [String] = ["JR-Bar"]
        switch spec.dot {
        case .idle: break
        case .working: parts.append("working")
        case .ask: parts.append("needs you")
        case .error: parts.append("failed")
        case .done: parts.append("finished")
        }
        if !spec.meters.isEmpty { parts.append(spec.meters.map(\.readout).joined(separator: ", ")) }
        if spec.overflow > 0 { parts.append("\(spec.overflow) more") }
        return parts.joined(separator: " · ")
    }

    /// The status item's tooltip: what state the app is in and what the
    /// counts are, then what the dot means, then every provider's figure.
    /// `headline` is the caller's "JR-Bar · Needs input · 1 working · 1
    /// needs you"; the meters and the dot's line come from the spec. For
    /// the `agents` style the caller passes `sessionLines` — one per live
    /// session ("docs-sweep · waiting on you 2h 31m · Codex"), capped at
    /// the strip's own six.
    public static func tooltip(_ spec: StatusIconSpec, headline: String, sessionLines: [String] = []) -> String {
        if spec.style == .agents {
            return ([headline] + sessionLines.prefix(maxSessionDots)).joined(separator: "\n")
        }
        guard spec.style.isMeters else { return headline }
        var lines = [headline, spec.dot.meaning]
        if !spec.meters.isEmpty {
            var readout = spec.meters.map(\.readout).joined(separator: " · ")
            if spec.overflow > 0 { readout += " · \(spec.overflow) more" }
            lines.append(readout)
        } else if spec.overflow > 0 {
            lines.append("\(spec.overflow) more")
        }
        return lines.joined(separator: "\n")
    }

    static func drawMark(cap capColor: NSColor, bar barColor: NSColor, center: NSPoint, scale: CGFloat) {
        let transform = NSAffineTransform()
        transform.translateX(by: center.x, yBy: center.y)
        transform.scale(by: scale)
        transform.translateX(by: -9, yBy: -9)
        transform.concat()
        defer { transform.invert(); transform.concat() }
        capColor.setFill()
        let cap = NSBezierPath()
        cap.move(to: NSPoint(x: 4.5, y: 15.5))
        cap.line(to: NSPoint(x: 13.5, y: 15.5))
        cap.line(to: NSPoint(x: 13.5, y: 12.2))
        cap.curve(to: NSPoint(x: 11.7, y: 10.4), controlPoint1: NSPoint(x: 13.5, y: 11.2), controlPoint2: NSPoint(x: 12.7, y: 10.4))
        cap.line(to: NSPoint(x: 6.3, y: 10.4))
        cap.curve(to: NSPoint(x: 4.5, y: 12.2), controlPoint1: NSPoint(x: 5.3, y: 10.4), controlPoint2: NSPoint(x: 4.5, y: 11.2))
        cap.close()
        cap.fill()
        barColor.setFill()
        NSBezierPath(roundedRect: NSRect(x: 2.5, y: 5.6, width: 13, height: 3.6), xRadius: 1.8, yRadius: 1.8).fill()
    }
}

extension NSColor {
    /// `#RRGGBB` (the `#` optional, surrounding whitespace ignored) as an
    /// sRGB colour; nil for anything else. The one parser the app, the
    /// settings pages and the status icon share.
    public convenience init?(hex: String) {
        var text = hex.trimmingCharacters(in: .whitespacesAndNewlines)
        if text.hasPrefix("#") { text.removeFirst() }
        guard text.count == 6, let value = UInt32(text, radix: 16) else { return nil }
        self.init(srgbRed: CGFloat((value >> 16) & 0xFF) / 255.0, green: CGFloat((value >> 8) & 0xFF) / 255.0,
                  blue: CGFloat(value & 0xFF) / 255.0, alpha: 1)
    }

    public var statusHex: String {
        guard let rgb = usingColorSpace(.sRGB) else { return "#000000" }
        return String(format: "#%02X%02X%02X", Int((rgb.redComponent * 255).rounded()), Int((rgb.greenComponent * 255).rounded()), Int((rgb.blueComponent * 255).rounded()))
    }
}
