import JRBarTestSupport
import AppKit
@testable import JRBarCore
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

@Suite("Usage density proofs", .serialized, .renderProofAppearance)
@MainActor
struct UsageDensityRenderProofTests {
    @Test(.enabled(if: WindowsRenderProofTests.enabled))
    func notchCountdownAndForecastKeepTheSameCard() throws {
        let now = Date()
        let stamp = now.timeIntervalSince1970
        let providers = ["claude", "codex"].map {
            CoreProviderUsage(id: $0, windows: [CoreUsageWindow(name: "5h", usedPct: 70, resetsAt: stamp + 4 * 3600)],
                forecast: CoreUsageForecast(exhaustsAt: stamp + 2 * 3600, pace: "ahead", ratePctPerHour: 15))
        }
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "jrbar-notch-caption-proof.sock")
        core.handle(.connected)
        core.apply(.state(CoreState(sessions: providers.map {
            CoreSession(id: $0.id + ":fixture", provider: $0.id, label: "Sample task", mode: "working")
        }, usage: CoreUsage(providers: providers))))
        let baseline = UsageForecastSurfaceTests.notchModel()
        let forecast = UsageForecastSurfaceTests.notchModel()
        for model in [baseline, forecast] {
            model.focus = ScreenBarFocus(style: ProviderStyle.style(for: "claude"), label: "Sample task", word: "Working", clickSession: nil)
            model.rows = NotchIsland.summarize(core.sessions).rows
            model.pinned = true
        }
        defer { baseline.pinned = false; forecast.pinned = false }
        baseline.meters = NotchIsland.meters(core.state?.usage)
        forecast.meters = UsageCenterStore.notchMeters(core: core, now: now)
        let before = NotchCardView(model: baseline, style: .island, width: 320, stillTurn: 1, stillReduced: true)
        let after = NotchCardView(model: forecast, style: .island, width: 320, stillTurn: 1, stillReduced: true)
        let beforeSize = NSHostingView(rootView: before).fittingSize
        let afterSize = NSHostingView(rootView: after).fittingSize
        #expect(beforeSize == afterSize)
        #expect(afterSize.width == 320)
        for dark in [false, true] {
            let look = dark ? "dark" : "light"
            let comparison = HStack(alignment: .top, spacing: 24) {
                notchFace(before, height: beforeSize.height)
                notchFace(after, height: afterSize.height)
            }.padding(20).background(Color(white: dark ? 0.18 : 0.87))
            try ProofRender.write(comparison, size: CGSize(width: 704, height: beforeSize.height + 76),
                name: "notch-countdown-forecast-parity-\(look)", dark: dark, settle: 0)
        }
    }

    private func notchFace<V: View>(_ card: V, height: CGFloat) -> some View {
        ZStack(alignment: .top) {
            NotchSilhouette(notchDepth: 32, restingRadius: 8, notchWidth: 185).fill(.black)
            card.padding(.top, 36)
        }.frame(width: 320, height: 36 + height)
    }
}
