import JRBarTestSupport
import AppKit
@testable import JRBarCore
import JRBarUI
import SwiftUI
import Testing
@testable import JRBarApp

@MainActor
@Suite(.serialized, .renderProofAppearance)
struct PolishRound2Tests {
    nonisolated static let providerIDs = Array(Set(ProviderUsageRoadmap.entries.map(\.registeredProviderID) + SettingsKey.providers + ["kimi", "kilo", "openai-api", "t3code", "mystery"])).sorted()
    nonisolated static let windowNames = ["5h", "7d", "7d Fable", "Daily", "Credits", "Gemini Weekly", "Gemini 5-Pro (High)", "Claude + Fable (Thinking)", "Gemini 4 Argon"]

    static func provider(_ id: String, windows: [CoreUsageWindow] = [], availability: String) -> CoreProviderUsage {
        var provider = CoreProviderUsage(id: id, windows: windows)
        provider.availability = availability
        return provider
    }

    static func accessibilityValue(_ element: NSObject, _ key: String) -> Any? {
        let selector = NSSelectorFromString(key)
        guard element.responds(to: selector) else { return nil }
        return element.perform(selector)?.takeUnretainedValue()
    }

    static func elements(_ root: Any) -> [NSObject] {
        guard let element = root as? NSObject else { return [] }
        let children = accessibilityValue(element, "accessibilityChildren") as? [Any] ?? []
        return [element] + children.flatMap(elements)
    }

    static func buttonLabels(_ host: NSView) -> [String] {
        let application = NSApplication.shared
        let attribute = NSAccessibility.Attribute(rawValue: "AXEnhancedUserInterface")
        let previous = application.accessibilityAttributeValue(attribute)
        application.accessibilitySetValue(true, forAttribute: attribute)
        defer { application.accessibilitySetValue(previous ?? false, forAttribute: attribute) }
        return elements(host).filter { accessibilityValue($0, "accessibilityRole") as? String == "AXButton" }
            .compactMap { accessibilityValue($0, "accessibilityLabel") as? String }
    }

    @Test("every catalogue provider keeps a visible identity and named button, including absent providers",
          arguments: providerIDs)
    func providerIdentity(_ id: String) throws {
        let name = ProviderPalette.displayName(for: id)
        for availability in ["absent", "ready", "not_found"] {
            let provider = Self.provider(id, availability: availability)
            let host = NSHostingView(rootView: UsageOverviewProviderRow(provider: provider, name: name, now: 0,
                connected: true, windowNames: [], columnWidth: 64, snapshotReceivedAt: nil, select: {})
                .frame(width: 360))
            host.frame.size = host.fittingSize
            host.layoutSubtreeIfNeeded()
            #expect(host.fittingSize.height >= 36, "The identity occupies a row for \(id), \(availability)")
            let labels = Self.buttonLabels(host)
            #expect(labels.contains(name), "\(id), \(availability): \(labels)")
            if availability == "absent" {
                let renderer = ImageRenderer(content: host.rootView.background(Color.white).environment(\.colorScheme, .light))
                let bitmap = NSBitmapImageRep(cgImage: try #require(renderer.cgImage))
                var inks = Set<Int>()
                for y in 12..<24 {
                    for x in 16..<28 {
                        let color = try #require(bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB))
                        inks.insert(Int((color.redComponent + color.greenComponent + color.blueComponent) * 100))
                    }
                }
                #expect(inks.count > 2, "\(id) draws a mark inside its tile, including fallback marks")
            }
        }
    }

    @Test("the longest quota window names fit their Overview columns")
    func fullWindowNames() {
        let width = UsageOverviewHeader.columnWidth(for: Self.windowNames)
        for name in Self.windowNames {
            let lines = UsageOverviewHeader.titleLines(for: name)
            #expect(lines.count == 1)
            #expect(lines[0] == (name == "5h" ? "5-hour" : name == "7d" ? "7-day" : UsageWindowLabel.column(name)))
            let host = NSHostingView(rootView: Text(lines.joined(separator: "\n")).font(JRBarTokens.TypeStyle.caption.font).fixedSize())
            #expect(host.fittingSize.width <= width)
        }
        #expect(ScreenBarFullScreen.allCases.allSatisfy { $0.title.count <= 12 })
    }

    @Test func summaryQuotaRowsStayBesideTheirProvider() {
        let names = ["5h", "7d", "Monthly"]
        let columnWidth = UsageOverviewHeader.columnWidth(for: names)
        let width = UsageGaugeRow.compactWidth(windowCount: names.count, columnWidth: columnWidth)
        let provider = PanelCompositionTests.usage()
        let row = UsageGaugeRow(provider: provider, name: "Claude", now: PanelCompositionTests.time,
            style: .compact, windowNames: names, compactColumnWidth: columnWidth)
        let host = NSHostingView(rootView: row.frame(width: width).fixedSize(horizontal: false, vertical: true))
        #expect(host.fittingSize.height == UsageGaugeRow.compactRowHeight)
    }

    @Test("switching providers starts at the header after scrolling Overview")
    func switchingProviderResetsScroll() async throws {
        let suite = "jrbar-polish-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set("overview", forKey: "usageCenter.provider")
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "jrbar-polish.sock")
        core.handle(.connected)
        let providers = Self.providerIDs.map { Self.provider($0, availability: "absent") }
        core.apply(.state(CoreState(usage: CoreUsage(providers: providers))))
        let store = UsageCenterStore(core: core)
        store.readProviderRows = { [] }
        let host = NSHostingView(rootView: UsageCenterView(store: store).defaultAppStorage(defaults))
        let window = NSWindow(contentRect: NSRect(x: -20000, y: -20000, width: 980, height: 720),
                              styleMask: [.borderless], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        defer { window.contentView = nil; window.close() }
        func settle() async {
            for _ in 0..<12 { host.layoutSubtreeIfNeeded(); await drainMainQueue() }
        }
        func scrollViews(_ view: NSView) -> [NSScrollView] {
            (view as? NSScrollView).map { [$0] } ?? view.subviews.flatMap(scrollViews)
        }
        await settle()
        let overview = try #require(scrollViews(host).first { $0.bounds.width > 500 && $0.hasVerticalScroller })
        overview.contentView.scroll(to: NSPoint(x: 0, y: 400))
        overview.reflectScrolledClipView(overview.contentView)
        #expect(overview.contentView.bounds.minY >= 300)
        store.focus(provider: "codex")
        await settle()
        let detail = try #require(scrollViews(host).first { $0.bounds.width > 500 && $0.hasVerticalScroller })
        #expect(detail.contentView.bounds.minY <= 1)
        #expect(store.focusProvider == nil)
    }

}
