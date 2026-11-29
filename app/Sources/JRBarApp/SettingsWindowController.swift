import JRBarCore
import AppKit
import SwiftUI

/// The "JR-Bar Settings" window: a standard titled, resizable window that
/// remembers its frame, hosting the SwiftUI split view. One per app; the
/// accessory app activates itself only while this window is up.
@MainActor
final class SettingsWindowController: NSObject, NSWindowDelegate {
    /// Room for a card's head and its switch column side by side and a
    /// page header above the fold; the frame is remembered after that.
    static let defaultSize = NSSize(width: 820, height: 620)
    static let windowStyle: NSWindow.StyleMask = [
        .titled, .closable, .miniaturizable, .resizable, .fullSizeContentView,
    ]

    let store: SettingsStore
    private var window: NSWindow?
    private var occlusionObserver: NSObjectProtocol?

    init(store: SettingsStore) {
        self.store = store
        super.init()
    }

    func show(page: SettingsStore.Page? = nil) {
        if let page { store.open(named: page.rawValue) }
        present()
    }

    /// Opens the window on the page that holds a chapter, scrolled to it.
    func show(chapter: SettingsStore.Chapter) {
        store.open(chapter: chapter)
        present()
    }

    /// Opens whatever a link, a script or an older build named: a page,
    /// a chapter of one, or (when nobody holds the name) General.
    func show(named name: String?) {
        store.open(named: name)
        present()
    }

    private func present() {
        let interval = AppLatency.begin("Settings open")
        defer { AppLatency.end("Settings open", interval) }
        let window = self.window ?? makeWindow()
        self.window = window
        attachSettingsContent(to: window)
        // Focus starts on the sidebar, as in System Settings, not on whichever
        // text field happens to come first in the key loop. A window the
        // person is already working in keeps its focus: ⌘, or a link while
        // typing in a field must not pull the cursor away.
        let alreadyKey = window.isKeyWindow
        WindowFront.bring(window)
        if !alreadyKey {
            DispatchQueue.main.async {
                guard let table = Self.sidebarTable(in: window.contentView) else { return }
                window.makeFirstResponder(table)
            }
        }
        noteOcclusion(of: window)
    }

    /// Occlusion covers every way the window goes out of sight while open —
    /// behind another window, minimised, on another Space. The previews
    /// hold their frame until some of it shows again (`windowCovered`).
    /// Internal for the test.
    func noteOcclusion(of window: NSWindow) {
        store.windowCovered = Self.covered(occlusion: window.occlusionState, visible: window.isVisible)
    }

    /// Nothing of the window shows: it is ordered out, or on screen with
    /// none of it visible.
    nonisolated static func covered(occlusion: NSWindow.OcclusionState, visible: Bool) -> Bool {
        !visible || !occlusion.contains(.visible)
    }

    private func makeWindow() -> NSWindow {
        let window = NSWindow(
            contentRect: NSRect(origin: .zero, size: Self.defaultSize),
            styleMask: Self.windowStyle,
            backing: .buffered,
            defer: false)
        attachSettingsContent(to: window)
        window.title = "JR-Bar Settings"
        window.toolbarStyle = .unified
        window.titlebarSeparatorStyle = .automatic
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.setContentSize(Self.defaultSize)
        window.minSize = NSSize(width: 640, height: 420)
        window.center()
        // Remember the frame across launches; the first launch keeps the default size.
        window.setFrameAutosaveName("JRBarSettings")
        if !window.setFrameUsingName("JRBarSettings") {
            window.setContentSize(Self.defaultSize)
            window.center()
        }
        window.identifier = NSUserInterfaceItemIdentifier("settings")
        // Developer switch: a tall window shows whole pages in one screenshot.
        if let tall = ProcessInfo.processInfo.environment["JRBAR_SETTINGS_HEIGHT"].flatMap(Double.init) {
            window.setContentSize(NSSize(width: Self.defaultSize.width, height: tall))
            window.center()
        }
        // A toolbar gives the unified title bar its height; the split view
        // supplies the sidebar toggle and the page title.
        let toolbar = NSToolbar(identifier: "settings-toolbar")
        toolbar.displayMode = .iconOnly
        window.toolbar = toolbar
        observePage(window)
        occlusionObserver = NotificationCenter.default.addObserver(
            forName: NSWindow.didChangeOcclusionStateNotification,
            object: window, queue: .main) { [weak self, weak window] _ in
                MainActor.assumeIsolated {
                    guard let self, let window else { return }
                    self.noteOcclusion(of: window)
                }
            }
        return window
    }

    /// A closed Settings window keeps its AppKit shell so its frame and
    /// toolbar survive the next open. Its SwiftUI graph does not
    /// (`WindowContentLifecycle`). Internal for the lifecycle test, which
    /// exercises this without showing or activating a desktop window.
    @discardableResult
    func attachSettingsContent(to window: NSWindow) -> NSViewController {
        self.window = window
        // The subtitle is the current page; `observePage` continues to own
        // later page changes while the window stays open.
        return WindowContentLifecycle.attach(to: window, title: "JR-Bar \(SurfaceWords.settings)", subtitle: store.page.title) {
            SettingsHostingController(rootView: AnyView(CheckedContent(content: SettingsRootView(store: store))))
        }
    }

    func detachSettingsContent(from window: NSWindow) {
        WindowContentLifecycle.detach(from: window)
    }

    /// The window title stays "JR-Bar Settings"; the page name rides in the
    /// subtitle.
    private func observePage(_ window: NSWindow) {
        withObservationTracking {
            window.title = "JR-Bar Settings"
            window.subtitle = store.page.title
        } onChange: { [weak self, weak window] in
            Task { @MainActor [weak self, weak window] in
                guard let self, let window else { return }
                self.observePage(window)
            }
        }
    }

    /// SwiftUI's sidebar `List` is backed by an `NSTableView`; the first one
    /// in the hierarchy is the sidebar.
    static func sidebarTable(in view: NSView?) -> NSTableView? {
        guard let view else { return nil }
        if let table = view as? NSTableView { return table }
        for subview in view.subviews {
            if let table = sidebarTable(in: subview) { return table }
        }
        return nil
    }

    func windowWillClose(_ notification: Notification) {
        if let closing = notification.object as? NSWindow, closing === window {
            store.windowCovered = true
            detachSettingsContent(from: closing)
            store.settingsWindowDidClose()
        }
        WindowContentLifecycle.retractWhenLastWindowCloses()
    }
}

@MainActor
final class SettingsHostingController: NSHostingController<AnyView>, ReleasingWindowContent {
    override init(rootView: AnyView) {
        super.init(rootView: rootView)
        sizingOptions = []
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { fatalError("init(coder:) is unavailable") }

    override func viewDidLayout() {
        super.viewDidLayout()
        // The shared row draws selection. Keep native List keyboard navigation.
        if let table = SettingsWindowController.sidebarTable(in: view), table.selectionHighlightStyle != .none {
            table.selectionHighlightStyle = .none
        }
    }

    func releaseRoot() {
        var transaction = Transaction()
        transaction.disablesAnimations = true
        withTransaction(transaction) { rootView = AnyView(EmptyView()) }
        _ = sizeThatFits(in: view.bounds.size)
        view.needsLayout = true
        view.layoutSubtreeIfNeeded()
    }
}
