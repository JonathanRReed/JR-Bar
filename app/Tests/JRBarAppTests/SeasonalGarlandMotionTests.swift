import AppKit
import JRBarCore
import JRBarLEDS
import JRBarTestSupport
import Testing
@testable import JRBarApp

/// The garland follows the Screen Bar: its width whenever the strip's
/// changes, and its light while a programme plays.
@Suite("Seasonal garland motion", .hangGuard)
@MainActor
struct SeasonalGarlandMotionTests {
    private let plan = SeasonLook.previewPlan(.christmas)
    private let places = stride(from: 0.05, through: 0.95, by: 0.1).map { $0 }

    /// A store that says it is Christmas Eve, with no calendar behind it.
    private func christmas() async throws -> SeasonalStore {
        var settings = SeasonalSettings()
        settings.enabled = true
        let day = try #require(Calendar.current.date(from: DateComponents(year: 2026, month: 12, day: 24, hour: 12)))
        let store = SeasonalStore(settings: { settings }, source: .inert, center: NotificationCenter())
        store.clock = { day }
        store.region = "US"
        store.settingsChanged()
        for _ in 0..<3 {
            await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
                DispatchQueue.main.async { store.queue.async { DispatchQueue.main.async { done.resume() } } }
            }
        }
        #expect(store.occasion?.holiday == .christmas)
        return store
    }

    @Test("an ear that grows inside an unchanged window takes the garland with it")
    func followsAnEar() async throws {
        let feed = ScreenBarLightFeed()
        let bar = ScreenBarView(frame: CGRect(x: 0, y: 0, width: 900, height: 80))
        bar.lightFeed = feed
        bar.earRecoveryReduceMotionOverride = true
        func lay(right: CGFloat) {
            bar.updateLayout {
                bar.notchCornerRadius = 8
                bar.wingGeometry = ScreenBarWingGeometry(notchWidth: 185, notchDepth: 32, bandSpan: 900,
                                                         leftExtent: 0, rightExtent: 0)
                bar.islandFrame = CGRect(x: 350, y: 20, width: 185 + right, height: 60)
            }
        }
        lay(right: 0)
        let store = try await christmas()
        defer { store.stop() }
        let overlay = SeasonalBandOverlay(seasonal: store, center: NotificationCenter(), feed: feed,
                                          strip: { bar.bandRect }, surroundings: { (nil, 32) })
        defer { overlay.stop() }
        let before = bar.bandRect
        /// Where the garland's ends and its string are on the screen.
        func hung() throws -> (left: Double, right: Double, y: Double) {
            let garland = try #require(overlay.garland), config = try #require(garland.config)
            let window = try #require(garland.window).frame
            #expect(window == window.integral, "AppKit keeps windows on whole points")
            return (window.minX + config.band.lowerBound, window.minX + config.band.upperBound, window.maxY - config.y + 0.5)
        }
        func expectAtTheStrip() throws {
            let at = try hung(), strip = bar.bandRect
            #expect(abs(at.left - strip.minX) < 1e-9 && abs(at.right - strip.maxX) < 1e-9 && abs(at.y - strip.minY) < 1e-9)
        }
        try expectAtTheStrip()
        let frame = bar.frame

        lay(right: 40)
        #expect(bar.frame == frame && bar.bandRect.width > before.width, "only the strip changed")
        try expectAtTheStrip()
    }

    @Test("a new programme reaches the garland at once, before the bar has installed it")
    func hearsAtOnce() {
        let feed = ScreenBarLightFeed()
        let bar = ScreenBarView(frame: CGRect(x: 0, y: 0, width: 300, height: 80))
        bar.lightFeed = feed
        bar.updateLayout { bar.bandSpan = 200 }
        bar.nextInstallTurn = { await Task.yield() }
        bar.play(plan: plan, anchor: 5)
        #expect(feed.light == .playing(plan, anchor: 5))
        bar.display(colors: plan.finalCodes.map(\.rgb), preservingPendingKeyframes: true)
        #expect(feed.light == .playing(plan, anchor: 5), "the frame clock paints the same plan")
        bar.display(colors: [])
        #expect(feed.light == .dark)
    }

    @Test("a light running along the bar lights the pieces in turn, and each leans as it passes")
    func lightsInTurn() throws {
        let rhythm = SeasonalRhythm.render(plan, places: places, leans: places.map { _ in 1 })
        let loop = try #require(rhythm.loop)
        #expect(loop.repeats && loop.count > 40)
        // On the way out each piece peaks later than the one before it.
        let out = 0...(loop.count / 2)
        let peaks = places.indices.map { i in out.max { loop.levels[$0][i] < loop.levels[$1][i] } ?? 0 }
        #expect(peaks == peaks.sorted() && Set(peaks).count > places.count / 2, "\(peaks)")
        for i in places.indices {
            let levels = loop.levels.map { $0[i] }, swings = loop.swings.map { $0[i] }
            #expect(levels.allSatisfy { (0...1).contains($0) })
            #expect(levels.max()! - levels.min()! > 0.3, "piece \(i) changes")
            #expect(swings.allSatisfy { abs($0) <= SeasonalRhythm.maximumSwing })
            #expect(swings.map(abs).max()! > 0.02, "piece \(i) moves")
        }
    }

    @Test("the loop meets itself, and an entrance hands over to it")
    func seams() throws {
        let lead = LEDSKeyframeTrack(offsetsMs: [0, 900], frames: [Array(repeating: .black, count: 8), plan.loop!.frames[0]])
        let full = LEDSKeyframePlan(lead: lead, loop: plan.loop, loopStartMs: 900, finalCodes: plan.finalCodes)
        let rhythm = SeasonalRhythm.render(full, places: places, leans: places.map { _ in -1 })
        let loop = try #require(rhythm.loop), entrance = try #require(rhythm.lead)
        #expect(loop.start == 0.9 && entrance.start == 0 && !entrance.repeats)
        for i in places.indices {
            #expect(abs(loop.levels.last![i] - loop.levels[0][i]) < 0.02)
            #expect(abs(loop.swings.last![i] - loop.swings[0][i]) < 0.012)
            #expect(abs(entrance.levels.last![i] - loop.levels[0][i]) < 1e-9)
            #expect(abs(entrance.swings.last![i] - loop.swings[0][i]) < 1e-9)
        }
    }

    @Test("a dark bar leaves the garland lit, and a steady one lights it evenly")
    func steady() {
        #expect(SeasonalRhythm.steady([], places: places).restLevels.allSatisfy { $0 == SeasonalRhythm.idleLevel })
        let glow = SeasonalRhythm.steady(Array(repeating: RGB(r: 0.3, g: 0.1, b: 0), count: 8), places: places)
        #expect(glow.loop == nil && glow.lead == nil && glow.restLevels.allSatisfy { $0 == 1 })
        let long = LEDSKeyframeTrack(offsetsMs: [0, 60_000, 120_000], frames: [plan.finalCodes, plan.loop!.frames[9], plan.finalCodes])
        let slow = LEDSKeyframePlan(lead: nil, loop: long, loopStartMs: 0, finalCodes: plan.finalCodes)
        #expect((SeasonalRhythm.render(slow, places: places, leans: places).loop?.count ?? 0) <= SeasonalRhythm.maximumSamples + 1)
    }

    @Test("a strip that changes width carries every piece to its exact place at once", arguments: SeasonalHoliday.allCases)
    func widthNeedsNoSecondMove(_ holiday: SeasonalHoliday) {
        func config(_ width: CGFloat) -> SeasonalGarlandView.Config {
            SeasonalGarland.config(SeasonalOccasion(holiday: holiday, day: 3), stripWidth: width, capRadius: 1)
        }
        func view() -> SeasonalGarlandView {
            SeasonalGarlandView(frame: CGRect(x: 0, y: 0, width: 237, height: SeasonalGarland.hang))
        }
        let moved = view(), still = view()
        moved.update(config(213))
        for width in [CGFloat(214.25), 215.5, 217] { moved.update(config(width)) }
        still.update(config(217))
        #expect(!still.places.isEmpty && moved.places == still.places)
    }

    @Test("every holiday hangs an odd, mirrored row and moves; Reduce Motion, a hidden window and a steady bar hold it still",
          arguments: SeasonalHoliday.allCases)
    func moves(_ holiday: SeasonalHoliday) async {
        let config = SeasonalGarland.config(SeasonalOccasion(holiday: holiday, day: 3), stripWidth: 217, capRadius: 2)
        let row = SeasonLook.Garland(holiday, span: config.span, y: config.y, sag: config.sag, size: config.size).hangings
        let hung = row.filter { $0.role != .light }
        #expect(hung.count % 2 == 1 && hung.count { $0.role == .hero } == 1)
        for piece in hung {
            #expect(hung.contains { abs(($0.top.x + piece.top.x) - (config.span.start + config.span.end)) < 1e-6
                && $0.slot == piece.slot }, "\(holiday): both halves match")
        }

        let view = SeasonalGarlandView(frame: CGRect(x: 0, y: 0, width: 237, height: SeasonalGarland.hang))
        view.stillOverride = false
        view.visibleOverride = true
        view.update(config)
        #expect(!view.isMoving, "a dark bar moves nothing")
        view.screenBarLightChanged(.playing(plan, anchor: CACurrentMediaTime()))
        await view.waitForRhythm()
        #expect(view.isMoving)
        // A slightly wider strip moves the row; nothing stops or is redrawn.
        let picture = view.pictures[0]
        view.update(SeasonalGarland.config(SeasonalOccasion(holiday: holiday, day: 3), stripWidth: 219, capRadius: 2))
        #expect(view.isMoving && picture != nil && view.pictures[0] === picture)
        view.visibleOverride = false
        view.updateMotion()
        #expect(!view.isMoving)
        view.visibleOverride = true
        view.updateMotion()
        await view.waitForRhythm()
        #expect(view.isMoving)
        view.stillOverride = true
        view.updateMotion()
        #expect(!view.isMoving && view.rhythm?.restLevels.allSatisfy { $0 == SeasonalRhythm.idleLevel } == true)
        view.stillOverride = false
        view.screenBarLightChanged(.frame(Array(repeating: RGB(r: 0, g: 0.4, b: 0.1), count: 8)))
        #expect(!view.isMoving)
    }
}
