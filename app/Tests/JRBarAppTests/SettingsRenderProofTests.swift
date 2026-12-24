import JRBarTestSupport
import JRBarUI
import QuartzCore
import AppKit
import Foundation
import SwiftUI
import Synchronization
import Testing
@testable import JRBarApp
@testable import JRBarCore

@Suite("Settings render proof", .renderProofAppearance)
@MainActor
struct SettingsRenderProofTests {
    nonisolated static let enabled = ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1"

    /// The detail pane's width at the window's older default size;
    /// `JRBAR_RENDER_PROOF_WIDTH=430` draws the narrowest the window allows.
    static let paneWidth: CGFloat = ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF_WIDTH"]
        .flatMap(Double.init).map { CGFloat($0) } ?? 560

    static var directory: URL {
        URL(fileURLWithPath: ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF_DIR"]
            ?? "/tmp/jrbar-settings-proof", isDirectory: true)
    }

    /// The mock's default document is the same across the Settings fixtures.
    /// Cache its subprocess result. The catalogue test loads it off the main actor.
    nonisolated private static let mockDocument = Result { try loadMockDocument() }

    nonisolated private static func document() throws -> JSONValue {
        if let path = ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF_SETTINGS"] {
            let data = try Data(contentsOf: URL(fileURLWithPath: path))
            return try JSONDecoder().decode(JSONValue.self, from: data)
        }
        return try mockDocument.get()
    }

    nonisolated private static func loadMockDocument() throws -> JSONValue {
        let script = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
            .appending(path: "scripts/mock-core.py")
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/env")
        process.arguments = ["python3", "-c", """
            import importlib.util, json, sys
            spec = importlib.util.spec_from_file_location("mock_core", sys.argv[1])
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            print(json.dumps(module.default_settings_document()))
            """, script.path]
        let pipe = Pipe()
        process.standardOutput = pipe
        try process.run()
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return try JSONDecoder().decode(JSONValue.self, from: data)
    }

    /// A Settings store over the mock document, with its toys and
    /// utilities built the way the delegate builds them but never started.
    struct Fixture {
        let core: CoreModel
        let settings: SettingsStore
        let toys: ToysStore
        let utilities: UtilitiesStore
    }

    static func fixture(firmware: FirmwareStore? = nil, document fixtureDocument: JSONValue? = nil) throws -> Fixture {
        let document = try fixtureDocument ?? Self.document()
        let core = CoreModel(socketPath: NSTemporaryDirectory() + "jrbar-render-proof.sock")
        core.apply(.settings(CoreSettings(generation: 1, schema: CoreProtocol.knownSettingsSchema,
                                          document: document)))
        let settings = SettingsStore(core: core, firmware: firmware)
        let toys = ToysStore(core: core, settings: settings, state: ToysState(),
                             cardModel: makeTestCardModel(), notchRuntimeEnabled: false)
        settings.toys = toys
        // A few agents with rules, so the Agent Overview card's table
        // has rows to draw: one loud, one quiet, one following.
        var state = UtilitiesState()
        state.agents.alertRules = [
            "claude": .followGlobal,
            "codex": AgentAlertRule(completions: true, escalationCeiling: 3),
            "grok": AgentAlertRule(asks: true, completions: false, sounds: false, escalationCeiling: 1),
        ]
        let utilities = UtilitiesStore(core: core, settings: settings, state: state)
        settings.utilities = utilities
        return Fixture(core: core, settings: settings, toys: toys, utilities: utilities)
    }

    // MARK: Rendering

    /// Draws `view` in an offscreen window at `size` under the given
    /// appearance and returns its layer tree as a bitmap — AppKit-backed
    /// controls included, which `ImageRenderer` cannot draw.
    static func snapshot<V: View>(_ view: V, size: CGSize, dark: Bool, growToFit: Bool = false,
                                  requiresKey: Bool = false) throws -> NSBitmapImageRep {
        if ProcessInfo.processInfo.environment["JRBAR_RENDER_PROOF"] == "1" { try RenderProofAppearance.pinDefaultAccent() }
        let appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
        let hosting = NSHostingView(rootView: view
            .environment(\.colorScheme, dark ? .dark : .light)
            .environment(\.controlActiveState, .key)
            .tint(.blue).accentColor(.blue)
            .frame(width: size.width, height: growToFit ? nil : size.height))
        let window = SettingsKeyProofWindow(contentRect: NSRect(origin: CGPoint(x: -20000, y: -20000), size: size),
                              styleMask: [.borderless], backing: .buffered, defer: false)
        window.appearance = appearance
        window.isReleasedWhenClosed = false
        window.contentView = hosting
        hosting.frame = NSRect(origin: .zero, size: size)
        defer { window.contentView = nil; window.close() }
        var captureSize = size
        if growToFit {
            hosting.layoutSubtreeIfNeeded()
            captureSize.height = max(size.height, ceil(hosting.fittingSize.height))
            window.setContentSize(captureSize)
            hosting.frame = NSRect(origin: .zero, size: captureSize)
        }
        if enabled && requiresKey {
            try WindowPresenter.renderProofKey(window)
            if !window.isKeyWindow { FoundationRenderProofTests.runUntilKey(window) }
            #expect(window.isKeyWindow)
        }
        for _ in 0..<6 {
            hosting.layoutSubtreeIfNeeded()
            window.displayIfNeeded()
            RunLoop.main.run(until: Date().addingTimeInterval(0.05))
        }
        let scale: CGFloat = 2
        let rep = try #require(NSBitmapImageRep(
            bitmapDataPlanes: nil, pixelsWide: Int(captureSize.width * scale), pixelsHigh: Int(captureSize.height * scale),
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0))
        rep.size = captureSize
        let context = try #require(NSGraphicsContext(bitmapImageRep: rep))
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        appearance?.performAsCurrentDrawingAppearance {
            hosting.cacheDisplay(in: hosting.bounds, to: rep)
        }
        NSGraphicsContext.restoreGraphicsState()
        return rep
    }

    /// Crops a snapshot's empty tail: rows at the bottom that match the
    /// last row's colour everywhere.
    static func cropped(_ rep: NSBitmapImageRep, margin: Int = 24) -> CGImage? {
        guard let image = rep.cgImage else { return nil }
        let width = image.width, height = image.height
        guard let data = image.dataProvider?.data, let bytes = CFDataGetBytePtr(data) else { return image }
        let row = image.bytesPerRow, pixel = image.bitsPerPixel / 8
        func color(_ x: Int, _ y: Int) -> (Int, Int, Int) {
            let offset = y * row + x * pixel
            return (Int(bytes[offset]), Int(bytes[offset + 1]), Int(bytes[offset + 2]))
        }
        let background = color(width / 2, height - 1)
        var last = height - 1
        scan: while last > 0 {
            for x in stride(from: 0, to: width, by: 3) {
                let c = color(x, last)
                if abs(c.0 - background.0) + abs(c.1 - background.1) + abs(c.2 - background.2) > 12 { break scan }
            }
            last -= 1
        }
        let keep = min(height, last + margin * 2)
        return image.cropping(to: CGRect(x: 0, y: 0, width: width, height: keep))
    }

    /// A monitor that answers, so buttons that need one draw enabled.
    private static func goLive(_ core: CoreModel) {
        core.handle(.connected)
        core.apply(.state(CoreState(sessions: [], asks: [])))
    }
}

@MainActor
private final class SettingsKeyProofWindow: NSWindow {
    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { true }
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
}

extension SettingsRenderProofTests {
    @Test(.enabled(if: enabled))
    func searchAndFeaturePages() throws {
        for dark in [false, true] {
            let fixture = try Self.fixture()
            defer { fixture.toys.shutdown() }
            Self.goLive(fixture.core)
            let store = fixture.settings
            func draw<V: View>(_ name: String, _ size: CGSize, _ view: V) throws {
                let ground = view.background(Color(nsColor: .windowBackgroundColor))
                let bitmap = try Self.snapshot(ground, size: size, dark: dark)
                let png = try #require(bitmap.representation(using: .png, properties: [:]))
                try FileManager.default.createDirectory(at: Self.directory, withIntermediateDirectories: true)
                try png.write(to: Self.directory.appendingPathComponent("settings-\(name)-\(dark ? "dark" : "light").png"))
            }
            let window = CGSize(width: 860, height: 720)
            store.searchQuery = "sound"
            store.settleSearch()
            store.moveSelectedHit(1)
            try draw("search-sound", window, SettingsRootView(store: store))
            store.searchQuery = ""
            for page in [SettingsStore.Page.toys, .notch] {
                store.page = page
                try draw("page-\(page.rawValue)", window, SettingsRootView(store: store))
            }
            try draw("feature-costs", CGSize(width: 620, height: 640), Form { FeatureCostGroup(store: store) }.formStyle(.grouped))
        }
    }

    static func assertCatalogueHomes() async throws {
        let expected = SettingsCatalogueHomes.expected
        #expect(Set(expected.keys) == Set(SettingsKey.all.map(\.path)), "Every catalogue key needs an explicit destination")
        let base = try await Task.detached { try document() }.value
        let fixture = try Self.fixture(document: base)
        defer { fixture.toys.shutdown() }
        Self.goLive(fixture.core)
        let hardware = fixture.settings.deviceEntries.map { CoreDevice(id: $0.id, kind: $0.kind, connected: true) }
        fixture.core.apply(.state(CoreState(devices: hardware)))
        let provider = try JSONDecoder().decode(ProviderRow.self, from: Data("""
        {"id":"claude","enabled":true,"usage_consent":{"granted":false,"version":1}}
        """.utf8))
        fixture.settings.providerList.readRows = { [provider] }
        await fixture.settings.providerList.refresh()
        fixture.settings.openFolds.formUnion([SettingsFold.dotClock, SettingsFold.eventSounds])
        let customShape = SettingsDocument(base)
            .replacing("screen_bar_notch_profile", with: .string("custom"))
            .replacing("auto_dim.mode", with: .string("ambient"))
            .replacing(SettingsPath(SettingsFormRows.namedFocusRules.path), with: .bool(true))
        fixture.core.apply(.settings(CoreSettings(generation: 2, schema: CoreProtocol.knownSettingsSchema, document: customShape.root)))

        var homes: [String: Set<String>] = [:]
        let renderedOwners = expected.merging(["calibration_profiles": "studio.profiles"]) { current, _ in current }
        let sheetOwners = Set(SettingsAdvancedGroup.allCases.map { "sheet.\($0)" })
        func record(_ paths: Set<String>, at route: String) {
            for key in paths.map(SettingsCatalogueHomes.normalized) where renderedOwners[key] != nil {
                let home = route == "advanced" && key.hasPrefix("devices[].") ? "devices/hardware" : route
                homes[key, default: []].insert(home)
            }
        }

        let store = fixture.settings
        for page in SettingsStore.Page.sidebarPages {
            store.page = page
            let form = SettingsPageBody(store: store, page: page).environment(store)
            record(try await controlPaths(form), at: page.rawValue)
        }
        store.openFeature("keepAwake")
        let awake = SettingsSheetContent(store: store, sheet: .feature("keepAwake"))
        record(try await controlPaths(awake), at: "notch/keepAwake")
        store.closeSettingsSheet()
        store.page = .agents
        let providerPage = SettingsProviderDetail(store: store, provider: provider.id)
        record(try await controlPaths(providerPage), at: "agents/provider")

        store.showAdvanced()
        store.advancedGroups = Set(SettingsAdvancedGroup.allCases.filter {
            expected.values.contains("sheet.\($0)")
        })
        record(try await controlPaths(SettingsSheetContent(store: store, sheet: .advanced)), at: "advanced")
        store.closeSettingsSheet()
        // The sheet above covers ambient settings. Search can also reveal
        // the two alternative controls without writing the active mode.
        for title in ["Between", "Display brightness floor"] {
            let entry = try #require(SettingsSearch.rows.first { $0.title == title })
            store.reveal(entry)
            #expect(store.sheet == .advanced && store.advancedGroups == [.dimming])
            record(try await controlPaths(AutoDimSection(store: store)), at: "advanced")
        }
        store.closeSettingsSheet()

        for device in store.deviceEntries where device.kind != "screen_bar" {
            let view = SettingsSheetContent(store: store, sheet: .device(device.id))
            record(try await controlPaths(view), at: "devices/hardware")
        }
        let device = try #require(store.deviceEntries.first)
        let calibration = CalibrationSheet(store: store, deviceID: device.id, dismiss: {}, fineTuneExpanded: true)
        record(try await controlPaths(calibration), at: "devices/calibration")

        let suite = "jrbar.catalogue-home-\(UUID().uuidString)"
        let defaults = try #require(UserDefaults(suiteName: suite))
        defer { defaults.removePersistentDomain(forName: suite) }
        let studio = EffectStudioStore(core: fixture.core, defaults: defaults, settings: store)
        studio.covered = true
        studio.lightsStudio.requestPlan = {
            StudioLightPlan(mixes: [StudioMix(id: "color_blend", name: "Smooth", parameters: [])], devices: [])
        }
        studio.finishLookLoader = {
            FinishLookList(current: "bloom", enabled: true, looks: [
                FinishLookList.Look(style: "bloom", label: "Bloom", program: "#0088FF", dotProgram: "#0088FF")])
        }
        studio.scenePackLoader = { [ScenePackSummary(id: "fixture", name: "Fixture", scenes: ["calm"], installed: true)] }
        await studio.loadScenePacks()
        await studio.lightsStudio.refreshPlan()
        var studioPaths: [EffectStudioStore.Mode: Set<String>] = [:]
        for mode in EffectStudioStore.Mode.allCases {
            studio.mode = mode
            // The workspace uses this page builder in the live window.
            // Its preview stage, sidebar, and alerts do not own settings.
            let paths = try await controlPaths(StudioWorkspace(store: studio).page)
            studioPaths[mode] = paths
            record(paths, at: "studio.\(mode.rawValue)")
        }

        for (key, destination) in renderedOwners {
            let route = sheetOwners.contains(destination) ? "advanced" : destination
            #expect(homes[key] == [route], "\(key): expected \(route), rendered \(homes[key] ?? [])")
        }
        let beforeSearch = fixture.core.settings?.document
        store.onOpenStudioSearch = { studio.reveal($0) }
        for entry in SettingsSearch.rows where entry.chapter == .lighting {
            let previousRequest = studio.searchRequest
            store.reveal(entry)
            #expect(studio.searchRequest == previousRequest + 1, "\(entry.id) must route through Studio")
            let target = try #require(studio.searchPath)
            #expect(studioPaths[studio.mode]?.contains(target) == true,
                    "\(entry.id) did not render its target \(target) in \(studio.mode)")
        }
        #expect(fixture.core.settings?.document == beforeSearch, "Search must not write settings to reveal a control")
    }

    static func controlPaths<V: View>(_ view: V) async throws -> Set<String> {
        let occurrences = await settingsPreference(SettingsControlOccurrences.self, in: view)
        let counts = Dictionary(grouping: occurrences, by: { $0 }).mapValues(\.count)
        #expect(counts.values.allSatisfy { $0 == 1 }, "Repeated rendered bindings: \(counts.filter { $0.value > 1 })")
        return Set(occurrences)
    }

    static func settingsPreference<Key: PreferenceKey, Content: View>(
        _ key: Key.Type, in view: Content
    ) async -> Key.Value where Key.Value: Equatable & Sendable {
        let value = Mutex(Key.defaultValue)
        let root = view.onPreferenceChange(key) { change in value.withLock { $0 = change } }
            .environment(\.ledPreviewsHeld, true)
            .environment(\.renderSnapshot, true)
        let renderer = ImageRenderer(content: root)
        renderer.proposedSize = ProposedViewSize(width: 720, height: 1)
        // Evaluate the view's preference graph without drawing or creating a window.
        renderer.render { _, _ in }
        await drainMainQueue()
        return withExtendedLifetime(renderer) { value.withLock { $0 } }
    }
}
