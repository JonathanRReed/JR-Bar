import AppKit
import Testing
@testable import JRBarApp

/// The divider never takes turns between two lengths. Seen live on the
/// owner's Mac (R7 B2): 83 ↔ 47 pt every 3–4 s for minutes. The plan
/// measured room from the drawn seat, recovery from a resting edge read on
/// a shifted bar, and recovery dropped the only cap that stopped the plan
/// growing back. Every case here runs on a hand-cranked clock against a
/// bar model that parks the divider when it does not fit.
@MainActor
@Suite("Menu Bar — the divider does not alternate lengths", .serialized)
struct MenuBarFitEdgeLoopTests {
    private let row = CGRect(x: 0, y: 0, width: 1512, height: 33)

    private func item(_ id: String, _ x: CGFloat, _ width: CGFloat = 24, overflow: Bool = false) -> MenuBarItem {
        MenuBarItem(id: id, ownerPID: 1234, ownerName: "Example",
                    bounds: CGRect(x: x, y: 4.5, width: width, height: 24),
                    title: nil, windowID: 0, isNativeOverflowControl: overflow)
    }

    /// R7's fixture: the resting edge is first read on a bar shifted
    /// 36 pt left, the shift ends, then real room drops to 200 pt while
    /// the plan wants 218. While parked, no neighbour is readable.
    /// `offRow` parks the divider off the row; otherwise it stays on the
    /// row under macOS's «.
    private func staleRestEpisode(glyph: CGFloat, offRow: Bool) -> (writes: [CGFloat], drawn: Bool) {
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var length: CGFloat = glyph + 30
        var shift: CGFloat = 0
        var trueLimit: CGFloat = 0
        var writes: [CGFloat] = []
        func right() -> CGFloat { 1121 - shift }
        func fits() -> Bool { right() - length >= trueLimit }
        hider.rowRect = { row }
        hider.guessedFitEdge = { 902.5 }
        hider.listItems = {
            guard !fits(), !offRow else { return [] }
            // The « drawn over the divider's glyph.
            return [self.item("Overflow", right() - glyph, 18, overflow: true)]
        }
        hider.controlFrames = {
            let y: CGFloat = fits() || !offRow ? 4.5 : 970
            return .init(hidden: CGRect(x: right() - length, y: y, width: length, height: 24),
                         hiddenGlyph: glyph, minimumGlyph: min(glyph, 17))
        }
        hider.setControlLength = { _, next in length = next; writes.append(next) }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.shuttersSuppressed = true
        hider.spacerCeiling = { .infinity }
        hider.listingIsScanned = { false }
        func ticks(_ seconds: Int) { for _ in 0..<seconds { clock += 1; hider.reconcile() } }

        shift = 36
        ticks(25)
        shift = 0
        ticks(10)
        trueLimit = 1121 - 200
        let before = writes.count
        ticks(120)
        return (Array(writes[before...]), fits())
    }

    @Test("a stale resting edge cannot make the divider take turns between two lengths",
          arguments: [false, true])
    func staleRestDoesNotLoop(offRow: Bool) {
        let episode = staleRestEpisode(glyph: 17, offRow: offRow)
        #expect(episode.writes.count <= 2 * MenuBarWriteBudget.perMinute, "lengths written in two minutes: \(episode.writes)")
        #expect(episode.drawn, "the icon is drawn at the end: \(episode.writes)")
        #expect(MenuBarItemHider.alternatingPair(episode.writes) == nil, "\(episode.writes)")
    }

    /// The four faces and a face with a label: the mark (17), numbers
    /// beside it (30), the usage meters (43), the agents' dots (60), and
    /// the mark with an ask label (17 + 52).
    @Test("every face width settles in a bounded episode", arguments: [17, 30, 43, 60, 69] as [CGFloat])
    func everyFaceSettles(glyph: CGFloat) {
        for offRow in [false, true] {
            let episode = staleRestEpisode(glyph: glyph, offRow: offRow)
            #expect(episode.writes.count <= 2 * MenuBarWriteBudget.perMinute, "glyph \(glyph), offRow \(offRow): \(episode.writes)")
            #expect(MenuBarItemHider.alternatingPair(episode.writes) == nil,
                    "glyph \(glyph), offRow \(offRow): \(episode.writes)")
        }
    }

    @Test("the backstop sees only a real A, B, A, B, A turn-taking")
    func alternationDetector() {
        #expect(MenuBarItemHider.alternatingPair([83, 47, 83, 47, 83]) == 47)
        #expect(MenuBarItemHider.alternatingPair([47, 83, 47, 83, 47]) == 47)
        #expect(MenuBarItemHider.alternatingPair([155, 83, 47, 83, 47, 83]) == 47)
        #expect(MenuBarItemHider.alternatingPair([83, 47, 83, 47]) == nil, "four writes are not yet a loop")
        #expect(MenuBarItemHider.alternatingPair([155, 147, 139, 131, 123]) == nil, "a recovery's steps")
        #expect(MenuBarItemHider.alternatingPair([83, 83, 83, 83, 83]) == nil)
        #expect(MenuBarItemHider.alternatingPair([83, 47, 83, 47, 60]) == nil)
    }

    @Test("a person revealing and hiding again and again never trips the backstop")
    func revealsAreNotALoop() {
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var length: CGFloat = 47
        var writes: [CGFloat] = []
        hider.rowRect = { row }
        hider.guessedFitEdge = { 902.5 }
        hider.listItems = { [] }
        hider.controlFrames = {
            .init(hidden: CGRect(x: 1121 - length, y: 4.5, width: length, height: 24), hiddenGlyph: 17)
        }
        hider.setControlLength = { _, next in length = next; writes.append(next) }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.shuttersSuppressed = true
        hider.spacerCeiling = { .infinity }
        hider.listingIsScanned = { false }
        func ticks(_ seconds: Int) { for _ in 0..<seconds { clock += 1; hider.reconcile() } }
        ticks(10)
        let concealed = length
        for _ in 0..<6 {
            hider.reveal([.hidden])
            ticks(2)
            hider.hide()
            ticks(2)
        }
        #expect(hider.oscillationHold == nil)
        #expect(length == concealed, "\(writes)")
    }

    /// Under Accessibility the listing loop reconciles after every scan
    /// that sees a change; the 1 Hz tick only has to notice our own frame.
    /// At rest it must not re-plan the same listing sixty times a minute.
    @Test("at rest under Accessibility the 1 Hz tick plans nothing until the frame moves")
    func scannedRestIsQuiet() async {
        let hider = MenuBarItemHider()
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var length: CGFloat = 47
        var right: CGFloat = 1121
        var generation = 0
        var plans = 0
        hider.rowRect = { row }
        hider.guessedFitEdge = { 902.5 }
        hider.listItems = { [self.item("Clock", right + 15, 31)] }
        hider.controlFrames = {
            .init(hidden: CGRect(x: right - length, y: 4.5, width: length, height: 24),
                  hiddenGlyph: 17, hasHost: true)
        }
        hider.setControlLength = { _, next in length = next }
        hider.now = { clock }
        hider.barShowing = { true }
        hider.barIsVisible = { true }
        hider.shuttersSuppressed = true
        hider.spacerCeiling = { .infinity }
        hider.listingIsScanned = { true }
        hider.listingGeneration = { generation }
        hider.settleSleep = { _ in }
        hider.refreshListingAfterReflow = { generation += 1; return true }
        hider.onPlan = { _ in plans += 1 }
        func tick() async {
            clock += 1
            hider.timerTick()
            for _ in 0..<4 { await Task.yield() }
        }
        for _ in 0..<60 { await tick() }
        #expect(length == 218)
        let settled = plans
        for _ in 0..<600 { await tick() }
        #expect(plans - settled <= 1, "600 ticks at rest: \(plans - settled) plans")
        // Our own frame moves (an item to our right quits): the tick sees it.
        right = 1159
        await tick()
        #expect(plans - settled >= 1)
    }
}
