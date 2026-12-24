import AppKit
import JRBarCore
import JRBarUI
import OSLog
import QuartzCore

/// Composites retain their source so an image identity cannot be reused
/// while its folded face is cached.
struct FoldedIconCache {
    private struct Key: Hashable {
        let source: ObjectIdentifier
        let spacer: CGFloat
        let trailing: CGFloat
    }

    static let limit = 24
    private var entries: [Key: (source: NSImage, image: NSImage)] = [:]
    /// How many icons were composed, not found.
    private(set) var compositions = 0
    var count: Int { entries.count }

    mutating func image(for source: NSImage, spacer: CGFloat, trailing: CGFloat,
                        compose: () -> NSImage) -> NSImage {
        let key = Key(source: ObjectIdentifier(source), spacer: spacer, trailing: trailing)
        if let entry = entries[key], entry.source === source { return entry.image }
        let image = compose()
        compositions += 1
        if entries.count >= Self.limit { entries.removeAll(keepingCapacity: true) }
        entries[key] = (source, image)
        return image
    }
}

@MainActor
final class StatusItemController: NSObject, NSMenuDelegate, MenuBarBoundaryHost {
    /// The `AXIdentifier` JR-Bar's own status item carries.
    nonisolated static let accessibilityIdentifier = "com.jonathanreed.jrbar.status-item"
    /// The one autosave name the item registers under — the key macOS
    /// files the person's ⌘-drag placement under.
    nonisolated static let autosaveName = "com.jonathanreed.jrbar.status-item"
    private static let log = Logger(subsystem: "devin.jrbar", category: "status-item")

    private let desktop: DesktopServices
    private var statusItem: NSStatusItem
    private let menu = NSMenu()
    private let headerItem = NSMenuItem()
    private let detailItem = NSMenuItem()
    private let feedItem = NSMenuItem()
    private let coreItem = NSMenuItem()
    /// "Restart background service", listed only while the service is stopped.
    private let restartItem = NSMenuItem()
    /// The tooltip's line about a stopped service, nil while it is not.
    private var offlineTip: String?
    /// One line per metered provider, under the lights line.
    private(set) var usageItems: [NSMenuItem] = []
    private var lastCoreDescription: String?
    private var coreIsLive = false
    private var retainingCounts = false
    private let snoozedItem = NSMenuItem()
    private let escalationItem = NSMenuItem()
    private let showBarItem: NSMenuItem
    private let showNotchWingsItem = NSMenuItem(title: "Show Notch Marks Again",
                                              action: #selector(showNotchWings(_:)), keyEquivalent: "")
    private let renderer = StatusIconRenderer.shared
    private var currentSpec: StatusIconSpec?
    private var currentImageKey: StatusIconSpec?
    private var desiredLabel: String?
    private var currentLabel: String?
    private var closingLabel = false
    private var labelRevision = 0
    private let labelClip = CALayer()
    private let labelContent = CALayer()
    private var labelContentsKey: String?
    private var labelAnimation: (from: CGFloat, to: CGFloat, revision: Int)?
    private let markBar = CALayer()
    private var markBarColor: NSColor?
    private var markState = StatusMarkState()
    /// The icon's own image and width before the boundary spacer is
    /// folded in — what `redraw` decided, kept so a spacer change can
    /// re-fold without re-deciding.
    private var naturalImage: NSImage?
    private var naturalWidth: CGFloat = 0
    /// What the button wears when it is the icon — the natural image, or
    /// the folded composite with a spacer out. `dressButton` decides
    /// whether it actually goes on.
    private var wornImage: NSImage?
    /// Whether the panel is open — the button's highlight.
    private var panelOpen = false
    /// Points of blank bar the item claims left of its icon — the Menu
    /// Bar utility's spacer. 0 is the plain icon.
    private(set) var boundarySpacer: CGFloat = 0
    private var managedBoundaryLength: CGFloat?
    private var managedBoundaryRevealed = false
    private var visibleLabelWidth: CGFloat = 0
    nonisolated static let labelReturnRoom: CGFloat = 4
    private var foldedCache = FoldedIconCache()
    var onBoundaryClick: (@MainActor () -> Void)?
    var onBoundaryWidthChange: (@MainActor () -> Void)?
    var onBoundarySeatChange: (@MainActor (CGRect?, CGFloat) -> Void)?
    var showHiddenItemsAction: (@MainActor () -> Void)?
    var canShowHiddenItems: (@MainActor () -> Bool)?
    var boundaryRoomNotice: (@MainActor () -> String?)?
    var hiddenCount = 0 { didSet { if hiddenCount != oldValue { syncTooltip() } } }
    private let showHiddenItem = NSMenuItem(title: StatusMarkWords.showHiddenItems,
                                            action: #selector(showHiddenItems(_:)), keyEquivalent: "")
    /// The catalog's Creator Micro row, shown once a pad has been seen.
    private var creatorMicroItem: NSMenuItem?
    private var aggregateTint: NSColor?
    private(set) var isPulsing = false
    var onToggleScreenBar: (@MainActor (Bool) -> Void)?
    var canShowNotchWings: (@MainActor () -> Bool)?
    var onShowNotchWings: (@MainActor () -> Void)?
    var onTogglePanel: (@MainActor () -> Void)?
    var onOpenSettings: (@MainActor () -> Void)?
    var onOpenHistory: (@MainActor () -> Void)?
    var onOpenOverview: (@MainActor () -> Void)?
    var onOpenReplay: (@MainActor () -> Void)?
    var onOpenUsageCenter: (@MainActor () -> Void)?
    var onOpenProviderUsage: (@MainActor (String) -> Void)?
    var onOpenEffects: (@MainActor () -> Void)?
    var onOpenControlCenter: (@MainActor () -> Void)?
    /// The ⇧⌘K palette.
    var onOpenPalette: (@MainActor () -> Void)?
    /// What's New, through the same route `jrbar://window/whats-new` takes.
    var onOpenWhatsNew: (@MainActor () -> Void)? = {
        _ = Task { await AppCommandRouter.shared.perform(.window(.whatsNew)) }
    }
    /// Sparkle's check, through the delegate.
    var onCheckForUpdates: (@MainActor () -> Void)?
    /// Whether a Creator Micro has been seen, read as the menu opens:
    /// its item is listed only then (`PanelStore.hasCreatorMicro`).
    var showsCreatorMicro: (@MainActor () -> Bool)?
    var onUnsnoozeAll: (@MainActor () -> Void)?
    /// Restart the background service: the action every offline surface offers.
    var onRestartService: (@MainActor () -> Void)?
    var isScreenBarShown = true { didSet { showBarItem.state = isScreenBarShown ? .on : .off } }
    private(set) var iconStyle: StatusIconStyle = .mark

    func setIconStyle(_ style: StatusIconStyle, mark: StatusMarkState) {
        let styleChanged = style != iconStyle
        guard styleChanged || mark != markState else { return }
        iconStyle = style
        markState = mark
        syncBreathing()
        redraw()
    }
    /// One meter per provider shown in the panel, in the panel's order,
    /// already capped by the renderer's `maxMeters` with the rest in `overflow`.
    var meters: [StatusMeter] = [] { didSet { if meters != oldValue { redraw() } } }
    var meterOverflow = 0 { didSet { if meterOverflow != oldValue { redraw() } } }
    /// The state dot changes with the meter strip.
    var dotState: StatusDotState = .idle {
        didSet {
            guard dotState != oldValue else { return }
            syncBreathing()
            redraw()
        }
    }
    /// The `agents` style: one dot per live session, in the panel's order.
    /// Open asks animate on the strip layer.
    var sessionDots: [SessionDot] = [] {
        didSet {
            guard sessionDots != oldValue else { return }
            syncBreathing()
            redraw()
        }
    }
    /// One tooltip line per session for the `agents` style
    /// ("docs-sweep · waiting on you 2h 31m · Codex"), same order.
    var sessionLines: [String] = [] { didSet { if sessionLines != oldValue { redraw() } } }
    private var breathStart: CFTimeInterval?
    private let breathLayer = CALayer()
    private var breathPlaceholder: NSImage?
    private var breathSource: NSImage?
    private var breathScale: CGFloat = 0
    private var phase: Double = 0
    override convenience init() { self.init(desktop: .automatic) }

    init(desktop: DesktopServices) {
        self.desktop = desktop
        if !WindowPresenter.suppressesDesktop {
            Self.healPersistedPlacement()
            Self.seedPreferredPosition()
        }
        statusItem = desktop.makeStatusItem(StatusIconRenderer.markSize.width)
        showBarItem = NSMenuItem(title: "Show Screen Bar", action: #selector(toggleScreenBar(_:)), keyEquivalent: "")
        super.init()
        let workspace = NSWorkspace.shared.notificationCenter
        workspace.addObserver(self, selector: #selector(displaySleepChanged(_:)),
                              name: NSWorkspace.screensDidSleepNotification, object: nil)
        workspace.addObserver(self, selector: #selector(displaySleepChanged(_:)),
                              name: NSWorkspace.screensDidWakeNotification, object: nil)
        let center = NotificationCenter.default
        center.addObserver(self, selector: #selector(appearanceOrVisibilityChanged(_:)),
                           name: NSWindow.didChangeOcclusionStateNotification, object: nil)
        center.addObserver(self, selector: #selector(appearanceOrVisibilityChanged(_:)),
                           name: NSWindow.didChangeBackingPropertiesNotification, object: nil)
        center.addObserver(self, selector: #selector(appearanceOrVisibilityChanged(_:)),
                           name: NSWindow.didMoveNotification, object: nil)
        powerWatch = center.addObserver(forName: .NSProcessInfoPowerStateDidChange, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated {
                self?.syncBreathing()
                self?.redraw()
            }
        }
        wireStatusItem()
        // Created visible, always: a saved "not visible" (a ⌘-drag off the
        // bar, an old build's write) must not outlive the launch.
        statusItem.isVisible = true

        headerItem.isEnabled = false
        detailItem.isEnabled = false
        feedItem.isEnabled = false
        coreItem.isEnabled = false
        restartItem.title = MonitorWords.restartAction
        restartItem.target = self
        restartItem.action = #selector(restartService(_:))
        restartItem.isHidden = true
        snoozedItem.isHidden = true
        snoozedItem.target = self
        snoozedItem.action = #selector(unsnoozeAll(_:))
        escalationItem.isHidden = true
        escalationItem.isEnabled = false
        showBarItem.target = self
        showBarItem.state = .on
        showNotchWingsItem.target = self
        showNotchWingsItem.isHidden = true

        showHiddenItem.target = self
        showHiddenItem.isHidden = true
        menu.addItem(showHiddenItem)
        menu.addItem(headerItem)
        menu.addItem(detailItem)
        menu.addItem(coreItem)
        menu.addItem(feedItem)
        menu.addItem(restartItem)
        menu.addItem(snoozedItem)
        menu.addItem(escalationItem)
        // The verbs come from the catalog the panel's More menu shares;
        // the item's own rows — Open Panel, Show Screen Bar, the hidden
        // items — sit among them.
        let sections = AppMenuCatalog.sections(creatorMicro: true)
        for (index, verbs) in sections.enumerated() {
            menu.addItem(.separator())
            for verb in verbs {
                let item = verb.menuItem(action: #selector(performVerb(_:)), target: self)
                if verb == .creatorMicro {
                    item.isHidden = true
                    creatorMicroItem = item
                }
                menu.addItem(item)
            }
            if index == 0 {
                let open = NSMenuItem(title: "Open Panel", action: #selector(openPanel(_:)), keyEquivalent: "")
                open.target = self
                menu.addItem(open)
            }
            if index == 1 {
                menu.addItem(showBarItem)
                menu.addItem(showNotchWingsItem)
            }
        }
        menu.autoenablesItems = false
        menu.delegate = self
        update(state: .idle, detail: "")
        setFeed(description: StatusMenuLines.lightsStarting)
        setCore(connection: .connecting(attempt: 1), hasState: false, isLive: false)
    }

    /// Fires when the status item's menu opens — the app uses it to poke
    /// the daemon's menu-open refresh so the meters shown are fresh
    /// rather than the idle cadence's last reading.
    var onMenuWillOpen: (() -> Void)?

    /// What the lights line says now. Asked when the menu opens and, while
    /// it is open, each time the light changes. Closed, nobody reads it.
    var lightsLine: (() -> String)?
    private var menuIsOpen = false

    func lightsChanged() {
        guard menuIsOpen, let lightsLine else { return }
        setFeed(description: lightsLine())
    }

    func menuDidClose(_ menu: NSMenu) {
        if menu === self.menu { menuIsOpen = false }
    }

    func menuWillOpen(_ menu: NSMenu) {
        guard menu === self.menu else { return }
        menuIsOpen = true
        lightsChanged()
        prepareConditionalRows()
        onMenuWillOpen?()
    }

    /// The `NSStatusItem Preferred Position` record macOS files the
    /// item's slot under. It is a sort key, not a measure — larger sorts
    /// further left (measured 2026-09-22: 300 → x 1062, 420 → 916, 440
    /// and up → the leftmost slot under the notch).
    nonisolated static let preferredPositionKey = "NSStatusItem Preferred Position \(autosaveName)"
    /// Marks the one-time sweep of the records the retired seat walk
    /// left: it overwrote the primary record at every step and
    /// registered `-rN` generations, none of them a placement the person
    /// chose.
    nonisolated static let seatMigrationKey = "jrbar.statusItemSeat.v2"

    /// The autosave record's other half: `NSStatusItem Visible <name>`
    /// (macOS writes `false` when the item is ⌘-dragged off the bar or
    /// `isVisible` is set false, and files it under the autosave name, so
    /// the next launch registers the item hidden). Nothing in JR-Bar ever
    /// wants the app's one status item gone, so a launch clears any such
    /// record — and a placement key that is not a sane sort key (not a
    /// number, negative, or far beyond any bar's width) — before the item
    /// registers, so the item is created visible and where macOS puts a
    /// fresh one. Returns what it removed, for the log. Pure over
    /// `defaults` so a test hands it a scratch suite.
    @discardableResult
    static func healPersistedPlacement(defaults: UserDefaults = .standard) -> [String] {
        var removed: [String] = []
        let visiblePrefix = "NSStatusItem Visible \(autosaveName)"
        for key in defaults.dictionaryRepresentation().keys {
            if key.hasPrefix(visiblePrefix) {
                if !Self.isTrue(defaults.object(forKey: key)) {
                    defaults.removeObject(forKey: key)
                    removed.append(key)
                }
            } else if key == preferredPositionKey || key.hasPrefix(preferredPositionKey + "-r") {
                if !Self.isSanePlacement(defaults.object(forKey: key)) {
                    defaults.removeObject(forKey: key)
                    removed.append(key)
                }
            }
        }
        if !removed.isEmpty {
            defaults.synchronize()
            Self.log.error("status item: cleared saved placement that could hide it: \(removed.joined(separator: ", "), privacy: .public)")
        }
        return removed
    }

    /// The beyond-the-bar bound: the widest bar macOS lays out is a few
    /// thousand points, and a key past it sorts the item under the
    /// notch's overflow.
    nonisolated static let sanePlacementLimit: Double = 3000

    nonisolated static func isSanePlacement(_ value: Any?) -> Bool {
        guard let number = value as? NSNumber else { return false }
        let key = number.doubleValue
        return key.isFinite && key >= 0 && key <= sanePlacementLimit
    }

    nonisolated private static func isTrue(_ value: Any?) -> Bool {
        if let number = value as? NSNumber { return number.boolValue }
        if let text = value as? String { return ["1", "yes", "true"].contains(text.lowercased()) }
        return false
    }

    /// Seeds the record before the item registers — best effort, since
    /// macOS offers no placement API. Once, the walk's records go; then,
    /// only while no record exists, a key that sorts just left of
    /// Wi-Fi's is written. A record that exists is the person's ⌘-drag
    /// and is never overwritten. The key is a hint, not a seat: with key
    /// 250 a signed probe landed flush left of Wi-Fi but JR-Bar at the
    /// leftmost visible slot (x 975, measured 2026-09-22), so nothing
    /// should rely on where the real item lands.
    ///
    /// The write is synchronised before returning: `UserDefaults.set`
    /// only updates the in-memory cache, and an item registered in the
    /// same run-loop turn reads cfprefsd before the seed lands there
    /// (measured 2026-09-21).
    static func seedPreferredPosition(defaults: UserDefaults = .standard,
                                      wifi: () -> Double? = wifiPreferredPosition) {
        var wrote = false
        if !defaults.bool(forKey: seatMigrationKey) {
            for key in defaults.dictionaryRepresentation().keys
                where key == preferredPositionKey || key.hasPrefix(preferredPositionKey + "-r") {
                defaults.removeObject(forKey: key)
            }
            defaults.set(true, forKey: seatMigrationKey)
            wrote = true
        }
        if defaults.object(forKey: preferredPositionKey) == nil {
            defaults.set(rightSideSeedKey(wifi: wifi()), forKey: preferredPositionKey)
            wrote = true
        }
        if wrote { defaults.synchronize() }
    }

    /// The fresh seed: just left of Wi-Fi when Control Center keeps a
    /// record for it (a slightly larger key sorts just left of it), else
    /// a key that sorts into the right-hand run of a typical bar.
    nonisolated static func rightSideSeedKey(wifi: Double?) -> Double {
        wifi.map { $0 + 4 } ?? 250
    }

    /// Control Center's own record for Wi-Fi — the right-hand run's
    /// anchor. nil when it has none.
    nonisolated static func wifiPreferredPosition() -> Double? {
        let value = CFPreferencesCopyAppValue("NSStatusItem Preferred Position WiFi" as CFString,
                                              "com.apple.controlcenter" as CFString)
        return (value as? NSNumber)?.doubleValue
    }

    /// The identity and wiring the item needs — autosave name, AX
    /// identifier, button target/action, the appearance watch.
    private func wireStatusItem() {
        // Where the item sits is the person's to choose (Command-drag);
        // macOS gives no API to ask for a slot. A stable autosave name is
        // the one thing the app can do: it is the key macOS remembers that
        // choice under, so a rebuild does not send the item back to the
        // middle of a busy menu bar.
        if !WindowPresenter.suppressesDesktop { statusItem.autosaveName = Self.autosaveName }
        // The Menu Bar utility finds this item in the AX listing by the
        // identifier.
        statusItem.button?.setAccessibilityIdentifier(Self.accessibilityIdentifier)
        visibilityWatch = statusItem.observe(\.isVisible) { [weak self] _, _ in
            Task { @MainActor in
                self?.syncBreathing()
                self?.redraw()
            }
        }
        if let button = statusItem.button {
            button.imagePosition = .imageOnly
            button.imageScaling = .scaleNone
            appearanceWatch = button.observe(\.effectiveAppearance) { [weak self] _, _ in
                Task { @MainActor in self?.redraw() }
            }
            button.postsFrameChangedNotifications = true
            NotificationCenter.default.addObserver(self, selector: #selector(appearanceOrVisibilityChanged(_:)),
                                                   name: NSView.frameDidChangeNotification, object: button)
            button.toolTip = "JR-Bar"
            button.target = self
            button.action = #selector(clicked(_:))
            button.sendAction(on: [.leftMouseUp, .rightMouseUp])
        }
        if let accessibilityWatch {
            NSWorkspace.shared.notificationCenter.removeObserver(accessibilityWatch)
        }
        accessibilityWatch = NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.accessibilityDisplayOptionsDidChangeNotification,
            object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.accessibilityOptionsChanged() }
        }
    }
    private var accessibilityWatch: NSObjectProtocol?
    private var powerWatch: NSObjectProtocol?
    private var appearanceWatch: NSKeyValueObservation?
    private var visibilityWatch: NSKeyValueObservation?

    @objc private func appearanceOrVisibilityChanged(_ note: Notification) {
        if let window = note.object as? NSWindow, window !== statusItem.button?.window { return }
        if let button = note.object as? NSStatusBarButton, button !== statusItem.button { return }
        // AppKit can post a frame change during a length write.
        syncBreathing()
        if note.name == NSView.frameDidChangeNotification || note.name == NSWindow.didMoveNotification {
            if let spec = currentSpec, spec.markBarVisible == shouldAnimateMark {
                redraw()
            } else if let button = statusItem.button {
                refreshFaceLayers(button)
            }
        } else {
            redraw()
        }
    }

    // MARK: Staying on the bar

    /// Put the item back on the bar by making it visible again — the
    /// cheap repair, safe to call any time. Returns whether it had to.
    @discardableResult
    func ensureVisible() -> Bool {
        guard !statusItem.isVisible else { return false }
        Self.log.error("status item: it was hidden; showing it again")
        statusItem.isVisible = true
        return true
    }

    /// The item's own `isVisible` flag — false only if something (a
    /// ⌘-drag off the bar, a stray write) hid it.
    var isFlaggedVisible: Bool { statusItem.isVisible }

    /// Whether the real item's window stands on a screen's top row — the
    /// strongest evidence short of a capture that macOS has drawn and
    /// adopted it: a pending or parked item has no window, or one far off
    /// every screen (y = -33 for an overflowed item).
    var isOnBarRow: Bool {
        let frame = statusItem.button?.window.flatMap { $0.isVisible ? $0.frame : nil }
        return Self.looksOnBarRow(windowFrame: frame, screens: NSScreen.screens.map(\.frame))
    }

    /// Pure: a window frame is on a bar row when it has a width and its
    /// top edge is within a menu bar's depth of some screen's top, inside
    /// that screen's width. Frames are AppKit's (origin at the bottom). An
    /// auto-hidden bar slides its windows up past the screen's top, which
    /// is still the bar's row: only a window far below, or on no screen,
    /// is parked.
    nonisolated static func looksOnBarRow(windowFrame: CGRect?, screens: [CGRect]) -> Bool {
        guard let frame = windowFrame, frame.width > 1, frame.height > 1 else { return false }
        return screens.contains { screen in
            // Hiding grows a spacer to the left. The visible icon stays
            // at the right edge even when the window's midpoint is offscreen.
            frame.maxX > screen.minX && frame.maxX <= screen.maxX
                && frame.maxY <= screen.maxY + 60 && frame.maxY >= screen.maxY - 60
        }
    }

    /// The last resort: give the bar a fresh item. A status item macOS
    /// filed hidden or parked stays so; removing it and registering a new one starts the
    /// adoption again with nothing in the way. `resetPlacement` also drops
    /// the saved slot first, so the new item lands where a fresh one does.
    /// Never two items: the old one is removed before the new registers.
    func recreate(resetPlacement: Bool, reason: String) {
        removeBreathLayer()
        appearanceWatch = nil
        visibilityWatch = nil
        if let button = statusItem.button {
            NotificationCenter.default.removeObserver(self, name: NSView.frameDidChangeNotification, object: button)
        }
        markBar.removeFromSuperlayer()
        labelClip.removeFromSuperlayer()
        Self.log.error("status item: recreating (\(reason, privacy: .public)), placement reset \(resetPlacement, privacy: .public)")
        // The new item lands wherever the bar seats it: nothing standing
        // on the old seat's account is right any more.
        onBoundarySeatChange?(nil, statusItem.length)
        statusItem.button?.target = nil
        statusItem.button?.action = nil
        desktop.removeStatusItem(statusItem)
        if resetPlacement {
            let defaults = UserDefaults.standard
            for key in defaults.dictionaryRepresentation().keys
                where key == Self.preferredPositionKey || key.hasPrefix(Self.preferredPositionKey + "-r")
                    || key.hasPrefix("NSStatusItem Visible \(Self.autosaveName)") {
                defaults.removeObject(forKey: key)
            }
            defaults.synchronize()
        }
        Self.healPersistedPlacement()
        Self.seedPreferredPosition()
        statusItem = desktop.makeStatusItem(StatusIconRenderer.markSize.width)
        wireStatusItem()
        statusItem.isVisible = true
        // Everything the old button wore, on the new one.
        currentSpec = nil
        dressButton()
        syncLength()
        redraw()
        syncTooltip()
        statusItem.button?.highlight(panelOpen)
    }

    /// The quit: the item leaves the bar with the app, so the bar
    /// reflows now rather than when the process finally exits behind the
    /// daemon's grace.
    private var tornDown = false

    func tearDown() {
        guard !tornDown else { return }
        tornDown = true
        if let accessibilityWatch {
            NSWorkspace.shared.notificationCenter.removeObserver(accessibilityWatch)
        }
        accessibilityWatch = nil
        appearanceWatch = nil
        visibilityWatch = nil
        if let powerWatch { NotificationCenter.default.removeObserver(powerWatch) }
        powerWatch = nil
        NotificationCenter.default.removeObserver(self)
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        removeBreathLayer()
        markBar.removeAllAnimations()
        labelClip.removeAllAnimations()
        labelRevision += 1
        desktop.removeStatusItem(statusItem)
    }

    /// Where the icon is on screen, for anchoring the panel. The panel's
    /// click-through test reads the same rect, so a second click on the
    /// visible icon closes the panel rather than closing and reopening it.
    var anchorRect: NSRect? {
        guard let button = statusItem.button, let window = button.window else { return nil }
        return window.convertToScreen(button.convert(button.bounds, to: nil))
    }

    // MARK: MenuBarBoundaryHost

    var boundaryScreen: NSScreen? {
        statusItem.button?.window?.screen ?? MenuBarItemLister.managedScreen
    }

    /// The icon's frame in Quartz coordinates (top-left origin), the
    /// space the Menu Bar utility measures in.
    var boundaryFrame: CGRect? {
        guard let rect = anchorRect else { return nil }
        let height = CGDisplayBounds(CGMainDisplayID()).height
        return CGRect(x: rect.minX, y: height - rect.maxY, width: rect.width, height: rect.height)
    }

    /// The blank seat left of the icon, in AppKit screen coordinates.
    var boundaryHoverFrame: NSRect? {
        guard let button = statusItem.button, let window = button.window else { return nil }
        let blank = boundaryBlankBounds(for: button)
        return window.convertToScreen(button.convert(blank, to: nil))
    }

    private func boundaryBlankBounds(for button: NSStatusBarButton) -> NSRect {
        Self.boundaryRevealBounds(for: button, spacer: boundarySpacer, glyphWidth: boundaryGlyphLength)
    }

    static func boundaryRevealBounds(for button: NSButton, spacer: CGFloat, glyphWidth: CGFloat) -> NSRect {
        // A pending image write must not lend the old icon a new blank seat.
        guard let image = button.image, spacer > 0,
              abs(image.size.width - (spacer + glyphWidth)) < 0.5 else { return .zero }
        return boundaryRevealBounds(button.bounds, spacer: spacer, glyphWidth: glyphWidth)
    }

    nonisolated static func boundaryRevealBounds(_ bounds: NSRect, spacer: CGFloat,
                                                 glyphWidth: CGFloat = 24,
                                                 trailingWidth: CGFloat = 0) -> NSRect {
        let width = min(max(0, spacer), max(0, bounds.width - glyphWidth - trailingWidth))
        guard width > 0, bounds.height > 0 else { return .zero }
        return NSRect(x: bounds.minX, y: bounds.minY, width: width, height: bounds.height)
    }

    nonisolated static func boundaryInkFrame(_ frame: CGRect, glyphWidth: CGFloat, spacer: CGFloat) -> CGRect {
        guard spacer > 0 else { return frame }
        let width = min(frame.width, max(glyphWidth, frame.width - spacer))
        return CGRect(x: frame.maxX - width, y: frame.minY, width: width, height: frame.height)
    }

    var boundaryOccupiedFrame: CGRect? {
        boundaryFrame.map { Self.boundaryInkFrame($0, glyphWidth: boundaryGlyphLength, spacer: boundarySpacer) }
    }

    /// The chosen face's own width: the mark, the numbers, the meters or
    /// the agents' dots.
    private var styleFaceWidth: CGFloat {
        naturalWidth > 0 ? naturalWidth : StatusIconRenderer.markSize.width
    }

    /// The narrowest the item can be. On a crowded bar the seat can fall
    /// below a wider face, and `narrowFaceSpec` stands in for it rather
    /// than the icon going missing.
    var minimumBoundaryGlyphLength: CGFloat {
        min(styleFaceWidth, StatusIconRenderer.markSize.width)
    }

    /// Whether the chosen face fits the seat; the narrow face is worn
    /// when it does not.
    nonisolated static func wearsChosenFace(seat: CGFloat?, faceWidth: CGFloat) -> Bool {
        seat.map { $0 >= faceWidth } ?? true
    }

    private var wornFaceWidth: CGFloat {
        Self.wearsChosenFace(seat: managedBoundaryLength, faceWidth: styleFaceWidth)
            ? styleFaceWidth : minimumBoundaryGlyphLength
    }

    var desiredBoundaryGlyphLength: CGFloat {
        let label = Self.labelWidth(currentLabel)
        let margin = managedBoundaryLength != nil && label > 0 ? Self.labelReturnRoom : 0
        return styleFaceWidth + label + margin
    }

    var boundaryGlyphLength: CGFloat {
        let width = wornFaceWidth + visibleLabelWidth
        return min(width, managedBoundaryLength ?? .infinity)
    }

    nonisolated static func fittedBoundaryLabel(wanted: CGFloat, mark: CGFloat,
                                                seat: CGFloat?, wasVisible: Bool) -> CGFloat {
        guard wanted > 0 else { return 0 }
        guard let seat else { return wanted }
        let margin = wasVisible ? 0 : labelReturnRoom
        return seat >= mark + wanted + margin ? wanted : 0
    }

    func setBoundaryLength(_ length: CGFloat, revealed: Bool) {
        guard managedBoundaryLength != length || managedBoundaryRevealed != revealed else { return }
        managedBoundaryLength = length
        managedBoundaryRevealed = revealed
        refold()
    }

    static func paintedLength(imageWidth: CGFloat, label: String?) -> CGFloat {
        imageWidth + labelWidth(label)
    }

    nonisolated private static func labelWidth(_ label: String?) -> CGFloat {
        label.map { min(220, ceil(labelTitle($0).size().width) + 8) } ?? 0
    }

    /// The utility's write: claim `length` points of blank bar left of
    /// the icon (0 collapses to the plain icon).
    func setBoundarySpacer(_ length: CGFloat) {
        let rounded = max(0, length.rounded())
        guard rounded != boundarySpacer || managedBoundaryLength != nil else { return }
        managedBoundaryLength = nil
        boundarySpacer = rounded
        refold()
    }

    /// The menu bar's appearance, read off the real button: a template
    /// glyph resolves to the bar's label colour, not the app's.
    var barAppearance: NSAppearance? { statusItem.button?.effectiveAppearance }

    private func dressButton() {
        guard let button = statusItem.button else { return }
        let image = breathLayer.superlayer === button.layer && breathPlaceholder?.size == wornImage?.size
            ? breathPlaceholder : wornImage
        if button.image !== image { button.image = image }
    }

    /// Every slot-width write goes through here, so every path lands on
    /// the same natural width.
    private func syncLength() {
        let length = managedBoundaryLength
            ?? Self.itemLength(spacer: boundarySpacer, contentWidth: boundaryGlyphLength)
        guard statusItem.length != length else { return }
        let before = boundaryFrame
        statusItem.length = length
        onBoundarySeatChange?(before.map { Self.seat(from: $0, length: length) }, length)
    }

    /// Where the item stands across a length change: the bar packs it
    /// from its right edge, so the new seat ends where the old one did.
    /// Both seats are given — the bar reflows on its own beat, and the
    /// item is drawn somewhere in their span until it lands. Quartz.
    nonisolated static func seat(from frame: CGRect, length: CGFloat) -> CGRect {
        let width = max(0, length)
        return frame.union(CGRect(x: frame.maxX - width, y: frame.minY, width: width, height: frame.height))
    }

    /// The image and title share one measured width with the divider.
    static func itemLength(spacer: CGFloat, contentWidth: CGFloat) -> CGFloat {
        if contentWidth > 0 { return contentWidth + spacer }
        return NSStatusItem.squareLength
    }

    /// The label style's title, as the button draws it.
    nonisolated static func labelTitle(_ label: String) -> NSAttributedString {
        NSAttributedString(string: label, attributes: [
            .font: NSFont.monospacedDigitSystemFont(ofSize: 11.5, weight: .medium),
            .foregroundColor: NSColor.labelColor,
        ])
    }

    private func refold() {
        let label = Self.labelWidth(currentLabel)
        visibleLabelWidth = Self.fittedBoundaryLabel(wanted: label, mark: wornFaceWidth,
            seat: managedBoundaryLength, wasVisible: visibleLabelWidth > 0)
        guard let button = statusItem.button, let chosen = naturalImage else { return }
        let wearsChosen = Self.wearsChosenFace(seat: managedBoundaryLength, faceWidth: styleFaceWidth)
        let source = wearsChosen ? chosen : renderer.image(for: narrowFaceSpec)
        if wearsChosen != woreChosenFace {
            woreChosenFace = wearsChosen
            syncAccessibilityLabel()
        }
        if let length = managedBoundaryLength {
            boundarySpacer = managedBoundaryRevealed ? 0 : max(0, length - boundaryGlyphLength)
        }
        let spacer = boundarySpacer
        let faceWidth = min(source.size.width, boundaryGlyphLength)
        let trailing = visibleLabelWidth
        if spacer == 0, trailing == 0, faceWidth == source.size.width {
            wornImage = source
        } else if faceWidth < source.size.width {
            wornImage = Self.folded(source, spacer: spacer, trailing: trailing, faceWidth: faceWidth)
        } else {
            wornImage = foldedCache.image(for: source, spacer: spacer, trailing: trailing) {
                Self.folded(source, spacer: spacer, trailing: trailing)
            }
        }
        dressButton()
        syncLength()
        refreshFaceLayers(button)
    }

    /// Whether the last fold wore the chosen face (false: the narrow one).
    private var woreChosenFace = true

    /// What VoiceOver hears: the face the item wears. The plain mark
    /// standing in for a wider face still names the ask or failure the
    /// mark carries.
    private func syncAccessibilityLabel() {
        guard let button = statusItem.button, let spec = currentSpec else { return }
        if woreChosenFace || narrowFaceSpec.style == iconStyle {
            let face = markState.face(for: iconStyle)
            button.setAccessibilityLabel(StatusIconRenderer.accessibilityLabel(
                spec, markStatus: showsMark ? face.description : nil))
        } else {
            let face = markState.face(for: .mark)
            button.setAccessibilityLabel(StatusIconRenderer.accessibilityLabel(
                Self.faceSpec(style: .mark, markCap: face.cap), markStatus: face.description))
        }
    }

    /// The face for a seat too narrow for the chosen one. The meters keep
    /// their columns, slimmer. For the session dots and the mark with
    /// numbers the plain mark stands in, in its own attention cap (an ask,
    /// a failure): the chosen face's spec can have a neutral cap.
    private var narrowFaceSpec: StatusIconSpec {
        if var meters = currentSpec, meters.style.isMeters, !meters.meters.isEmpty {
            meters.narrow = true
            return meters
        }
        return Self.faceSpec(style: .mark, markCap: markState.face(for: .mark).cap)
    }

    private func refreshFaceLayers(_ button: NSStatusBarButton) {
        refreshBreathLayer(button)
        if currentLabel != nil || currentSpec?.markBarVisible == false { button.wantsLayer = true }
        refreshMarkBar(button)
        refreshLabelLayer(button)
    }

    private func refreshMarkBar(_ button: NSStatusBarButton) {
        guard shouldAnimateMark, currentSpec?.markBarVisible == false, let parent = button.layer,
              let frame = button.cell?.imageRect(forBounds: button.bounds), !frame.isEmpty else {
            markBar.removeAllAnimations()
            markBar.removeFromSuperlayer()
            return
        }
        let tint = Self.resolvedLabelColor(button.effectiveAppearance)
        let scale = button.window?.backingScaleFactor ?? 2
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        if markBar.contents == nil || tint != markBarColor || scale != markBar.contentsScale {
            markBar.contents = StatusBreathTrack.raster(StatusIconRenderer.markBar(ink: tint), scale: scale)
            markBar.contentsScale = scale
            markBarColor = tint
        }
        markBar.frame = CGRect(x: frame.minX + boundarySpacer, y: frame.midY - StatusIconRenderer.markSize.height / 2,
                               width: StatusIconRenderer.markSize.width, height: StatusIconRenderer.markSize.height)
        if markBar.superlayer !== parent { parent.addSublayer(markBar) }
        StatusBreathTrack.setMarkBreathing(true, on: markBar)
        CATransaction.commit()
    }

    private func refreshLabelLayer(_ button: NSStatusBarButton) {
        let width = visibleLabelWidth
        guard width > 8, let label = currentLabel, let parent = button.layer,
              let frame = button.cell?.imageRect(forBounds: button.bounds), !frame.isEmpty else {
            labelClip.removeFromSuperlayer()
            if closingLabel, width == 0 {
                let revision = labelRevision
                _ = Task { [weak self] in self?.finishLabelClose(revision: revision) }
            }
            return
        }
        let scale = button.window?.backingScaleFactor ?? 2
        let ink = Self.resolvedLabelColor(button.effectiveAppearance)
        let key = "\(label)|\(ink)|\(scale)|\(width)"
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        if labelContentsKey != key {
            let image = Self.labelImage(label, ink: ink, fittedWidth: width)
            labelContent.contents = StatusBreathTrack.raster(image, scale: scale)
            labelContent.contentsScale = scale
            labelContentsKey = key
        }
        labelClip.anchorPoint = .zero
        labelClip.position = CGPoint(x: frame.maxX - width, y: frame.midY - 9)
        labelClip.masksToBounds = true
        labelClip.bounds = CGRect(x: 0, y: 0, width: closingLabel ? 0 : width, height: 18)
        labelContent.frame = CGRect(x: 0, y: 0, width: width, height: 18)
        if labelClip.superlayer !== parent {
            labelClip.addSublayer(labelContent)
            parent.addSublayer(labelClip)
        }
        if let animation = labelAnimation {
            labelAnimation = nil
            let slide = CABasicAnimation(keyPath: "bounds.size.width")
            slide.fromValue = min(width, animation.from)
            slide.toValue = min(width, animation.to)
            slide.duration = 0.14
            slide.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
            if animation.to == 0 {
                CATransaction.setCompletionBlock { [weak self] in
                    Task { @MainActor in self?.finishLabelClose(revision: animation.revision) }
                }
            }
            labelClip.add(slide, forKey: "status-label")
        }
        CATransaction.commit()
    }

    nonisolated static func labelImage(_ label: String, ink: NSColor, fittedWidth: CGFloat? = nil) -> NSImage {
        NSImage(size: NSSize(width: fittedWidth ?? labelWidth(label), height: 18), flipped: false) { rect in
            let paragraph = NSMutableParagraphStyle()
            paragraph.lineBreakMode = .byTruncatingTail
            let words = NSMutableAttributedString(attributedString: labelTitle(label))
            words.addAttributes([.foregroundColor: ink, .paragraphStyle: paragraph],
                                range: NSRange(location: 0, length: words.length))
            let height = words.size().height
            words.draw(with: NSRect(x: 5, y: (rect.height - height) / 2, width: rect.width - 8, height: height),
                       options: [.usesLineFragmentOrigin, .truncatesLastVisibleLine])
            return true
        }
    }

    private func refreshBreathLayer(_ button: NSStatusBarButton) {
        guard canAnimateMark, let started = breathStart, let spec = currentSpec, let wornImage, !wornImage.isTemplate,
              let window = button.window,
              let frame = button.cell?.imageRect(forBounds: button.bounds), !frame.isEmpty else {
            removeBreathLayer()
            return
        }
        button.wantsLayer = true
        guard let parent = button.layer else { return }
        let scale = window.backingScaleFactor
        if breathSource !== wornImage || breathLayer.superlayer !== parent || scale != breathScale {
            var frames: [CGImage] = []
            for phase in StatusBreathTrack.phases {
                var frameSpec = woreChosenFace ? spec : narrowFaceSpec
                frameSpec.phase = phase
                let source = renderer.image(for: frameSpec)
                let width = min(source.size.width, boundaryGlyphLength)
                let frame = boundarySpacer == 0 && width == source.size.width ? source
                    : Self.folded(source, spacer: boundarySpacer, faceWidth: width)
                guard let cgImage = StatusBreathTrack.raster(frame, scale: scale) else {
                    removeBreathLayer()
                    return
                }
                frames.append(cgImage)
            }
            CATransaction.begin()
            CATransaction.setDisableActions(true)
            breathLayer.removeFromSuperlayer()
            parent.addSublayer(breathLayer)
            breathLayer.frame = frame
            breathLayer.contentsScale = scale
            breathLayer.contents = frames.first
            let animation = StatusBreathTrack.animation(frames: frames, start: started, on: breathLayer)
            breathLayer.add(animation, forKey: "status-breath")
            CATransaction.commit()
            breathSource = wornImage
            breathScale = scale
            breathPlaceholder = NSImage(size: wornImage.size)
            dressButton()
        } else if breathLayer.frame != frame {
            CATransaction.begin()
            CATransaction.setDisableActions(true)
            breathLayer.frame = frame
            CATransaction.commit()
        }
    }

    private static func resolvedLabelColor(_ appearance: NSAppearance) -> NSColor {
        var tint = NSColor.labelColor
        appearance.performAsCurrentDrawingAppearance {
            tint = NSColor.labelColor.usingColorSpace(.sRGB) ?? .labelColor
        }
        return tint
    }

    private func removeBreathLayer() {
        guard breathLayer.superlayer != nil || breathPlaceholder != nil else { return }
        breathLayer.removeAllAnimations()
        breathLayer.removeFromSuperlayer()
        breathLayer.contents = nil
        breathSource = nil
        breathPlaceholder = nil
        dressButton()
    }

    nonisolated static func folded(_ source: NSImage, spacer: CGFloat, trailing: CGFloat = 0,
                                   faceWidth: CGFloat? = nil) -> NSImage {
        let face = NSSize(width: faceWidth ?? source.size.width, height: source.size.height)
        let size = NSSize(width: face.width + spacer + trailing, height: face.height)
        let image = NSImage(size: size, flipped: false) { _ in
            source.draw(in: NSRect(origin: NSPoint(x: spacer, y: 0), size: face))
            return true
        }
        image.isTemplate = source.isTemplate
        return image
    }

    private func syncTooltip() {
        let headline = retainingCounts ? "\(stateSummary) · Last known" : stateSummary
        guard let button = statusItem.button else { return }
        var tip = currentSpec.map {
            StatusIconRenderer.tooltip($0, headline: headline, sessionLines: sessionLines)
        } ?? headline
        if let offlineTip { tip += "\n" + offlineTip }
        if let desiredLabel { tip += "\n" + desiredLabel }
        if hiddenCount > 0 {
            tip += "\n\(hiddenCount) hidden. Hover or click the blank stretch to show."
        }
        button.toolTip = tip
    }

    func setPanelOpen(_ open: Bool) {
        panelOpen = open
        statusItem.button?.highlight(open)
    }

    func update(state: AgentAggregateState, detail: String) {
        let hidesSummary = detail.isEmpty || detail == AgentMonitorFeed.noStateDetail
        if !coreIsLive, !Self.hasUsableCount(detail), Self.hasUsableCount(menuDetail) {
            if !retainingCounts {
                retainingCounts = true
                refreshMenuDetail()
                syncTooltip()
            }
            return
        }
        retainingCounts = false
        headerItem.attributedTitle = NSAttributedString(string: "JR-Bar · \(state.label)", attributes: [
            .font: NSFont.menuBarFont(ofSize: 0).withWeight(.semibold),
            .foregroundColor: NSColor.labelColor,
        ])
        menuDetail = detail
        headerItem.isHidden = hidesSummary
        detailItem.isHidden = hidesSummary
        feedItem.isHidden = hidesSummary
        refreshMenuDetail()
        aggregateTint = state.tint
        stateSummary = "JR-Bar · \(state.label)" + (detail.isEmpty ? "" : " · \(detail)")
        syncTooltip()
        redraw()
    }

    private static func hasUsableCount(_ detail: String) -> Bool {
        detail.first?.isNumber == true || detail == "No agents running" || detail == "No sessions"
    }

    /// "JR-Bar · Working · 2 working · 1 needs you", the tooltip's first half.
    private var stateSummary = "JR-Bar"
    private var menuDetail = ""

    private func refreshMenuDetail() {
        let alert = showsMark && visibleLabelWidth == 0 ? markState.face(for: .mark).label : nil
        let extra = alert.flatMap { menuDetail.contains($0) ? nil : $0 }
        let retained = retainingCounts ? "Last known" : nil
        let parts = [menuDetail.isEmpty ? nil : menuDetail, retained, extra, boundaryRoomNotice?()]
        let text = parts.compactMap { $0 }.joined(separator: " · ")
        detailItem.attributedTitle = NSAttributedString(string: text, attributes: [
            .font: NSFont.menuFont(ofSize: NSFont.smallSystemFontSize),
            .foregroundColor: NSColor.secondaryLabelColor,
        ])
    }

    private var showsMark: Bool { iconStyle == .mark || iconStyle == .markNumbers }

    private var canAnimateMark: Bool {
        guard statusItem.isVisible, let button = statusItem.button, !button.isHiddenOrHasHiddenAncestor,
              let window = button.window, window.isVisible else { return false }
        let screens = NSScreen.screens.map(\.frame)
        let visible = Self.looksOnBarRow(windowFrame: window.frame, screens: screens)
            && screens.contains { $0.intersects(window.frame) }
        return Self.breathes(moving: true, reduceMotion: NSWorkspace.shared.accessibilityDisplayShouldReduceMotion,
                             displayAsleep: displayAsleep, occluded: !window.occlusionState.contains(.visible) || !visible,
                             lowPower: ProcessInfo.processInfo.isLowPowerModeEnabled)
    }

    private var shouldAnimateMark: Bool { showsMark && (markState.working ?? 0) > 0 && canAnimateMark }

    nonisolated static func faceSpec(style: StatusIconStyle, tint: NSColor? = nil,
                                     markCap: StatusIconSpec.MarkCap = .neutral, markBarVisible: Bool = true,
                                     meters: [StatusMeter] = [], overflow: Int = 0, dot: StatusDotState = .idle,
                                     escalating: Bool = false, sessions: [SessionDot] = [],
                                     phase: Double = 0, shapes: Bool = false) -> StatusIconSpec {
        let mark = style == .mark || style == .markNumbers
        return StatusIconSpec(style: style, tintHex: mark ? nil : tint?.statusHex,
                              markCap: markCap, markBarVisible: markBarVisible,
                              meters: style.isMeters ? meters : [], overflow: style.isMeters ? overflow : 0,
                              dot: style.isMeters ? (escalating && dot != .error ? .ask : dot) : .idle,
                              sessions: style == .agents ? sessions : [], phase: phase, shapes: shapes)
    }

    private func redraw() {
        guard !tornDown, let button = statusItem.button else { return }
        let face = markState.face(for: iconStyle)
        let spec = Self.faceSpec(style: iconStyle, tint: aggregateTint, markCap: showsMark ? face.cap : .neutral,
                                 markBarVisible: !shouldAnimateMark,
                                 meters: meters, overflow: meterOverflow, dot: dotState, escalating: isPulsing,
                                 sessions: sessionDots, phase: phase, shapes: Self.dotsNeedShapes)
        let previousWidth = desiredBoundaryGlyphLength
        if closingLabel, !canAnimateMark {
            closingLabel = false
            currentLabel = nil
            labelAnimation = nil
            labelClip.removeAnimation(forKey: "status-label")
        }
        if spec != currentSpec {
            let imageKey = spec.cacheKey
            if currentSpec == nil || imageKey != currentImageKey {
                currentImageKey = imageKey
                naturalImage = renderer.image(for: imageKey)
                naturalWidth = StatusIconRenderer.size(for: spec).width
            }
            currentSpec = spec
        }
        setLabel(showsMark ? face.label : nil)
        syncAccessibilityLabel()
        syncTooltip()
        if desiredBoundaryGlyphLength != previousWidth { onBoundaryWidthChange?() }
        refold()
    }

    private func setLabel(_ label: String?) {
        guard desiredLabel != label else { return }
        desiredLabel = label
        labelRevision += 1
        labelAnimation = nil
        let previous = currentLabel
        let from = labelClip.presentation()?.bounds.width ?? (closingLabel ? 0 : Self.labelWidth(previous))
        labelClip.removeAnimation(forKey: "status-label")
        closingLabel = false
        if canAnimateMark, labelClip.superlayer != nil, visibleLabelWidth > 8, label == nil, previous != nil {
            closingLabel = true
            labelAnimation = (from, 0, labelRevision)
            return
        }
        currentLabel = label
        if canAnimateMark, label != nil, previous == nil || from < Self.labelWidth(previous) {
            labelAnimation = (from, Self.labelWidth(label), labelRevision)
        }
    }

    private func finishLabelClose(revision: Int) {
        guard revision == labelRevision, closingLabel else { return }
        closingLabel = false
        currentLabel = nil
        onBoundaryWidthChange?()
        refold()
    }

    /// Whether the dots are told apart by shape: with Reduce Motion the
    /// rhythm that separated an ask from a failure is gone, and with
    /// Differentiate Without Color the colour is not enough.
    static var dotsNeedShapes: Bool {
        let workspace = NSWorkspace.shared
        return workspace.accessibilityDisplayShouldReduceMotion
            || workspace.accessibilityDisplayShouldDifferentiateWithoutColor
    }

    /// The display options changed in System Settings: the breathing clock
    /// and the dot shapes follow at once instead of at the next relaunch.
    private func accessibilityOptionsChanged() {
        syncBreathing()
        redraw()
    }

    /// The strip keeps the same four faces and half-second holds.
    private func syncBreathing() {
        let moving = (iconStyle.isMeters && dotState.animates)
            || (iconStyle == .agents && sessionDots.contains { $0.state.breathes && !$0.dimmed })
        let wanted = moving && canAnimateMark
        if wanted, breathStart == nil {
            phase = 0.5
            breathStart = CACurrentMediaTime()
        } else if !wanted, breathStart != nil {
            breathStart = nil
            phase = 0.5
            removeBreathLayer()
        }
    }

    /// Whether the breathing clock should run. Nobody sees the menu bar
    /// while the display sleeps, so an overnight run redraws nothing there.
    nonisolated static func breathes(moving: Bool, reduceMotion: Bool, displayAsleep: Bool,
                                     occluded: Bool = false, lowPower: Bool = false) -> Bool {
        moving && !reduceMotion && !displayAsleep && !occluded && !lowPower
    }

    /// The displays went to sleep or woke. The dot picks its breath back up
    /// on wake, and its colour was current all along: only the motion rests.
    private(set) var displayAsleep = false

    func setDisplayAsleep(_ asleep: Bool) {
        guard asleep != displayAsleep else { return }
        displayAsleep = asleep
        syncBreathing()
        redraw()
    }

    @objc private func displaySleepChanged(_ note: Notification) {
        setDisplayAsleep(note.name == NSWorkspace.screensDidSleepNotification)
    }

    /// Stage-2 escalation keeps the Usage meters state dot amber.
    func setEscalationPulse(_ on: Bool) {
        guard on != isPulsing else { return }
        isPulsing = on
        redraw()
    }

    /// While an unanswered ask is escalating, the menu names what is
    /// happening — a pulsing icon or a recurring chime is otherwise a
    /// mystery with no off switch in sight.
    func setEscalation(stage: Int, asksOpen: Bool) {
        setEscalationPulse(stage >= 2 && asksOpen)
        let active = stage >= 2 && asksOpen
        escalationItem.isHidden = !active
        guard active else { return }
        let what = stage >= 3 ? "Chime" : "Menu bar"
        escalationItem.attributedTitle = NSAttributedString(
            string: "Escalating: \(what.lowercased()), an ask is unanswered", attributes: [
                .font: NSFont.menuFont(ofSize: NSFont.smallSystemFontSize),
                .foregroundColor: NSColor.systemOrange,
            ])
    }

    /// The lights line, whole (`StatusMenuLines.lights`).
    func setFeed(description: String) {
        guard description != feedItem.attributedTitle?.string else { return }
        feedItem.attributedTitle = Self.infoLine(description)
    }

    /// The background service line, whole (`StatusMenuLines.monitor`).
    func setCore(connection: CoreModel.Connection, hasState: Bool, isLive: Bool,
                 supervisor: CoreSupervisor.State? = nil, startup: CoreModel.SupervisedStartup? = nil) {
        coreIsLive = isLive
        let offline = MonitorWords.isOffline(connection, supervisor: supervisor, hasState: hasState, startup: startup)
        let canRestart = offline && onRestartService != nil
        restartItem.isHidden = !canRestart
        let tip = canRestart
            ? MonitorWords.menuHint(connection, supervisor: supervisor, hasState: hasState, startup: startup) : nil
        if tip != offlineTip {
            offlineTip = tip
            syncTooltip()
        }
        let monitor = StatusMenuLines.monitor(connection, hasState: hasState, supervisor: supervisor, startup: startup)
        let description = hasState && !isLive ? "\(monitor) · Last known state" : monitor
        guard description != lastCoreDescription else { return }
        lastCoreDescription = description
        coreItem.attributedTitle = Self.infoLine(description)
    }

    /// The menu's usage lines, one per metered provider, below the lights
    /// line. The same figures the meters draw, in words a screen reader and
    /// the keyboard can reach.
    func setUsageLines(_ lines: [String], providers: [String?] = []) {
        let identities = lines.indices.map { providers.indices.contains($0) ? providers[$0] : nil }
        let current = usageItems.map { $0.representedObject as? String }
        guard lines != usageItems.map(\.title) || identities != current else { return }
        for item in usageItems { menu.removeItem(item) }
        usageItems = lines.enumerated().map { index, line in
            let provider = identities[index]
            let action = provider == nil ? nil : #selector(openProviderUsage(_:))
            let item = NSMenuItem(title: line, action: action, keyEquivalent: "")
            item.target = self
            item.representedObject = provider
            item.isEnabled = provider != nil
            item.attributedTitle = NSAttributedString(string: line, attributes: [
                .font: NSFont.menuFont(ofSize: NSFont.smallSystemFontSize),
                .foregroundColor: NSColor.secondaryLabelColor,
            ])
            return item
        }
        var index = menu.index(of: feedItem) + 1
        for item in usageItems {
            menu.insertItem(item, at: index)
            index += 1
        }
    }

    /// The menu's status lines, as text that is not a button.
    private static func infoLine(_ text: String) -> NSAttributedString {
        NSAttributedString(string: text, attributes: [
            .font: NSFont.menuFont(ofSize: NSFont.smallSystemFontSize),
            .foregroundColor: NSColor.secondaryLabelColor,
        ])
    }

    /// Snooze is a right-click gesture on a row, so its only reminder lives
    /// here: while any family is snoozed the menu says how many and offers
    /// the lift-all. Hidden at zero — a quiet menu is the default.
    func setSnoozed(_ count: Int) {
        snoozedItem.isHidden = count <= 0
        guard count > 0 else { return }
        let noun = count == 1 ? "1 session snoozed" : "\(count) sessions snoozed"
        snoozedItem.attributedTitle = NSAttributedString(string: "\(noun): unsnooze all", attributes: [
            .font: NSFont.menuFont(ofSize: NSFont.smallSystemFontSize),
            .foregroundColor: NSColor.secondaryLabelColor,
        ])
    }

    @objc private func clicked(_ sender: Any?) {
        let event = NSApp.currentEvent
        Self.log.debug("status click: native button action")
        // ⌘ on a status item is macOS's own rearranging gesture, the one
        // that drags the icon across the apps it hides or shows. The
        // release that ends the drag must never read as a click on the
        // spacer (a reveal) or the icon (the panel) under the person's hand.
        if event?.modifierFlags.contains(.command) == true {
            Self.log.debug("status click: ⌘ — a rearranging drag, not a click")
            return
        }
        let secondary = event?.type == .rightMouseUp || event?.modifierFlags.contains(.option) == true
        let screenPoint = NSEvent.mouseLocation
        // A primary click on the blank spacer reveals the hidden run.
        if !secondary, let event, let button = statusItem.button, boundarySpacer > 0,
           let point = Self.clickPoint(button: button, screenPoint: screenPoint) {
            let x = point.x
            Self.log.debug("status click: x=\(x, privacy: .public) spacer=\(self.boundarySpacer, privacy: .public) win=\(event.locationInWindow.x, privacy: .public) type=\(event.type.rawValue, privacy: .public) pointerX=\(screenPoint.x, privacy: .public) width=\(button.bounds.width, privacy: .public)")
            if boundaryBlankBounds(for: button).contains(point) {
                onBoundaryClick?()
                return
            }
        }
        if secondary {
            statusItem.menu = preparedMenu()
            WindowPresenter.automatic.perform { statusItem.button?.performClick(nil) }
            statusItem.menu = nil
        } else {
            onTogglePanel?()
        }
    }

    static func clickPoint(button: NSButton, screenPoint: NSPoint) -> NSPoint? {
        guard let window = button.window else { return nil }
        // Native status actions can report the whole item's center instead of the click.
        return button.convert(window.convertPoint(fromScreen: screenPoint), from: nil)
    }

    /// Refresh the menu just before it opens.
    func preparedMenu() -> NSMenu {
        refreshMenuDetail()
        prepareConditionalRows()
        creatorMicroItem?.isHidden = showsCreatorMicro?() != true
        return menu
    }

    private func prepareConditionalRows() {
        showHiddenItem.isHidden = canShowHiddenItems?() != true
        showNotchWingsItem.isHidden = canShowNotchWings?() != true
    }

    @objc private func showHiddenItems(_ sender: NSMenuItem) { showHiddenItemsAction?() }

    @objc private func showNotchWings(_ sender: NSMenuItem) { onShowNotchWings?() }

    @objc private func openProviderUsage(_ sender: NSMenuItem) {
        guard let provider = sender.representedObject as? String else { return }
        onOpenProviderUsage?(provider)
    }

    @objc private func openPanel(_ sender: Any?) {
        onTogglePanel?()
    }

    @objc private func unsnoozeAll(_ sender: Any?) {
        onUnsnoozeAll?()
    }

    @objc private func restartService(_ sender: Any?) {
        onRestartService?()
    }

    @objc private func performVerb(_ sender: NSMenuItem) {
        guard let raw = sender.representedObject as? String, let verb = AppMenuVerb(rawValue: raw) else { return }
        perform(verb)
    }

    func perform(_ verb: AppMenuVerb) {
        switch verb {
        case .commandPalette: onOpenPalette?()
        case .history: onOpenHistory?()
        case .events: onOpenReplay?()
        case .overview: onOpenOverview?()
        case .usageCenter: onOpenUsageCenter?()
        case .effects: onOpenEffects?()
        case .creatorMicro: onOpenControlCenter?()
        case .whatsNew: onOpenWhatsNew?()
        case .checkForUpdates: onCheckForUpdates?()
        case .settings: onOpenSettings?()
        case .quit: NSApp.terminate(nil)
        }
    }

    @objc private func toggleScreenBar(_ sender: NSMenuItem) {
        isScreenBarShown.toggle()
        onToggleScreenBar?(isScreenBarShown)
    }

    /// The plain glyph, for places that draw the app's mark inline.
    static func glyph() -> NSImage { inlineGlyph }

    private static let inlineGlyph: NSImage = {
        let cap = StatusIconRenderer.shared.image(for: StatusIconSpec(style: .mark, markBarVisible: false))
        let bar = StatusIconRenderer.markBar(ink: .black)
        let image = NSImage(size: StatusIconRenderer.size, flipped: false) { rect in
            let art = CGRect(x: rect.midX - cap.size.width / 2, y: 0, width: cap.size.width, height: cap.size.height)
            cap.draw(in: art, from: .zero, operation: .sourceOver, fraction: 0.38)
            bar.draw(in: art)
            return true
        }
        image.isTemplate = true
        return image
    }()

    /// Writes every style at 8× into `directory` (a menu-bar mock-up: dark
    /// bar, the icon, the label beside it where the style has one).
    /// `live` is the item's own meters when the core has answered, so a
    /// design review is of the reader's real providers rather than of a
    /// sample nobody has; empty falls back to the sample.
    static func renderStyles(to directory: String, live: [StatusMeter] = [], liveDots: [SessionDot] = []) {
        try? FileManager.default.createDirectory(atPath: directory, withIntermediateDirectories: true)
        let scale: CGFloat = 8
        let sample = live.isEmpty ? StatusItemController.sampleMeters : live
        let dots = liveDots.isEmpty ? StatusItemController.sampleSessionDots : liveDots
        let samples: [(String, StatusIconSpec, String?)] = [
            ("mark", StatusIconSpec(style: .mark), nil),
            ("mark_numbers", StatusIconSpec(style: .markNumbers), "2 working · 1 ask · Claude 42%"),
            ("agents", StatusIconSpec(style: .agents, sessions: dots, phase: 0.4), nil),
            ("meters", StatusIconSpec(style: .meters, meters: sample), nil),
        ]
        for (name, spec, label) in samples {
            let image = StatusIconRenderer.shared.image(for: spec)
            let font = NSFont.monospacedDigitSystemFont(ofSize: 11.5 * scale, weight: .medium)
            let attributes: [NSAttributedString.Key: Any] = [.font: font, .foregroundColor: NSColor.white]
            let textWidth = label.map { ($0 as NSString).size(withAttributes: attributes).width + 6 * scale } ?? 0
            let iconSize = StatusIconRenderer.size(for: spec)
            let size = NSSize(width: (iconSize.width + 8) * scale + textWidth, height: 24 * scale)
            let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(size.width), pixelsHigh: Int(size.height), bitsPerSample: 8,
                                       samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
            NSGraphicsContext.saveGraphicsState()
            NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
            NSColor(white: 0.12, alpha: 1).setFill()
            NSRect(origin: .zero, size: size).fill()
            let tinted: NSImage
            if image.isTemplate, let tint = spec.tintHex.flatMap({ NSColor(hex: $0) }) ?? Optional(NSColor.white) {
                tinted = NSImage(size: image.size, flipped: false) { rect in
                    image.draw(in: rect)
                    tint.setFill()
                    rect.fill(using: .sourceAtop)
                    return true
                }
            } else {
                tinted = image
            }
            tinted.draw(in: NSRect(x: 4 * scale, y: (24 - iconSize.height) / 2 * scale,
                                   width: iconSize.width * scale, height: iconSize.height * scale))
            if let label {
                (label as NSString).draw(at: NSPoint(x: 26 * scale, y: 5.5 * scale), withAttributes: attributes)
            }
            NSGraphicsContext.restoreGraphicsState()
            if let png = rep.representation(using: .png, properties: [:]) {
                try? png.write(to: URL(fileURLWithPath: directory).appendingPathComponent("\(name).png"))
            }
        }
    }

    /// Four believable providers for the icon previews and the Settings
    /// picker, used whenever the daemon has nothing to meter yet.
    static var sampleMeters: [StatusMeter] {
        [
            StatusMeter(id: "claude", name: "Claude", fraction: 0.16),
            StatusMeter(id: "codex", name: "Codex", fraction: 0.83),
            StatusMeter(id: "devin", name: "Devin", fraction: 0.41, approximate: true),
        ]
    }

    /// Five believable sessions for the `agents` previews, in the panel's
    /// order (asks first, done last), used whenever the daemon has none.
    static var sampleSessionDots: [SessionDot] {
        [
            SessionDot(id: "s-ask", state: .ask),
            SessionDot(id: "s-claude", state: .working, accentHex: "#D97757"),
            SessionDot(id: "s-codex", state: .working, accentHex: "#2B8FFF"),
            SessionDot(id: "s-done", state: .done),
            SessionDot(id: "s-idle", state: .idle),
        ]
    }

    /// A provider's panel style as a menu-bar meter. `fraction` is nil
    /// when the provider reports its primary window without a number; the
    /// strip marks that column as unread. `document` carries the
    /// configured `colors.agent_colors.<id>` accent, when one validates.
    static func meter(for provider: String, fraction: Double?, approximate: Bool,
                      document: SettingsDocument? = nil,
                      verdict: UsageForecast.Verdict? = nil) -> StatusMeter {
        let style = ProviderStyle.style(for: provider, document: document)
        return StatusMeter(id: style.id, name: style.name, fraction: fraction,
                           approximate: approximate,
                           accentHex: document?.agentColorHex(provider),
                           paceVerdict: paceVerdict(for: verdict))
    }

    /// One provider's meter as the Settings and Setup previews draw it:
    /// the same window, figure and staleness the menu bar's column gets,
    /// so a stale or lapsed reading looks the same in both places. The
    /// reset countdown and pace tint stay with the live item.
    static func previewMeter(for provider: CoreProviderUsage, document: SettingsDocument?, now: Double) -> StatusMeter {
        let window = UsageCenterStore.primaryWindow(of: provider)
        let reading = AppDelegate.meterReading(of: provider, window: window, now: now)
        var drawn = Self.meter(for: provider.id, fraction: reading.fraction,
                               approximate: provider.isDerived, document: document)
        drawn.stale = reading.stale
        return drawn
    }

    /// The app-side verdict collapsed onto the meter's tint vocabulary.
    static func paceVerdict(for verdict: UsageForecast.Verdict?) -> StatusMeter.PaceVerdict {
        switch verdict {
        case .exhausted: return .exhausted
        case .runsOut: return .runsOut
        case .comfortable: return .comfortable
        case .guarded: return .guarded
        case .unknown, .unmeasured, nil: return .unknown
        }
    }
}

private extension NSFont {
    func withWeight(_ weight: NSFont.Weight) -> NSFont {
        NSFont.systemFont(ofSize: pointSize, weight: weight)
    }
}
