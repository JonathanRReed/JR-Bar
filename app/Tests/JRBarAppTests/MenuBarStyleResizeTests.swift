import AppKit
import JRBarCore
import JRBarUI
import Testing
@testable import JRBarApp

@Suite("Menu bar icon width changes")
@MainActor
struct MenuBarStyleResizeTests {
    private final class Host: MenuBarBoundaryHost {
        var desiredBoundaryGlyphLength: CGFloat = 17
        var nativeLength: CGFloat = 17
        var writes: [CGFloat] = []
        var boundaryGlyphLength: CGFloat { min(nativeLength, desiredBoundaryGlyphLength) }
        var boundaryFrame: CGRect? {
            CGRect(x: 1123 - nativeLength, y: 4, width: nativeLength, height: 24)
        }

        func setBoundaryLength(_ length: CGFloat, revealed: Bool) {
            guard nativeLength != length else { return }
            writes.append(length)
            nativeLength = length
        }

        func setBoundarySpacer(_ length: CGFloat) {
            nativeLength = desiredBoundaryGlyphLength + length
        }

        var onBoundaryClick: (@MainActor () -> Void)?
        var onBoundaryWidthChange: (@MainActor () -> Void)?
        var hiddenCount = 0
        var barAppearance: NSAppearance? { nil }
    }

    @Test("a face change keeps a standing seat or writes one revealed width",
          arguments: StatusIconStyle.allCases, [false, true])
    func stylesAndLiveCounts(style: StatusIconStyle, revealed: Bool) throws {
        for pillCount in 0...2 {
            let host = Host()
            let utility = MenuBarUtility()
            utility.settings = { MenuBarSettings(enabled: true) }
            utility.host = host
            let hider = utility.hider
            hider.rowRect = { CGRect(x: 0, y: 0, width: 1512, height: 33) }
            hider.listItems = {
                (0..<pillCount).map { n in
                    MenuBarItem(id: "Pill \(n)", ownerPID: 700, ownerName: "MenuBarAgent",
                        bounds: CGRect(x: 890 + 55 * n, y: 4, width: 41, height: 24),
                        title: nil, windowID: 0, subrole: "AXLiveActivity")
                }
            }
            hider.listingIsComplete = { true }
            hider.listingIsScanned = { false }
            hider.pointerHolds = { false }
            hider.guessedFitEdge = { 902 }
            hider.barIsVisible = { true }
            hider.barShowing = { true }
            hider.spacerCeiling = { .infinity }
            hider.shuttersSuppressed = true
            var time = Date(timeIntervalSinceReferenceDate: 1000)
            hider.now = { time += 1.1; return time }
            defer { hider.stop() }
            hider.reconcile()
            hider.reconcile()
            if revealed { hider.reveal([.hidden]) }
            let standing = try #require(host.boundaryFrame).minX

            for count in [0, 1, 6, 12, 2, 0] {
                let meters = (0..<min(count, StatusIconRenderer.maxMeters)).map {
                    StatusMeter(id: "fixture-\($0)", name: "Provider \($0)", fraction: 0.42)
                }
                let sessions = (0..<count).map { SessionDot(id: "fixture-\($0)", state: .working) }
                let spec = StatusItemController.faceSpec(style: style, meters: meters,
                    overflow: max(0, count - StatusIconRenderer.maxMeters), sessions: sessions)
                let mark = StatusMarkState(working: count, asks: count % 3, failed: count == 6 ? 1 : 0,
                    quota: count == 0 ? nil : .init(provider: "Claude", used: 92, alerts: true))
                let label = style == .mark || style == .markNumbers ? mark.face(for: style).label : nil
                let width = StatusItemController.paintedLength(
                    imageWidth: StatusIconRenderer.size(for: spec).width, label: label)
                let before = host.writes.count
                host.desiredBoundaryGlyphLength = width
                let notify = try #require(host.onBoundaryWidthChange)
                notify()
                #expect(host.writes.count == before, "a width change goes through two passes")
                for _ in 0..<8 { hider.reconcile() }
                if revealed {
                    #expect(host.writes.count <= before + 1)
                    #expect(host.nativeLength == host.boundaryGlyphLength)
                } else {
                    #expect(host.writes.count == before)
                    #expect(host.boundaryFrame?.minX == standing)
                }
                #expect(!hider.fitEdgeLearned)
                #expect(hider.wake.verdict == .idle)
            }
        }
    }

    @Test func theMeterCapIsSix() {
        #expect(StatusIconRenderer.maxMeters == 6)
    }
}
