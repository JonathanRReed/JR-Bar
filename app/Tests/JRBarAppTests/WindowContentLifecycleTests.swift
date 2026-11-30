import AppKit
import Darwin
import JRBarTestSupport
import SwiftUI
import JRBarCore
import Testing
@testable import JRBarApp

/// The shared attach/detach every titled window uses. Nothing here is
/// shown or activated: each test builds its own offscreen window.
@MainActor
@Suite("Window content lifecycle")
struct WindowContentLifecycleTests {
    static func window(resizable: Bool = true) -> NSWindow {
        var style: NSWindow.StyleMask = [.titled, .closable, .fullSizeContentView]
        if resizable { style.insert(.resizable) }
        let window = NSWindow(contentRect: NSRect(x: 80, y: 120, width: 700, height: 480),
                              styleMask: style, backing: .buffered, defer: false)
        window.toolbarStyle = .unified
        window.toolbar = NSToolbar(identifier: "lifecycle-test")
        return window
    }

    @Test func detachReleasesTheGraphAndKeepsTheGeometry() async {
        let window = Self.window()
        weak var firstHost: NSViewController?
        weak var firstView: NSView?
        autoreleasepool {
            let host = WindowContentLifecycle.attach(to: window, title: "Studio", subtitle: "JR-Bar") {
                WindowContentLifecycle.hosting(Text("studio").frame(width: 300, height: 200))
            }
            firstHost = host
            firstView = host.view
            #expect(window.contentViewController === host)
        }
        #expect(window.title == "Studio")
        #expect(window.subtitle == "JR-Bar")
        window.minSize = NSSize(width: 600, height: 400)
        window.setFrame(NSRect(x: 80, y: 120, width: 760, height: 560), display: false)
        let frame = window.frame
        let minSize = window.minSize
        let maxSize = window.maxSize

        autoreleasepool { WindowContentLifecycle.detach(from: window) }
        for _ in 0..<3 { await Task.yield() }
        await drainMainQueue()
        #expect(window.contentViewController == nil)
        #expect(firstHost == nil, "a closed window must not keep its SwiftUI graph")
        #expect(firstView == nil, "the NSHostingView goes too, not only its controller")
        #expect(window.frame == frame)
        #expect(window.minSize == minSize)
        #expect(window.maxSize == maxSize)

        for _ in 0..<2 {
            let host = WindowContentLifecycle.attach(to: window, title: "Studio", subtitle: "JR-Bar") {
                WindowContentLifecycle.hosting(Text("studio").frame(width: 300, height: 200))
            }
            #expect(window.contentViewController === host)
            #expect(window.subtitle == "JR-Bar")
            #expect(window.frame == frame, "reopening must not resize the window to its content")
            #expect(window.minSize == minSize)
            #expect(window.maxSize == maxSize)
            WindowContentLifecycle.detach(from: window)
        }
    }

    @Test func attachingTwiceKeepsTheLiveContent() {
        let window = Self.window()
        var built = 0
        let first = WindowContentLifecycle.attach(to: window, title: "History") {
            built += 1
            return WindowContentLifecycle.hosting(Text("history"))
        }
        let second = WindowContentLifecycle.attach(to: window, title: "History") {
            built += 1
            return WindowContentLifecycle.hosting(Text("history"))
        }
        #expect(first === second)
        #expect(built == 1, "an open window keeps its graph; only a closed one rebuilds")
    }

    @Test func theHostingControllerLeavesTheLimitsToTheWindow() {
        let hosting = WindowContentLifecycle.hosting(Text("x"))
        #expect(hosting.sizingOptions == [])
    }

    // MARK: The content's size on the way in

    /// Every size a window passes through while it is watched. Resize
    /// notifications are posted on the main thread as the frame changes,
    /// so the list is complete when the watched call returns.
    final class ResizeLog: @unchecked Sendable {
        var sizes: [NSSize] = []
        private var observer: NSObjectProtocol?

        @MainActor
        func watch(_ window: NSWindow?) {
            observer = NotificationCenter.default.addObserver(
                forName: NSWindow.didResizeNotification, object: window, queue: nil
            ) { [weak self] note in
                let resized = note.object as? NSWindow
                MainActor.assumeIsolated {
                    guard let resized else { return }
                    self?.sizes.append(resized.frame.size)
                }
            }
        }

        func stop() {
            if let observer { NotificationCenter.default.removeObserver(observer) }
            observer = nil
        }
    }

    /// A window takes the size of the view it is handed, and a hosting
    /// view that owns no size is zero by zero. The content goes in already
    /// at the window's content size, so the window never folds to a
    /// sliver on the way: that fold squeezed the toolbar's title into
    /// conflicting constraints when the Overview was built.
    @Test(arguments: [true, false])
    func contentArrivesAtTheWindowsContentSize(fullSizeContent: Bool) {
        var style: NSWindow.StyleMask = [.titled, .closable, .resizable]
        if fullSizeContent { style.insert(.fullSizeContentView) }
        let window = NSWindow(contentRect: NSRect(x: 80, y: 120, width: 700, height: 480),
                              styleMask: style, backing: .buffered, defer: false)
        window.toolbarStyle = .unified
        window.toolbar = NSToolbar(identifier: "lifecycle-size-test")
        let frame = window.frame
        let contentSize = window.contentRect(forFrameRect: frame).size
        let log = ResizeLog()
        log.watch(window)
        let host = WindowContentLifecycle.attach(to: window, title: "Sample window", subtitle: "JR-Bar") {
            WindowContentLifecycle.hosting(Text("overview").frame(maxWidth: .infinity, maxHeight: .infinity))
        }
        log.stop()
        defer { WindowContentLifecycle.detach(from: window) }

        #expect(!window.isVisible, "built, not shown")
        #expect(host.view.frame.size == contentSize, "the hosting view is the window's content size")
        #expect(window.contentView?.frame.size == contentSize)
        #expect(log.sizes.isEmpty, "the window never changes size on the way: \(log.sizes)")
        #expect(window.frame == frame)
        #expect(window.title == "Sample window")
        #expect(window.subtitle == "JR-Bar")
    }

    /// The Overview is built with its titlebar settled first: the window
    /// never passes through a size under its own minimum, and it comes out
    /// at its size and minimum, titled, with the content filling it.
    @Test func theOverviewIsBuiltAtItsSize() {
        let controller = OverviewWindowController(store: OverviewStore(core: CoreModel()))
        let log = ResizeLog()
        log.watch(nil)
        let window = controller.makeWindow()
        log.stop()
        defer { WindowContentLifecycle.detach(from: window) }

        let minimum = NSSize(width: 960, height: 480)
        let undersized = log.sizes.filter { $0.width < minimum.width || $0.height < minimum.height }
        #expect(undersized.isEmpty, "no window folds below the Overview's minimum while it is built: \(undersized)")
        #expect(!window.isVisible, "built, not shown")
        // AppKit may add the toolbar's height to the content minimum.
        #expect(window.minSize.width == minimum.width)
        #expect(window.minSize.height >= minimum.height)
        #expect(window.toolbarStyle == .unified)
        #expect(window.title == "Agents")
        #expect(window.subtitle == "JR-Bar")
        let contentSize = window.contentRect(forFrameRect: window.frame).size
        #expect(window.contentViewController?.view.frame.size == contentSize)
    }

    // MARK: Every titled window

    /// Attaches a controller's content to a plain window, lays it out so
    /// the SwiftUI graph is really built, closes it through the
    /// controller's own delegate method, and checks the graph went.
    private func expectCloseReleasesContent(
        of delegate: NSWindowDelegate, window: NSWindow = window(), profile: String? = nil,
        attach: (NSWindow) -> NSViewController,
        sourceLocation: SourceLocation = #_sourceLocation
    ) async {
        weak var host: NSViewController?
        weak var view: NSView?
        sampleMemory(profile, phase: "before-attach")
        let start = ProcessInfo.processInfo.systemUptime
        autoreleasepool {
            let attached = attach(window)
            attached.view.layoutSubtreeIfNeeded()
            host = attached
            view = attached.view
            #expect(window.contentViewController === attached, sourceLocation: sourceLocation)
        }
        sampleMemory(profile, phase: "laid-out", since: start)
        autoreleasepool {
            delegate.windowWillClose?(Notification(name: NSWindow.willCloseNotification, object: window))
        }
        for _ in 0..<3 { await Task.yield() }
        await drainMainQueue()
        sampleMemory(profile, phase: "closed")
        #expect(window.contentViewController == nil, sourceLocation: sourceLocation)
        #expect(host == nil, "a closed window must not keep its SwiftUI graph", sourceLocation: sourceLocation)
        #expect(view == nil, "the hosting view goes with its controller", sourceLocation: sourceLocation)
        if profile != nil, Self.profiling {
            autoreleasepool { _ = malloc_zone_pressure_relief(nil, 0) }
            sampleMemory(profile, phase: "after-allocator-relief")
            autoreleasepool {
                let reopen = ProcessInfo.processInfo.systemUptime
                let attached = attach(window)
                attached.view.layoutSubtreeIfNeeded()
                sampleMemory(profile, phase: "reopened", since: reopen)
                delegate.windowWillClose?(Notification(name: NSWindow.willCloseNotification, object: window))
            }
        }
    }

    private static let profiling = ProcessInfo.processInfo.environment["JRBAR_WINDOW_MEMORY_PROFILE"] == "1"

    /// Measure the isolated test host. This includes the SwiftUI layout
    /// but no WindowServer presentation or real daemon work.
    private func sampleMemory(_ surface: String?, phase: String, since: TimeInterval? = nil) {
        guard Self.profiling, let surface else { return }
        let layoutMS = since.map { (ProcessInfo.processInfo.systemUptime - $0) * 1_000 } ?? 0
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout.size(ofValue: info) / MemoryLayout<integer_t>.size)
        let result = withUnsafeMutablePointer(to: &info) {
            $0.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
            }
        }
        #expect(result == KERN_SUCCESS)
        print("WINDOW_MEM surface=\(surface) phase=\(phase) physical=\(info.phys_footprint) peak=\(info.ledger_phys_footprint_peak) layout_ms=\(layoutMS)")
    }

    @Test func effectStudioDropsItsGraphOnClose() async {
        let store = EffectStudioStore(core: CoreModel())
        store.search = "aurora"
        let controller = EffectStudioWindowController(store: store)
        await expectCloseReleasesContent(of: controller, profile: "studio") { controller.attachContent(to: $0) }
        #expect(store.search == "aurora")
    }

    @Test func controlCenterDropsItsGraphOnClose() async {
        let store = DeckStore(core: CoreModel())
        store.applyAuxiliary = true
        let controller = ControlCenterWindowController(store: store)
        await expectCloseReleasesContent(of: controller, profile: "control-center") { controller.attachContent(to: $0) }
        #expect(store.applyAuxiliary)
        #expect(!store.isWindowOpen)
    }

    @Test func creatorMicroIsNamedForThePad() {
        let controller = ControlCenterWindowController(store: DeckStore(core: CoreModel()))
        let window = Self.window(resizable: true)
        controller.attachContent(to: window)
        #expect(window.title == "Creator Micro")
        #expect(window.subtitle.isEmpty, "the name says it; no second line repeats it")
        WindowContentLifecycle.detach(from: window)
    }

    @Test func historyDropsItsGraphOnClose() async {
        let store = HistoryStore(core: CoreModel())
        store.mode = .events
        store.replay.isOpen = true
        store.replay.events = [CoreEvent(id: "fixture", kind: "completion")]
        let controller = HistoryWindowController(store: store)
        await expectCloseReleasesContent(of: controller, profile: "history") { controller.attachContent(to: $0) }
        #expect(store.mode == .events)
        #expect(store.replay.events.isEmpty)
    }

    @Test func usageCenterDropsItsGraphOnClose() async {
        let store = UsageCenterStore(core: CoreModel())
        store.focusProvider = "codex"
        let controller = UsageCenterWindowController(store: store)
        await expectCloseReleasesContent(of: controller, profile: "usage-center") { controller.attachContent(to: $0) }
        #expect(store.focusProvider == "codex")
    }

    @Test func overviewDropsItsGraphOnClose() async {
        let store = OverviewStore(core: CoreModel())
        store.search = "ship"
        if Self.profiling {
            store.pane = .graph
            store.graphScope = .everything
            store.roster = (0..<2_000).map { index in
                CoreRosterEntry(session: CoreSession(id: "fixture-\(index)", provider: "codex", mode: "working"))
            }
        }
        store.timelinePage = CoreTimelinePage(gaps: ["Synthetic page"])
        store.timelineSessionID = "fixture"
        let controller = OverviewWindowController(store: store)
        await expectCloseReleasesContent(of: controller, profile: "overview") { controller.attachContent(to: $0) }
        #expect(store.search == "ship")
        #expect(store.timelinePage == nil)
        #expect(store.timelineSessionID == nil)
    }

    @Test func setupDropsItsGlassCardOnClose() async {
        let store = SetupStore(model: SetupModel(), load: { SetupState() }, persist: { _ in })
        store.jump(to: .agents)
        let controller = SetupWindowController(store: store)
        await expectCloseReleasesContent(of: controller, window: Self.window(resizable: false), profile: "setup") {
            controller.attachContent(to: $0)
        }
        #expect(store.step == .agents)
    }

    @Test func whatsNewDropsItsGlassCardOnClose() async {
        let controller = WhatsNewWindowController()
        await expectCloseReleasesContent(of: controller, window: Self.window(resizable: false), profile: "whats-new") {
            controller.attachContent(to: $0)
        }
    }

    @Test(.temporaryDirectory) func aquariumDropsItsHostingViewOnClose() async throws {
        let core = CoreModel()
        let toys = ToysStore(core: core, settings: SettingsStore(core: core), state: ToysState(),
                             cardModel: makeTestCardModel(), notchRuntimeEnabled: false,
                             nativeSourcesEnabled: false)
        defer { toys.shutdown() }
        let tank = try #require(toys.aquarium)
        let controller = AquariumWindowController(toy: tank)
        weak var view: NSView?
        sampleMemory("aquarium", phase: "before-attach")
        let start = ProcessInfo.processInfo.systemUptime
        autoreleasepool {
            controller.show(activate: false)
            view = controller.lifecycleWindow?.contentView
            view?.layoutSubtreeIfNeeded()
        }
        #expect(view != nil)
        sampleMemory("aquarium", phase: "laid-out", since: start)
        autoreleasepool { controller.close() }
        await drainMainQueue()
        sampleMemory("aquarium", phase: "closed")
        #expect(controller.lifecycleWindow == nil)
        #expect(controller.lifecycleObservers.isEmpty)
        #expect(view == nil)
    }
}
