import JRBarCore
import SwiftUI

/// What each holiday wears on each surface: what hangs on its garland,
/// its centrepiece, its props on the tank's sand, the particles that
/// drift through the water, and the small accent in Settings. Drawn with
/// `SeasonArt`; every drawing takes the occasion, so Hanukkah lights the
/// night's candles and Kwanzaa the day's.
enum SeasonLook {
    typealias Context = GraphicsContext

    // MARK: Garland

    static func string(_ holiday: SeasonalHoliday) -> Color {
        switch holiday {
        case .christmas, .stPatricks, .earthDay: return SeasonArt.paint(0.2, 0.36, 0.22)
        case .halloween: return SeasonArt.paint(0.3, 0.22, 0.36)
        case .lunarNewYear, .ramadanEid, .newYear, .hanukkah: return SeasonArt.gold.mix(with: .black, by: 0.15)
        default: return Color(white: 0.82)
        }
    }

    /// How many pieces hang on a garland `width` points long: always odd, so
    /// one hangs in the middle.
    static func count(for width: Double, holiday: SeasonalHoliday) -> Int {
        let pitch: Double
        switch holiday {
        case .lunarNewYear, .ramadanEid: pitch = 24
        case .christmas, .pride: pitch = 16
        default: pitch = 18
        }
        return max(3, Int((width / pitch).rounded())) | 1
    }

    /// One thing on the string: a piece, the set's own piece in the middle,
    /// or a fairy light between two of them.
    struct Hanging: Equatable {
        enum Role: Equatable { case piece, hero, light }
        var role: Role
        /// How many pieces from the middle, so both halves match.
        var slot: Int
        /// -1 on the left half, 1 on the right.
        var side: Double
        var top: CGPoint
    }

    /// How a piece moves as the Screen Bar's light passes it.
    enum Motion: Equatable {
        /// Hung from a point: it swings.
        case swing
        /// Sewn along its top edge: the free end sways.
        case sway
        /// A bat's wings.
        case flap
        /// A heart, a star: it swells with the light.
        case beat
        /// A snowflake: it turns.
        case turn
    }

    static func motion(_ holiday: SeasonalHoliday, _ piece: Hanging) -> Motion {
        if piece.role == .hero {
            switch holiday {
            case .christmas, .valentines, .hanukkah, .stPatricks, .independenceDay, .pride, .groundhogDay: return .beat
            default: return .swing
            }
        }
        switch holiday {
        case .halloween: return isBat(piece.slot) ? .flap : .swing
        case .diaDeMuertos, .kwanzaa: return .sway
        case .birthday, .stPatricks, .hanukkah: return piece.slot.isMultiple(of: 2) ? .sway : .swing
        case .independenceDay, .newYear: return piece.slot.isMultiple(of: 2) ? .sway : .beat
        case .groundhogDay: return piece.slot.isMultiple(of: 2) ? .swing : .turn
        case .valentines: return .beat
        default: return .swing
        }
    }

    private static func isBat(_ slot: Int) -> Bool { slot % 3 == 2 }

    /// The piece in the middle, `s` tall from the string down.
    static func hero(_ c: inout Context, _ occasion: SeasonalOccasion, top: CGPoint, size s: Double, lit: Double) {
        let p = CGPoint(x: top.x, y: top.y + s * 0.56)
        func halo(_ color: Color, _ strength: Double = 0.42) {
            SeasonArt.glow(&c, at: p, radius: s * 0.8, color: color, strength: strength * lit)
        }
        hangString(&c, from: top, length: s * 0.2)
        switch occasion.holiday {
        case .halloween:
            SeasonArt.pumpkin(&c, at: CGPoint(x: p.x, y: p.y + s * 0.04), size: s * 0.74, carved: true, glow: lit)
        case .diaDeMuertos:
            SeasonArt.sugarSkull(&c, at: CGPoint(x: p.x, y: p.y + s * 0.04), size: s * 0.92)
        case .thanksgiving:
            SeasonArt.pumpkin(&c, at: CGPoint(x: p.x, y: p.y + s * 0.04), size: s * 0.7)
        case .hanukkah:
            halo(SeasonArt.hanukkahBlue, 0.6)
            SeasonArt.hexagram(&c, at: p, size: s * 0.86, color: SeasonArt.paint(0.98, 0.82, 0.42))
        case .christmas:
            halo(SeasonArt.gold, 0.55)
            SeasonArt.star(&c, at: p, size: s * 0.94, color: SeasonArt.gold)
        case .kwanzaa:
            SeasonArt.kinara(&c, at: CGPoint(x: p.x, y: p.y + s * 0.02), size: s * 0.9, days: occasion.day)
        case .newYear:
            halo(SeasonArt.gold, 0.4)
            SeasonArt.midnightClock(&c, at: p, size: s * 0.84)
        case .lunarNewYear:
            SeasonArt.redLantern(&c, top: CGPoint(x: top.x, y: top.y + s * 0.02), size: s, glowing: 0.9 * lit)
        case .ramadanEid:
            halo(SeasonArt.gold, 0.4)
            SeasonArt.crescent(&c, at: CGPoint(x: p.x, y: p.y), size: s * 0.8)
            SeasonArt.star(&c, at: CGPoint(x: p.x + s * 0.17, y: p.y - s * 0.03), size: s * 0.36, color: SeasonArt.gold)
        case .valentines:
            halo(SeasonArt.paint(1, 0.35, 0.5), 0.45)
            SeasonArt.heart(&c, at: p, size: s * 0.82, color: SeasonArt.paint(0.95, 0.2, 0.38))
        case .stPatricks:
            halo(SeasonArt.paint(0.35, 0.9, 0.45), 0.35)
            SeasonArt.shamrock(&c, at: CGPoint(x: p.x, y: p.y - s * 0.04), size: s * 0.98, leaves: 4)
        case .easter:
            SeasonArt.egg(&c, at: p, size: s * 0.88, color: SeasonArt.paint(1, 0.86, 0.5),
                          band: SeasonArt.paint(0.9, 0.42, 0.58))
        case .earthDay:
            SeasonArt.globe(&c, at: CGPoint(x: p.x, y: p.y + s * 0.02), size: s * 0.92)
        case .pride:
            halo(.white, 0.3)
            SeasonArt.rainbowHeart(&c, at: p, size: s * 0.86)
        case .independenceDay:
            halo(.white, 0.3)
            SeasonArt.starBadge(&c, at: p, size: s * 0.88)
        case .groundhogDay:
            SeasonArt.sun(&c, at: p, size: s * 0.92)
        case .birthday:
            SeasonArt.cake(&c, at: CGPoint(x: p.x, y: p.y + s * 0.06), size: s * 0.82, candles: 3)
        }
    }

    /// A fairy light on the string: a warm bead, and its glow while lit.
    private static func fairyLight(_ c: inout Context, at p: CGPoint, size s: Double, lit: Double) {
        let warm = SeasonArt.paint(1, 0.86, 0.58)
        let at = CGPoint(x: p.x, y: p.y + s * 0.1)
        SeasonArt.glow(&c, at: at, radius: s * 0.42, color: warm, strength: 0.7 * lit)
        let bead = CGRect(x: at.x - s * 0.085, y: at.y - s * 0.085, width: s * 0.17, height: s * 0.17)
        c.fill(Path(ellipseIn: bead), with: .color(warm.mix(with: .white, by: 0.45)))
    }

    /// Whatever hangs at `piece`, `size` points tall. `lit` is how much light
    /// its own lamp gives, 0 for one that is out.
    static func draw(_ c: inout Context, _ occasion: SeasonalOccasion, _ piece: Hanging, size: Double, lit: Double = 1) {
        switch piece.role {
        case .hero: hero(&c, occasion, top: piece.top, size: size * heroScale, lit: lit)
        case .light: fairyLight(&c, at: piece.top, size: size, lit: lit)
        case .piece: garlandPiece(&c, occasion, piece, size: size, lit: lit)
        }
    }

    static let heroScale = 1.26

    private static func garlandPiece(_ c: inout Context, _ occasion: SeasonalOccasion, _ piece: Hanging,
                                     size s: Double, lit: Double) {
        let i = piece.slot, top = piece.top, side = piece.side
        let p = CGPoint(x: top.x, y: top.y + s * 0.5)
        func pick(_ colors: [Color]) -> Color { colors[(i - 1) % colors.count] }
        switch occasion.holiday {
        case .halloween:
            if isBat(i) {
                SeasonArt.bat(&c, at: CGPoint(x: p.x, y: p.y + s * 0.02), size: s * 0.72)
            } else {
                hangString(&c, from: top, length: s * 0.2)
                SeasonArt.pumpkin(&c, at: CGPoint(x: p.x, y: p.y + s * 0.12), size: s * 0.7, carved: true, glow: 0.6 * lit)
            }
        case .diaDeMuertos:
            let colors = [SeasonArt.paint(0.95, 0.3, 0.6), SeasonArt.paint(1, 0.6, 0.12),
                          SeasonArt.paint(0.98, 0.84, 0.2), SeasonArt.paint(0.3, 0.78, 0.5),
                          SeasonArt.paint(0.25, 0.6, 0.95), SeasonArt.paint(0.62, 0.38, 0.9)]
            SeasonArt.papelPicado(&c, top: top, w: s * 0.98, h: s * 1.02, color: pick(colors))
        case .thanksgiving:
            let colors = [SeasonArt.paint(0.86, 0.3, 0.12), SeasonArt.paint(0.95, 0.6, 0.14),
                          SeasonArt.paint(0.74, 0.4, 0.16), SeasonArt.paint(0.9, 0.75, 0.25)]
            hangString(&c, from: top, length: s * 0.14)
            if i % 3 == 0 {
                SeasonArt.acorn(&c, at: CGPoint(x: p.x, y: p.y + s * 0.1), size: s * 0.78)
            } else {
                SeasonArt.leaf(&c, at: CGPoint(x: p.x, y: p.y + s * 0.08), size: s * 0.95, angle: .pi + 0.3 * side,
                               color: pick(colors))
            }
        case .hanukkah:
            if i.isMultiple(of: 2) {
                let blue = i % 4 == 2
                pennant(&c, top: top, s: s, color: blue ? SeasonArt.hanukkahBlue : SeasonArt.paint(0.92, 0.95, 1))
                SeasonArt.hexagram(&c, at: CGPoint(x: top.x, y: top.y + s * 0.33), size: s * 0.36,
                                   color: blue ? .white : SeasonArt.hanukkahBlue)
            } else {
                hangString(&c, from: top, length: s * 0.15)
                SeasonArt.dreidel(&c, at: CGPoint(x: p.x, y: p.y + s * 0.12), size: s * 0.84, tilt: 0.2 * side)
            }
        case .christmas:
            if i.isMultiple(of: 2) {
                let drop = s * 0.12
                hangString(&c, from: top, length: drop)
                let color = i % 4 == 2 ? SeasonArt.paint(0.93, 0.16, 0.22) : SeasonArt.gold
                SeasonArt.bauble(&c, top: CGPoint(x: top.x, y: top.y + drop), size: s * 0.86, color: color)
            } else {
                let colors = [SeasonArt.paint(1, 0.3, 0.28), SeasonArt.paint(0.25, 0.86, 0.42),
                              SeasonArt.paint(1, 0.76, 0.28), SeasonArt.paint(0.32, 0.62, 1)]
                SeasonArt.bulb(&c, top: top, size: s * 0.98, color: colors[(i / 2) % colors.count], glowing: lit)
            }
        case .kwanzaa:
            let colors = [SeasonArt.paint(0.88, 0.16, 0.16), Color(white: 0.17), SeasonArt.paint(0.12, 0.62, 0.3)]
            pennant(&c, top: top, s: s, color: pick(colors), trim: SeasonArt.gold)
        case .newYear:
            if i.isMultiple(of: 2) {
                pennant(&c, top: top, s: s, color: i % 4 == 2 ? SeasonArt.gold : Color(white: 0.84))
                SeasonArt.star(&c, at: CGPoint(x: top.x, y: top.y + s * 0.33), size: s * 0.36,
                               color: i % 4 == 2 ? .white : SeasonArt.gold)
            } else {
                hangString(&c, from: top, length: s * 0.2)
                SeasonArt.mirrorBall(&c, at: CGPoint(x: p.x, y: p.y + s * 0.12), size: s * 0.72, lit: lit)
            }
        case .lunarNewYear:
            hangString(&c, from: top, length: s * 0.12)
            SeasonArt.redLantern(&c, top: CGPoint(x: top.x, y: top.y + s * 0.06), size: s * 0.92, glowing: 0.7 * lit)
        case .ramadanEid:
            if i.isMultiple(of: 2) {
                hangString(&c, from: top, length: s * 0.24)
                SeasonArt.crescent(&c, at: CGPoint(x: top.x, y: top.y + s * 0.52), size: s * 0.56)
                SeasonArt.star(&c, at: CGPoint(x: top.x + s * 0.12, y: top.y + s * 0.5), size: s * 0.24, color: SeasonArt.gold)
            } else {
                hangString(&c, from: top, length: s * 0.14)
                SeasonArt.fanous(&c, top: CGPoint(x: top.x, y: top.y + s * 0.12), size: s * 1.08, glowing: 0.8 * lit)
            }
        case .valentines:
            let colors = [SeasonArt.paint(1, 0.55, 0.7), SeasonArt.paint(0.95, 0.25, 0.4),
                          SeasonArt.paint(0.98, 0.76, 0.82)]
            hangString(&c, from: top, length: s * 0.2)
            SeasonArt.heart(&c, at: CGPoint(x: p.x, y: p.y + s * 0.06), size: s * (i.isMultiple(of: 2) ? 0.7 : 0.58), color: pick(colors))
        case .stPatricks:
            if i.isMultiple(of: 2) {
                pennant(&c, top: top, s: s * 0.94, color: i % 4 == 2 ? SeasonArt.gold : SeasonArt.paint(0.2, 0.62, 0.32))
            } else {
                SeasonArt.shamrock(&c, at: CGPoint(x: p.x, y: p.y - s * 0.02), size: s * 0.86, angle: 0.2 * side)
            }
        case .easter:
            let pastels = [SeasonArt.paint(0.98, 0.72, 0.78), SeasonArt.paint(0.7, 0.86, 1),
                           SeasonArt.paint(0.75, 0.93, 0.72), SeasonArt.paint(0.86, 0.76, 0.98)]
            hangString(&c, from: top, length: s * 0.12)
            SeasonArt.egg(&c, at: CGPoint(x: p.x, y: p.y + s * 0.1), size: s * 0.8, color: pick(pastels),
                          band: pastels[(i + 1) % pastels.count].mix(with: .black, by: 0.2), tilt: 0.15 * side)
        case .earthDay:
            let green = SeasonArt.paint(0.36, 0.72, 0.32)
            if i % 3 == 2 {
                hangString(&c, from: top, length: s * 0.2)
                SeasonArt.marigold(&c, at: CGPoint(x: p.x, y: p.y), size: s * 0.66, hue: SeasonArt.paint(0.98, 0.85, 0.3))
            } else {
                SeasonArt.leaf(&c, at: CGPoint(x: p.x, y: p.y), size: s * 0.92, angle: .pi + 0.45 * side,
                               color: green.mix(with: i.isMultiple(of: 2) ? .white : .black, by: 0.08))
            }
        case .pride:
            // The six colours run once from each end to the middle.
            SeasonArt.bulb(&c, top: top, size: s, color: SeasonArt.rainbow[(i - 1) % SeasonArt.rainbow.count], glowing: lit)
        case .independenceDay:
            if i.isMultiple(of: 2) {
                pennant(&c, top: top, s: s, color: i % 4 == 2 ? SeasonArt.usRed : .white)
            } else {
                hangString(&c, from: top, length: s * 0.18)
                SeasonArt.star(&c, at: CGPoint(x: p.x, y: p.y + s * 0.08), size: s * 0.82, color: SeasonArt.paint(0.3, 0.46, 0.92))
            }
        case .groundhogDay:
            if i.isMultiple(of: 2) {
                hangString(&c, from: top, length: s * 0.2)
                SeasonArt.sun(&c, at: CGPoint(x: p.x, y: p.y + s * 0.1), size: s * 0.72)
            } else {
                hangString(&c, from: top, length: s * 0.14)
                SeasonArt.snowflake(&c, at: CGPoint(x: p.x, y: p.y + s * 0.06), size: s * 0.8)
            }
        case .birthday:
            let colors = [SeasonArt.paint(1, 0.46, 0.58), SeasonArt.paint(0.42, 0.72, 1), SeasonArt.paint(1, 0.8, 0.28),
                          SeasonArt.paint(0.55, 0.84, 0.42), SeasonArt.paint(0.76, 0.55, 1)]
            if i.isMultiple(of: 2) {
                pennant(&c, top: top, s: s, color: pick(colors), dots: true)
            } else {
                SeasonArt.balloon(&c, top: top, size: s, color: pick(colors))
            }
        }
    }

    private static func hangString(_ c: inout Context, from top: CGPoint, length: Double) {
        var line = Path()
        line.move(to: top)
        line.addLine(to: CGPoint(x: top.x, y: top.y + length))
        c.stroke(line, with: .color(Color(white: 0.75).opacity(0.7)), lineWidth: 0.5)
    }

    private static func pennant(_ c: inout Context, top: CGPoint, s: Double, color: Color, dots: Bool = false,
                                trim: Color? = nil) {
        let flag = SeasonArt.pennantPath(top: top, w: s * 0.82, h: s)
        let rect = CGRect(x: top.x - s * 0.41, y: top.y, width: s * 0.82, height: s)
        c.fill(flag, with: SeasonArt.fall(color, in: rect, light: 0.22, dark: 0.18))
        if let trim {
            c.stroke(flag, with: .color(trim.opacity(0.85)), lineWidth: max(0.4, s * 0.05))
        } else {
            SeasonArt.rim(&c, flag, color, width: 0.35)
        }
        guard dots else { return }
        var inside = c
        inside.clip(to: flag)
        for (dx, dy) in [(-0.16, 0.18), (0.14, 0.2), (0.0, 0.48)] {
            let r = s * 0.07
            inside.fill(Path(ellipseIn: CGRect(x: top.x + dx * s - r, y: top.y + dy * s - r, width: r * 2, height: r * 2)),
                        with: .color(.white.opacity(0.8)))
        }
    }

    /// Half the widest piece a set hangs, as a share of the piece's size:
    /// a bat's wings, a turned leaf, a sheet of papel picado, and a little
    /// more for its swing. The first and last pieces sit this far inside the
    /// string's ends.
    static func pieceHalfWidth(_ holiday: SeasonalHoliday) -> Double {
        switch holiday {
        case .halloween: return 0.7
        case .thanksgiving, .earthDay, .diaDeMuertos, .lunarNewYear: return 0.56
        case .christmas: return 0.38
        default: return 0.5
        }
    }

    /// The string under a strip and everything on it. The one layout for the
    /// still drawing and for the moving one.
    struct Garland: Equatable {
        var span: SeasonalGarlandSpan
        /// The string's height at its ends, and how far each loop sags.
        var y: Double
        var sag: Double
        /// How tall a piece is.
        var size: Double
        var hangings: [Hanging] = []

        private var loops: Int { span.length >= 128 ? 2 : 1 }

        /// `keepClear` is a stretch of the string that carries no pieces (the
        /// card's caption and centrepiece).
        init(_ holiday: SeasonalHoliday, span: SeasonalGarlandSpan, y: Double, sag: Double, size: Double,
             keepClear: ClosedRange<Double>? = nil) {
            self.span = span
            self.y = y
            self.sag = sag
            self.size = size
            guard span.length > 0 else { return }
            let half = SeasonLook.pieceHalfWidth(holiday) * size
            let centres = span.centres(count: SeasonLook.count(for: span.length, holiday: holiday), halfWidth: half)
            let middle = centres.count / 2
            func clear(_ x: Double, _ reach: Double) -> Bool {
                keepClear.map { x + reach <= $0.lowerBound || x - reach >= $0.upperBound } ?? true
            }
            for (i, x) in centres.enumerated() where clear(x, half) {
                hangings.append(Hanging(role: i == middle ? .hero : .piece, slot: abs(i - middle), side: i < middle ? -1 : 1,
                                        top: CGPoint(x: x, y: height(at: x))))
            }
            // The sets made of bulbs need no more lights on their string.
            guard holiday != .christmas, holiday != .pride else { return }
            for (i, pair) in zip(centres, centres.dropFirst()).enumerated() {
                let x = (pair.0 + pair.1) / 2
                guard clear(x, size * 0.2) else { continue }
                hangings.append(Hanging(role: .light, slot: abs(i - middle), side: i < middle ? -1 : 1,
                                        top: CGPoint(x: x, y: height(at: x))))
            }
        }

        /// The string's own height at `x`.
        func height(at x: Double) -> Double {
            let width = span.length / Double(loops)
            let u = (x - span.start).truncatingRemainder(dividingBy: width) / width
            return y + 4 * sag * u * (1 - u)
        }

        var cord: Path {
            let width = span.length / Double(loops)
            var line = Path()
            line.move(to: CGPoint(x: span.start, y: y))
            for loop in 0..<loops {
                let x = span.start + Double(loop) * width
                line.addQuadCurve(to: CGPoint(x: x + width, y: y), control: CGPoint(x: x + width / 2, y: y + sag * 2))
            }
            return line
        }
    }

    /// The string itself; Christmas wraps it in fir.
    static func drawCord(_ c: inout Context, _ holiday: SeasonalHoliday, _ garland: Garland) {
        guard garland.span.length > 0 else { return }
        let line = garland.cord
        c.stroke(line.offsetBy(dx: 0, dy: 0.5), with: .color(.black.opacity(0.36)), lineWidth: 1.3)
        if holiday == .christmas {
            // From the middle out, so the two ends are each other's mirror.
            let middle = (garland.span.start + garland.span.end) / 2
            for (k, away) in stride(from: 0, through: garland.span.length / 2, by: 1.5).enumerated() {
                let lean = Double(k % 5 - 2) * 0.5
                let green = SeasonArt.paint(0.16, 0.5 + Double(k % 3) * 0.07, 0.28)
                for side in k == 0 ? [1.0] : [-1.0, 1.0] {
                    let x = middle + side * away, y = garland.height(at: x)
                    var needle = Path()
                    needle.move(to: CGPoint(x: x, y: y))
                    needle.addLine(to: CGPoint(x: x + side * lean, y: y + (k.isMultiple(of: 2) ? 2.1 : -1.1)))
                    c.stroke(needle, with: .color(green), style: StrokeStyle(lineWidth: 0.8, lineCap: .round))
                }
            }
        }
        c.stroke(line, with: .color(string(holiday).mix(with: SeasonArt.gold, by: 0.22)), lineWidth: 0.85)
    }

    /// The whole garland as a still.
    static func garland(_ c: inout Context, _ occasion: SeasonalOccasion, span: SeasonalGarlandSpan, y: Double,
                        sag: Double, size: Double, keepClear: ClosedRange<Double>? = nil) {
        let garland = Garland(occasion.holiday, span: span, y: y, sag: sag, size: size, keepClear: keepClear)
        drawCord(&c, occasion.holiday, garland)
        for piece in garland.hangings { draw(&c, occasion, piece, size: size) }
    }

    // MARK: Centrepiece

    /// The set's centrepiece, `s` tall, standing on `base` (its bottom
    /// centre).
    static func centerpiece(_ c: inout Context, _ occasion: SeasonalOccasion, base: CGPoint, size s: Double,
                            phase: Double = 0, ground: Color = SeasonArt.paint(0.5, 0.38, 0.26)) {
        let p = CGPoint(x: base.x, y: base.y - s * 0.5)
        let flicker = sin(phase * 7)
        switch occasion.holiday {
        case .halloween:
            SeasonArt.pumpkin(&c, at: CGPoint(x: p.x, y: p.y + s * 0.08), size: s * 0.8, carved: true, glow: 1)
            SeasonArt.bat(&c, at: CGPoint(x: p.x + s * 0.5, y: p.y - s * 0.38), size: s * 0.3, flap: sin(phase * 3) * 0.5)
        case .diaDeMuertos:
            SeasonArt.sugarSkull(&c, at: CGPoint(x: p.x, y: p.y + s * 0.02), size: s * 0.82)
            SeasonArt.marigold(&c, at: CGPoint(x: p.x - s * 0.42, y: p.y + s * 0.34), size: s * 0.3)
            SeasonArt.marigold(&c, at: CGPoint(x: p.x + s * 0.42, y: p.y + s * 0.36), size: s * 0.26)
        case .thanksgiving:
            SeasonArt.leaf(&c, at: CGPoint(x: p.x - s * 0.38, y: p.y + s * 0.18), size: s * 0.36, angle: -1.2,
                           color: SeasonArt.paint(0.86, 0.3, 0.12))
            SeasonArt.leaf(&c, at: CGPoint(x: p.x + s * 0.4, y: p.y + s * 0.2), size: s * 0.32, angle: 1.1,
                           color: SeasonArt.paint(0.95, 0.62, 0.14))
            SeasonArt.pie(&c, at: CGPoint(x: p.x, y: p.y + s * 0.2), size: s * 0.6)
        case .hanukkah:
            SeasonArt.menorah(&c, at: CGPoint(x: p.x, y: p.y + s * 0.0), size: s * 0.9, nights: occasion.day,
                              flicker: flicker)
        case .christmas:
            SeasonArt.tree(&c, at: CGPoint(x: p.x, y: p.y), size: s, twinkle: phase)
            SeasonArt.gift(&c, at: CGPoint(x: p.x + s * 0.38, y: p.y + s * 0.36), size: s * 0.24,
                           color: SeasonArt.paint(0.86, 0.2, 0.24))
        case .kwanzaa:
            SeasonArt.kinara(&c, at: CGPoint(x: p.x, y: p.y + s * 0.05), size: s * 0.9, days: occasion.day,
                             flicker: flicker)
        case .newYear:
            SeasonArt.firework(&c, at: CGPoint(x: p.x - s * 0.18, y: p.y - s * 0.22), r: s * 0.26, color: SeasonArt.gold)
            SeasonArt.firework(&c, at: CGPoint(x: p.x + s * 0.3, y: p.y - s * 0.34), r: s * 0.17,
                               color: SeasonArt.paint(0.75, 0.6, 1))
            SeasonArt.partyPopper(&c, at: CGPoint(x: p.x + s * 0.1, y: p.y + s * 0.18), size: s * 0.6)
        case .lunarNewYear:
            SeasonArt.redLantern(&c, top: CGPoint(x: p.x - s * 0.24, y: p.y - s * 0.5), size: s * 0.62)
            SeasonArt.redLantern(&c, top: CGPoint(x: p.x + s * 0.26, y: p.y - s * 0.36), size: s * 0.52)
            SeasonArt.redEnvelope(&c, at: CGPoint(x: p.x + s * 0.02, y: p.y + s * 0.3), size: s * 0.36)
        case .ramadanEid:
            if occasion.phase == .eid {
                SeasonArt.crescent(&c, at: CGPoint(x: p.x - s * 0.06, y: p.y - s * 0.08), size: s * 0.66)
                SeasonArt.star(&c, at: CGPoint(x: p.x + s * 0.28, y: p.y - s * 0.22), size: s * 0.22, color: SeasonArt.gold)
                SeasonArt.gift(&c, at: CGPoint(x: p.x + s * 0.24, y: p.y + s * 0.32), size: s * 0.3,
                               color: SeasonArt.paint(0.22, 0.6, 0.55))
            } else {
                SeasonArt.fanous(&c, top: CGPoint(x: p.x - s * 0.08, y: p.y - s * 0.46), size: s * 0.9)
                SeasonArt.crescent(&c, at: CGPoint(x: p.x + s * 0.34, y: p.y - s * 0.3), size: s * 0.3)
            }
        case .valentines:
            SeasonArt.heart(&c, at: CGPoint(x: p.x - s * 0.06, y: p.y + s * 0.06), size: s * 0.7,
                            color: SeasonArt.paint(0.92, 0.2, 0.36))
            SeasonArt.heart(&c, at: CGPoint(x: p.x + s * 0.34, y: p.y - s * 0.3), size: s * 0.28,
                            color: SeasonArt.paint(1, 0.55, 0.7))
        case .stPatricks:
            SeasonArt.potOfGold(&c, at: CGPoint(x: p.x, y: p.y + s * 0.08), size: s * 0.8)
        case .easter:
            let pastels = [SeasonArt.paint(0.98, 0.72, 0.78), SeasonArt.paint(0.7, 0.86, 1),
                           SeasonArt.paint(0.98, 0.92, 0.6)]
            grass(&c, base: base, width: s * 1.1, height: s * 0.22)
            SeasonArt.egg(&c, at: CGPoint(x: p.x - s * 0.28, y: p.y + s * 0.2), size: s * 0.5, color: pastels[0],
                          band: pastels[1].mix(with: .black, by: 0.2), tilt: -0.2)
            SeasonArt.egg(&c, at: CGPoint(x: p.x + s * 0.06, y: p.y + s * 0.08), size: s * 0.66, color: pastels[1],
                          band: pastels[2].mix(with: .black, by: 0.25))
            SeasonArt.egg(&c, at: CGPoint(x: p.x + s * 0.36, y: p.y + s * 0.24), size: s * 0.44, color: pastels[2],
                          band: pastels[0].mix(with: .black, by: 0.2), tilt: 0.25)
        case .earthDay:
            SeasonArt.globe(&c, at: CGPoint(x: p.x, y: p.y + s * 0.06), size: s * 0.82)
        case .pride:
            SeasonArt.rainbowArc(&c, at: CGPoint(x: p.x, y: p.y), size: s)
        case .independenceDay:
            SeasonArt.firework(&c, at: CGPoint(x: p.x + s * 0.24, y: p.y - s * 0.28), r: s * 0.22, color: SeasonArt.usRed)
            SeasonArt.firework(&c, at: CGPoint(x: p.x - s * 0.3, y: p.y - s * 0.12), r: s * 0.16,
                               color: SeasonArt.paint(0.4, 0.6, 1))
            SeasonArt.flag(&c, base: CGPoint(x: p.x - s * 0.12, y: base.y), size: s * 0.8, wave: sin(phase))
        case .groundhogDay:
            SeasonArt.sun(&c, at: CGPoint(x: p.x + s * 0.34, y: p.y - s * 0.3), size: s * 0.3)
            SeasonArt.groundhog(&c, at: CGPoint(x: p.x, y: p.y + s * 0.2), size: s * 0.82, ground: ground)
        case .birthday:
            SeasonArt.cake(&c, at: CGPoint(x: p.x, y: p.y + s * 0.04), size: s * 0.82, candles: 3, flicker: flicker)
        }
    }

    private static func grass(_ c: inout Context, base: CGPoint, width: Double, height: Double) {
        let green = SeasonArt.paint(0.42, 0.75, 0.34)
        for k in 0..<14 {
            let x = base.x - width / 2 + Double(k) / 13 * width
            var blade = Path()
            blade.move(to: CGPoint(x: x - 1, y: base.y))
            blade.addQuadCurve(to: CGPoint(x: x + (k.isMultiple(of: 2) ? 1.5 : -1.5), y: base.y - height * (0.6 + Double(k % 3) * 0.2)),
                               control: CGPoint(x: x, y: base.y - height * 0.5))
            blade.addLine(to: CGPoint(x: x + 1, y: base.y))
            blade.closeSubpath()
            c.fill(blade, with: .color(green.mix(with: .black, by: Double(k % 3) * 0.1)))
        }
    }

    // MARK: The tank's sand

    /// One or two props on the tank's sand, standing on `base`, `s` tall.
    /// The groundhog peeks out of the sand itself.
    static func sandProps(_ c: inout Context, _ occasion: SeasonalOccasion, base: CGPoint, size s: Double,
                          sand: Color, night: Double, phase: Double) {
        switch occasion.holiday {
        case .halloween:
            SeasonArt.pumpkin(&c, at: CGPoint(x: base.x, y: base.y - s * 0.32), size: s * 0.72, carved: true,
                              glow: 0.35 + 0.65 * night)
            SeasonArt.pumpkin(&c, at: CGPoint(x: base.x + s * 0.68, y: base.y - s * 0.2), size: s * 0.42)
        case .lunarNewYear:
            // Lanterns bob on their strings, tied to a stone on the sand.
            let stone = CGRect(x: base.x - s * 0.18, y: base.y - s * 0.12, width: s * 0.36, height: s * 0.16)
            c.fill(Path(ellipseIn: stone), with: SeasonArt.lit(Color(white: 0.5), in: stone))
            for (k, dx) in [-0.16, 0.2].enumerated() {
                let bob = sin(phase * 0.6 + Double(k) * 2) * s * 0.04
                let top = CGPoint(x: base.x + dx * s, y: base.y - s * (1.05 - Double(k) * 0.18) + bob)
                var tether = Path()
                tether.move(to: CGPoint(x: base.x, y: base.y - s * 0.08))
                tether.addLine(to: CGPoint(x: top.x, y: top.y + s * 0.5))
                c.stroke(tether, with: .color(Color(white: 0.85).opacity(0.6)), lineWidth: 0.6)
                SeasonArt.redLantern(&c, top: top, size: s * (0.48 - Double(k) * 0.08), glowing: 0.4 + 0.5 * night)
            }
        case .independenceDay:
            SeasonArt.flag(&c, base: base, size: s * 0.95, wave: sin(phase * 0.8))
            SeasonArt.star(&c, at: CGPoint(x: base.x + s * 0.7, y: base.y - s * 0.14), size: s * 0.26,
                           color: SeasonArt.paint(0.98, 0.92, 0.75))
        case .groundhogDay:
            SeasonArt.groundhog(&c, at: CGPoint(x: base.x, y: base.y - s * 0.16), size: s, ground: sand,
                                peek: 0.75 + 0.25 * sin(phase * 0.4))
        case .pride:
            // A rainbow of six flags staked in the sand.
            for (k, color) in SeasonArt.rainbow.enumerated() {
                let x = base.x - s * 0.5 + Double(k) * s * 0.2
                var stake = Path()
                stake.move(to: CGPoint(x: x, y: base.y))
                stake.addLine(to: CGPoint(x: x, y: base.y - s * 0.62))
                c.stroke(stake, with: .color(Color(white: 0.8)), lineWidth: 0.7)
                let flag = Path(roundedRect: CGRect(x: x, y: base.y - s * 0.62, width: s * 0.17, height: s * 0.13),
                                cornerSize: CGSize(width: s * 0.02, height: s * 0.02))
                c.fill(flag, with: .color(color))
            }
        default:
            centerpiece(&c, occasion, base: base, size: s, phase: phase, ground: sand)
        }
    }

    // MARK: Accent

    /// The small mark beside the Utilities & Toys header and in the
    /// holiday list: the set's one motif, `s` tall, centred.
    static func accent(_ c: inout Context, _ holiday: SeasonalHoliday, at p: CGPoint, size s: Double, day: Int = 3) {
        switch holiday {
        case .halloween: SeasonArt.pumpkin(&c, at: CGPoint(x: p.x, y: p.y + s * 0.06), size: s * 0.72, carved: true, glow: 0.4)
        case .diaDeMuertos: SeasonArt.marigold(&c, at: p, size: s * 0.86)
        case .thanksgiving:
            SeasonArt.leaf(&c, at: p, size: s * 0.9, angle: 0.5, color: SeasonArt.paint(0.9, 0.42, 0.12))
        case .hanukkah: SeasonArt.menorah(&c, at: CGPoint(x: p.x, y: p.y), size: s * 0.8, nights: day)
        case .christmas: SeasonArt.tree(&c, at: p, size: s * 0.92)
        case .kwanzaa: SeasonArt.kinara(&c, at: p, size: s * 0.8, days: day)
        case .newYear: SeasonArt.partyPopper(&c, at: p, size: s * 0.8)
        case .lunarNewYear: SeasonArt.redLantern(&c, top: CGPoint(x: p.x, y: p.y - s * 0.46), size: s * 0.82, glowing: 0.3)
        case .ramadanEid:
            SeasonArt.crescent(&c, at: CGPoint(x: p.x - s * 0.06, y: p.y), size: s * 0.7)
            SeasonArt.star(&c, at: CGPoint(x: p.x + s * 0.26, y: p.y - s * 0.12), size: s * 0.24, color: SeasonArt.gold)
        case .valentines: SeasonArt.heart(&c, at: p, size: s * 0.8, color: SeasonArt.paint(0.92, 0.2, 0.36))
        case .stPatricks: SeasonArt.shamrock(&c, at: CGPoint(x: p.x, y: p.y - s * 0.08), size: s * 0.9)
        case .easter:
            SeasonArt.egg(&c, at: p, size: s * 0.8, color: SeasonArt.paint(0.7, 0.86, 1),
                          band: SeasonArt.paint(0.9, 0.5, 0.6), tilt: 0.2)
        case .earthDay: SeasonArt.globe(&c, at: CGPoint(x: p.x, y: p.y + s * 0.04), size: s * 0.82)
        case .pride: SeasonArt.rainbowArc(&c, at: CGPoint(x: p.x, y: p.y - s * 0.02), size: s * 0.9)
        case .independenceDay: SeasonArt.rosette(&c, at: CGPoint(x: p.x, y: p.y - s * 0.2), size: s * 0.9)
        case .groundhogDay:
            SeasonArt.groundhog(&c, at: CGPoint(x: p.x, y: p.y + s * 0.06), size: s * 0.8,
                                ground: SeasonArt.paint(0.55, 0.42, 0.3))
        case .birthday: SeasonArt.cake(&c, at: CGPoint(x: p.x, y: p.y + s * 0.02), size: s * 0.82, candles: 1)
        }
    }
}
