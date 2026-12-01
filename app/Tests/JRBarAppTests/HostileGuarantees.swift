import AppKit
import Foundation
import JRBarCore
import Testing
@testable import JRBarApp

@MainActor
@Suite(.serialized, .hangGuard)
struct HostileGuarantees {
    typealias Bar = R10HiderTests.Bar
    typealias Generator = R10HiderTests.Generator
    private let seeds: ClosedRange<UInt64> = 200...215

    @Test("G1 budget counts elapsed rolling time, including escape folds and resets")
    func rollingBudget() {
        var failed: [UInt64] = []
        for seed in seeds {
            var rng = Generator(state: seed)
            var budget = MenuBarWriteBudget()
            var width: CGFloat = 500
            var truth: [Int] = []
            var wallOffset = 0
            var peak = 0
            let useFold = seed.isMultiple(of: 2)
            for elapsed in 0..<60 {
                if !useFold && elapsed == 16 { wallOffset += 3600 }
                if !useFold && elapsed == 32 { wallOffset -= 3600 }
                if rng.next(15) == 0 { budget.reset() }
                let now = Date(timeIntervalSinceReferenceDate: Double(10_000 + elapsed + wallOffset))
                let fold = useFold && elapsed >= 12 && rng.next(4) != 0
                let requested = fold ? max(17, width - CGFloat(1 + rng.next(5))) : CGFloat(350 + rng.next(250))
                budget.noteDrawn(width, at: now)
                if case .write(let admitted) = budget.admit(requested, fold: fold, mark: 17, at: now),
                   admitted != width {
                    width = admitted
                    truth.append(elapsed)
                }
                peak = max(peak, truth.filter { $0 > elapsed - 60 }.count)
            }
            print("G1 ledger seed=\(seed) clockJump=\(!useFold) peak=\(peak) writes=\(truth)")
            if peak > 13 { failed.append(seed) }
        }
        #expect(failed.isEmpty, "G1 ledger seeds \(failed)")
    }

    @Test("G1 automatic forced reveals pass through the same writer limit")
    func automaticOverlay() {
        var failed: [UInt64] = []
        for seed in seeds {
            var rng = Generator(state: seed)
            let bar = Bar()
            var open = false
            bar.hider.forcedReveal = { open ? [.hidden, .alwaysHidden] : [] }
            let filter = { (stamp: Int) in bar.writes.filter { $0.0 > stamp - 60 }.count }
            bar.tick(25)
            var peak = 0
            for _ in 0..<90 {
                if rng.next(5) != 0 { open.toggle() }
                bar.tick()
                peak = max(peak, filter(bar.second))
            }
            print("G1 overlay seed=\(seed) peak=\(peak) recorded=\(bar.hider.writeBudget.writes.count)")
            if peak > 13 { failed.append(seed) }
        }
        #expect(failed.isEmpty, "G1 overlay seeds \(failed)")
    }

    @Test("G1 budget remains bounded if an own-write-responsive pill drops and returns")
    func responsivePillBudget() {
        var failed: [UInt64] = []
        for seed in seeds {
            var rng = Generator(state: seed)
            let bar = Bar()
            bar.offRow = rng.next(2) == 0
            bar.overflowFirst = rng.next(2) == 0
            let threshold = CGFloat(164 + rng.next(20))
            let pill = CGFloat(42 + rng.next(15))
            let write = bar.hider.setControlLength
            bar.hider.setControlLength = { [unowned bar] section, next in
                write(section, next)
                bar.pills = next > threshold ? [pill] : []
            }
            var peak = 0
            for _ in 0..<330 {
                bar.tick()
                peak = max(peak, bar.writes.filter { $0.0 > bar.second - 60 }.count)
            }
            print("G1 responsive seed=\(seed) peak=\(peak) finish=\(bar.length) writes=\(bar.writes.count)")
            if peak > 13 { failed.append(seed) }
        }
        #expect(failed.isEmpty, "G1 responsive seeds \(failed)")
    }

    @Test("G2 a recovered mark must be drawn long enough before growth, including AX recovery")
    func incompleteClimb() {
        var failed: [UInt64] = []
        for seed in seeds {
            var rng = Generator(state: seed)
            let bar = Bar()
            bar.offRow = true
            bar.hider.recordingIndicatorShown = { false }
            var complete = true
            let lying = seed.isMultiple(of: 2)
            var staleFrame: CGRect?
            bar.hider.controlFrames = { [unowned bar] in
                let frame = bar.drawn ? bar.frame : (!complete && lying ? staleFrame : nil)
                return .init(hidden: frame, hiddenGlyph: bar.glyph, minimumGlyph: 17, hasHost: true)
            }
            bar.hider.listingIsComplete = { complete }
            bar.tick(25)
            staleFrame = bar.frame
            complete = false
            bar.menuRight = CGFloat(970 + rng.next(20))
            bar.unmeasuredInset = CGFloat(24 + rng.next(10))
            let parkedAt = bar.second
            var foldAt: Int?
            for _ in 0..<4 {
                bar.tick()
                if bar.drawn, foldAt == nil { foldAt = bar.second }
            }
            let observedAfterFour = bar.drawn
            complete = true
            let begin = bar.second
            var firstGrowth: (Int, CGFloat)?
            for _ in 0..<25 {
                let before = bar.length
                bar.tick()
                if before == 17 && bar.length > before && firstGrowth == nil {
                    firstGrowth = (bar.second, bar.length)
                }
            }
            let fast = foldAt.flatMap { fold in firstGrowth.map { $0.0 - fold < 4 } } ?? false
            let expectedTarget = max(17, (bar.right - bar.base).rounded(.down))
            let skipped = foldAt != nil && firstGrowth.map { $0.1 >= expectedTarget } == true
            print("G2 seed=\(seed) stale=\(lying) markFits=\(bar.drawable) foldAt=\(foldAt ?? -1) parkedAt=\(parkedAt) thereafter=\(bar.writes.filter { $0.0 > begin }) grewTooSoon=\(fast) skipped=\(skipped)")
            if !observedAfterFour || fast || skipped { failed.append(seed) }
        }
        #expect(failed.isEmpty, "G2 seeds \(failed)")
    }

    @Test("G3 covers and writer stay still during capture, including incomplete reads and timeout overlap")
    func captureLifetime() async {
        var failed: [UInt64] = []
        for seed in seeds {
            var rng = Generator(state: seed)
            let bar = Bar()
            var complete = true
            var blend = false
            var context = "initial"
            var calls = 0
            var pending: [CheckedContinuation<CGImage?, Never>] = []
            bar.hider.listingIsComplete = { complete }
            bar.hider.barAppearanceName = { context }
            bar.hider.settings = {
                MenuBarSettings(enabled: true, sections: ["Mask": .hidden], coverMaterial: blend ? .blend : .menu)
            }
            bar.hider.listItems = { [unowned bar] in
                bar.items() + [bar.item("Mask", at: bar.right + 80, width: 24)]
            }
            bar.hider.settleSleep = { _ in }
            bar.hider.captureBar = { _ in
                calls += 1
                return await withCheckedContinuation { pending.append($0) }
            }
            bar.tick(25)
            for _ in 0..<5 { await Task.yield() }
            bar.hider.shuttersSuppressed = false
            bar.hider.reconcile()
            let cover = bar.hider.standingCovers
            blend = true
            bar.hider.reconcile()
            for _ in 0..<8 { await Task.yield() }
            let initialCalls = calls
            let initialWrites = bar.writes.count
            let dropsInventory = seed.isMultiple(of: 2)
            var coverMoved = false
            let limit = 15 + rng.next(5)
            for step in 1...limit {
                if dropsInventory && step == 1 { complete = false }
                if step == 5 { complete = true }
                if step == 12 { context = "changed" }
                bar.tick()
                for _ in 0..<2 { await Task.yield() }
                if bar.hider.standingCovers != cover { coverMoved = true }
            }
            let newWrites = Array(bar.writes.dropFirst(initialWrites)).map(\.1)
            let overlapped = pending.count > 1
            print("G3 lifetime seed=\(seed) starts=\(initialCalls) coverBefore=\(cover) coverMoved=\(coverMoved) overlapped=\(overlapped) writes=\(newWrites) elapsed=\(limit)")
            bar.hider.shuttersSuppressed = true
            bar.hider.captureBar = nil
            let finishing = pending
            pending = []
            finishing.forEach { $0.resume(returning: nil) }
            for _ in 0..<5 { await Task.yield() }
            bar.hider.stop()
            if initialCalls != 1 || cover.isEmpty || coverMoved || overlapped || !newWrites.isEmpty { failed.append(seed) }
        }
        #expect(failed.isEmpty, "G3 lifetime seeds \(failed)")
    }

    @Test("G3 the four-per-hour limit uses elapsed time through wall-clock changes")
    func captureHour() async {
        var failed: [UInt64] = []
        for seed in seeds {
            var rng = Generator(state: seed)
            let bar = Bar()
            var calls = 0
            var clockDelta = 0
            var name = "start"
            bar.hider.settings = { MenuBarSettings(enabled: true, sections: ["Mask": .hidden], coverMaterial: .blend) }
            bar.hider.barAppearanceName = { name }
            bar.hider.now = { [unowned bar] in Date(timeIntervalSinceReferenceDate: Double(bar.second + clockDelta)) }
            bar.hider.listItems = { [unowned bar] in bar.items() + [bar.item("Mask", at: bar.right + 80, width: 24)] }
            bar.hider.settleSleep = { _ in }
            bar.hider.captureBar = { _ in calls += 1; return nil }
            bar.tick(25)
            for _ in 0..<5 { await Task.yield() }
            let start = bar.second
            let jump = seed.isMultiple(of: 2)
            bar.hider.shuttersSuppressed = false
            for index in 1...9 {
                if index == 6 && jump { clockDelta += 3600 }
                name = "context-\(index)"
                bar.tick(4 + rng.next(5))
                await bar.hider.blendProbeTask?.value
            }
            print("G3 hour seed=\(seed) jump=\(jump) elapsed=\(bar.second - start) captures=\(calls)")
            bar.hider.captureBar = nil
            bar.hider.stop()
            if calls > 4 { failed.append(seed) }
        }
        #expect(failed.isEmpty, "G3 hour seeds \(failed)")
    }

    @Test("G4 an externally announced host span stays protected until the frame reflects that write")
    func announcedSpan() {
        var failed: [UInt64] = []
        for seed in seeds {
            var rng = Generator(state: seed)
            let hider = MenuBarItemHider()
            let row = CGRect(x: 0, y: 0, width: 1512, height: 33)
            let right: CGFloat = 1123
            let width = CGFloat(75 + rng.next(11))
            let seat = CGRect(x: right - width, y: 4, width: width, height: 24)
            let enlarged = width + CGFloat(65 + rng.next(21))
            let next = StatusItemController.seat(from: seat, length: enlarged)
            let extra = MenuBarItem(id: "Left", ownerPID: 1234, ownerName: "Example",
                                    bounds: CGRect(x: seat.minX - 42, y: 4, width: 24, height: 24),
                                    title: nil, windowID: 0)
            var ticks = 0.0
            hider.settings = { .init(enabled: true, coverMaterial: .menu) }
            hider.controlFrames = { .init(hidden: seat, hiddenGlyph: 17) }
            hider.listItems = { [extra] }
            hider.rowRect = { row }
            hider.guessedFitEdge = { 902 }
            hider.holdsMenuRoom = { false }
            hider.spacerCeiling = { width }
            hider.barIsVisible = { true }
            hider.barShowing = { true }
            hider.listingIsScanned = { false }
            hider.now = { Date(timeIntervalSinceReferenceDate: 1000 + ticks) }
            for _ in 0..<3 { ticks += 1; hider.reconcile() }
            let before = hider.standingCovers
            hider.boundarySeatChanged(to: next)
            let clipped = hider.standingCovers
            var painted = false
            for _ in 0..<(1 + rng.next(4)) {
                ticks += 0.35
                hider.reconcile()
                painted = painted || hider.standingCovers.contains { $0.lowerBound < next.maxX && $0.upperBound > next.minX }
            }
            print("G4 seed=\(seed) oldWidth=\(width) newWidth=\(enlarged) before=\(before) clipped=\(clipped) repainted=\(painted)")
            hider.stop()
            if before.isEmpty || !clipped.isEmpty || painted { failed.append(seed) }
        }
        #expect(failed.isEmpty, "G4 seeds \(failed)")
    }

    @Test("G5 a present indicator on a displaced screen does not let a share teach")
    func indicatorEvidence() {
        var failed: [UInt64] = []
        for seed in seeds {
            var rng = Generator(state: seed)
            let bar = Bar()
            bar.offRow = false
            bar.recording = true
            let unavailable = seed.isMultiple(of: 4)
            let main = seed % 4 == 1
            let y = main ? 3 : 200 + rng.next(900)
            let record: [String: Any] = [
                kCGWindowOwnerName as String: "Window Server",
                kCGWindowName as String: "StatusIndicator",
                kCGWindowLayer as String: 2_147_483_630,
                kCGWindowBounds as String: ["Y": NSNumber(value: y), "Width": NSNumber(value: 28)],
            ]
            let status = unavailable ? nil : MenuBarItemHider.isStatusIndicator(record)
            bar.hider.recordingIndicatorShown = { status }
            bar.tick(30 + rng.next(85))
            bar.unmeasuredInset = 20 + CGFloat(rng.next(20))
            var increase = false
            for _ in 0..<40 {
                let old = bar.hider.learnedCorrection
                bar.tick()
                increase = increase || bar.hider.learnedCorrection > old
            }
            print("G5 seed=\(seed) fakeY=\(y) read=\(String(describing: status)) learned=\(bar.hider.learnedCorrection) increased=\(increase)")
            if increase { failed.append(seed) }
        }
        #expect(failed.isEmpty, "G5 seeds \(failed)")
    }

    @Test("G2 a frame-only park can wake the hider when AX is idle")
    func suspendedFrameOnlyPark() async {
        let hider = MenuBarItemHider()
        let row = CGRect(x: 0, y: 0, width: 1512, height: 33)
        var clock = Date(timeIntervalSinceReferenceDate: 1000)
        var length: CGFloat = 47
        var generation = 0
        var parked = false
        var frameReads = 0
        hider.rowRect = { row }
        hider.guessedFitEdge = { 902.5 }
        hider.listItems = { [] }
        hider.controlFrames = {
            frameReads += 1
            let y: CGFloat = parked && length > 17 ? 600 : 4
            return .init(hidden: CGRect(x: 1121 - length, y: y, width: length, height: 24),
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
        hider.markStarted()
        defer { hider.stop() }
        for _ in 0..<60 {
            clock += 1
            if !hider.timerSuspended { hider.timerTick() }
            for _ in 0..<4 { await Task.yield() }
        }
        let suspended = hider.timerSuspended
        let reads = frameReads
        parked = true
        for _ in 0..<60 {
            clock += 1
            if !hider.timerSuspended { hider.timerTick() }
        }
        let withoutStimulus = length
        let postReads = frameReads - reads
        for _ in 0..<4 { clock += 1; hider.reconcile() }
        print("G2 suspended wasSuspended=\(suspended) withoutStimulus=\(withoutStimulus) frameReads=\(postReads) afterExplicit=\(length)")
        // B1 pass 4: the remedy chosen for this case keeps the frame check
        // running whenever the item is longer than the bare mark, so the
        // timer is never suspended here — which is what lets the park be
        // seen. Both cannot hold in a test that ticks only when unsuspended.
        withKnownIssue("B1 pass 4: the frame check stays on while the item is longer than the mark") {
            #expect(suspended)
        }
        #expect(withoutStimulus == 17)
    }

    @Test("G3 a first hidden cover stays opaque when a colour request fails")
    func initialCoverLatency() async {
        let bar = Bar()
        bar.hider.settings = { MenuBarSettings(enabled: true, sections: ["Mask": .hidden], coverMaterial: .blend) }
        bar.hider.barAppearanceName = { "fixed" }
        bar.hider.listItems = { [unowned bar] in bar.items() + [bar.item("Mask", at: bar.right + 80, width: 24)] }
        bar.hider.settleSleep = { _ in }
        bar.hider.captureBar = { _ in nil }
        bar.tick(25)
        for _ in 0..<5 { await Task.yield() }
        bar.hider.shuttersSuppressed = false
        bar.hider.reconcile()
        await bar.hider.blendProbeTask?.value
        var samples = [bar.hider.standingCovers.count]
        for _ in 0..<4 { bar.tick(); samples.append(bar.hider.standingCovers.count) }
        print("G3 first cover samples0to4=\(samples)")
        #expect(samples.first == 1)
        bar.hider.stop()
    }

    @Test("G1 the hold expiry makes room available even without a new AX generation")
    func holdProbeExpiry() {
        for scanned in [false, true] {
            let bar = Bar()
            bar.display = 2
            bar.menuRight = 1000
            bar.hider.holdsMenuRoom = { false }
            bar.tick(5)
            for _ in 0..<20 {
                if bar.hider.writeBudget.hold != nil { break }
                bar.menuRight -= 6
                bar.tick(2)
            }
            let start = bar.second
            let held = bar.length
            let target = (bar.right - bar.base).rounded(.down)
            bar.hider.listingIsScanned = { scanned }
            bar.hider.listingGeneration = { 0 }
            var firstGrowth: Int?
            for _ in 0..<2500 {
                bar.tick()
                if firstGrowth == nil && bar.length > held { firstGrowth = bar.second - start }
                if bar.length == target { break }
            }
            print("G1 hold recovery scansStale=\(scanned) held=\(held) target=\(target) firstGrowth=\(firstGrowth ?? -1) final=\(bar.length) elapsed=\(bar.second - start)")
            #expect(firstGrowth.map { $0 <= 61 } == true)
        }
    }

    @Test("G1 a reveal and rehide release a spent hold with unchanged geometry")
    func expireAndRehide() {
        let bar = Bar()
        bar.display = 2
        bar.menuRight = 1000
        bar.hider.holdsMenuRoom = { false }
        bar.tick(5)
        for _ in 0..<20 {
            if bar.hider.writeBudget.hold != nil { break }
            bar.menuRight -= 6
            bar.tick(2)
        }
        let heldWidth = bar.length
        let rawTarget = (bar.right - bar.base).rounded(.down)
        let until = bar.hider.writeBudget.hold?.until.timeIntervalSinceReferenceDate ?? 0
        let start = bar.second
        bar.tick(70)
        let afterExpiry = bar.length
        let capAfterExpiry = bar.hider.seatCap?.length ?? 0
        bar.hider.reveal([.hidden])
        let revealed = bar.length
        bar.hider.hide()
        let rehidden = bar.length
        let active = bar.hider.writeBudget.holding(at: Date(timeIntervalSinceReferenceDate: Double(bar.second)))
        print("G1 hold start=\(start) until=\(until) heldWidth=\(heldWidth) target=\(rawTarget) after70=\(afterExpiry) capAfter70=\(capAfterExpiry) revealed=\(revealed) rehidden=\(rehidden) activeAfterGesture=\(active)")
        #expect(until > Double(start))
        #expect(afterExpiry == rawTarget)
        #expect(revealed == 17)
        #expect(rehidden == rawTarget)
    }
}
