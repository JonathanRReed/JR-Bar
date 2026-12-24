import AppKit
import ApplicationServices

/// The frontmost app's menu titles, which the status-item listing never
/// sees even though they sit on the notch's flanks too. A long menu bar
/// runs its last titles under the left ear. An app with more menus than
/// fit left of the notch continues them on its right, where the right
/// ear painted over "Window" and "Help". The band merges these frames
/// with the item limits (`ScreenBarGeometry.earLimits`), so an ear with
/// no room collapses instead.
///
/// One settled read after an owner change, wake or display change.
/// The divider and the Screen Bar share the result.
@MainActor
final class AppMenuExtent {
    enum Client: Hashable { case divider, screenBar }
    static let shared = AppMenuExtent()

    private var clients: Set<Client> = []
    private var geometry: [CGRect] = []
    private var appKitTitles: [CGRect] = []
    var titles: [CGRect] { clients.contains(.screenBar) ? appKitTitles : [] }
    private(set) var rightEdge: CGFloat?
    func rightEdge(on row: CGRect) -> CGFloat? {
        geometry.lazy.filter { $0.intersects(row) }.map(\.maxX).max()
    }
    var onChange: (@MainActor () -> Void)?

    static let settleDelay: TimeInterval = 0.6
    nonisolated static let messagingTimeout: Float = 0.5

    var owningPID: @MainActor () -> pid_t? = { MenuBarItemLister.menuBarOwnerApp()?.processIdentifier }
    var trusted: @MainActor () -> Bool = { MenuBarItemLister.axTrusted() }
    var desktopTop: @MainActor () -> CGFloat? = { NSScreen.screens.first?.frame.maxY }
    var readFrames: @MainActor (pid_t) async -> [CGRect] = { pid in
        await Task.detached(priority: .utility) { AppMenuExtent.titleFrames(pid: pid) }.value
    }
    var schedule: (TimeInterval, DispatchWorkItem) -> Void = { delay, work in
        DispatchQueue.main.asyncAfter(deadline: .now() + delay, execute: work)
    }

    private var workspaceObservers: [NSObjectProtocol] = []
    private var displayObserver: NSObjectProtocol?
    private var displayLayout: MenuBarDisplayLayout?
    private var settleWork: DispatchWorkItem?
    private var generation = 0
    private var requestedOwner: pid_t?
    private var inFlight = false
    private var readAgain = false

    func start(_ client: Client) {
        let wasIdle = clients.isEmpty
        clients.insert(client)
        guard wasIdle else { return }
        displayLayout = .current()
        let workspace = NSWorkspace.shared.notificationCenter
        for name in [NSWorkspace.didActivateApplicationNotification, NSWorkspace.didWakeNotification] {
            let force = name == NSWorkspace.didWakeNotification
            workspaceObservers.append(workspace.addObserver(forName: name, object: nil, queue: .main) {
                [weak self] _ in
                MainActor.assumeIsolated { self?.requestRead(force: force) }
            })
        }
        displayObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main
        ) { [weak self] _ in
            MainActor.assumeIsolated {
                let layout = MenuBarDisplayLayout.current()
                guard let self, self.displayLayout != layout else { return }
                self.displayLayout = layout
                self.requestRead(force: true)
            }
        }
        requestRead(force: true)
    }

    func stop(_ client: Client) {
        guard clients.remove(client) != nil, clients.isEmpty else { return }
        for observer in workspaceObservers { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
        workspaceObservers.removeAll()
        if let displayObserver { NotificationCenter.default.removeObserver(displayObserver) }
        displayObserver = nil
        settleWork?.cancel()
        settleWork = nil
        requestedOwner = nil
        readAgain = false
        generation += 1
        geometry = []
        appKitTitles = []
        rightEdge = nil
    }

    func requestRead(force: Bool = false) {
        guard !clients.isEmpty else { return }
        let pid = owningPID()
        guard force || requestedOwner != pid else { return }
        requestedOwner = pid
        generation += 1
        settleWork?.cancel()
        let work = DispatchWorkItem { [weak self] in
            MainActor.assumeIsolated { self?.read() }
        }
        settleWork = work
        schedule(Self.settleDelay, work)
    }

    private func read() {
        settleWork = nil
        guard !clients.isEmpty else { return }
        guard !inFlight else { readAgain = true; return }
        guard trusted(), let pid = requestedOwner else { publish([]); return }
        let token = generation
        inFlight = true
        Task { [weak self] in
            guard let self else { return }
            let frames = await readFrames(pid)
            inFlight = false
            if token == generation { publish(frames) }
            if readAgain {
                readAgain = false
                if settleWork == nil { read() }
            }
        }
    }

    private func publish(_ frames: [CGRect]) {
        let converted = appKitFrames(frames)
        guard frames != geometry || converted != appKitTitles else { return }
        let before = rightEdge
        geometry = frames
        appKitTitles = converted
        rightEdge = frames.map(\.maxX).max()
        if clients.contains(.screenBar) { onChange?() }
        if clients.contains(.divider), let reach = [before, rightEdge].compactMap({ $0 }).max() {
            MenuBarItemLister.noteMenus(reach: reach)
        }
    }

    /// AX answers in Quartz points (origin at the menu-bar screen's top
    /// left, y down); the band works in AppKit's (bottom left, y up).
    /// The x axis is shared.
    private func appKitFrames(_ quartz: [CGRect]) -> [CGRect] {
        guard let top = desktopTop() else { return [] }
        return quartz.map { CGRect(x: $0.minX, y: top - $0.maxY, width: $0.width, height: $0.height) }
    }

    /// The `AXMenuBarItem` children of `pid`'s `AXMenuBar` (the Apple
    /// menu, the app's name, File, …) in Quartz points. The status items
    /// live on `AXExtrasMenuBar` instead and are not read here.
    private nonisolated static func titleFrames(pid: pid_t) -> [CGRect] {
        let app = AXUIElementCreateApplication(pid)
        AXUIElementSetMessagingTimeout(app, messagingTimeout)
        guard let bar = element(app, kAXMenuBarAttribute),
              let items = copy(bar, kAXChildrenAttribute) as? [AXUIElement] else { return [] }
        return items.compactMap { item in
            AXUIElementSetMessagingTimeout(item, messagingTimeout)
            guard copy(item, kAXRoleAttribute) as? String == kAXMenuBarItemRole,
                  let origin = axValue(item, kAXPositionAttribute),
                  let size = axValue(item, kAXSizeAttribute) else { return nil }
            var point = CGPoint.zero
            var extent = CGSize.zero
            guard AXValueGetValue(origin, .cgPoint, &point),
                  AXValueGetValue(size, .cgSize, &extent),
                  extent.width > 0 else { return nil }
            return CGRect(origin: point, size: extent)
        }
    }

    private nonisolated static func copy(_ element: AXUIElement, _ attribute: String) -> CFTypeRef? {
        var value: CFTypeRef?
        guard AXUIElementCopyAttributeValue(element, attribute as CFString, &value) == .success else { return nil }
        return value
    }

    private nonisolated static func element(_ element: AXUIElement, _ attribute: String) -> AXUIElement? {
        guard let value = copy(element, attribute), CFGetTypeID(value) == AXUIElementGetTypeID() else { return nil }
        let child = value as! AXUIElement
        AXUIElementSetMessagingTimeout(child, messagingTimeout)
        return child
    }

    private nonisolated static func axValue(_ element: AXUIElement, _ attribute: String) -> AXValue? {
        guard let raw = copy(element, attribute), CFGetTypeID(raw) == AXValueGetTypeID() else { return nil }
        return (raw as! AXValue)
    }
}
