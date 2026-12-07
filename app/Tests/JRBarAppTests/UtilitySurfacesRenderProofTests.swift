import JRBarTestSupport
import AppKit
import Foundation
import SwiftUI
import Testing
@testable import JRBarApp
@testable import JRBarCore

/// Render proof for the utility surfaces people see: the Dock's preview
/// panel and ⌥⇥ switcher, the menu bar's Item Bar and layout editor, and
/// the rebuilt session timeline — each with realistic
/// fixtures (real app icons, drawn window stills, live agent marks), in
/// light and dark, over a desktop-like backdrop with a stand-in for the
/// glass the real panels float on. Rendered through `NSHostingView` and
/// `cacheDisplay`, so scroll views and buttons draw as themselves rather
/// than as ImageRenderer's placeholder. Off by default; set
/// `JRBAR_RENDER_PROOF=1` to write PNGs into `JRBAR_RENDER_PROOF_DIR`
/// (default `/tmp/jrbar-audit/utilities`).
@Suite("Utility surfaces render proof", .renderProofAppearance)
@MainActor
struct UtilitySurfacesRenderProofTests {

    // MARK: Always on

    /// The panel, the switcher and the Item Bar draw their fixtures
    /// without tripping — the proof shots below only run on request.
    @Test("the Dock preview, the switcher and the Item Bar render")
    func surfacesRender() throws {
        let preview = DockPreviewView(content: Fixtures.terminalContent(),
                                      actions: DockPreviewActions(content: Fixtures.terminalContent()))
        let switcher = DockSwitcherView(model: Fixtures.switcherModel(stills: true))
        let bar = MenuBarBarView(model: Fixtures.barModel(), tiles: MenuBarLiveTiles(),
                                 onTrigger: { _ in }, onRevealItem: { _ in },
                                 itemSection: { _ in .hidden }, onMoveItem: { _, _ in })
            .frame(width: 320, height: MenuBarBarLayout.contentSize(itemCount: 7).height)
        for view in [AnyView(preview), AnyView(switcher), AnyView(bar)] {
            let hosting = NSHostingView(rootView: view.fixedSize())
            hosting.layoutSubtreeIfNeeded()
            #expect(hosting.fittingSize.width > 40 && hosting.fittingSize.height > 20)
        }
    }

    private static func sized(_ content: DockPreviewContent, _ size: DockPreviewSize) -> DockPreviewContent {
        content.previewSize = size
        return content
    }

    private static let sizeFixtures: [(String, (DockPreviewSize) -> DockPreviewContent)] = [
        ("browser", { sized(Fixtures.browserContent(), $0) }),
        ("terminal", { sized(Fixtures.terminalContent(), $0) }),
        ("music", { sized(Fixtures.musicContent(), $0) }),
        ("compact", { sized(Fixtures.compactContent(), $0) }),
        ("nostills", { sized(Fixtures.noStillsContent(), $0) }),
    ]

    @Test("each preview size fits its viewport without changing native-card width")
    func sizesFitThePanel() {
        for (name, make) in Self.sizeFixtures {
            for size in DockPreviewSize.allCases {
                let content = make(size)
                let panel = DockPreviewPanel(content: content)
                let measured = panel.fittingSize()
                #expect(measured.height > 0 && measured.height <= size.maximumHeight, "\(name) at \(size)")
                if content.hasNativeCard { #expect(measured.width == size.contentWidth) }
                panel.close()
            }
        }
    }

    @Test("the Settings sample's desk holds every size at the farthest gap")
    func sampleDeskHoldsEverySetting() {
        for size in DockPreviewSize.allCases {
            let content = Self.sized(DockPreviewSamples.browser(), size)
            let preview = DockPreviewPanel(content: content)
            let panel = preview.fittingSize()
            let air = DockPreviewSample.air(dockGap: 40, coversLabel: false)
            let dock = DockPreviewSample.tile + DockPreviewSample.dockPad * 2
            let needed = panel.height + air + dock + 8
            #expect(needed <= DockPreviewSample.desk.height)
            #expect(panel.width + 16 <= DockPreviewSample.desk.width)
            preview.close()
        }
    }

    /// Pointing at a card brings up its verbs, and never widens it: a
    /// portrait window's narrow still stacks them down its edge instead,
    /// so the strip can't reflow under the pointer.
    @Test("a card's hover verbs never widen it, even a portrait window's")
    func hoverVerbsKeepTheCardsWidth() {
        let content = DockPreviewSamples.shapes(hug: true)
        let cases = content.windows.flatMap { window in [(window, false), (window, true)] }
        for (window, large) in cases {
            let size = DockEnhanceMath.cardSize(size: large ? .large : .small, aspect: DockEnhanceMath.aspect(of: window))
            func card(_ hover: Bool) -> CGSize {
                let view = DockPreviewCard(window: window, icon: content.icon, size: size, fillsStill: true,
                                           metrics: content.metrics, hoverShown: hover,
                                           actions: DockPreviewActions(content: content))
                let hosting = NSHostingView(rootView: view.fixedSize())
                hosting.layoutSubtreeIfNeeded()
                return hosting.fittingSize
            }
            let resting = card(false)
            let hovered = card(true)
            #expect(hovered == resting, "\(window.title) (large \(large)): \(resting) grew to \(hovered) on hover")
            #expect(resting.width >= DockPreviewCard.minColumn, "\(window.title) keeps a readable caption")
        }
    }

    /// The key row reads its caps off the line the controller writes, a
    /// tool's node follows its name, and a yellow disc takes dark ink.
    @Test("key caps, tool glyphs and verb ink read what they are given")
    func chromeHelpers() {
        let caps = DockKeyHints.parse(DockSwitcherList.verbHints(appMode: false, drilled: true))
        #expect(caps.count == 6)
        #expect(caps.first?.key == "W" && caps.first?.word == "close")
        #expect(caps[2].key == "F" && caps[2].word == "full screen")
        #expect(caps.last?.key == "↑" && caps.last?.word == "apps")
        #expect(ReconstructedTimelineView.toolSymbol("Bash") == "terminal.fill")
        #expect(ReconstructedTimelineView.toolSymbol("apply_patch") == "pencil")
        #expect(ReconstructedTimelineView.toolSymbol(nil) == "wrench.and.screwdriver.fill")
        #expect(DockChrome.isLight(DockChrome.caution))
        #expect(!DockChrome.isLight(DockChrome.stop))
    }

    /// A window title as long as a browser tab's truncates in its row;
    /// it never pushes the compact panel wider than short titles do.
    @Test("a long window title never widens the compact list")
    func compactTitleKeepsWidth() {
        let short = DockPreviewPanel(content: Fixtures.compactContent()).fittingSize()
        let long = Fixtures.compactContent()
        long.windows[3] = Fixtures.window(4, String(repeating: "a very long page title ", count: 12))
        let widened = DockPreviewPanel(content: long).fittingSize()
        #expect(widened.width == short.width)
    }

    @Test("one thumbnail bounds a Nightly name and a long status line")
    func oneCardHeaderStaysBounded() {
        let short = Fixtures.noStillsContent()
        short.windows = Array(short.windows.prefix(1))
        short.appName = "Short Application (Nightly)"
        let shortSize = DockPreviewPanel(content: short).fittingSize()

        let long = Fixtures.noStillsContent()
        long.windows = Array(long.windows.prefix(1))
        long.appName = "A Long Synthetic Application (Nightly)"
        long.appAgents = Array(repeating: Fixtures.working, count: 24)
        let longSize = DockPreviewPanel(content: long).fittingSize()

        #expect(longSize.width == shortSize.width)
        let card = DockEnhanceMath.cardSize(size: long.previewSize).width
        let expected = card + 2 * long.metrics.cardPad + 2 * long.metrics.panelInset
        #expect(longSize.width == expected)
    }

    @Test("a portrait thumbnail remains the panel's width")
    func portraitCardOwnsPanelWidth() throws {
        let content = DockPreviewSamples.shapes(hug: true)
        let portrait = try #require(content.windows.min { left, right in
            DockEnhanceMath.cardSize(size: content.previewSize, aspect: DockEnhanceMath.aspect(of: left)).width
                < DockEnhanceMath.cardSize(size: content.previewSize, aspect: DockEnhanceMath.aspect(of: right)).width
        })
        content.windows = [portrait]
        content.appName = "A Long Synthetic Application (Nightly)"
        content.appAgents = Array(repeating: Fixtures.working, count: 24)

        let panel = DockPreviewPanel(content: content).fittingSize()
        let card = DockEnhanceMath.cardSize(size: content.previewSize,
                                            aspect: DockEnhanceMath.aspect(of: portrait)).width
        let column = max(card, DockPreviewCard.minColumn)
        let expected = column + 2 * content.metrics.cardPad + 2 * content.metrics.panelInset
        #expect(panel.width == expected)
    }

    @Test("paused video metadata keeps its width and stays within the size limit")
    func pausedVideoMetadataKeepsWidth() {
        for size in DockPreviewSize.allCases {
            let short = Self.pausedVideo(title: "A video", artist: "A channel")
            short.previewSize = size
            let expected = DockPreviewPanel(content: short).fittingSize()
            let cases: [(String, String)] = [
                (String(repeating: "A synthetic video title ", count: 12), "A channel"),
                ("A video", String(repeating: "A synthetic channel name ", count: 12)),
            ]
            for (title, artist) in cases {
                let content = Self.pausedVideo(title: title, artist: artist)
                content.previewSize = size
                let actual = DockPreviewPanel(content: content).fittingSize()
                #expect(actual.width == expected.width)
                #expect(actual.height > 0 && actual.height <= size.maximumHeight)
            }
        }
    }

    @Test("hour-long video timestamps stay on one row")
    func pausedVideoHourTimestampsKeepHeight() {
        let short = Self.pausedVideo(title: "A video", artist: "A channel", duration: 258)
        let expected = DockPreviewPanel(content: short).fittingSize()
        for (duration, elapsed) in [(3600.0, 149.0), (7200.0, 3601.0), (360000.0, 359999.0)] {
            let content = Self.pausedVideo(title: "A video", artist: "A channel", duration: duration, elapsed: elapsed)
            let actual = DockPreviewPanel(content: content).fittingSize()
            #expect(actual.width == expected.width)
            #expect(actual.height == expected.height)
        }
    }

    private static func pausedVideo(title: String, artist: String, spacing: Double = 1,
                                    duration: Double = 3600, elapsed: Double = 149) -> DockPreviewContent {
        let content = Fixtures.musicContent(spacing: spacing)
        content.appName = "Video App"
        content.bundleID = "test.video-player"
        content.icon = NSImage(systemSymbolName: "play.rectangle", accessibilityDescription: nil)
        content.media = AlcoveMedia(title: title, artist: artist, playing: false,
                                    bundleIdentifier: "test.video-player", duration: duration, elapsed: elapsed,
                                    timestamp: 0)
        return content
    }
}

// MARK: - Fixtures

@MainActor
private enum Fixtures {
    // The Dock preview's fixtures live with the card's live sample
    // (`DockPreviewSamples`), so the proofs and Settings draw the same.
    static func icon(_ path: String) -> NSImage { DockPreviewSamples.icon(path) }
    static var terminalIcon: NSImage { DockPreviewSamples.terminalIcon }
    static var waiting: DockAgentMark { DockPreviewSamples.waiting }
    static var working: DockAgentMark { DockPreviewSamples.working }

    static func window(_ id: Int, _ title: String, still: NSImage? = nil,
                       minimized: Bool = false, fullScreen: Bool? = false) -> DockPreviewWindow {
        DockPreviewSamples.window(id, title, still: still, minimized: minimized, fullScreen: fullScreen)
    }

    static func terminalContent(large: Bool = false, spacing: Double = 1) -> DockPreviewContent {
        DockPreviewSamples.terminal(large: large, spacing: spacing)
    }

    static func browserContent(spacing: Double = 1) -> DockPreviewContent {
        DockPreviewSamples.browser(spacing: spacing)
    }

    static func noStillsContent(spacing: Double = 1) -> DockPreviewContent {
        DockPreviewSamples.noStills(spacing: spacing)
    }

    static func compactContent(spacing: Double = 1) -> DockPreviewContent {
        DockPreviewSamples.compact(spacing: spacing)
    }

    static func musicContent(spacing: Double = 1) -> DockPreviewContent {
        DockPreviewSamples.music(spacing: spacing)
    }

    // MARK: Switcher

    static func switcherModel(stills: Bool, query: String = "", latched: Bool = false,
                              armed: Bool = false, hints: Bool = false) -> DockSwitcherModel {
        let model = DockSwitcherModel()
        var waitingItem = SwitcherItem(id: "w1", pid: 1, appName: "Ghostty", icon: terminalIcon,
                                       title: "✳ polish the dock", minimized: false, onScreen: true,
                                       element: nil, windowID: 11)
        waitingItem.agent = waiting
        var workingItem = SwitcherItem(id: "w2", pid: 1, appName: "Ghostty", icon: terminalIcon,
                                       title: "release notes — codex", minimized: false, onScreen: true,
                                       element: nil, windowID: 12)
        workingItem.agent = working
        var mail = SwitcherItem(id: "w4", pid: 3, appName: "Mail", icon: icon("/System/Applications/Mail.app"),
                                title: "Inbox — 3 unread", minimized: false, onScreen: true,
                                element: nil, windowID: 14)
        mail.badge = "3"
        let all = [
            waitingItem,
            SwitcherItem(id: "w3", pid: 2, appName: "Safari", icon: icon("/Applications/Safari.app"),
                         title: "Liquid Glass — Apple Developer", minimized: false, onScreen: true,
                         element: nil, windowID: 13),
            workingItem,
            mail,
            SwitcherItem(id: "w5", pid: 4, appName: "Notes", icon: icon("/System/Applications/Notes.app"),
                         title: "Overnight plan", minimized: true, onScreen: false,
                         element: nil, windowID: 15),
            SwitcherItem(id: "w6", pid: 5, appName: "Finder", icon: icon("/System/Library/CoreServices/Finder.app"),
                         title: "Downloads", minimized: false, onScreen: false,
                         element: nil, windowID: 16),
        ]
        model.items = query.isEmpty ? all : all.filter { $0.appName.lowercased().hasPrefix(query) }
        model.selection = query.isEmpty ? 1 : 0
        model.query = query
        model.latched = latched
        if stills {
            model.thumbnails = [
                "w1": Still.terminal(.waiting), "w2": Still.terminal(.working),
                "w3": Still.browser(hue: 0.58), "w4": Still.browser(hue: 0.6),
                "w5": Still.browser(hue: 0.13),
            ]
        }
        if armed {
            model.armedID = "w1"
            model.armedAccent = waiting.accent
            model.armedNote = "Claude is waiting on you here — ⌘W again to close"
        }
        if hints {
            model.hints = DockSwitcherList.verbHints(appMode: false, drilled: false)
        }
        return model
    }

    // MARK: Item Bar

    static let barItems: [MenuBarItem] = [
        MenuBarItem(id: "istat", ownerPID: 11, ownerName: "iStat Menus",
                    bounds: CGRect(x: 1200, y: 0, width: 58, height: 24), title: "CPU",
                    windowID: 1, bundleID: "com.bjango.istatmenus"),
        MenuBarItem(id: "weather", ownerPID: 12, ownerName: "Weather",
                    bounds: CGRect(x: 1250, y: 0, width: 40, height: 24), title: "72°",
                    windowID: 2, bundleID: "com.apple.weather.menu"),
        MenuBarItem(id: "vpn", ownerPID: 13, ownerName: "ProtonVPN",
                    bounds: CGRect(x: 4000, y: 0, width: 24, height: 24), title: "VPN",
                    windowID: 3, bundleID: "ch.protonvpn.mac"),
        MenuBarItem(id: "tailscale", ownerPID: 14, ownerName: "Tailscale",
                    bounds: CGRect(x: 4030, y: 0, width: 24, height: 24), title: nil,
                    windowID: 4, bundleID: "io.tailscale.ipn.macos"),
        MenuBarItem(id: "dropover", ownerPID: 15, ownerName: "Dropover",
                    bounds: CGRect(x: 4060, y: 0, width: 24, height: 24), title: nil,
                    windowID: 5, bundleID: "me.damir.dropover-mac"),
        MenuBarItem(id: "shottr", ownerPID: 16, ownerName: "Shottr",
                    bounds: CGRect(x: 4090, y: 0, width: 24, height: 24), title: nil,
                    windowID: 6, bundleID: "cc.ffitch.shottr"),
        MenuBarItem(id: "bt", ownerPID: 17, ownerName: "Bluetooth",
                    bounds: CGRect(x: 4120, y: 0, width: 24, height: 24), title: nil,
                    windowID: 7, bundleID: nil),
    ]

    static func barModel(query: String? = nil, selection: Int = 0) -> MenuBarBarModel {
        let model = MenuBarBarModel()
        model.items = barItems
        model.parkedIDs = ["bt"]
        model.glyphs = [
            "vpn": glyph("lock.shield.fill"),
            "tailscale": glyph("point.3.filled.connected.trianglepath.dotted"),
            "dropover": glyph("tray.and.arrow.down.fill"),
        ]
        model.updatedIDs = ["tailscale"]
        if let query { model.keys = MenuBarBarKeys.State(query: query, selection: selection) }
        return model
    }

    static func glyph(_ symbol: String) -> MenuBarGlyphCache.Face {
        let config = NSImage.SymbolConfiguration(pointSize: 14, weight: .medium)
        let image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)?
            .withSymbolConfiguration(config) ?? NSImage()
        image.isTemplate = true
        return MenuBarGlyphCache.Face(image: image, width: max(18, image.size.width + 4), template: true)
    }
}

// MARK: - Drawn window stills

/// The drawn stills the Dock samples use — a terminal running an
/// agent, a browser page — shared with the card's live sample.
private typealias Still = DockSampleStill
