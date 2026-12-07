import JRBarTestSupport
import AppKit
import JRBarCore
import JRBarLEDS
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("0.9.17.2 notch parity", .temporaryDirectory)
@MainActor
struct NotchReleaseParityTests {
    nonisolated private static let render = ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1"
    private let slot: CGFloat = 185
    private let depth: CGFloat = 32

    private func fixture() -> (NotchToy, ToysStore) {
        let core = CoreModel(socketPath: (TestTemporaryDirectory.currentURL.path + "/") + "jrbar-notch-parity.sock")
        core.apply(.state(CoreState(sessions: [
            CoreSession(id: "claude:sample", provider: "claude", label: "Sample task", mode: "working"),
            CoreSession(id: "codex:sample", provider: "codex", label: "Sample check", mode: "working"),
        ])))
        let defaults = UserDefaults(suiteName: "jrbar-notch-parity-\(UUID().uuidString)")!
        let tray = ShelfTrayModel(defaults: defaults)
        let timers = ShelfTimerModel(storeURL: TestTemporaryDirectory.currentURL
            .appendingPathComponent("jrbar-notch-parity-\(UUID().uuidString).json"), schedulingEnabled: false)
        let power = AlcovePowerState(hasBattery: true, onAC: true, charging: false, percent: 100, fullyCharged: true)
        let model = NotchCardModel(timers: timers, tray: tray, utility: ShelfUtilityModel(power: power), runtimeEnabled: false)
        model.focus = ScreenBarFocus(style: ProviderStyle.style(for: "claude"), label: "Sample task", word: "Working", clickSession: nil)
        model.rows = NotchIsland.summarize(core.sessions).rows
        var state = ToysState()
        state.notch = NotchSettings(enabled: true, provider: .jrbar, islandEnabled: true)
        let owner = ToysStore(core: core, settings: SettingsStore(core: core), state: state,
                              cardModel: model, notchRuntimeEnabled: false)
        let toy = owner.notch!
        toy.islandVisible = true
        toy.capsuleTimer = { _, _ in }
        return (toy, owner)
    }

    @Test func closedAndHoverWidths() {
        let (toy, owner) = fixture()
        defer { withExtendedLifetime(owner) {} }
        let layout = toy.idleLayout
        let closed = NotchIslandLayout.idleSize(slotWidth: slot, notchDepth: depth,
            leftShoulder: layout.windowShoulder, rightShoulder: layout.windowShoulder)
        // Measured at 740c1b92 using this same fixture.
        #expect(abs(closed.width - 277) <= 2)
        #expect(closed.height == 32)
        let hover = NotchIslandLayout.peekAdjusted(closed, bare: false)
        #expect(abs(hover.width - 283) <= 2)
        #expect(abs(hover.height - 36) <= 2)
        #expect(NotchIslandLayout.expandedWidth(slotWidth: 185) == 320)
        #expect(NotchIslandLayout.expandedWidth(slotWidth: 1000) == 380)
    }

    @Test func cardAndNativeWindowFrames() throws {
        let (toy, owner) = fixture()
        defer { withExtendedLifetime(owner) {} }
        let window = NotchIslandWindow(toy: toy)
        toy.cardModel.pinned = true
        toy.stage.noteFace(expanded: true, settled: true)
        defer { window.contentView = nil; window.close(); toy.cardModel.pinned = false }
        for page in [NotchCardModel.Page.now, .shelf] {
            toy.cardModel.show(page)
            let card = NotchCardView(model: toy.cardModel, style: .island, width: 320, pinnedLayout: true)
            let probe = NSHostingView(rootView: card)
            probe.layoutSubtreeIfNeeded()
            let measured = window.expandedCardHeight(width: 320)
            #expect(abs(probe.fittingSize.width - 320) <= 2)
            #expect(abs(measured - probe.fittingSize.height) <= 2)
            let baselineHeight: CGFloat = page == .now ? 181 : 176
            #expect(abs(measured - baselineHeight) <= 2)
            let size = CGSize(width: 320, height: 36 + ceil(measured))
            toy.stage.cardWidth = size.width
            toy.stage.cardHeight = size.height
            let target = CGRect(x: 5000, y: 6000 - size.height, width: size.width, height: size.height)
            window.applyFrame(target, animated: false)
            #expect(window.frame == target)
            #expect(window.presentedFrame == target)
            #expect(toy.stage.shape == nil)
            #expect(window.contentView?.bounds.size == size)
            #expect(!window.isOpaque && window.backgroundColor == .clear)
            if Self.render {
                try FileManager.default.createDirectory(at: ProofRender.directory, withIntermediateDirectories: true)
                let name = page == .now ? "now" : "shelf"
                let values = ["width": Double(size.width), "cardHeight": Double(measured), "islandHeight": Double(size.height)]
                let data = try JSONSerialization.data(withJSONObject: values, options: [.prettyPrinted, .sortedKeys])
                try data.write(to: ProofRender.directory.appendingPathComponent("frame-\(name).json"))
            }
        }
        #expect(window.level == .statusBar)
        if ProcessInfo.processInfo.environment["JRBAR_CAPTURE_CARD"] == nil {
            #expect(window.sharingType == .none)
        }
    }
}
