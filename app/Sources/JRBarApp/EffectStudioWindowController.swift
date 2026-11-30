import JRBarCore
import AppKit
import SwiftUI

/// The Studio window (Settings › Devices & Lighting › Effects…, the panel's
/// overflow menu, the status menu and the app menu).
@MainActor
final class EffectStudioWindowController: NSObject, NSWindowDelegate {
    private let store: EffectStudioStore
    private var window: NSWindow?
    private var occlusionObserver: NSObjectProtocol?

    private let restart: (@MainActor () -> Void)?

    init(store: EffectStudioStore, restart: (@MainActor () -> Void)? = nil) {
        self.store = store
        self.restart = restart
        super.init()
        store.prepareForOpening()
    }

    func show(search entry: SettingsSearchEntry) {
        store.reveal(entry)
        show()
    }

    func showDevices() {
        if let mode = EffectStudioStore.Mode(rawValue: "devices") { store.mode = mode }
        show()
    }

    func show(effect: String? = nil) {
        let interval = AppLatency.begin("Studio open")
        defer { AppLatency.end("Studio open", interval) }
        let window = self.window ?? makeWindow()
        self.window = window
        attachContent(to: window)
        if let effect {
            store.mode = store.catalog?.effect(effect)?.catalog == "provider_animation" ? .providers : .effects
            store.selectedID = effect
        }
        store.windowDidOpen()
        WindowFront.bring(window)
        noteOcclusion(of: window)
    }

    /// Occlusion covers every way the studio goes out of sight while open —
    /// behind another window, minimised, on another Space — and the
    /// ordering out at close. The store holds its previews and its clock
    /// until some of the window shows again. Internal for the test.
    func noteOcclusion(of window: NSWindow) {
        store.covered = !window.occlusionState.contains(.visible)
    }

    /// The studio's SwiftUI graph lives only while the window is open
    /// (`WindowContentLifecycle`); the selection lives in the store.
    /// Internal for the lifecycle test.
    @discardableResult
    func attachContent(to window: NSWindow) -> NSViewController {
        WindowContentLifecycle.attach(to: window, title: SurfaceWords.studio, subtitle: "JR-Bar") {
            WindowContentLifecycle.hosting(EffectStudioView(store: store), core: store.core, restart: restart)
        }
    }

    private func makeWindow() -> NSWindow {
        let window = NSWindow(
            contentRect: NSRect(x: 0, y: 0, width: 1160, height: 860),
            styleMask: [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView],
            backing: .buffered, defer: false)
        attachContent(to: window)
        window.toolbarStyle = .unified
        window.setContentSize(NSSize(width: 1160, height: 860))
        window.minSize = NSSize(width: 960, height: 640)
        window.isReleasedWhenClosed = false
        window.delegate = self
        window.center()
        window.setFrameAutosaveName("JRBarEffectStudio")
        window.identifier = NSUserInterfaceItemIdentifier("jrbar.effects")
        let toolbar = NSToolbar(identifier: "effects-toolbar")
        toolbar.displayMode = .iconAndLabel
        window.toolbar = toolbar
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

    func windowWillClose(_ notification: Notification) {
        if let closing = notification.object as? NSWindow { WindowContentLifecycle.detach(from: closing) }
        store.windowDidClose()
        WindowContentLifecycle.retractWhenLastWindowCloses()
    }
}
