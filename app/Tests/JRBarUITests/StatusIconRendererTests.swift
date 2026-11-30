import JRBarTestSupport
import AppKit
import Testing
@testable import JRBarUI

@Suite("Status item icon renderer", .renderProofAppearance)
struct StatusIconRendererTests {
    @Test("session replacement reuses the image while an ask changes it")
    func identitiesDoNotChangeTheImage() {
        let renderer = StatusIconRenderer()
        let first = StatusIconSpec(style: .agents, sessions: [SessionDot(id: "first", state: .working)])
        let image = renderer.image(for: first)
        for index in 0..<500 {
            let next = StatusIconSpec(style: .agents, sessions: [SessionDot(id: "next-\(index)", state: .working)])
            #expect(renderer.image(for: next) === image)
        }
        #expect(renderer.cachedCount == 1)
        let ask = StatusIconSpec(style: .agents, sessions: [SessionDot(id: "first", state: .ask)])
        #expect(renderer.image(for: ask) !== image)
        #expect(renderer.cachedCount == 2)
    }

    static func pixels(_ image: NSImage) -> [UInt8] {
        let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 36, pixelsHigh: 36, bitsPerSample: 8, samplesPerPixel: 4,
                                   hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        image.draw(in: NSRect(x: 0, y: 0, width: 36, height: 36))
        NSGraphicsContext.restoreGraphicsState()
        return Array(UnsafeBufferPointer(start: rep.bitmapData, count: rep.bytesPerRow * 36))
    }

    @Test("the mark stays a template until the cap carries an alert")
    func mark() {
        let renderer = StatusIconRenderer()
        let quiet = StatusIconSpec(style: .mark)
        let ask = StatusIconSpec(style: .mark, markCap: .attention)
        let failed = StatusIconSpec(style: .mark, markCap: .failure)
        #expect(renderer.image(for: quiet).isTemplate)
        #expect(!renderer.image(for: ask).isTemplate)
        #expect(!renderer.image(for: failed).isTemplate)
        #expect(Self.pixels(renderer.image(for: ask)) != Self.pixels(renderer.image(for: failed)))
        #expect(renderer.image(for: quiet) === renderer.image(for: quiet))
        #expect(renderer.image(for: quiet).size.width == 17)
    }

    @Test("saved settings decode to the four current styles")
    func settingNames() {
        for raw in ["mark", "glyph", "glyph_ring", "orbit", "hidden", "unknown"] {
            #expect(StatusIconStyle(setting: raw) == .mark)
        }
        for raw in ["mark_numbers", "compact_percent", "glyph_label", "meters_percent"] {
            #expect(StatusIconStyle(setting: raw) == .markNumbers)
        }
        #expect(StatusIconStyle(setting: nil) == .mark)
        #expect(StatusIconStyle(setting: " Agents ") == .agents)
        #expect(StatusIconStyle(setting: "meters") == .meters)
        #expect(StatusIconStyle.allCases == [.mark, .markNumbers, .agents, .meters])
    }
}

@Suite("Session dots menu bar icon", .renderProofAppearance)
struct StatusSessionDotsTests {
    static func pixels(_ image: NSImage) -> [UInt8] {
        StatusMetersTests.pixels(image)
    }

    static func dots(_ states: [StatusDotState]) -> [SessionDot] {
        states.enumerated().map { SessionDot(id: "s\($0.offset)", state: $0.element,
                                             accentHex: $0.element == .working ? "#2B8FFF" : nil) }
    }

    @Test("no sessions is the mark alone, square like the glyph styles")
    func empty() {
        let spec = StatusIconSpec(style: .agents)
        #expect(StatusIconRenderer.size(for: spec) == StatusIconRenderer.size)
        let image = StatusIconRenderer().image(for: spec)
        #expect(image.size == NSSize(width: 18, height: 18))
        #expect(image.isTemplate, "a mark alone follows the menu bar's own colour")
    }

    @Test("the strip grows one dot per session and caps at six, then prints +n")
    func cap() {
        let six = StatusIconRenderer.size(for: StatusIconSpec(style: .agents, sessions: Self.dots([.working, .working, .working, .working, .working, .working])))
        let five = StatusIconRenderer.size(for: StatusIconSpec(style: .agents, sessions: Self.dots([.idle, .idle, .idle, .idle, .idle])))
        let seven = StatusIconRenderer.size(for: StatusIconSpec(style: .agents, sessions: Self.dots(Array(repeating: .idle, count: 7))))
        #expect(six.height == StatusIconRenderer.barHeight && six.width > five.width)
        #expect(seven.width == six.width + StatusIconRenderer.agentsGap + StatusIconRenderer.overflowWidth(1))
        let renderer = StatusIconRenderer()
        let sixImage = renderer.image(for: StatusIconSpec(style: .agents, sessions: Self.dots(Array(repeating: .done, count: 6))))
        let sevenImage = renderer.image(for: StatusIconSpec(style: .agents, sessions: Self.dots(Array(repeating: .done, count: 7))))
        #expect(Self.pixels(sixImage) != Self.pixels(sevenImage))
    }

    @Test("the dots' order is the spec's order, not re-sorted")
    func ordering() {
        let renderer = StatusIconRenderer()
        let askFirst = renderer.image(for: StatusIconSpec(style: .agents, sessions: Self.dots([.ask, .done]), phase: 0.5))
        let doneFirst = renderer.image(for: StatusIconSpec(style: .agents, sessions: Self.dots([.done, .ask]), phase: 0.5))
        #expect(Self.pixels(askFirst) != Self.pixels(doneFirst), "the first dot is the first session")
    }

    @Test("a working dot carries the provider's accent; only open asks breathe")
    func coloursAndBreathing() {
        let renderer = StatusIconRenderer()
        let working = renderer.image(for: StatusIconSpec(style: .agents, sessions: Self.dots([.working])))
        let plain = renderer.image(for: StatusIconSpec(style: .agents, sessions: [SessionDot(id: "s", state: .working)]))
        #expect(Self.pixels(working) != Self.pixels(plain), "an accent changes the dot")
        #expect(!working.isTemplate && !plain.isTemplate)
        // Only asks move the strip: a working dot's phase is
        // pinned so the picture (and the cache) holds still.
        #expect(StatusDotState.ask.breathes && !StatusDotState.error.breathes)
        #expect(!StatusDotState.working.breathes && !StatusDotState.idle.breathes && !StatusDotState.done.breathes)
        let breathing = StatusIconSpec(style: .agents, sessions: Self.dots([.ask]), phase: 0.9)
        #expect(breathing.cacheKey.phase == 1, "an ask in the strip keeps the clock")
        let still = StatusIconSpec(style: .agents, sessions: Self.dots([.working]), phase: 0.9)
        #expect(still.cacheKey.phase == 0, "a strip with no open ask ignores the clock")
        let a = renderer.image(for: StatusIconSpec(style: .agents, sessions: Self.dots([.ask]), phase: 0.1))
        let b = renderer.image(for: StatusIconSpec(style: .agents, sessions: Self.dots([.ask]), phase: 0.5))
        #expect(Self.pixels(a) != Self.pixels(b), "an ask dot breathes")
    }

    @Test("standing failures stay steady while an unrelated ask breathes")
    func standingFailureIsStatic() {
        let renderer = StatusIconRenderer()
        let a = StatusIconSpec(style: .agents, sessions: Self.dots([.error]), phase: 0.1)
        let b = StatusIconSpec(style: .agents, sessions: Self.dots([.error]), phase: 0.75)
        #expect(a.cacheKey == b.cacheKey)
        #expect(Self.pixels(renderer.image(for: a)) == Self.pixels(renderer.image(for: b)))
        let asking = StatusIconSpec(style: .agents, sessions: Self.dots([.error, .ask]), phase: 0.75)
        #expect(asking.cacheKey.phase != a.cacheKey.phase)
    }

    @Test("the tooltip keeps the headline and adds one line per session, six at most")
    func tooltipLines() {
        let spec = StatusIconSpec(style: .agents, sessions: Self.dots([.ask, .working, .done]))
        let lines = StatusIconRenderer.tooltip(spec, headline: "JR-Bar · Working",
                                               sessionLines: ["a · working 4m · Claude", "b · waiting on you 2m · Codex"])
            .split(separator: "\n").map(String.init)
        #expect(lines == ["JR-Bar · Working", "a · working 4m · Claude", "b · waiting on you 2m · Codex"])
        let many = (1...9).map { "s\($0)" }
        let capped = StatusIconRenderer.tooltip(spec, headline: "JR-Bar", sessionLines: many).split(separator: "\n")
        #expect(capped.count == 7, "headline + six sessions")
        let voice = StatusIconRenderer.accessibilityLabel(spec)
        #expect(voice.contains("needs you") && voice.contains("working") && voice.contains("finished"))
    }
}

@Suite("Menu bar meters", .renderProofAppearance)
struct StatusMetersTests {
    static func meter(_ id: String, _ fraction: Double, approximate: Bool = false) -> StatusMeter {
        StatusMeter(id: id, name: id.capitalized, fraction: fraction, approximate: approximate)
    }

    static func pixels(_ image: NSImage) -> [UInt8] {
        let width = Int(image.size.width * 2), height = Int(image.size.height * 2)
        let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height, bitsPerSample: 8, samplesPerPixel: 4,
                                   hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        image.draw(in: NSRect(x: 0, y: 0, width: image.size.width, height: image.size.height))
        NSGraphicsContext.restoreGraphicsState()
        return Array(UnsafeBufferPointer(start: rep.bitmapData, count: rep.bytesPerRow * height))
    }

    @Test("the strip is menu-bar tall and grows one cell per provider")
    func sizeGrowsWithProviders() {
        let one = StatusIconRenderer.size(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.2)]))
        let two = StatusIconRenderer.size(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.2), Self.meter("codex", 0.5)]))
        let three = StatusIconRenderer.size(for: StatusIconSpec(style: .meters, meters: [
            Self.meter("claude", 0.2), Self.meter("codex", 0.5), Self.meter("gemini", 0.9),
        ]))
        #expect(one.height == StatusIconRenderer.barHeight)
        #expect(two.height == StatusIconRenderer.barHeight)
        #expect(two.width > one.width)
        #expect(three.width > two.width)
        // Every extra provider costs the same: one cell plus its gap.
        #expect(abs((two.width - one.width) - (three.width - two.width)) <= 1)
        #expect(one.width > StatusIconRenderer.size.width, "a metered strip is wider than the old square glyph")
    }

    @Test("meter overflow adds its own width")
    func widths() {
        let meters = [Self.meter("claude", 0.16), Self.meter("codex", 0.83)]
        let bare = StatusIconRenderer.size(for: StatusIconSpec(style: .meters, meters: meters))
        let overflow = StatusIconRenderer.size(for: StatusIconSpec(style: .meters, meters: meters, overflow: 3))
        #expect(overflow.width > bare.width)
        // Nothing to meter yet still leaves a mark to click on.
        #expect(StatusIconRenderer.size(for: StatusIconSpec(style: .meters)).width > 0)
    }

    @Test("a meter turns amber at 80 % and red at 95 %, which drops the template flag")
    func thresholds() {
        #expect(Self.meter("claude", 0.79).warning == .none)
        #expect(Self.meter("claude", 0.80).warning == .amber)
        #expect(Self.meter("claude", 0.94).warning == .amber)
        #expect(Self.meter("claude", 0.95).warning == .red)
        #expect(Self.meter("claude", 1.0).warning == .none)

        let renderer = StatusIconRenderer()
        let calm = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.4)]))
        let amber = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.85)]))
        let red = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.97)]))
        #expect(calm.isTemplate, "a quiet strip follows the menu bar's own colour")
        #expect(!amber.isTemplate)
        #expect(!red.isTemplate)
        #expect(Self.pixels(amber) != Self.pixels(red))
        #expect(StatusIconSpec(style: .meters, meters: [Self.meter("a", 0.5), Self.meter("b", 0.97)]).meterWarning == .red,
                "the worst window sets the strip's warning")
        #expect(StatusIconSpec(style: .meters, meters: [Self.meter("a", 0.5), Self.meter("b", 0.85)]).meterWarning == .amber)
        #expect(StatusIconSpec(style: .meters, meters: [Self.meter("a", 0.5)]).meterWarning == .none)
    }

    @Test("a window with no reading is marked as unread, not drawn as empty")
    func unknownWindow() {
        // `used_pct: null` is the daemon saying "this window exists and
        // nobody measured it". An empty column would read as a window
        // barely touched -- the same confident lie a 0 % bar told.
        let unknown = StatusMeter(id: "codex", name: "Codex", fraction: nil)
        #expect(unknown.isUnknown)
        #expect(unknown.warning == .none, "unread is not a warning, and not a promise either")
        #expect(unknown.readout == "Codex no reading")

        let renderer = StatusIconRenderer()
        let unread = renderer.image(for: StatusIconSpec(style: .meters, meters: [unknown]))
        let empty = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("codex", 0)]))
        let low = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("codex", 0.04)]))
        #expect(Self.pixels(unread) != Self.pixels(empty), "no reading must not look like nothing used")
        #expect(Self.pixels(unread) != Self.pixels(low))
        #expect(unread.size == empty.size, "the column keeps its place in the strip")
        // The strip stays a template: an unread window is not a warning.
        #expect(unread.isTemplate)
        // And it says so out loud.
        #expect(StatusIconRenderer.accessibilityLabel(StatusIconSpec(style: .meters, meters: [unknown])).contains("no reading"))
    }

    /// The alpha down the middle of the first column, top to bottom, with
    /// the strip drawn at 4× so a pixel row is a quarter point. The column
    /// starts after the edge inset, the state dot and its gap.
    static func firstColumnAlpha(_ image: NSImage) -> [UInt8] {
        let scale: CGFloat = 4
        let width = Int(image.size.width * scale), height = Int(image.size.height * scale)
        guard let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height,
                                         bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
                                         colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0) else { return [] }
        rep.size = image.size
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        image.draw(in: NSRect(origin: .zero, size: image.size))
        NSGraphicsContext.restoreGraphicsState()
        let left = StatusIconRenderer.edgeInset + StatusIconRenderer.dotDiameter + StatusIconRenderer.dotGap
        let x = Int(((left + StatusIconRenderer.meterBarWidth / 2) * scale).rounded(.down))
        guard let data = rep.bitmapData else { return [] }
        return (0..<height).map { data[$0 * rep.bytesPerRow + x * 4 + 3] }
    }

    @Test("fully spent meters keep normal ink while near-spent windows still warn")
    func fullySpentMetersAreQuiet() {
        let renderer = StatusIconRenderer()
        let spent = Self.meter("claude", 1.0)
        #expect(spent.warning == .none)
        #expect(spent.readout == "Claude 100% used")
        #expect(renderer.image(for: StatusIconSpec(style: .meters, meters: [spent])).isTemplate)
        #expect(Self.meter("claude", 0.97).warning == .red)
        #expect(Self.meter("claude", 0.85).warning == .amber)
        var confirmed = Self.meter("claude", 0.97)
        confirmed.paceVerdict = .exhausted
        #expect(confirmed.warning == .none)
    }

    @Test("a stale figure fills the same continuous column, faint, and never warns")
    func staleMeter() {
        var stale = Self.meter("claude", 0.5)
        stale.stale = true
        #expect(stale.warning == .none)
        var nearlyFull = Self.meter("claude", 0.97)
        nearlyFull.stale = true
        #expect(nearlyFull.warning == .none, "an old figure cannot turn the strip red")
        #expect(StatusIconSpec(style: .meters, meters: [nearlyFull]).meterWarning == .none)
        #expect(stale.readout == "Claude 50% used (stale)")
        var unread = StatusMeter(id: "grok", name: "Grok", fraction: nil)
        unread.stale = true
        #expect(unread.readout == "Grok no reading (stale)")

        let renderer = StatusIconRenderer()
        let freshImage = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.5)]))
        let staleImage = renderer.image(for: StatusIconSpec(style: .meters, meters: [stale]))
        #expect(staleImage.isTemplate, "a stale column is not a warning")
        #expect(staleImage.size == freshImage.size, "the column keeps its place in the strip")
        #expect(Self.pixels(staleImage) != Self.pixels(freshImage))

        let fresh = Self.firstColumnAlpha(freshImage)
        let faint = Self.firstColumnAlpha(staleImage)
        let track = fresh.filter { $0 > 0 }.min() ?? 0
        let freshFill = fresh.max() ?? 0
        let staleFill = faint.max() ?? 0
        #expect(staleFill > track + 30, "the faint fill still reads above the track: \(staleFill) vs \(track)")
        #expect(staleFill + 30 < freshFill, "and plainly below a fresh fill: \(staleFill) vs \(freshFill)")
        // Continuous: the filled rows are one run from the bottom, and
        // the stale fill covers as many rows as the fresh one.
        let filledRows = faint.indices.filter { faint[$0] > track + 30 }
        let firstFilled = filledRows.first ?? 0
        let lastFilled = filledRows.last ?? 0
        #expect(filledRows.count == lastFilled - firstFilled + 1, "one unbroken fill, no segments")
        let freshRows = fresh.indices.filter { fresh[$0] > track + 30 }
        #expect(abs(freshRows.count - filledRows.count) <= 1, "the same height as a fresh fill")

        // An accent is not drawn for a stale figure, so it does not cost
        // the strip its template colouring.
        var accented = stale
        accented.accentHex = "#D97757"
        #expect(renderer.image(for: StatusIconSpec(style: .meters, meters: [accented])).isTemplate)
        let voice = StatusIconRenderer.accessibilityLabel(StatusIconSpec(style: .meters, meters: [stale]))
        #expect(voice.contains("(stale)"))
    }

    @Test("a live state dot colours the strip; a quiet one leaves it a template")
    func stateDot() {
        let renderer = StatusIconRenderer()
        let meters = [Self.meter("claude", 0.3)]
        let idle = renderer.image(for: StatusIconSpec(style: .meters, meters: meters, dot: .idle))
        let working = renderer.image(for: StatusIconSpec(style: .meters, tintHex: "#00E5FF", meters: meters, dot: .working, phase: 0.5))
        let ask = renderer.image(for: StatusIconSpec(style: .meters, meters: meters, dot: .ask, phase: 0.5))
        let done = renderer.image(for: StatusIconSpec(style: .meters, meters: meters, dot: .done))
        // A failure had no dot at all before 2026-09-10: a crashed run showed
        // the working dot if anything else was running, and the quiet hollow
        // one if nothing was.
        let error = renderer.image(for: StatusIconSpec(style: .meters, meters: meters, dot: .error, phase: 0.2))
        #expect(idle.isTemplate)
        #expect(!working.isTemplate && !ask.isTemplate && !done.isTemplate && !error.isTemplate)
        #expect(Self.pixels(working) != Self.pixels(ask))
        #expect(Self.pixels(ask) != Self.pixels(done))
        #expect(Self.pixels(error) != Self.pixels(ask), "a failure is not an ask")
        #expect(Self.pixels(error) != Self.pixels(done))
        #expect(idle.size == working.size && idle.size == error.size, "the dot never changes the width")
        #expect(StatusDotState.working.animates && StatusDotState.ask.animates && !StatusDotState.error.animates)
        #expect(!StatusDotState.idle.animates && !StatusDotState.done.animates)
        #expect(StatusDotState.error.meaning == "Red dot: something failed.")
        // A standing failure stays red at every phase.
        let lit = renderer.image(for: StatusIconSpec(style: .meters, meters: meters, dot: .error, phase: 0.2))
        let dark = renderer.image(for: StatusIconSpec(style: .meters, meters: meters, dot: .error, phase: 0.75))
        #expect(Self.pixels(lit) == Self.pixels(dark))
        #expect(lit === dark, "a standing failure does not spend redraw work on phase")
    }

    @Test("the breathing phase moves the picture but is bucketed, so 2 Hz costs three images")
    func breathing() {
        let renderer = StatusIconRenderer()
        let meters = [Self.meter("claude", 0.3)]
        func image(_ phase: Double) -> NSImage {
            renderer.image(for: StatusIconSpec(style: .meters, meters: meters, dot: .working, phase: phase))
        }
        #expect(Self.pixels(image(0)) != Self.pixels(image(0.5)))
        #expect(image(0.5) === image(0.51), "a phase inside the bucket is the same image")
        _ = image(0.25); _ = image(0.75)
        #expect(renderer.cachedCount <= 5)
        // A still dot ignores the phase entirely: one image, whatever the clock says.
        let quiet = StatusIconRenderer()
        #expect(quiet.image(for: StatusIconSpec(style: .meters, meters: meters, dot: .done, phase: 0.1))
                === quiet.image(for: StatusIconSpec(style: .meters, meters: meters, dot: .done, phase: 0.9)))
    }

    @Test("meters are cached by bucketed fraction, and a moved meter redraws")
    func caching() {
        let renderer = StatusIconRenderer()
        let a = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.421)]))
        let b = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.429)]))
        let c = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.62)]))
        #expect(a === b)
        #expect(a !== c)
        #expect(renderer.cachedCount == 2)
    }

    @Test("the strip reads itself out for VoiceOver and the tooltip")
    func readout() {
        let spec = StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.16), Self.meter("codex", 0.83, approximate: true)],
                                  overflow: 2, dot: .ask)
        let label = StatusIconRenderer.accessibilityLabel(spec)
        #expect(label.contains("needs you"))
        #expect(label.contains("Claude 16%"))
        #expect(label.contains("Codex ~83%"))
        #expect(label.contains("2 more"))
        #expect(StatusIconRenderer.accessibilityLabel(StatusIconSpec(style: .mark)) == "JR-Bar")
    }

    @Test("the tooltip names the counts, what the dot means and every figure")
    func tooltip() {
        let spec = StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.42), Self.meter("codex", 1.0)],
                                  overflow: 2, dot: .ask)
        let lines = StatusIconRenderer.tooltip(spec, headline: "JR-Bar · Needs input · 2 working · 1 needs you")
            .split(separator: "\n").map(String.init)
        #expect(lines.count == 3)
        #expect(lines[0] == "JR-Bar · Needs input · 2 working · 1 needs you")
        #expect(lines[1] == "Amber dot: something needs you.")
        #expect(lines[2] == "Claude 42% used · Codex 100% used · 2 more")
        // Every dot state says what it means, and none of them repeats another.
        let meanings = StatusDotState.allCases.map(\.meaning)
        #expect(Set(meanings).count == StatusDotState.allCases.count)
        #expect(meanings.allSatisfy { $0.hasSuffix(".") })
        // Nothing to meter: the dot still explains itself.
        let quiet = StatusIconSpec(style: .meters, meters: [], dot: .idle)
        #expect(StatusIconRenderer.tooltip(quiet, headline: "JR-Bar · Idle")
            == "JR-Bar · Idle\nHollow dot: nothing is running.")
        // A glyph style has no dot to explain.
        #expect(StatusIconRenderer.tooltip(StatusIconSpec(style: .mark), headline: "JR-Bar · Idle") == "JR-Bar · Idle")
    }

    @Test("a configured provider colour tints the column, which drops the template flag")
    func accentColours() {
        let renderer = StatusIconRenderer()
        let plain = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.4)]))
        var coloured = Self.meter("claude", 0.4)
        coloured.accentHex = "#112233"
        let tinted = renderer.image(for: StatusIconSpec(style: .meters, meters: [coloured]))
        #expect(plain.isTemplate, "a calm uncoloured strip follows the menu bar")
        #expect(!tinted.isTemplate, "a coloured column cannot be a template image")
        #expect(Self.pixels(plain) != Self.pixels(tinted))
        // A warning still wins over the accent: near-full is red, not brand.
        var hot = Self.meter("claude", 0.97)
        hot.accentHex = "#112233"
        #expect(hot.warning == .red)
        let warned = renderer.image(for: StatusIconSpec(style: .meters, meters: [hot]))
        let warnedPlain = renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", 0.97)]))
        #expect(Self.pixels(warned) == Self.pixels(warnedPlain), "the warning colour is the warning colour")
    }

    @Test("a snoozed ask draws dim and holds still, and is not read as 'needs you'")
    func dimmedSessionDots() {
        let renderer = StatusIconRenderer()
        let snoozed = SessionDot(id: "claude:1", state: .ask, dimmed: true)
        let live = SessionDot(id: "claude:1", state: .ask)
        let still = StatusIconSpec(style: .agents, sessions: [snoozed], phase: 0.0)
        let later = StatusIconSpec(style: .agents, sessions: [snoozed], phase: 0.9)
        // Nothing animates, so the breathing phase is bucketed away: a
        // muted mailbox must not make the strip twitch every frame.
        #expect(still.cacheKey == later.cacheKey)
        let moving = StatusIconSpec(style: .agents, sessions: [live], phase: 0.9)
        #expect(still.cacheKey != moving.cacheKey)
        // A dimmed dot is visibly quieter than a live ask at its bright
        // quarter, but still there — ink, not absence.
        let bright = StatusIconSpec(style: .agents, sessions: [live], phase: 0.25)
        let dimmedInk = Self.ink(renderer.image(for: still))
        #expect(dimmedInk > 0)
        #expect(dimmedInk < Self.ink(renderer.image(for: bright)))
        #expect(StatusIconRenderer.accessibilityLabel(still) == "JR-Bar · 1 snoozed")
        #expect(StatusIconRenderer.accessibilityLabel(moving) == "JR-Bar · 1 needs you")
        // A snoozed ask beside a live ask: one snoozed, one needs you.
        let mixed = StatusIconSpec(style: .agents, sessions: [snoozed, SessionDot(id: "codex:2", state: .ask)])
        #expect(StatusIconRenderer.accessibilityLabel(mixed) == "JR-Bar · 1 needs you · 1 snoozed")
    }

    /// How much ink a strip carries: the fill is opaque, the track is not,
    /// so a taller fill is a bigger number. Enough to tell two levels apart
    /// without asserting pixels.
    static func ink(_ image: NSImage) -> Int {
        let width = Int(image.size.width.rounded(.up)), height = Int(image.size.height.rounded(.up))
        let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: width, pixelsHigh: height, bitsPerSample: 8, samplesPerPixel: 4,
                                   hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
        image.draw(in: NSRect(x: 0, y: 0, width: CGFloat(width), height: CGFloat(height)))
        NSGraphicsContext.restoreGraphicsState()
        let bytes = UnsafeBufferPointer(start: rep.bitmapData, count: rep.bytesPerRow * height)
        return stride(from: 3, to: bytes.count, by: 4).reduce(0) { $0 + Int(bytes[$1]) }
    }

    @Test("a column's level is readable: 1 %, 36 % and 100 % all look different")
    func meterLevelsDiffer() {
        // The fill used to be a capsule of its own, and a capsule cannot be
        // shorter than it is wide: every figure under 29 % drew the same
        // 3.5 pt blob, so Claude at 36 % and Grok at 1 % were the same
        // picture on the real menu bar.
        let renderer = StatusIconRenderer()
        func strip(_ fraction: Double) -> NSImage {
            renderer.image(for: StatusIconSpec(style: .meters, meters: [Self.meter("claude", fraction)]))
        }
        let empty = Self.ink(strip(0)), sliver = Self.ink(strip(0.01))
        let third = Self.ink(strip(0.36)), full = Self.ink(strip(1))
        #expect(empty < sliver, "1 % is not nothing")
        #expect(Double(third) > Double(sliver) * 1.10, "36 % is visibly more than 1 %")
        #expect(full > third, "100 % is visibly more than 36 %")
        #expect(Self.pixels(strip(0.01)) != Self.pixels(strip(0.36)))
    }
}

struct HexColorTests {
    @Test("#RRGGBB parses with or without the hash and round-trips; anything else is nil")
    func parses() throws {
        let cyan = try #require(NSColor(hex: "#00E5FF"))
        #expect(cyan.statusHex == "#00E5FF")
        #expect(NSColor(hex: "  00e5ff\n")?.statusHex == "#00E5FF")
        for bad in ["", "#", "#FFF", "#00E5FF00", "zzzzzz", "#12 456"] {
            #expect(NSColor(hex: bad) == nil, "\(bad)")
        }
    }
}

@Suite("Status dots told apart by shape", .renderProofAppearance)
struct StatusDotShapeTests {
    /// One state's dot drawn in plain ink, so any difference is the outline.
    static func shape(_ state: StatusDotState, phase: Double = 0.5) -> [UInt8] {
        let image = NSImage(size: NSSize(width: 36, height: 36), flipped: false) { _ in
            StatusIconRenderer.drawShapedDot(state, rect: NSRect(x: 6, y: 6, width: 24, height: 24),
                                             color: nil, ink: .black, breath: 1, phase: phase)
            return true
        }
        return StatusIconRendererTests.pixels(image)
    }

    @Test("idle, working, ask, failure and done each have a shape of their own, with no colour to lean on")
    func fiveShapes() {
        let all = StatusDotState.allCases
        for (index, first) in all.enumerated() {
            for second in all[(index + 1)...] {
                #expect(Self.shape(first) != Self.shape(second), "\(first) and \(second) look alike")
            }
        }
    }

    @Test("a held ask and a held failure still differ, which Reduce Motion needs")
    func heldStatesDiffer() {
        #expect(Self.shape(.ask, phase: 0) != Self.shape(.error, phase: 0))
        #expect(Self.shape(.ask, phase: 0.5) != Self.shape(.error, phase: 0.5))
    }

    @Test("the spec carries the choice, so the strip is redrawn when the setting flips")
    func specCarriesIt() {
        let sessions = [SessionDot(id: "a", state: .ask), SessionDot(id: "b", state: .error), SessionDot(id: "c", state: .done)]
        let plain = StatusIconSpec(style: .agents, sessions: sessions)
        let shaped = StatusIconSpec(style: .agents, sessions: sessions, shapes: true)
        #expect(plain != shaped)
        let renderer = StatusIconRenderer()
        #expect(StatusIconRendererTests.pixels(renderer.image(for: plain))
                != StatusIconRendererTests.pixels(renderer.image(for: shaped)))
    }
}
