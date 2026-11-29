import AppKit
import JRBarCore
import JRBarUI
import SwiftUI

/// One wing slot's content: a lobe of the notch itself — the selected
/// task on the left, the headline usage meter on the right, or a
/// transient device notice. The ear draws a mark only — the provider's
/// bare glyph, a quota ring, or an SF symbol; `text` is the peek's and
/// VoiceOver's copy, not the ear's face. `tone` is the state colour.
struct ScreenBarWingSlot: Equatable {
    /// The bytes a media ear draws, compared by `ArtworkPrint` — the feed
    /// resends a cover on every line, and the wings' `==` used to walk
    /// the whole payload per diff.
    struct Artwork: Equatable {
        let data: Data
        let print: ArtworkPrint
        init(_ data: Data) {
            self.data = data
            self.print = ArtworkPrint(data)
        }
        static func == (left: Self, right: Self) -> Bool { left.print == right.print }

        /// The decoded cover: made once per print — the shared store's
        /// own thumbnail — so a media ear under the live meter does not
        /// decode the payload on every render.
        var image: NSImage? { ArtworkThumbCache.shared.image(for: data) }
    }

    enum Tone: Equatable {
        /// White on the black lobe — ambient information.
        case neutral
        /// Waiting is amber everywhere in the app.
        case attention
        /// Failed is red.
        case alert

        /// How loudly the ear speaks: a dismissal never outlasts a louder one.
        var urgency: Int {
            switch self {
            case .neutral: return 0
            case .attention: return 1
            case .alert: return 2
            }
        }
    }

    var text: String
    var provider: String?
    /// A working provider activity selected by the activity carousel.
    var workingActivity = false
    /// An SF Symbol leading the words instead of a provider glyph —
    /// "bolt.fill" for a charger, "headphones" for an output route.
    var symbol: String?
    /// The ear's ring fill, 0…1 — the usage meter's fraction. nil means
    /// no ring (state ears, notices).
    var meter: Double?
    /// The mark is a live equalizer instead of a glyph — the media ear,
    /// drawn only while something is actually playing. `text` still
    /// carries the track line for the peek and VoiceOver.
    var visualizer = false
    /// The track's album art — a PNG/JPEG payload the mark shows as a
    /// rounded tile, Alcove's media-wing grammar: art on the left ear,
    /// the equalizer on the right. nil leaves the other marks to draw.
    var artwork: Artwork?
    /// How long this ear's ask has waited, as a ring that fills on its
    /// own clock toward the loudest escalation stage. nil draws the bare
    /// glyph. Only the asking session's ear carries one.
    var askAge: ScreenBarAskAge?
    /// The privacy dots — the island's mic and camera LEDs, carried onto
    /// the right ear while the ears own the notch's shoulders (the island
    /// rests bare then, so they would otherwise never draw). nil or quiet
    /// draws none.
    var sensors: NotchSensorState?
    var tone: Tone = .neutral
    /// A second, smaller mark at the ear's outer end — the keep-awake
    /// cup or the closed-lid laptop riding beside whatever the ear shows,
    /// so a hold that lasts all afternoon never takes the meter's place.
    /// nil draws none.
    var accessory: ScreenBarWingAccessory?
    /// A menu bar item's own glyph as the mark — a newcomer's, or a
    /// hidden item that changed — photographed off the bar, re-tinted
    /// when it is a template. nil leaves the other marks to draw.
    var glyph: ScreenBarWingGlyph?
    /// Which of its kind this mark is, when the kind alone does not say:
    /// two nudges both draw a glyph, and the second is news even while
    /// the first ear is dismissed. nil for every mark that needs none.
    var markID: String?

    /// Whether the slot draws a mark of its own beside any dots. A slot
    /// with neither still holds its claim with the lone resting dot.
    var hasMark: Bool {
        provider != nil || symbol != nil || meter != nil || visualizer
            || artwork != nil || askAge != nil || glyph != nil
    }

    @MainActor var minimumMarkWidth: CGFloat {
        let bareProvider = provider != nil && symbol == nil && meter == nil
            && !visualizer && artwork == nil && askAge == nil && glyph == nil
        // A constrained bare mark uses 9 points with two-point margins.
        // Privacy groups retain their existing full-size mark allowance.
        if bareProvider { return showsSensors ? 17 : 13 }
        if artwork != nil { return 19 }
        if glyph != nil { return 19 }
        if meter != nil || askAge != nil || visualizer { return 18 }
        if symbol != nil { return 15 }
        return 7
    }

    /// Keep the full provider glyph whenever its two-point margins fit.
    static func providerMarkSize(width: CGFloat) -> CGFloat {
        width >= 17 ? 13 : 9
    }

    /// Whether the slot carries lit privacy dots.
    var showsSensors: Bool { sensors?.anyInUse ?? false }

    /// Size the shoulder for its marks instead of an empty fixed-width slab.
    @MainActor var preferredEarWidth: CGFloat {
        let mark: CGFloat = hasMark ? ScreenBarView.markMinWidth : (showsSensors ? 0 : 4)
        let extra = accessory == nil ? 0 : ScreenBarWingAccessory.width
        if showsSensors {
            let primary = hasMark ? (glyph == nil ? mark : ScreenBarWingGlyph.maxWidth) : 0
            let separator = primary > 0 || extra > 0 ? ScreenBarSensorDots.inset : 0
            return min(74, max(32, ScreenBarSensorDots.width(sensors)
                              + 2 * ScreenBarSensorDots.inset + separator + primary + extra))
        }
        return min(74, max(32, mark + extra + 8))
    }

    @MainActor var compactMinimumWidth: CGFloat {
        if showsSensors { return 7 }
        if !hasMark, accessory != nil { return 15 }
        return minimumMarkWidth
    }

    @MainActor var compactEarWidth: CGFloat {
        if showsSensors, !hasMark { return CGFloat(4 * (sensors?.dotCount ?? 0) + 3) }
        if !hasMark { return accessory == nil ? 9 : 17 }
        if provider != nil, meter == nil, askAge == nil { return max(17, minimumMarkWidth) }
        return preferredEarWidth
    }

    var textColor: Color {
        switch tone {
        case .neutral: return .white.opacity(0.92)
        case .attention: return JRBarUI.Tone.ask.color
        case .alert: return JRBarUI.Tone.failure.color
        }
    }
}

/// A photographed menu bar glyph as an ear's mark. Equal when it is the
/// same picture — the glyph cache hands out one image per photograph.
struct ScreenBarWingGlyph: Equatable {
    var image: NSImage
    /// Drawn in the slot's tone, as the bar draws a template item.
    var template: Bool

    /// The room the mark may take inside the ear's 36 pt. Only an
    /// icon-sized photograph or an app icon reaches the ear — a glyph
    /// carrying text is the peek's, never the ear's — so the cap only
    /// ever eases a wide icon in a point or two rather than let it spill.
    static let maxWidth: CGFloat = 26
    static let maxHeight: CGFloat = 15
}

/// The ear's second mark: an SF symbol a size down from the main one,
/// at the ear's outer end, in its own tone.
struct ScreenBarWingAccessory: Equatable {
    var symbol: String
    var tone: ScreenBarWingSlot.Tone = .neutral
    var compactTurn = false

    /// The room it adds to its ear.
    static let width: CGFloat = 18
    /// Its point size — the menu bar's small glyphs, beside the 13 pt
    /// mark.
    static let size: CGFloat = 10
}

/// The two slots: nil means the side draws nothing and claims no room —
/// empty slots collapse rather than hold space open.
struct ScreenBarWings: Equatable {
    var left: ScreenBarWingSlot?
    var right: ScreenBarWingSlot?

    static let empty = ScreenBarWings()

    subscript(side: ScreenBarWingSide) -> ScreenBarWingSlot? {
        get { side == .left ? left : right }
        set { if side == .left { left = newValue } else { right = newValue } }
    }

    /// `wings` with the privacy dots on the right ear — the island's own
    /// shoulder for them — beside whatever mark it holds, or as an ear of
    /// their own when nothing else claims that side. The dots are a
    /// privacy fact, not a subject: they never change the ear's identity
    /// for a dismissal, and a dismissed ear still shows them.
    static func withSensors(_ sensors: NotchSensorState, on wings: ScreenBarWings) -> ScreenBarWings {
        guard sensors.anyInUse else { return wings }
        var dressed = wings
        let words = sensorWords(sensors)
        if var right = dressed.right {
            right.sensors = sensors
            right.text += " · " + words.lowercased()
            dressed.right = right
        } else {
            dressed.right = ScreenBarWingSlot(text: words, sensors: sensors)
        }
        return dressed
    }

    /// VoiceOver's words for the dots — the island's own phrasing.
    static func sensorWords(_ sensors: NotchSensorState) -> String {
        if sensors.cameraInUse, sensors.microphoneInUse { return "Camera and microphone in use" }
        return sensors.cameraInUse ? "Camera in use" : "Microphone in use"
    }
}

/// The privacy dots' measure on an ear: 5 pt dots at the island's 4 pt
/// rhythm, set in from the bezel's edge by the island's separator width,
/// so the pair reads as the hardware LED's neighbours, not a stray mark.
enum ScreenBarSensorDots {
    static let diameter: CGFloat = 5
    static let spacing: CGFloat = 4
    /// From the ear's inner (bezel) edge to the first dot, and from the
    /// last dot to the mark's own zone.
    static let inset: CGFloat = NotchIsland.sensorSeparatorWidth

    /// The dots' own width.
    static func width(_ sensors: NotchSensorState?) -> CGFloat {
        let dots = sensors.map { $0.anyInUse ? $0.dotCount : 0 } ?? 0
        return dots > 0 ? CGFloat(dots) * diameter + CGFloat(dots - 1) * spacing : 0
    }

    /// What the dots add to an ear: the inset before them and their
    /// width; a dots-only ear closes with the inset on its far side too.
    static func lead(_ sensors: NotchSensorState?) -> CGFloat {
        let dots = width(sensors)
        return dots > 0 ? inset + dots : 0
    }

    struct Layout: Equatable {
        var dotX: CGFloat
        var dotWidth: CGFloat
        var diameter: CGFloat
        var spacing: CGFloat
        var markX: CGFloat = 0
        var markWidth: CGFloat = 0
        var accessoryX: CGFloat = 0
        var accessoryWidth: CGFloat = 0
    }

    /// Coordinates run from the bezel toward the outer edge. Keep privacy
    /// visible first; constrained dots-only groups center within the ear.
    static func layout(_ sensors: NotchSensorState?, width: CGFloat,
                       markWidth: CGFloat = 0, accessoryWidth: CGFloat = 0) -> Layout {
        let width = width.isFinite ? max(0, width) : 0
        let count = sensors?.dotCount ?? 0
        let natural = Self.width(sensors)
        let room = width - natural - 3 * inset
        let keepsMark = markWidth > 0 && room >= markWidth
        let keepsAccessory = accessoryWidth > 0
            && (markWidth == 0 || keepsMark) && room >= markWidth + accessoryWidth
        if count > 0, keepsMark || keepsAccessory {
            let extra = keepsAccessory ? accessoryWidth : 0
            let markX = inset + natural + inset
            return Layout(dotX: inset, dotWidth: natural, diameter: diameter, spacing: spacing,
                          markX: markX, markWidth: keepsMark ? width - inset - extra - markX : 0,
                          accessoryX: width - inset - extra, accessoryWidth: extra)
        }
        guard count > 0 else { return Layout(dotX: 0, dotWidth: 0, diameter: 0, spacing: 0) }
        if count == 1 {
            let size = min(diameter, width)
            return Layout(dotX: (width - size) / 2, dotWidth: size, diameter: size, spacing: 0)
        }
        // At 12 pt both colors remain separate: 3 pt dots, a 1 pt gap,
        // and 2.5 pt margins. Full-size dots return as space permits.
        let minimum: CGFloat = 7
        let target = min(width, max(minimum, min(natural, width - 2 * inset)))
        let blend = max(0, min(1, (target - minimum) / (natural - minimum)))
        let scale = min(1, width / minimum)
        let size = (3 + 2 * blend) * scale
        let gap = (1 + 3 * blend) * scale
        let group = 2 * size + gap
        return Layout(dotX: (width - group) / 2, dotWidth: group, diameter: size, spacing: gap)
    }
}

/// An open ask's wait, read as the escalation ladder reads it: the ring
/// is empty when the ask opens and full when the ladder reaches the
/// loudest stage `escalation_tier` allows — the same seconds Settings ›
/// Notifications › Escalation sets. It fills on its own clock, so the
/// wings are not re-laid every tick; the ear redraws the arc alone.
struct ScreenBarAskAge: Equatable {
    /// When the ask opened — the daemon's `opened_at`.
    var openedAt: Date
    /// Seconds from open to a full ring.
    var fullAfter: TimeInterval
    /// Whose ask it is: the ring only lands on that provider's mark.
    var provider: String

    /// The ring's fill at `now`, 0…1.
    func fraction(at now: Date) -> Double {
        guard fullAfter > 0 else { return 1 }
        return min(1, max(0, now.timeIntervalSince(openedAt) / fullAfter))
    }

    /// When the ring is full and the ear stops redrawing it.
    var fullAt: Date { openedAt.addingTimeInterval(max(0, fullAfter)) }

    /// The span a full ring stands for: the threshold of the loudest
    /// stage the tier lets an ignored ask reach — the ramp for "light
    /// only", the menu-bar pulse for "menu bar", the final stage for
    /// chime and take-over. A ladder switched off still ages the ring,
    /// on the final stage's patient clock. Absent timings are the
    /// daemon's defaults (30 s, 120 s, 300 s).
    static func span(tier: String?, ramp: Double?, menuBar: Double?, final: Double?) -> TimeInterval {
        let ramp = max(1, ramp ?? 30)
        let menuBar = max(1, menuBar ?? 120)
        let final = max(1, final ?? 300)
        switch EventPolicy.escalationCeiling(tier) {
        case 1: return ramp
        case 2: return menuBar
        default: return final
        }
    }

    /// The tier that governs one provider's asks: the global
    /// `escalation_tier`, lowered by that provider's own ceiling in
    /// `escalation_tier_by_provider` — which only ever lowers the stage,
    /// never arms one the global tier does not.
    static func tier(global: String?, provider: String?) -> String? {
        guard let provider, EventPolicy.escalationCeiling(global) > 0,
              EventPolicy.escalationCeiling(provider) < EventPolicy.escalationCeiling(global) else { return global }
        return provider
    }

    /// The ring for `ask`, or nil when the daemon never dated it — an
    /// undated ask has no age to show, and a guess would be a lie.
    static func make(ask: CoreAsk?, provider: String, document: SettingsDocument) -> ScreenBarAskAge? {
        guard let opened = ask?.openedAt else { return nil }
        let ceiling = document.object("escalation_tier_by_provider")?[provider]?.stringValue
        return ScreenBarAskAge(
            openedAt: Date(timeIntervalSince1970: opened),
            fullAfter: span(tier: tier(global: document.string("escalation_tier"), provider: ceiling),
                            ramp: document.double("escalation_ramp_seconds"),
                            menuBar: document.double("escalation_menu_bar_seconds"),
                            final: document.double("escalation_final_seconds")),
            provider: provider)
    }
}

/// When the ask-age ring redraws: about 120 steps across the whole span
/// — under half a point of arc each on a 16 pt ring, so the fill reads
/// as continuous — and none once it is full. Low-frequency mode (the
/// display dimmed) takes quarter the steps.
struct ScreenBarAskAgeSchedule: TimelineSchedule {
    let age: ScreenBarAskAge

    static let steps: Double = 120

    func entries(from startDate: Date, mode: TimelineScheduleMode) -> AnyIterator<Date> {
        let steps = mode == .lowFrequency ? Self.steps / 4 : Self.steps
        let step = max(1, age.fullAfter / steps)
        let end = age.fullAt
        var next: Date? = startDate
        return AnyIterator {
            guard let current = next else { return nil }
            let following = current.addingTimeInterval(step)
            // One last entry lands exactly on full, then the ring rests.
            if current >= end {
                next = nil
            } else {
                next = following < end ? following : end
            }
            return current
        }
    }
}

/// What the ears add on top of the panel store's slots — facts only the
/// Screen Bar draws: the ask-age ring on the asking session's mark, the
/// moon while a quiet is dimming the lights, and the keep-awake mark on
/// the right. The store's slots stay the one pick of who is on top;
/// these only dress them.
struct ScreenBarEarMarks: Equatable {
    /// The quiet in force, as the ear shows it: a mark, and the words
    /// the peek and VoiceOver read ("Paused until 14:30").
    struct Quiet: Equatable {
        var symbol: String
        var text: String
    }

    /// The daemon's hold on sleep, as the right ear shows it: the cup
    /// while the person's own lease holds, the laptop while the
    /// closed-lid hold keeps a shut lid running, an amber battery or
    /// charger mark while the battery cannot carry the run; the words
    /// for the peek and VoiceOver ("Held awake until 14:30"). Amber when
    /// heat or the battery floor made the hold yield.
    struct Awake: Equatable {
        var symbol: String
        var text: String
        var tone: ScreenBarWingSlot.Tone = .neutral
    }

    var askAge: ScreenBarAskAge?
    var quiet: Quiet?
    var awake: Awake?
    var compactAwakeTurn = false

    /// The lease's cup — Amphetamine's mark, the notch chip's glyph.
    static let leaseSymbol = "cup.and.saucer.fill"
    /// The closed-lid hold's mark — the laptop itself, since the moon
    /// on the other ear means quiet and only quiet.
    static let lidSymbol = "laptopcomputer"

    /// The battery's runway marks, amber: the run holding the Mac awake
    /// will not outlast the battery, or the charger cannot keep up with
    /// the agents' load.
    static let runwaySymbol = "battery.25percent"
    static let adapterSymbol = "bolt.trianglebadge.exclamationmark.fill"

    /// The right ear's power mark for `state.power`: the runway's warning
    /// when the battery cannot carry the run, else the hold's own mark,
    /// else nil. The warning outranks the hold's mark on the ear; the
    /// peek and VoiceOver hear both.
    static func awake(power: CorePower?, calendar: Calendar = .current) -> Awake? {
        guard let power else { return nil }
        let held = hold(power: power, calendar: calendar)
        guard let runway = runway(battery: power.battery) else { return held }
        guard let held else { return runway }
        return Awake(symbol: runway.symbol, text: runway.text + " · " + held.text, tone: .attention)
    }

    /// `state.power.battery.runway` as a mark, or nil while the battery
    /// can carry the run. The words never count minutes down — they move
    /// only when the warning does, so the ear is not repainted every
    /// minute.
    static func runway(battery: CoreBattery?) -> Awake? {
        guard let runway = battery?.runway else { return nil }
        if runway.short == true {
            return Awake(symbol: runwaySymbol,
                         text: "The battery won't outlast the agents — under half an hour left",
                         tone: .attention)
        }
        if runway.adapterShort == true {
            let fix = runway.fullSpeedWatts.map { " — a \(Int(saturating: $0.rounded())) W adapter keeps up" } ?? ""
            return Awake(symbol: adapterSymbol,
                         text: "The charger can't keep up with the agents" + fix,
                         tone: .attention)
        }
        return nil
    }

    /// The hold's own mark, or nil while neither hold runs. The agents'
    /// own automatic hold is not shown: it comes and goes with every
    /// run, and the band already says the agents are working. The
    /// closed-lid hold shows only while the lid really is shut, and then
    /// outranks a lease — it is the one keeping a shut laptop running.
    /// With the lid open it is only armed, which is not news: the ear
    /// shows the lease's cup, or nothing. A lease's end reads as a clock
    /// time, so the words only move when the lease does.
    private static func hold(power: CorePower, calendar: Calendar) -> Awake? {
        if let lid = power.closedLid, lid.holding == true, lid.lidClosed == true {
            return Awake(symbol: lidSymbol, text: "Running with the lid closed")
        }
        guard let hold = power.hold, hold.isManual, let lease = hold.lease else { return nil }
        if let yielded = hold.suspended {
            let why = yielded == "thermal" ? "the Mac is too warm"
                : yielded == "battery" ? "the battery is low" : "it yielded"
            return Awake(symbol: leaseSymbol, text: "Keep-awake paused — \(why)", tone: .attention)
        }
        var text: String
        switch lease.kind {
        case "duration":
            if let until = lease.until {
                let clock = UsageTime.shortClock(Date(timeIntervalSince1970: until), calendar: calendar)
                text = "Held awake until \(clock)"
            } else {
                text = "Held awake"
            }
        case "agents":
            text = "Held awake until the agents finish"
        case "process":
            let name = lease.label.flatMap { $0.isEmpty ? nil : $0 } ?? "a command"
            text = "Held awake while \(name) runs"
        default:
            text = "Held awake until you turn it off"
        }
        if lease.display == true { text += ", the screen too" }
        return Awake(symbol: leaseSymbol, text: text)
    }

    /// The quiet modes that change the light. Mute stills only the
    /// sounds — the band is as bright as ever, so it needs no moon.
    static let lightQuietModes: Set<String> = ["pause", "dim", "asks_only", "dark"]

    /// The moon for `mode` and its words, or nil for a quiet that leaves
    /// the lights alone. A timed quiet names its end as a clock time —
    /// the ear's words only move when the quiet does, never every minute.
    static func quiet(mode: String?, word: String, until: Date?, calendar: Calendar = .current) -> Quiet? {
        guard let mode, lightQuietModes.contains(mode) else { return nil }
        guard let until else { return Quiet(symbol: "moon.fill", text: word) }
        // A value type, not an allocated formatter — the ear redraws on
        // every state push a timed quiet spans.
        let clock = Date.FormatStyle(date: .omitted, time: .shortened,
                                     calendar: calendar, timeZone: calendar.timeZone)
        return Quiet(symbol: "moon.fill", text: "\(word) until \(until.formatted(clock))")
    }

    /// `wings` dressed with these marks. The ring joins the left ear only
    /// while that ear is the asking session's own mark (amber, its
    /// provider's glyph). The moon takes a left ear that has nothing
    /// louder to say — empty, or a working or finished session — and
    /// never an ask, a failure, or the media ear, which is a live
    /// activity of its own. The keep-awake mark rides the right ear as
    /// its accessory, beside whatever it shows, or is the ear's own
    /// mark when nothing else claims the side.
    static func apply(_ marks: ScreenBarEarMarks, to wings: ScreenBarWings) -> ScreenBarWings {
        var dressed = wings
        if let age = marks.askAge, var left = dressed.left, left.tone == .attention,
           left.provider == age.provider, left.symbol == nil, left.artwork == nil,
           !left.visualizer, left.meter == nil {
            left.askAge = age
            dressed.left = left
        }
        if let quiet = marks.quiet {
            let yields: Bool
            if let left = dressed.left {
                yields = left.tone == .neutral && left.artwork == nil && !left.visualizer
            } else {
                yields = true
            }
            if yields {
                dressed.left = ScreenBarWingSlot(text: quiet.text, symbol: quiet.symbol)
            }
        }
        if let awake = marks.awake {
            if var right = dressed.right {
                right.accessory = ScreenBarWingAccessory(symbol: awake.symbol, tone: awake.tone,
                                                         compactTurn: marks.compactAwakeTurn)
                right.text += " · " + awake.text
                dressed.right = right
            } else {
                dressed.right = ScreenBarWingSlot(text: awake.text, symbol: awake.symbol, tone: awake.tone)
            }
        }
        return dressed
    }
}

extension PanelStore {
    /// The ears' own marks for this moment: the longest-waiting ask's
    /// age (the same row the left ear names — asks lead `rows`, oldest
    /// first), the light-changing quiet, if one is in force, and the
    /// keep-awake hold read from `state.power`.
    var screenBarEarMarks: ScreenBarEarMarks { screenBarEarMarks(at: providerClock()) }

    func screenBarEarMarks(at now: Double) -> ScreenBarEarMarks {
        var marks = ScreenBarEarMarks()
        let document = settingsDocument ?? SettingsDocument()
        if let row = askRows.first {
            marks.askAge = ScreenBarAskAge.make(ask: row.ask, provider: row.style.id, document: document)
        }
        if let quiet {
            marks.quiet = ScreenBarEarMarks.quiet(mode: quiet.mode, word: Self.quietWord(quiet.mode),
                                                  until: quiet.until)
        }
        // A dead daemon holds nothing: its last word is not a hold.
        if core.isLive {
            marks.awake = ScreenBarEarMarks.awake(power: core.state?.power)
        }
        let canCycle = screenBarShown && compactAwakeEligible && marks.awake != nil
            && screenBarWings.right != nil
        let entries = canCycle ? ["mark", "power"] : []
        marks.compactAwakeTurn = compactAwakeCarousel.update(entries, now: now) == "power"
        return marks
    }
}

/// What the wings view draws: each side's slot and the rect the
/// geometry claimed for it, plus the tray — the one continuous shape
/// that runs from the left claim, under the bezel, to the right claim,
/// ending where the bezel ends. All in view coordinates (origin
/// bottom-left, as `ScreenBarGeometry.wingSlotRect` returns them — the
/// view flips y for SwiftUI's top-left space).
@MainActor
@Observable
final class ScreenBarWingsModel {
    /// Each tuple's rect is the mark's zone — on the right it stops
    /// short of the handle slice, so the mark centres in what is left.
    var left: (slot: ScreenBarWingSlot, rect: CGRect)?
    var right: (slot: ScreenBarWingSlot, rect: CGRect)?
    /// The right ear's full bounds, for the hover wash. nil when no right
    /// ear draws.
    var rightEar: CGRect?
    /// The shared body — the ears are its visible ends, the stretch
    /// behind the bezel joins them. nil on notch-less screens, where the chips
    /// carry their own capsules beside the band.
    var tray: CGRect?
    var corners = ScreenBarTrayShape.Corners(left: NotchProfile.standardCornerRadius,
                                              right: NotchProfile.standardCornerRadius)
    var notchCorner: CGFloat {
        get { max(corners.left, corners.right) }
        set { corners = .init(left: newValue, right: newValue) }
    }
    var notchDepth: CGFloat = 0
    var viewHeight: CGFloat = 0
    /// The dismiss-pull: the ear rides the finger's horizontal travel,
    /// already eased, so a flick visibly drags it off the notch.
    var leftPull: CGFloat = 0
    var rightPull: CGFloat = 0
    /// The hover tell: the ear under the pointer swells — proof the
    /// notch is alive while the intent debounce decides on the card.
    var leftSwell = false
    var rightSwell = false
    /// Somebody can see the band — shown, the display awake, not stepped
    /// aside for a video. The media ear's bars stand still while false.
    var live = false
}

/// The wing lobes. The drawn ear is a fixed-size complication hugging
/// the bezel — a mark inside the notch's own black shape continuing,
/// flush with the screen's top edge, where a centred capsule or bare
/// text in open menu-bar space reads as clutter. The claim is only the
/// ceiling on room; the ear's drawn bounds are what hit regions follow.
struct ScreenBarTrayShape: Shape {
    struct Corners: Equatable {
        var left: CGFloat
        var right: CGFloat
    }

    var corners: Corners

    func path(in rect: CGRect) -> Path {
        UnevenRoundedRectangle(topLeadingRadius: 0, bottomLeadingRadius: corners.left,
            bottomTrailingRadius: corners.right, topTrailingRadius: 0, style: .continuous).path(in: rect)
    }

    func appKitPath(in rect: CGRect) -> CGPath {
        var transform = CGAffineTransform(a: 1, b: 0, c: 0, d: -1, tx: rect.minX, ty: rect.maxY)
        let local = path(in: CGRect(origin: .zero, size: rect.size)).cgPath
        return local.copy(using: &transform) ?? CGMutablePath()
    }

    nonisolated static func islandPath(_ frame: CGRect, stemWidth: CGFloat,
                                       notchDepth: CGFloat, radius: CGFloat) -> CGPath? {
        guard frame.width > 0, frame.height > 0 else { return nil }
        let shape = NotchSilhouette(notchDepth: notchDepth,
            restingRadius: radius, notchWidth: stemWidth)
        var transform = CGAffineTransform(a: 1, b: 0, c: 0, d: -1,
                                          tx: frame.minX, ty: frame.maxY)
        return shape.path(in: CGRect(origin: .zero, size: frame.size)).cgPath.copy(using: &transform)
    }
}

private struct CompactMenuWingClip: ViewModifier {
    var active: Bool
    var height: CGFloat

    @ViewBuilder func body(content: Content) -> some View {
        if active { content.clipShape(MenuWingBounds(height: height)) }
        else { content }
    }

    private struct MenuWingBounds: Shape {
        var height: CGFloat
        func path(in rect: CGRect) -> Path {
            Path(CGRect(x: rect.minX, y: rect.midY - height / 2,
                        width: rect.width, height: height))
        }
    }
}

struct ScreenBarWingsView: View {
    @Bindable var model: ScreenBarWingsModel

    var body: some View {
        ZStack(alignment: .topLeading) {
            if let tray = model.tray {
                // A continuous body joins the wings across the physical notch.
                ScreenBarTrayShape(corners: model.corners)
                    .fill(.black)
                    .frame(width: tray.width, height: tray.height)
                    .position(x: tray.midX, y: model.viewHeight - tray.midY)
            }
            if let left = model.left { chip(left.slot, rect: left.rect, side: .left) }
            if let right = model.right { chip(right.slot, rect: right.rect, side: .right) }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .accessibilityElement(children: .contain)
    }

    /// The hover tell's reach — outward only, never over the bezel.
    static let swellReach: CGFloat = 3
    /// …and its grow — a whisper of scale on the mark itself.
    static let swellScale: CGFloat = 1.18

    /// The slot's mark — a symbol, never words. The ear is a complication
    /// on the bezel: the provider's bare glyph for state, a meter ring
    /// for quota, an SF mark for notices. The words stay in the peek and
    /// in VoiceOver.
    @ViewBuilder
    private func chip(_ slot: ScreenBarWingSlot, rect: CGRect, side: ScreenBarWingSide) -> some View {
        let tint = slot.tone == .neutral ? nil : slot.textColor
        // A dismiss-pull drags the ear off the bezel, fading as it goes.
        let pull = side == .left ? model.leftPull : model.rightPull
        // The tell reaches only outward — inward travel would paint the
        // mark over the bezel.
        let swell = side == .left ? model.leftSwell : model.rightSwell
        let reach = swell ? Self.swellReach * (side == .left ? -1 : 1) : 0
        let compactMenu = model.tray != nil && model.notchDepth > 0
            && rect.width <= ScreenBarGeometry.wingMenuRowExtent + 1e-4
        let showCompactAccessory = compactMenu && !slot.showsSensors
            && slot.accessory != nil && (slot.accessory?.compactTurn == true || !slot.hasMark)
        let minimumRingSeat: CGFloat = 18
        let compactRing = compactMenu && slot.provider != nil
            && (slot.meter != nil || slot.askAge != nil) && !slot.showsSensors
            && rect.width >= minimumRingSeat
        let ringDiameter: CGFloat = compactRing ? 15 : 16
        let minimumMarkWidth = slot.minimumMarkWidth
        let glyphWidth = compactMenu ? max(0, rect.width - 4) : ScreenBarWingGlyph.maxWidth
        let primaryWidth = slot.hasMark ? (slot.glyph == nil ? minimumMarkWidth : glyphWidth) : 0
        let privacy = slot.showsSensors && !compactMenu ? ScreenBarSensorDots.layout(slot.sensors, width: rect.width,
            markWidth: primaryWidth, accessoryWidth: slot.accessory == nil ? 0 : ScreenBarWingAccessory.width) : nil
        let accessoryW: CGFloat = privacy?.accessoryWidth ?? (!compactMenu && slot.accessory != nil
            && rect.width >= ScreenBarView.markMinWidth + ScreenBarWingAccessory.width
            ? ScreenBarWingAccessory.width : 0)
        let markZone = privacy.map {
            CGRect(x: side == .right ? rect.minX + $0.markX : rect.maxX - $0.markX - $0.markWidth,
                   y: rect.minY, width: $0.markWidth, height: rect.height)
        } ?? CGRect(x: rect.minX + (side == .left ? accessoryW : 0), y: rect.minY,
                              width: max(0, rect.width - accessoryW), height: rect.height)
        let showsPrimary = markZone.width + 1e-4 >= max(primaryWidth, minimumMarkWidth)
        let stacksDots = compactMenu && slot.showsSensors && slot.hasMark && showsPrimary
        let markRise = stacksDots ? max(0, 30 - model.notchDepth) / 2 : 0
        let accessoryZone = CGRect(x: privacy.map {
            side == .right ? rect.minX + $0.accessoryX : rect.maxX - $0.accessoryX - accessoryW
        } ?? (side == .left ? rect.minX : markZone.maxX), y: rect.minY,
                                   width: accessoryW, height: rect.height)
        let mark = Group {
            if let image = slot.artwork?.image {
                // Album art — Alcove's media ear: a small rounded tile,
                // the track's own face against the notch black.
                Image(nsImage: image)
                    .resizable()
                    .aspectRatio(contentMode: .fill)
                    .frame(width: 19, height: 19)
                    .clipShape(RoundedRectangle(cornerRadius: 4.5, style: .continuous))
            } else if let glyph = slot.glyph {
                // A menu bar item's own face — a newcomer, or a hidden
                // item that changed — at the bar's own glyph size.
                Image(nsImage: glyph.image)
                    .renderingMode(glyph.template ? .template : .original)
                    .resizable()
                    .aspectRatio(contentMode: .fit)
                    .foregroundStyle(slot.textColor)
                    .frame(maxWidth: glyphWidth, maxHeight: ScreenBarWingGlyph.maxHeight)
            } else if slot.visualizer {
                // The media ear: the island strip's shared bars, not a
                // spectrum. The slot only exists while the track plays;
                // Reduce Motion pins them still, and so does a band
                // nobody can see. Narrow bars keep six inside the
                // artwork tile's width.
                DecorativeBars(live: model.live, color: slot.textColor,
                               barWidth: 2, spacing: 1.2, height: 13)
            } else if let symbol = slot.symbol {
                if compactMenu {
                    Image(systemName: symbol)
                        .resizable()
                        .scaledToFit()
                        .foregroundStyle(slot.textColor)
                        .frame(width: 13, height: 13)
                } else {
                    Image(systemName: symbol)
                        .font(.system(size: 13, weight: .semibold))
                        .foregroundStyle(slot.textColor)
                }
            } else if let meter = slot.meter {
                ring(meter, slot: slot, tint: tint, diameter: ringDiameter)
            } else if let age = slot.askAge {
                // The ask's wait: the quota ear's ring grammar, in the
                // ask's amber, filling toward the loudest stage.
                TimelineView(ScreenBarAskAgeSchedule(age: age)) { context in
                    ring(age.fraction(at: context.date), slot: slot, tint: tint, diameter: ringDiameter)
                }
            } else if let provider = slot.provider {
                glyph(NotchProviderTile.style(for: provider), size: ScreenBarWingSlot.providerMarkSize(width: markZone.width), tint: tint)
            } else if !slot.showsSensors {
                // A slot with words but no mark still holds its claim —
                // the lone dot is the resting grammar.
                Circle().fill(slot.textColor).frame(width: 5, height: 5)
            }
        }
        .scaleEffect(swell && !compactMenu ? Self.swellScale : 1)
        .opacity(1 - min(1, abs(pull) / 40))
        // The privacy dots sit at the ear's inner edge, beside the bezel
        // — the camera LED's own neighbourhood — the accessory at its
        // outer end, and the mark centres in what is left of the zone.
        // A flank too tight for both gives up the accessory first.


        if model.tray != nil {
            // The wash covers the ear's full span — the mark's zone plus
            // the handle's slice on the right; the mark keeps its own
            // rect so it centres left of the handle.
            let wash = side == .right ? (model.rightEar ?? rect) : rect
            ZStack {
                if swell {
                    // The hover tell's body: a light wash over the ear's
                    // own silhouette — square top, the outer bottom
                    // corner rounded like the tray's cap — so the wing
                    // itself answers the pointer, not just the mark.
                    UnevenRoundedRectangle(
                        topLeadingRadius: 0,
                        bottomLeadingRadius: side == .left ? model.corners.left : 0,
                        bottomTrailingRadius: side == .right ? model.corners.right : 0,
                        topTrailingRadius: 0, style: .continuous)
                        .fill(.white.opacity(0.10))
                }
                // An ear the flank shrank below a mark's room draws the
                // cap alone — a glyph that size clips against the edge.
                if showsPrimary {
                    Group {
                        if showCompactAccessory, let accessory = slot.accessory {
                            Image(systemName: accessory.symbol)
                                .resizable()
                                .scaledToFit()
                                .foregroundStyle(ScreenBarWingSlot(text: "", tone: accessory.tone).textColor)
                                .frame(width: 13, height: 13)
                                .accessibilityHidden(true)
                        } else {
                            mark
                        }
                    }
                    .offset(x: markZone.midX - wash.midX + pull
                            + (compactMenu ? 0 : reach), y: -markRise)
                }
                if let accessory = slot.accessory, accessoryW > 0 {
                    accessoryMark(accessory)
                        .scaleEffect(swell ? Self.swellScale : 1)
                        .opacity(1 - min(1, abs(pull) / 40))
                        .offset(x: accessoryZone.midX - wash.midX + pull + reach)
                }
                // The dots outrank the mark for room: a privacy light
                // is never the thing a crowded flank squeezes out.
                if let sensors = slot.sensors, let privacy, privacy.dotWidth > 0 {
                    sensorDots(sensors, diameter: privacy.diameter, spacing: privacy.spacing)
                        .offset(x: (side == .right ? rect.minX + privacy.dotX + privacy.dotWidth / 2
                                    : rect.maxX - privacy.dotX - privacy.dotWidth / 2) - wash.midX + pull)
                        .opacity(1 - min(1, abs(pull) / 40))
                }
            }
            .overlay {
                if compactMenu {
                    if let sensors = slot.sensors, sensors.anyInUse {
                        sensorDots(sensors, diameter: 3, spacing: 1)
                            .offset(x: pull, y: stacksDots ? max(0, model.notchDepth / 2 - 5) : 0)
                            .opacity(1 - min(1, abs(pull) / 40))
                    }
                }
            }
            .frame(width: wash.width, height: compactMenu ? model.notchDepth : wash.height)
            .modifier(CompactMenuWingClip(active: compactMenu, height: model.notchDepth))
            // The wash stays welded to the tray; the mark rides the
            // pull and the outward reach inside it.
            .position(x: wash.midX, y: model.viewHeight - wash.midY)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(Text(slot.text))
        } else if let privacy, let sensors = slot.sensors {
            ZStack {
                if markZone.width >= max(primaryWidth, minimumMarkWidth) {
                    mark.offset(x: markZone.midX - rect.midX)
                }
                if let accessory = slot.accessory, accessoryW > 0 {
                    accessoryMark(accessory).offset(x: accessoryZone.midX - rect.midX)
                }
                sensorDots(sensors, diameter: privacy.diameter, spacing: privacy.spacing)
                    .offset(x: (side == .right ? rect.minX + privacy.dotX + privacy.dotWidth / 2
                                : rect.maxX - privacy.dotX - privacy.dotWidth / 2) - rect.midX)
            }
            .frame(width: rect.width, height: rect.height)
            .background(Capsule(style: .continuous).fill(.black))
            .position(x: rect.midX + pull + reach, y: model.viewHeight - rect.midY)
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(Text(slot.text))
        } else {
            HStack(spacing: ScreenBarSensorDots.inset) {
                if let sensors = slot.sensors, sensors.anyInUse { sensorDots(sensors) }
                if side == .left, let accessory = slot.accessory { accessoryMark(accessory) }
                mark
                if side == .right, let accessory = slot.accessory { accessoryMark(accessory) }
            }
                .padding(.vertical, 4)
                .fixedSize()
                .background(Capsule(style: .continuous).fill(.black))
                .frame(width: rect.width, height: rect.height,
                       alignment: side == .left ? .trailing : .leading)
                .position(x: rect.midX + pull + reach, y: model.viewHeight - rect.midY)
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(Text(slot.text))
        }
    }

    /// The ear's second mark — a symbol a size down, in its own tone.
    private func accessoryMark(_ accessory: ScreenBarWingAccessory, size: CGFloat = ScreenBarWingAccessory.size) -> some View {
        Image(systemName: accessory.symbol)
            .font(.system(size: size, weight: .semibold))
            .foregroundStyle(ScreenBarWingSlot(text: "", tone: accessory.tone).textColor)
            .frame(width: ScreenBarWingAccessory.width)
            .accessibilityHidden(true)
    }

    /// The privacy dots — macOS's own convention in the island's dot
    /// language: green while a camera rolls, orange while a mic is live,
    /// the camera nearest the notch like the hardware LED it mirrors.
    private func sensorDots(_ sensors: NotchSensorState, diameter: CGFloat = ScreenBarSensorDots.diameter,
                            spacing: CGFloat = ScreenBarSensorDots.spacing) -> some View {
        HStack(spacing: spacing) {
            if sensors.cameraInUse {
                Circle().fill(JRBarUI.Tone.done.color)
                    .frame(width: diameter, height: diameter)
            }
            if sensors.microphoneInUse {
                Circle().fill(JRBarUI.Tone.ask.color)
                    .frame(width: diameter, height: diameter)
            }
        }
    }

    /// The quota ear: a thin ring filling to `fraction` — the battery-glyph
    /// grammar every Mac user reads — with the provider's mark inside.
    /// The reset countdown lives in the ear's text and tooltip: a second
    /// arc inside the ring read as a stray line over the mark, so it went.
    /// Sized to the menu bar's own glyphs: an 18 pt ring inked ~20 pt
    /// tall beside Wi-Fi's 11.5 and the battery's 13.5 (measured
    /// 2026-09-22) and made the right ear read heavy. 16 pt keeps the
    /// inner mark — the OpenAI blossom included — legible at 8 pt.
    private func ring(_ fraction: Double, slot: ScreenBarWingSlot, tint: Color?, diameter: CGFloat = 16) -> some View {
        let inset: CGFloat = diameter < 16 ? 0.7 : 0
        return ZStack {
            Circle()
                .inset(by: inset)
                .stroke(.white.opacity(0.22), lineWidth: 1.4)
            Circle()
                .inset(by: inset)
                .trim(from: 0, to: min(1, max(0, fraction)))
                .stroke(tint ?? (slot.provider.map { NotchProviderTile.style(for: $0).accent } ?? .white),
                        style: StrokeStyle(lineWidth: 1.4, lineCap: .round))
                .rotationEffect(.degrees(-90))
            if let provider = slot.provider {
                glyph(NotchProviderTile.style(for: provider), size: 8, tint: tint)
            }
        }
        .frame(width: diameter, height: diameter)
    }

    /// The provider's bare mark in its accent — no badge: the boxed
    /// `ProviderTile` reads as a menu-bar icon where the references draw a
    /// plain mark against the notch extension. The accent is lifted to
    /// 3:1 on the bar's black where it would vanish (Kiro's crimson);
    /// `tint` wins for the attention/alert tones.
    @ViewBuilder
    private func glyph(_ style: ProviderStyle, size: CGFloat, tint: Color? = nil) -> some View {
        let ink = ProviderStyle.table[style.id] == nil ? style.markInk(on: .black) : tint ?? style.markInk(on: .black)
        switch style.mark {
        case .logo(let logo):
            ProviderLogoMark(logo: logo, size: size)
                .foregroundStyle(ink)
        case .symbol(let name):
            Image(systemName: name)
                .font(.system(size: size, weight: .semibold))
                .foregroundStyle(ink)
        case .text(let text):
            Text(text)
                .font(.system(size: size, weight: .semibold, design: .rounded))
                .foregroundStyle(ink)
        }
    }
}
