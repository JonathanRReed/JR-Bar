import AppKit
import JRBarCore
import JRBarTestSupport
import JRBarUI
import Testing
@testable import JRBarApp

@MainActor
@Suite(.renderProofAppearance)
struct StatusItemDividerRenderProofTests {
    @MainActor
    private struct Sample {
        var name: String
        var style: StatusIconStyle = .mark
        var state = StatusMarkState()
        var opacity: CGFloat?
        var dots = 0
        var label: String? { style == .mark || style == .markNumbers ? state.face(for: style).label : nil }

        func spec(shapes: Bool = false) -> StatusIconSpec {
            let sessions = (0..<dots).map {
                SessionDot(id: "session-\($0)", state: [.working, .ask, .error, .done, .idle][$0 % 5])
            }
            return StatusItemController.faceSpec(style: style, markCap: state.face(for: style).cap,
                markBarVisible: opacity == nil, meters: StatusItemController.sampleMeters,
                dot: state.asks > 0 ? .ask : state.failed > 0 ? .error : state.working > 0 ? .working : .idle,
                sessions: sessions, phase: 0.5, shapes: shapes)
        }
    }

    private static let quota = StatusMarkState.Quota(provider: "Claude", used: 92, alerts: true)
    private static let forecast = StatusMarkState.Quota(provider: "Codex", used: 94, remaining: "4h left", alerts: true)
    private static let markSamples = [
        Sample(name: "Rest"),
        Sample(name: "Working, 100%", state: .init(working: 2), opacity: 1),
        Sample(name: "Working, 60%", state: .init(working: 2), opacity: 0.6),
        Sample(name: "One ask", state: .init(asks: 1)),
        Sample(name: "Two asks", state: .init(asks: 2)),
        Sample(name: "Failure", state: .init(failed: 1)),
        Sample(name: "Quota alert", state: .init(quota: quota)),
        Sample(name: "Forecast", state: .init(quota: forecast)),
    ]

    private static var samples: [Sample] {
        markSamples + [
            Sample(name: "Mark and numbers", style: .markNumbers, state: .init(working: 2, asks: 1,
                   quota: .init(provider: "Claude", used: 42))),
            Sample(name: "One session", style: .agents, dots: 1),
            Sample(name: "Six sessions", style: .agents, dots: 6),
            Sample(name: "Nine sessions", style: .agents, dots: 9),
            Sample(name: "Usage meters", style: .meters),
        ]
    }

    @Test func markUsesAskFailureQuotaPrecedence() {
        var state = StatusMarkState(working: 2, asks: 2, failed: 1, quota: Self.quota)
        #expect(state.face(for: .mark).label == "2 asks")
        #expect(state.face(for: .mark).description == "2 agents working, 2 asks, 1 session failed, Claude 92% used.")
        state.asks = 0
        #expect(state.face(for: .mark).label == "1 failed")
        #expect(state.face(for: .mark).cap == .failure)
        state.failed = 0
        #expect(state.face(for: .mark).label == "Claude 92% used")
        state.quota = Self.forecast
        #expect(state.face(for: .mark).label == "Codex 4h left")
        #expect(state.face(for: .mark).description == "2 agents working, Codex 94% used, runs out in 4h.")
        state.quota?.alerts = false
        #expect(state.face(for: .mark).label == nil)
        #expect(state.face(for: .markNumbers).label == "2 working · 0 asks · Codex 94% used")
    }

    @Test func quotaReadsTheTightestCurrentWindowAndUsesTheSharedForecast() throws {
        let (panel, _, fixture) = UsageForecastSurfaceTests.fixture("runs out", providerID: "codex")
        var codex = fixture
        let now = panel.now.timeIntervalSince1970
        codex.windows[0].usedPct = 94
        codex.windows[0].resetsAt = now + 5 * 3600
        codex.windows[0].forecast = CoreUsageForecast(exhaustsAt: now + 4 * 3600, pace: "ahead", ratePctPerHour: 1.5)
        codex.windows.append(CoreUsageWindow(name: "elapsed", usedPct: 100, resetsAt: now - 1))
        let stale = CoreProviderUsage(id: "claude", windows: [.init(name: "weekly", usedPct: 99)], state: "stale")
        let top = try #require(StatusMenuLines.tightestQuota([stale, codex], core: panel.core,
                                                            threshold: 90, now: panel.now))
        #expect(top.provider == "Codex")
        #expect(top.used == 94 && top.alerts)
        #expect(top.remaining == "4h left")
        let highThreshold = StatusMenuLines.tightestQuota([codex], core: panel.core, threshold: 95, now: panel.now)
        #expect(highThreshold?.alerts == false)
        #expect(highThreshold?.percent == "Codex 94% used")
    }

    @Test func migratedSelectionSurvivesRoundTripAndLetsMetersReturn() throws {
        var state = try JSONDecoder().decode(AppState.self, from: Data(#"{"menuBarIconStyle":"meters"}"#.utf8))
        #expect(AppDelegate.migrateSavedMenuBarStyle(&state))
        #expect(state.menuBarIconStyle == "mark")
        state.menuBarIconStyle = "meters"
        var reloaded = try JSONDecoder().decode(AppState.self, from: JSONEncoder().encode(state))
        #expect(!AppDelegate.migrateSavedMenuBarStyle(&reloaded))
        #expect(reloaded.menuBarIconStyle == "meters")
    }

    @Test(arguments: [NSAppearance.Name.aqua, .darkAqua])
    func everyStateAndStyleHasInkDescriptionAndBoundedWidth(name: NSAppearance.Name) throws {
        let appearance = try #require(NSAppearance(named: name))
        for style in StatusIconStyle.allCases {
            for sample in Self.markSamples {
                var fixture = sample
                fixture.style = style
                fixture.dots = style == .agents && sample.name != "Rest" ? 9 : 0
                if style != .mark { fixture.opacity = nil }
                let spec = fixture.spec()
                let image = StatusIconRenderer().image(for: spec)
                let description = style == .mark || style == .markNumbers ? fixture.state.face(for: style).description : nil
                #expect(StatusIconRenderer.accessibilityLabel(spec, markStatus: description).hasPrefix("JR-Bar"))
                let width = StatusItemController.paintedLength(imageWidth: image.size.width, label: fixture.label)
                #expect((17...237).contains(width))
                let bitmap: CGImage? = appearance.withDrawingAppearance {
                    StatusBreathTrack.raster(image, scale: 2)
                }
                let pixels = try #require(bitmap?.dataProvider?.data) as Data
                #expect(pixels.contains(where: { $0 != 0 }))
            }
        }
    }

    @Test func hiddenActionIsFirstOnlyWhileHiddenAndCallsDirectly() throws {
        _ = NSApplication.shared
        let controller = StatusItemController(desktop: DesktopServices())
        defer { controller.tearDown() }
        var available = false
        var reveals = 0
        controller.canShowHiddenItems = { available }
        controller.showHiddenItemsAction = { reveals += 1 }
        let menu = controller.preparedMenu()
        let first = try #require(menu.items.first)
        #expect(first.isHidden)
        available = true
        _ = controller.preparedMenu()
        #expect(!first.isHidden)
        #expect(first.title == StatusMarkWords.showHiddenItems)
        #expect(first.submenu == nil)
        menu.performActionForItem(at: 0)
        #expect(reveals == 1)
    }

    @Test(.enabled(if: ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1"))
    func renderProof() throws {
        let path = ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF_DIR"] ?? "/tmp/jrbar-u1"
        let directory = URL(fileURLWithPath: path, isDirectory: true)
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        let controller = StatusItemController(desktop: DesktopServices())
        defer { controller.tearDown() }
        controller.canShowHiddenItems = { true }
        let menu = controller.preparedMenu()
        let appearances: [(String, NSAppearance.Name, Bool)] = [
            ("light", .aqua, false), ("dark", .darkAqua, false),
            ("light-contrast", .accessibilityHighContrastAqua, true),
            ("dark-contrast", .accessibilityHighContrastDarkAqua, true),
        ]
        for (name, appearanceName, contrast) in appearances {
            let appearance = try #require(NSAppearance(named: appearanceName))
            for scale in [1, 2] {
                let image = NSImage(size: NSSize(width: 650, height: 900), flipped: false) { rect in
                    let dark = name.hasPrefix("dark")
                    (dark ? NSColor.black : NSColor(white: contrast ? 1 : 0.96, alpha: 1)).setFill()
                    rect.fill()
                    for (index, sample) in Self.samples.enumerated() {
                        Self.drawRow(sample, y: rect.height - 28 - CGFloat(index) * 28)
                    }
                    Self.drawMenu(menu, y: 8)
                    return true
                }
                let rendered = appearance.withDrawingAppearance { StatusBreathTrack.raster(image, scale: CGFloat(scale)) }
                let bitmap = NSBitmapImageRep(cgImage: try #require(rendered))
                let png = try #require(bitmap.representation(using: .png, properties: [:]))
                try png.write(to: directory.appendingPathComponent("status-\(name)-\(scale)x.png"))
            }
        }
        for sample in Self.samples {
            let width = StatusItemController.paintedLength(imageWidth: StatusIconRenderer.size(for: sample.spec()).width,
                                                           label: sample.label)
            print("U1 face | \(sample.name) | \(width) pt")
        }
    }

    private static func drawRow(_ sample: Sample, y: CGFloat) {
        let ink = NSColor.labelColor
        let spec = sample.spec()
        let mark = StatusIconRenderer.shared.image(for: spec)
        let width = StatusItemController.paintedLength(imageWidth: mark.size.width, label: sample.label)
        let x = 548 - width
        drawText(sample.name, x: 9, center: y + 12, font: .systemFont(ofSize: 10), color: .secondaryLabelColor)
        drawText("«", x: x - 21, center: y + 12, font: .systemFont(ofSize: 16, weight: .semibold), color: ink)
        let frame = CGRect(x: x, y: y + (24 - mark.size.height) / 2, width: mark.size.width, height: mark.size.height)
        drawImage(mark, in: frame, tint: mark.isTemplate ? ink : nil)
        if let opacity = sample.opacity {
            let bar = StatusIconRenderer.markBar(ink: ink)
            bar.draw(in: frame, from: .zero, operation: .sourceOver, fraction: opacity)
        }
        if let label = sample.label {
            let image = StatusItemController.labelImage(label, ink: ink)
            image.draw(in: CGRect(origin: CGPoint(x: frame.maxX, y: y + 3), size: image.size))
        }
        if let wifi = NSImage(systemSymbolName: "wifi", accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 14, weight: .medium)) {
            let size = wifi.size
            drawImage(wifi, in: CGRect(x: 558, y: y + (24 - size.height) / 2, width: size.width, height: size.height), tint: ink)
        }
        drawText("2:10 PM", x: 583, center: y + 12, font: .menuBarFont(ofSize: 13), color: ink)
    }

    private static func drawImage(_ image: NSImage, in frame: CGRect, tint: NSColor?) {
        if let tint {
            let tinted = NSImage(size: image.size, flipped: false) { rect in
                image.draw(in: rect)
                tint.setFill()
                rect.fill(using: .sourceAtop)
                return true
            }
            tinted.draw(in: frame)
        } else {
            image.draw(in: frame)
        }
    }

    private static func drawText(_ text: String, x: CGFloat, center: CGFloat, font: NSFont, color: NSColor) {
        let title = NSAttributedString(string: text, attributes: [.font: font, .foregroundColor: color])
        title.draw(at: CGPoint(x: x, y: center - title.size().height / 2))
    }

    private static func drawMenu(_ menu: NSMenu, y: CGFloat) {
        let rows = menu.items.filter { !$0.isHidden && !$0.isSeparatorItem && !$0.title.isEmpty }
        let frame = CGRect(x: 96, y: y, width: 450, height: CGFloat(rows.count) * 20 + 12)
        NSColor.windowBackgroundColor.setFill()
        NSBezierPath(roundedRect: frame, xRadius: 8, yRadius: 8).fill()
        for (index, item) in rows.enumerated() {
            drawText(item.title, x: frame.minX + 12, center: frame.maxY - 15 - CGFloat(index) * 20,
                     font: .menuFont(ofSize: 0), color: item.isEnabled ? .labelColor : .secondaryLabelColor)
        }
    }
}

private extension NSAppearance {
    func withDrawingAppearance<T>(_ draw: () -> T) -> T {
        var result: T?
        performAsCurrentDrawingAppearance { result = draw() }
        return result!
    }
}
