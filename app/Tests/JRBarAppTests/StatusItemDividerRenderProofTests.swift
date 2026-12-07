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
    private static let forecast = StatusMarkState.Quota(provider: "Codex", used: 94, remaining: "Runs out in about 4h", alerts: true)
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
        #expect(state.face(for: .mark).label == "Codex Runs out in about 4h")
        #expect(state.face(for: .mark).description == "2 agents working, Codex 94% used, Runs out in about 4h.")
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
        #expect(top.remaining == "Runs out in about 4h")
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

    @Test func aSuppressedAlertAndAFullBarStillHaveMenuText() {
        let controller = StatusItemController(desktop: DesktopServices())
        defer { controller.tearDown() }
        controller.setBoundaryLength(17, revealed: false)
        controller.setIconStyle(.mark, mark: .init(asks: 1))
        controller.boundaryRoomNotice = { "Make room for the JR-Bar icon." }
        let text = controller.preparedMenu().items.map { $0.attributedTitle?.string ?? $0.title }
        #expect(text.contains { $0.contains("1 ask") })
        #expect(text.contains { $0.contains("Make room for the JR-Bar icon.") })
    }

    @Test func aSeatedMarkDropsTheWholeLabelAndWaitsForSpareRoom() {
        let mark = StatusIconRenderer.markSize.width
        let desiredWidths = Self.samples.compactMap { sample in
            sample.label.map { StatusItemController.paintedLength(imageWidth: mark, label: $0) }
        }
        for fullWidth in desiredWidths {
            let label = fullWidth - mark
            var visible = false
            for room in 0...140 {
                let seat = CGFloat(room)
                let fitted = StatusItemController.fittedBoundaryLabel(
                    wanted: label, mark: mark, seat: seat, wasVisible: visible)
                visible = fitted > 0
                #expect(visible == (seat >= fullWidth + StatusItemController.labelReturnRoom))
                if seat >= mark { #expect(mark + fitted <= seat) }
            }
            for room in (0...140).reversed() {
                let seat = CGFloat(room)
                let fitted = StatusItemController.fittedBoundaryLabel(
                    wanted: label, mark: mark, seat: seat, wasVisible: visible)
                if fitted > 0 { #expect(mark + fitted <= seat) }
                if visible && seat >= fullWidth { #expect(fitted == label) }
                visible = fitted > 0
            }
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
