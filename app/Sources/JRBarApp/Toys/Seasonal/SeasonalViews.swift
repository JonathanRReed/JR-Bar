import AppKit
import JRBarCore
import JRBarUI
import SwiftUI

/// Where a garland hangs along the Screen Bar's lit strip: its string runs
/// from the centre of one rounded end cap to the other, so it starts and
/// ends exactly where the strip does, and its pieces stay inside that span.
/// Derived from the strip's own rect and its cap radius
/// (`ScreenBarGeometry.bandCapRadius`), never a constant of its own, so it
/// follows every notch width and every display.
struct SeasonalGarlandSpan: Equatable {
    var start: Double
    var end: Double

    var length: Double { max(0, end - start) }

    init(start: Double, end: Double) {
        self.start = start
        self.end = end
    }

    /// The span along `band`, the strip's rect in the drawing's coordinates.
    init(band: CGRect) {
        let cap = Double(ScreenBarGeometry.bandCapRadius(band))
        start = Double(band.minX) + cap
        end = Double(band.maxX) - cap
    }

    /// Where `count` pieces, each `halfWidth` either side of its centre,
    /// hang: evenly, the first and last flush inside the ends.
    func centres(count: Int, halfWidth: Double) -> [Double] {
        let first = start + halfWidth
        let last = end - halfWidth
        guard count > 0, last >= first else { return [] }
        guard count > 1 else { return [(first + last) / 2] }
        let pitch = (last - first) / Double(count - 1)
        return (0..<count).map { first + Double($0) * pitch }
    }

    /// The strip under the island, in the island's own coordinates, as
    /// `ScreenBarView` seats it there: the island's body (its frame less
    /// the top shoulders), the end caps tucked inside the corner the
    /// island has at `islandSize` (`ScreenBarGeometry.coupledBand`).
    static func coupledStrip(islandSize: CGSize, notchWidth: CGFloat, notchDepth: CGFloat,
                             restingRadius: CGFloat) -> CGRect {
        let frame = CGRect(origin: .zero, size: islandSize)
        let body = NotchSilhouetteGeometry.body(of: frame, notchWidth: notchWidth, notchDepth: notchDepth)
        let radius = NotchSilhouetteGeometry.radius(size: islandSize, notchDepth: notchDepth,
                                                    restingRadius: restingRadius)
        let room = CGSize(width: islandSize.width, height: islandSize.height + ScreenBarDesign.glowHeight)
        let coupled = ScreenBarGeometry.coupledBand(in: room, island: body, cornerRadius: radius)
        return coupled.band
    }
}

/// The island's measures the card strip needs to find the Screen Bar
/// under it.
struct SeasonalIslandMetrics: Equatable {
    var notchWidth: CGFloat
    var notchDepth: CGFloat
    var restingRadius: CGFloat
    /// The island's black above the card's own frame.
    var topPad: CGFloat
}

/// The garland that hangs from the Screen Bar under the closed notch: its
/// string runs from one of the strip's caps to the other. `SeasonalGarlandView`
/// moves it with the bar's light; this holds its measures, and draws it still
/// for a picture.
struct SeasonalGarland: View {
    let config: SeasonalGarlandView.Config

    /// How far below the band the garland hangs, in points.
    static let hang: CGFloat = 20
    /// Room past each end of the strip for the last lamps' glow.
    static let bleed: CGFloat = 10

    /// The garland under a strip `width` wide, in a view `bleed` wider at
    /// each end. `offset` is how far into the view, right and down, it begins.
    static func config(_ occasion: SeasonalOccasion, stripWidth width: CGFloat, capRadius: CGFloat,
                       offset: CGPoint = .zero) -> SeasonalGarlandView.Config {
        let band = Double(offset.x + bleed)...Double(offset.x + bleed + max(1, width))
        return SeasonalGarlandView.Config(
            occasion: occasion, band: band,
            span: SeasonalGarlandSpan(start: band.lowerBound + Double(capRadius), end: band.upperBound - Double(capRadius)),
            y: 0.5 + Double(offset.y), sag: Double(hang) * 0.16, size: 11.5)
    }

    var body: some View {
        Canvas { context, _ in
            var c = context
            SeasonLook.garland(&c, config.occasion, span: config.span, y: config.y, sag: config.sag, size: config.size,
                               keepClear: config.keepClear)
            if let stand = config.centerpiece {
                SeasonLook.centerpiece(&c, config.occasion, base: stand.base, size: stand.size, phase: 0.4)
            }
        }
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}

/// A garland in a SwiftUI tree: it moves, or stands still in a render proof.
private struct SeasonalGarlandStage: View {
    let config: SeasonalGarlandView.Config
    let source: SeasonalMovingGarland.Source
    @Environment(\.renderSnapshot) private var snapshot

    var body: some View {
        if snapshot {
            SeasonalGarland(config: config)
        } else {
            SeasonalMovingGarland(config: config, source: source).allowsHitTesting(false).accessibilityHidden(true)
        }
    }
}

/// The open notch card's strip: under the Now · Shelf · Agent Overview
/// row, just above the Screen Bar, a garland that runs exactly along the
/// Screen Bar below it, the set's centrepiece at its bottom right, and a
/// word or two when there is one to say ("Night 3", "Alex's birthday").
/// An overlay: the card's layout and size don't change.
struct SeasonalCardStrip: View {
    let occasion: SeasonalOccasion
    /// The island's measures; the strip reads the Screen Bar's span from
    /// them and from the card's size.
    var metrics = SeasonalIslandMetrics(notchWidth: 185, notchDepth: 32, restingRadius: 8, topPad: 36)
    /// The whole card's height, for the island's corner.
    var cardHeight: CGFloat = 300

    /// The Screen Bar's span under a card `width` wide and `height` tall.
    static func span(cardWidth width: CGFloat, cardHeight height: CGFloat,
                     metrics: SeasonalIslandMetrics) -> SeasonalGarlandSpan {
        let island = CGSize(width: width, height: height + metrics.topPad)
        let strip = SeasonalGarlandSpan.coupledStrip(islandSize: island, notchWidth: metrics.notchWidth,
                                                     notchDepth: metrics.notchDepth,
                                                     restingRadius: metrics.restingRadius)
        return SeasonalGarlandSpan(band: strip)
    }

    var body: some View {
        GeometryReader { proxy in
            let size = proxy.size
            let span = Self.span(cardWidth: size.width, cardHeight: cardHeight, metrics: metrics)
            let piece = min(24, max(0, Double(size.height) - 6))
            // The centrepiece stands at the span's right end, inside it:
            // the widest (a menorah, a kinara) is about 0.6 of its height
            // either side of its centre.
            let centreX = span.end - piece * 0.6
            // A caption takes its room from the garland's pieces, never
            // its string: about six points a letter at the caption size.
            let captionRoom = min(span.length * 0.46, occasion.caption.map { Double($0.count) * 7 + 12 } ?? 0)
            let clearFrom = centreX - piece * 0.62 - 6 - captionRoom
            ZStack(alignment: .bottomTrailing) {
                SeasonalGarlandStage(config: SeasonalGarlandView.Config(
                    occasion: occasion, band: span.start...max(span.start, span.end), span: span, y: 2,
                    sag: Double(size.height) * 0.12, size: min(12, Double(size.height) * 0.42),
                    keepClear: clearFrom...max(clearFrom, span.end),
                    centerpiece: .init(base: CGPoint(x: centreX, y: Double(size.height) - 3), size: piece)), source: .screenBar)
                if let caption = occasion.caption {
                    // The island is black in both appearances; the ink
                    // goes inside the type style, which brings its own.
                    Text(caption)
                        .foregroundStyle(Color.white.opacity(0.84))
                        .jrbarType(.caption)
                        .lineLimit(1)
                        .frame(maxWidth: max(0, captionRoom - 4), alignment: .trailing)
                        .padding(.trailing, Double(size.width) - centreX + piece * 0.62 + 4)
                        .padding(.bottom, 8)
                }
            }
            .frame(width: size.width, height: size.height)
        }
        .allowsHitTesting(false)
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(occasion.caption ?? occasion.holiday.displayName)
    }
}

/// The small mark beside the Utilities & Toys header while a set is
/// on, and each holiday's icon in the Settings list.
struct SeasonalAccent: View {
    let holiday: SeasonalHoliday
    var day = 3
    var size: CGFloat = 18

    var body: some View {
        Canvas { context, canvasSize in
            var c = context
            SeasonLook.accent(&c, holiday, at: CGPoint(x: canvasSize.width / 2, y: canvasSize.height / 2),
                              size: Double(min(canvasSize.width, canvasSize.height)), day: day)
        }
        .frame(width: size, height: size)
        .accessibilityHidden(true)
    }
}

/// The buddy's seasonal piece in the wardrobe's box (`SeasonOutfit`).
struct SeasonalOutfitPiece: View {
    let holiday: SeasonalHoliday

    var body: some View {
        Canvas { context, size in
            var c = context
            SeasonOutfit.draw(&c, holiday, in: CGRect(origin: .zero, size: size))
        }
        .frame(width: SeasonOutfit.box.width, height: SeasonOutfit.box.height)
        .allowsHitTesting(false)
    }
}

// MARK: Settings

/// The picker previews the notch without changing the active occasion: the
/// notch, a light running along the strip under it, and the garland keeping
/// time with that light.
struct SeasonalNotchPreview: View {
    let holiday: SeasonalHoliday

    private static let strip: CGFloat = 200

    var body: some View {
        let config = SeasonalGarland.config(SeasonalOccasion(holiday: holiday), stripWidth: Self.strip, capRadius: 2)
        VStack(spacing: 0) {
            UnevenRoundedRectangle(bottomLeadingRadius: 9, bottomTrailingRadius: 9)
                .fill(.black)
                .frame(width: Self.strip + 12, height: 18)
                .overlay(alignment: .bottom) {
                    SeasonalPreviewStrip(holiday: holiday).frame(width: Self.strip, height: 4)
                }
            SeasonalGarlandStage(config: config, source: .preview)
                .frame(width: Self.strip + 2 * SeasonalGarland.bleed, height: SeasonalGarland.hang)
        }
        .padding(.horizontal, 12)
        .padding(.bottom, 6)
        .background(.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.control))
        .accessibilityHidden(true)
    }
}

/// The preview's strip of light, from the same programme its garland follows.
private struct SeasonalPreviewStrip: View {
    let holiday: SeasonalHoliday
    @Environment(\.renderSnapshot) private var snapshot
    @Environment(\.ledPreviewsHeld) private var held
    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    var body: some View {
        TimelineView(.animation(minimumInterval: 1.0 / 30, paused: snapshot || held || reduceMotion)) { _ in
            let colors = SeasonLook.previewColors(holiday, at: snapshot ? nil : CACurrentMediaTime())
            Capsule().fill(LinearGradient(colors: colors.map { Color(red: $0.r, green: $0.g, blue: $0.b) },
                                          startPoint: .leading, endPoint: .trailing))
        }
    }
}

struct SeasonalSettingsSection: View {
    let toys: ToysStore
    var showsHeading = true

    private var settings: SeasonalSettings { toys.state.seasonal }

    @ViewState private var previewHoliday = SeasonalHoliday.christmas

    private var status: String {
        guard settings.enabled else { return "Off" }
        if toys.seasonal.calendarAccess == .granted && toys.seasonal.reading == nil { return "Checking dates" }
        if let occasion = toys.seasonal.occasion { return "On · " + occasion.holiday.displayName }
        return "On · No occasion today"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
            if showsHeading { SettingsFeatureHeading(
                title: "Holidays", symbol: "sparkles",
                purpose: SettingsWords.holidays, status: status, compact: true
            ) {
                Toggle(
                    "Holidays",
                    isOn: Binding(
                        get: { settings.enabled },
                        set: { toys.state.seasonal.enabled = $0 })
                ).labelsHidden().toggleStyle(.switch)
            }
            }
            if settings.enabled { FeatureNote(line: toys.seasonal.sourceLine) }
            SettingGroup("Preview") {
                LabeledContent {
                    Picker("Preview holiday", selection: $previewHoliday) {
                        ForEach(SeasonalHoliday.allCases) { holiday in
                            Text(holiday.displayName).tag(holiday)
                        }
                    }.labelsHidden().pickerStyle(.menu).fixedSize()
                } label: {
                    SettingLabel(title: SettingsFormRows.previewHoliday.title)
                }
                let date = Text(previewHoliday.when)
                    .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.callout)
                ViewThatFits(in: .horizontal) {
                    HStack(spacing: JRBarTokens.Space.md) {
                        SeasonalNotchPreview(holiday: previewHoliday)
                        date.fixedSize()
                    }
                    VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
                        SeasonalNotchPreview(holiday: previewHoliday)
                        date.fixedSize(horizontal: false, vertical: true)
                    }
                }.frame(maxWidth: .infinity, alignment: .leading)
            }
            SettingsFeatureMoreOptions(id: "seasonal") {
                SettingGroup("Holidays") {
                    ForEach(SeasonalHoliday.allCases) { holiday in holidayRow(holiday) }
                }
                if settings.isOn(.birthday) {
                    SettingGroup("Birthdays") { birthdays }
                }
            }
        }
        .environment(\.featureRowAnchors, true)
        .id(SettingsStore.groupAnchor("Seasonal touches"))
    }

    private func holidayRow(_ holiday: SeasonalHoliday) -> some View {
        Toggle(
            isOn: Binding(
                get: { settings.isOn(holiday) },
                set: { toys.state.seasonal.set(holiday, on: $0) })
        ) {
            HStack(spacing: 10) {
                SeasonalAccent(holiday: holiday, size: 22)
                SettingLabel(title: holiday.displayName, subtitle: holiday.when)
                if toys.seasonal.occasion?.holiday == holiday {
                    StatusBadge("Today", tone: .live)
                }
            }
        }
    }

    @ViewBuilder private var birthdays: some View {
        VStack(alignment: .leading, spacing: 6) {
            let people = toys.seasonal.people
            Text(
                people.isEmpty
                    ? "No birthdays found. Allow Calendar access in Notch & Shelf to choose people. Names stay on this Mac."
                    : "Choose whose birthdays to celebrate. Names stay on this Mac."
            )
            .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption)
            .fixedSize(horizontal: false, vertical: true)
            ForEach(people.prefix(40)) { person in
                Toggle(
                    isOn: Binding(
                        get: { toys.state.seasonal.celebrates(person.id) },
                        set: { on in
                            toys.state.seasonal.celebrated.removeAll { $0.id == person.id }
                            if on { toys.state.seasonal.celebrated.append(person) }
                        })
                ) {
                    SettingLabel(title: person.name, subtitle: "Celebrate this person's birthday.")
                }
            }
        }
        .padding(.leading, 32)
    }
}

// MARK: The closed notch's garland window

/// Hangs the garland under the Screen Bar while the notch is closed.
///
/// A click-through window of its own, placed under the band's panel and
/// moved with it, so the notch and the band keep every size, shape and
/// motion they had: the garland is an overlay only. The Screen Bar tells it
/// when the strip moves or changes width (`ScreenBarLightFeed`: an ear that
/// grows does so inside a window that keeps its frame), and the windows'
/// own notifications say when either is shown or hidden. It stands down
/// while the island is open (the card has its own strip) or nothing is in
/// season.
@MainActor
final class SeasonalBandOverlay: ScreenBarLightFollower {
    private let seasonal: SeasonalStore
    private let center: NotificationCenter
    private let feed: ScreenBarLightFeed
    private var window: NSPanel?
    private(set) var garland: SeasonalGarlandView?
    private var observers: [NSObjectProtocol] = []
    /// Where the strip and the island are; tests supply their own.
    private let strip: () -> NSRect?
    private let surroundings: () -> (island: NSRect?, notchDepth: CGFloat)

    init(seasonal: SeasonalStore, center: NotificationCenter = .default, feed: ScreenBarLightFeed = .shared,
         strip: @escaping () -> NSRect? = { SeasonalBandOverlay.stripScreenRect },
         surroundings: @escaping () -> (island: NSRect?, notchDepth: CGFloat) = {
             let depth = ScreenBarGeometry.preferredScreen().map { ScreenBarGeometry.notchDepth(of: $0) } ?? 0
             return (ScreenBarGeometry.islandScreenRect, depth)
         }) {
        self.seasonal = seasonal
        self.center = center
        self.feed = feed
        self.strip = strip
        self.surroundings = surroundings
        track()
    }

    /// Re-arm on every change of the day's occasion.
    private func track() {
        withObservationTracking {
            _ = seasonal.occasion
        } onChange: { [weak self] in
            DispatchQueue.main.async {
                MainActor.assumeIsolated {
                    self?.sync()
                    self?.track()
                }
            }
        }
        sync()
    }

    func sync() {
        guard seasonal.occasion != nil else {
            stop()
            return
        }
        if observers.isEmpty {
            let names: [Notification.Name] = [NSWindow.didMoveNotification, NSWindow.didResizeNotification,
                                              NSWindow.didChangeOcclusionStateNotification,
                                              NSWindow.didChangeScreenNotification]
            for name in names {
                observers.append(center.addObserver(forName: name, object: nil, queue: .main) { [weak self] note in
                    let isBand = note.object is ScreenBarPanel || note.object is NotchIslandWindow
                    guard isBand else { return }
                    MainActor.assumeIsolated { self?.place() }
                })
            }
            feed.follow(self)
        }
        place()
    }

    func stop() {
        for observer in observers { center.removeObserver(observer) }
        observers.removeAll()
        feed.leave(self)
        if let garland { feed.leave(garland) }
        window?.orderOut(nil)
        window = nil
        garland = nil
    }

    func screenBarLightChanged(_ light: ScreenBarLight) {}
    func screenBarBandMoved() { place() }

    /// Where the garland's window goes: under the lit strip's lower edge,
    /// `SeasonalGarland.bleed` past each end of it, or nil while there is no
    /// strip, the island is open, or nothing is in season. `strip` is the
    /// Screen Bar's own band rect on screen (`stripScreenRect`), so the
    /// string's ends meet its caps.
    static func frame(strip: NSRect?, island: NSRect?, notchDepth: CGFloat) -> NSRect? {
        guard let strip, strip.width > 1 else { return nil }
        if let island, island.height > notchDepth + 12 { return nil }
        return NSRect(x: strip.minX - SeasonalGarland.bleed, y: strip.minY - SeasonalGarland.hang,
                      width: strip.width + 2 * SeasonalGarland.bleed, height: SeasonalGarland.hang)
    }

    /// The Screen Bar's lit strip on screen, read off its view, or nil
    /// while the band is ordered out.
    static var stripScreenRect: NSRect? {
        for window in NSApp?.windows ?? [] where window is ScreenBarPanel {
            guard window.isVisible, let view = window.contentView as? ScreenBarView,
                  !view.bandRect.isEmpty else { continue }
            return window.convertToScreen(view.convert(view.bandRect, to: nil))
        }
        return nil
    }

    private func place() {
        guard let occasion = seasonal.occasion else { return stop() }
        let around = surroundings()
        guard let strip = strip(),
              let frame = Self.frame(strip: strip, island: around.island, notchDepth: around.notchDepth) else {
            // Asked on every tick of an opening card: hide it once.
            if let window, window.isVisible { window.orderOut(nil) }
            return
        }
        let panel = window ?? makeWindow()
        // AppKit keeps windows on whole points. The garland takes up the rest
        // inside its own, or it would step as the strip glides into its seat.
        let whole = frame.integral
        if panel.frame != whole { panel.setFrame(whole, display: false) }
        garland?.update(SeasonalGarland.config(occasion, stripWidth: strip.width,
                                               capRadius: ScreenBarGeometry.bandCapRadius(strip),
                                               offset: CGPoint(x: frame.minX - whole.minX, y: whole.maxY - frame.maxY)))
        // Through the guarded presenter, so a test process never orders
        // a real window in.
        if !panel.isVisible { WindowPresenter.automatic.order(panel) }
    }

    private func makeWindow() -> NSPanel {
        let panel = NSPanel(contentRect: .zero, styleMask: [.borderless, .nonactivatingPanel],
                            backing: .buffered, defer: true)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.ignoresMouseEvents = true
        panel.collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        panel.hidesOnDeactivate = false
        panel.isReleasedWhenClosed = false
        panel.animationBehavior = .none
        panel.title = "JR-Bar seasonal garland"
        panel.level = NSWindow.Level(rawValue: NSWindow.Level.statusBar.rawValue + 2)
        let garland = SeasonalGarlandView(frame: .zero)
        panel.contentView = garland
        self.garland = garland
        window = panel
        feed.follow(garland)
        return panel
    }
}
