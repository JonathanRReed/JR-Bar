import AppKit
import Foundation
import JRBarTestSupport
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore
@testable import JRBarUI

@MainActor
@Suite("Approval and quota legibility", .serialized, .renderProofAppearance)
struct LegibilityRound2Tests {
    private static let command = #"printf "Starting fixture cleanup" && git reset --hard && printf "Fixture complete""#

    private func ask(preview: String = Self.command, detail: CoreAskDetail? = nil) -> CoreAsk {
        var ask = AskDetailSurfaceTests.command
        ask.preview = preview
        ask.detail = detail
        return ask
    }

    @Test func clippedPreviewOffersDisclosureAndCanExpandThePanel() throws {
        let request = ask()
        let store = WindowsRenderProofTests.panelStore(AskDetailSurfaceTests.state([request]))
        let panel = NSHostingView(rootView: WindowsRenderProofTests.panel(store).frame(width: 372))
        panel.frame.size = panel.fittingSize
        panel.layoutSubtreeIfNeeded()
        #expect(PolishRound2Tests.buttonLabels(panel).contains("Hide full command"), "it is read before Approve")

        let openHeight = store.layout.totalHeight
        let expansion = AskExpansion.shared
        defer { expansion.collapse(request) }
        #expect(store.layoutContent.expandedAsks == 1)
        expansion.toggle(request, includingPreview: true)
        #expect(store.layoutContent.expandedAsks == 0)
        #expect(store.layout.totalHeight < openHeight)
        expansion.toggle(request, includingPreview: true)
        #expect(!expansion.isShowing(request), "The raw ask still has no notch detail")
        if WindowsRenderProofTests.enabled {
            try save(commandBitmap(store, dark: false, increased: false), name: "round-2-command-expanded-light")
        }

        let rail = NSHostingView(rootView: RailLabelView(title: "Fixture", subtitle: "Needs you",
                                                         provider: nil, number: "1", ask: request))
        rail.frame.size = rail.fittingSize
        rail.layoutSubtreeIfNeeded()
        #expect(PolishRound2Tests.buttonLabels(rail).contains("Hide full command"))

        let content = DockPreviewContent()
        content.appName = "Fixture Terminal"
        content.appAgents = [DockPreviewSamples.mark("claude:fix", provider: "claude", name: "Claude",
                                                    label: "Fixture cleanup", activity: .waiting, ask: request)]
        let dock = NSHostingView(rootView: DockPreviewView(content: content, actions: DockPreviewActions(content: content)))
        dock.frame.size = dock.fittingSize
        dock.layoutSubtreeIfNeeded()
        #expect(PolishRound2Tests.buttonLabels(dock).contains("Hide full command"))
    }

    @Test func fittingPreviewNeedsNoDisclosure() {
        let request = ask(preview: "printf …")
        let store = WindowsRenderProofTests.panelStore(AskDetailSurfaceTests.state([request]))
        let panel = NSHostingView(rootView: WindowsRenderProofTests.panel(store).frame(width: 372))
        panel.frame.size = panel.fittingSize
        panel.layoutSubtreeIfNeeded()
        #expect(!PolishRound2Tests.buttonLabels(panel).contains("Show full command"))
    }

    @Test func truncatedCommandOffersAnExcerpt() throws {
        let request = ask(detail: CoreAskDetail(command: Self.command, truncated: true))
        let store = WindowsRenderProofTests.panelStore(AskDetailSurfaceTests.state([request]))
        let panel = NSHostingView(rootView: WindowsRenderProofTests.panel(store).frame(width: 372))
        panel.frame.size = panel.fittingSize
        panel.layoutSubtreeIfNeeded()
        #expect(PolishRound2Tests.buttonLabels(panel).contains("Hide command details"))
        if WindowsRenderProofTests.enabled {
            try save(commandBitmap(store, dark: false, increased: false), name: "round-2-command-excerpt-light")
        }
    }

    @Test(arguments: [false, true], [false, true])
    func previewAndQuotaCaptionsReachBodyContrast(dark: Bool, increased: Bool) throws {
        let store = WindowsRenderProofTests.panelStore(AskDetailSurfaceTests.state([ask()]))
        let look = "\(increased ? "increased" : "default")-\(dark ? "dark" : "light")"
        try JRBarTokens.Ink.withIncreasedContrast(increased) {
            let panel = try commandBitmap(store, dark: dark, increased: increased)
            try save(panel, name: "round-2-command-\(look)")
            let quotas = try quotaBitmap(dark: dark, increased: increased)
            try save(quotas, name: "round-2-quota-\(look)")

            let commandRatio = try contrast(in: panel, x: 96..<615, y: 242..<266)
            let warningPixels = try pixels(in: quotas, x: 210..<558, y: 65..<96, renderedSRGB: true)
            let exhaustedPixels = try pixels(in: quotas, x: 350..<558, y: 169..<200, renderedSRGB: true)
            let warningRatio = try contrast(warningPixels)
            let exhaustedRatio = try contrast(exhaustedPixels)
            print("round-2 \(look) command \(commandRatio) runs out \(warningRatio) used up \(exhaustedRatio)")
            #expect(commandRatio >= 4.5)
            #expect(warningRatio >= 4.5)
            #expect(exhaustedRatio >= 4.5)

            let badgeText = TextInk.attention.color(InkLook(dark: dark, increased: increased))
            let badgePixels = try pixels(in: quotas, x: 38..<132, y: 215..<243, renderedSRGB: true)
            let matchingPixels = badgePixels.filter {
                abs($0.red - badgeText.red) < 0.015 && abs($0.green - badgeText.green) < 0.015
                    && abs($0.blue - badgeText.blue) < 0.015
            }
            #expect(matchingPixels.count >= 8, "The drawn badge word uses the attention ink")
        }
    }

    private func commandBitmap(_ store: PanelStore, dark: Bool, increased: Bool) throws -> NSBitmapImageRep {
        let panel = WindowsRenderProofTests.panel(store).jrbarAccessibility(increaseContrast: increased)
            .background(WindowsRenderProofTests.Plate.glass.color(dark: dark))
            .environment(\.renderSnapshot, true)
        return try SettingsRenderProofTests.snapshot(panel, size: WindowsRenderProofTests.panelSize(store), dark: dark)
    }

    @Test(arguments: [false, true])
    func hardwareSettingsAndWaitingDockInk(dark: Bool) throws {
        let look = dark ? "dark" : "light"
        let glass = WindowsRenderProofTests.Plate.glass.color(dark: dark)
        let hardware = JoystickControl(store: DeckStore(core: CoreModel(socketPath: "/nonexistent.sock")), sectors: [])
        let joystick = try SettingsRenderProofTests.snapshot(hardware, size: CGSize(width: 160, height: 90), dark: dark)
        try save(joystick, name: "council-joystick-\(look)")
        let joystickRatio = try contrast(in: joystick, x: 16..<145, y: 142..<174)
        #expect(joystickRatio >= 4.5)

        let settings = SettingLabel(title: "Preview settings", subtitle: "Needs the sleep helper.")
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(glass)
        let label = try SettingsRenderProofTests.snapshot(settings, size: CGSize(width: 200, height: 52), dark: dark)
        try save(label, name: "council-setting-label-\(look)")
        let titleRatio = try contrast(in: label, x: 0..<220, y: 0..<33)
        let subtitleRatio = try contrast(in: label, x: 0..<275, y: 36..<70)
        #expect(subtitleRatio >= 4.5)
        #expect(titleRatio > subtitleRatio * 1.15, "The subtitle draws in secondary ink")

        let content = DockPreviewSamples.terminal()
        let window = try #require(content.windows.first)
        let waiting = DockPreviewSamples.mark("claude:fixture", provider: "claude", name: "Claude",
                                              label: "Fixture", activity: .waiting, fact: "Waiting on you")
        let card = DockPreviewCard(window: window, icon: nil, size: CGSize(width: 168, height: 70),
                                   showsTitle: false, captionLines: 1, agent: waiting,
                                   actions: DockPreviewActions(content: content))
            .fixedSize()
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .background(glass)
        let dock = try SettingsRenderProofTests.snapshot(card, size: CGSize(width: 200, height: 108), dark: dark)
        try save(dock, name: "council-dock-waiting-\(look)")
        let waitingRatio = try contrast(in: dock, x: 80..<320, y: 158..<192)
        print("council ink \(look) joystick \(joystickRatio) title \(titleRatio) subtitle \(subtitleRatio) waiting \(waitingRatio)")
        #expect(waitingRatio >= 4.5)
    }

    @Test(arguments: [false, true])
    func quietedHeldAskAndInspectorHeadings(dark: Bool) throws {
        let look = dark ? "dark" : "light"
        let now = WindowsRenderProofTests.t
        var request = DecidedAskFixture.openAsk()
        request.openedAt = now - 15
        request.decision = CoreAskDecision(holdUntil: now + 30, always: true)
        request.isQuieted = true
        request.isDismissible = true
        let store = WindowsRenderProofTests.panelStore(AskDetailSurfaceTests.state([request]))
        store.moveSelection(by: 1)
        #expect(WindowsRenderProofTests.panelSize(store).width == 372)
        #expect(store.chordOwner(.deny) == request.session)
        #expect(store.chordOwner(.approve) == request.session)
        let panel = try commandBitmap(store, dark: dark, increased: false)
        try save(panel, name: "quieted-held-ask-372-\(look)")

        let quietedRatio = try contrast(in: panel, x: 28..<360, y: 276..<305)
        let statusPixels = try pixels(in: panel, x: 430..<708, y: 274..<310)
        let fill = try #require(TextInk.attention.fill(InkLook(dark: dark, increased: false)))
        let holdRingPixels = statusPixels.filter {
            abs($0.red - fill.red) < 0.02 && abs($0.green - fill.green) < 0.02 && abs($0.blue - fill.blue) < 0.02
        }
        #expect(holdRingPixels.count >= 6, "The hold ring is on the quieted status row")
        #expect(quietedRatio >= 4.5)

        var headings: [Double] = []
        for answered in [false, true] {
            let ask = answered ? DecidedAskFixture.decidedAsk() : request
            let session = CoreSession(id: DecidedAskFixture.session, provider: "claude", label: "Fixture cleanup",
                                      mode: "waiting", lifecycle: "active", ask: ask)
            let entry = CoreRosterEntry(session: session, schema: 1, pinned: true, visibility: "live")
            let overview = OverviewStore(core: CoreModel(socketPath: "/nonexistent.sock"))
            let inspector = OverviewSessionInspector(store: overview, entry: entry) { _ in }
                .environment(\.renderSnapshot, true)
                .background(Color(nsColor: .windowBackgroundColor))
            let bitmap = try SettingsRenderProofTests.snapshot(inspector, size: CGSize(width: 340, height: 320), dark: dark)
            let heading = answered ? "answered" : "waiting"
            try save(bitmap, name: "inspector-\(heading)-\(look)")
            let ratio = try contrast(in: bitmap, x: 92..<315, y: 183..<210)
            headings.append(ratio)
            #expect(ratio >= 4.5, "Overview's \(heading) heading")
        }
        print("council round 2 \(look) quieted \(quietedRatio) waiting \(headings[0]) answered \(headings[1])")
    }

    private func quotaSheet(dark: Bool, increased: Bool) -> some View {
        VStack(alignment: .leading, spacing: 0) {
            quotaCell(used: 75, verdict: .runsOut(exhaustsAt: 3600)).frame(height: 52)
            quotaCell(used: 100, verdict: .exhausted).frame(height: 52)
            StatusBadge("Warning", tone: .warning)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .jrbarAccessibility(increaseContrast: increased)
        .background(WindowsRenderProofTests.Plate.glass.color(dark: dark))
    }

    private func quotaBitmap(dark: Bool, increased: Bool) throws -> NSBitmapImageRep {
        let appearance = try #require(NSAppearance(named: dark ? .darkAqua : .aqua))
        // Draw the glyphs at 2x, even when the runner's window server rasterizes layers at 1x.
        let sheet = quotaSheet(dark: dark, increased: increased)
            .environment(\.colorScheme, dark ? .dark : .light)
            .environment(\.displayScale, 2)
            .frame(width: 280, height: 140)
        let renderer = ImageRenderer(content: sheet)
        renderer.colorMode = .nonLinear
        renderer.scale = 2
        var image: CGImage?
        appearance.performAsCurrentDrawingAppearance { image = renderer.cgImage }
        return NSBitmapImageRep(cgImage: try #require(image))
    }

    private func quotaCell(used: Double, verdict: UsageForecast.Verdict) -> some View {
        let window = CoreUsageWindow(key: "5h", name: "5h", usedPct: used, resetsAt: 7200)
        let provider = CoreProviderUsage(id: "codex", windows: [window], fidelity: "official", state: "ready")
        let forecast = UsageForecast(window: "5h", usedPct: used, resetsAt: 7200, verdict: verdict,
                                     ratePctPerHour: nil, source: .daemon)
        let reading = UsageGaugeReading(window: window, provider: provider, now: 0, forecast: forecast)
        return PanelUsageCell(reading: reading, title: "5h", accent: .blue, form: .named,
                              compactCaption: false, help: "")
    }

    private func pixels(in bitmap: NSBitmapImageRep, x: Range<Int>, y: Range<Int>,
                        renderedSRGB: Bool = false) throws -> [InkRGBA] {
        try y.flatMap { row in
            try x.map { column in
                let stored = try #require(bitmap.colorAt(x: column, y: row))
                // AppKit labels these samples calibrated RGB even for an sRGB ImageRenderer bitmap.
                let pixel = renderedSRGB ? stored : try #require(stored.usingColorSpace(.sRGB))
                return InkRGBA(red: pixel.redComponent, green: pixel.greenComponent, blue: pixel.blueComponent)
            }
        }
    }

    private func contrast(in bitmap: NSBitmapImageRep, x: Range<Int>, y: Range<Int>) throws -> Double {
        try contrast(pixels(in: bitmap, x: x, y: y))
    }

    private func contrast(_ pixels: [InkRGBA]) throws -> Double {
        let histogram = Dictionary(grouping: pixels, by: { $0 }).mapValues(\.count)
        let background = try #require(histogram.max { $0.value < $1.value }?.key)
        return histogram.filter { $0.value >= 8 }.keys.map { InkContrast.ratio($0, over: background) }.max() ?? 1
    }

    private func save(_ bitmap: NSBitmapImageRep, name: String) throws {
        guard WindowsRenderProofTests.enabled else { return }
        let directory = WindowsRenderProofTests.directory
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let png = try #require(bitmap.representation(using: .png, properties: [:]))
        try png.write(to: directory.appendingPathComponent(name + ".png"))
    }
}
