import AppKit
import JRBarCore
import JRBarUI
import OSLog
import QuartzCore
import SwiftUI

/// The floating panel under the status item. Non-activating so the app
/// never steals focus, but key while open so arrows, Return and Esc work;
/// it closes on a click anywhere else, on Esc, and when it resigns key.
///
/// Glass: `NSGlassEffectView` carries the SwiftUI tree; set
/// `JRBAR_PLAIN_MATERIAL=1` to fall back to an `NSVisualEffectView`.
@MainActor
final class PanelController {
    private static let log = Logger(subsystem: "devin.jrbar", category: "panel")
    static let cornerRadius = JRBarTokens.Radius.panel
    static let gapBelowStatusItem: CGFloat = 5

    private let store: PanelStore
    private let panel: FloatingPanel
    private(set) var hosting: NSHostingView<PanelView>?
    /// The closed panel's content, out of its window. SwiftUI re-evaluates
    /// a view in an ordered-out window on every daemon update; out of the
    /// window it waits, keeps its state, and catches up when it goes back.
    private var parkedContent: NSView?
    private var trimAfterClose = false
    private var presentationRevision = 0
    private var globalMonitor: Any?
    private var localMonitor: Any?
    private var anchorProvider: (@MainActor () -> NSRect?)?
    private var whyPopover: WhyDetailPanel?
    private var whyHide: DispatchWorkItem?
    private var frameLogTask: Task<Void, Never>?
    private var openedAt = Date.distantPast
    var onOpenStateChange: (@MainActor (Bool) -> Void)?
    private(set) var isOpen = false {
        didSet {
            if isOpen != oldValue {
                Self.log.debug("panel: open=\(self.isOpen, privacy: .public)")
                onOpenStateChange?(isOpen)
            }
        }
    }

    init(store: PanelStore) {
        self.store = store
        panel = FloatingPanel(contentRect: NSRect(x: 0, y: 0, width: PanelView.width, height: 200))
        panel.onResignKey = { [weak self] in self?.close() }

        store.onClose = { [weak self] in self?.close() }
        store.onLayoutChange = { [weak self] layout in self?.fit(to: layout) }
        store.onWhyHover = { [weak self] hovering, frame in self?.whyHover(hovering, frame: frame) }
        _ = mountContent()
        parkContent()
    }

    private func parkContent() {
        guard let content = panel.contentView, hosting != nil else { return }
        parkedContent = content
        panel.contentView = NSView()
    }

    private func mountContent() -> NSHostingView<PanelView> {
        if let parkedContent {
            panel.contentView = parkedContent
            self.parkedContent = nil
        }
        if let hosting { return hosting }
        let hosting = DiagnosedHostingView(rootView: PanelView(store: store))
        // The window is sized from `PanelLayout`, never from the view: the
        // hosting view just fills whatever frame the window has.
        hosting.sizingOptions = []
        hosting.translatesAutoresizingMaskIntoConstraints = false

        let backdrop: NSView
        let plain = ProcessInfo.processInfo.environment["JRBAR_PLAIN_MATERIAL"] != nil
        if !plain {
            let glass = NSGlassEffectView(frame: NSRect(x: 0, y: 0, width: PanelView.width, height: 200))
            glass.cornerRadius = Self.cornerRadius
            glass.style = .regular
            glass.contentView = hosting
            backdrop = glass
        } else {
            let effect = NSVisualEffectView(frame: NSRect(x: 0, y: 0, width: PanelView.width, height: 200))
            effect.material = .popover
            effect.blendingMode = .behindWindow
            effect.state = .active
            effect.wantsLayer = true
            effect.layer?.cornerRadius = Self.cornerRadius
            effect.layer?.cornerCurve = .continuous
            effect.layer?.masksToBounds = true
            effect.addSubview(hosting)
            NSLayoutConstraint.activate([
                hosting.leadingAnchor.constraint(equalTo: effect.leadingAnchor),
                hosting.trailingAnchor.constraint(equalTo: effect.trailingAnchor),
                hosting.topAnchor.constraint(equalTo: effect.topAnchor),
                hosting.bottomAnchor.constraint(equalTo: effect.bottomAnchor),
            ])
            backdrop = effect
        }

        let content = GlassBackdrop.rounded(backdrop, cornerRadius: Self.cornerRadius)
        panel.contentView = content
        self.hosting = hosting
        return hosting
    }

    // MARK: "Why this light" popover

    /// A child window (never key, so the panel keeps the keyboard) hanging
    /// under the row with the programs and the brightness settings.
    private func whyHover(_ hovering: Bool, frame: CGRect) {
        guard isOpen else { return }
        whyHide?.cancel()
        whyHide = nil
        guard hovering, let hosting, let explanation = store.lightExplanation else {
            let work = DispatchWorkItem { [weak self] in MainActor.assumeIsolated { self?.hideWhyPopover() } }
            whyHide = work
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.12, execute: work)
            return
        }
        let popover = whyPopover ?? WhyDetailPanel()
        whyPopover = popover
        // SwiftUI's global space is the hosting view's (flipped) space.
        let inWindow = hosting.convert(frame, to: nil)
        let onScreen = panel.convertToScreen(inWindow)
        popover.present(explanation, log: store.lightLog, anchoredTo: onScreen, panelFrame: panel.frame, reduced: store.reduceMotion)
        if popover.parent == nil {
            WindowPresenter.automatic.perform { panel.addChildWindow(popover, ordered: .above) }
        }
    }

    /// Screenshot aid (`JRBAR_OPEN_PANEL=why`): shows the popover as if the row were hovered.
    func showWhyPopover() {
        whyHover(true, frame: store.whyRowFrame)
    }

    private func hideWhyPopover() {
        guard let whyPopover, whyPopover.isVisible else { return }
        whyPopover.dismiss { [weak self] in
            guard let self, let popover = self.whyPopover, !popover.isVisible || popover.alphaValue < 0.01 else { return }
            self.panel.removeChildWindow(popover)
            popover.orderOut(nil)
        }
    }

    /// Where the status item is, in screen coordinates, for anchoring.
    func setAnchorProvider(_ provider: @escaping @MainActor () -> NSRect?) {
        anchorProvider = provider
    }

    func toggle() {
        if isOpen { close() } else { open() }
    }

    func open() {
        let interval = AppLatency.begin("Panel open")
        defer { AppLatency.end("Panel open", interval) }
        guard !isOpen else { return }
        presentationRevision &+= 1
        isOpen = true
        store.panelDidOpen()
        // Size once, from the content, before anything is on screen.
        let screen = screenForAnchor()
        store.screenHeight = Double(screen?.visibleFrame.height ?? 900)
        let layout = store.layout
        let frame = frameFor(height: CGFloat(layout.totalHeight), screen: screen)
        panel.setFrame(frame, display: false)
        mountContent().layoutSubtreeIfNeeded()
        panel.alphaValue = store.reduceMotion ? 0 : 0.5
        WindowPresenter.automatic.order(panel, as: .key)
        installMonitors()
        openedAt = Date()
        #if DEBUG
        logFrame("t=0 (target)", frame)
        #endif

        let reduced = store.reduceMotion
        let duration = reduced ? PanelMotion.reducedDuration : PanelMotion.unfoldDuration
        // This arrival's stamp — a reopen inside the animation leaves a
        // completion that must not arm marks mid-arrival.
        let opened = openedAt
        animateScale(from: reduced ? 1 : 0.98, to: 1, duration: duration)
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = duration
            context.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 0.8, 0.2, 1)
            panel.animator().alphaValue = 1
        }, completionHandler: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, self.isOpen, self.openedAt == opened else { return }
                // Keep the final frame exact across a close and reopen.
                if self.panel.frame != frame { self.panel.setFrame(frame, display: true) }
                // From here on, data changes may animate.
                self.store.animationsArmed = true
            }
        })
        #if DEBUG
        frameLogTask = Task { @MainActor [weak self] in
            do { try await Task.sleep(for: .seconds(1)) } catch { return }
            guard let self, self.isOpen, self.openedAt == opened else { return }
            self.frameLogTask = nil
            self.logFrame("t=1s", self.panel.frame)
        }
        #endif
    }

    /// One line per open on stdout ("panel frame t=0 (target): …", then
    /// "t=1s"), so a run can prove the frame never moved after opening.
    private func logFrame(_ label: String, _ frame: NSRect) {
        let primaryHeight = NSScreen.screens.first?.frame.height ?? 0
        let f = String(format: "x=%.0f y=%.0f w=%.0f h=%.0f top=%.0f", frame.origin.x, frame.origin.y, frame.width, frame.height, primaryHeight - frame.maxY)
        print("panel frame \(label): \(f) rows=\(store.rows.count) usage=\(store.usage.count) window=\(panel.windowNumber)")
    }

    private func animateScale(from: CGFloat, to: CGFloat, duration: TimeInterval) {
        guard let content = panel.contentView else { return }
        content.wantsLayer = true
        guard let layer = content.layer else { return }
        layer.anchorPoint = CGPoint(x: 0.5, y: 0.5)
        layer.position = CGPoint(x: content.bounds.midX, y: content.bounds.midY)
        let animation = CABasicAnimation(keyPath: "transform.scale")
        animation.fromValue = from
        animation.toValue = to
        animation.duration = duration
        animation.timingFunction = to == 1
            ? CAMediaTimingFunction(controlPoints: 0.2, 0.8, 0.2, 1)
            : CAMediaTimingFunction(controlPoints: 0.4, 0, 1, 1)
        layer.transform = CATransform3DMakeScale(to, to, 1)
        layer.add(animation, forKey: "panelScale")
    }

    func close() {
        guard isOpen else { return }
        presentationRevision &+= 1
        let revision = presentationRevision
        isOpen = false
        removeMonitors()
        frameLogTask?.cancel()
        frameLogTask = nil
        whyHide?.cancel()
        whyHide = nil
        if let whyPopover, whyPopover.parent != nil {
            panel.removeChildWindow(whyPopover)
            whyPopover.orderOut(nil)
        }
        whyPopover = nil
        store.panelDidClose()
        guard panel.isVisible else {
            finishClose(revision: revision)
            return
        }
        // Give the hosted popovers their closed bindings while the
        // anchor is still in the window and the panel is fading.
        if store.hasPanelPopover {
            hosting?.needsLayout = true
            hosting?.layoutSubtreeIfNeeded()
        }
        let reduced = store.reduceMotion
        if !reduced { animateScale(from: 1, to: 0.98, duration: JRBarTokens.Motion.quick.duration) }
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = reduced ? JRBarTokens.Motion.reduced.duration : JRBarTokens.Motion.quick.duration
            context.timingFunction = CAMediaTimingFunction(controlPoints: 0.4, 0, 1, 1)
            panel.animator().alphaValue = 0
        }, completionHandler: { [weak self] in
            Task { @MainActor [weak self] in
                self?.finishClose(revision: revision)
            }
        })
    }

    private func finishClose(revision: Int) {
        guard presentationRevision == revision, !isOpen else { return }
        panel.orderOut(nil)
        if trimAfterClose { trimClosedContent() } else { parkContent() }
    }

    func trimClosedContent() {
        guard !isOpen else { return }
        trimAfterClose = panel.isVisible
        guard !trimAfterClose else { return }
        panel.contentView = nil
        parkedContent = nil
        hosting = nil
        store.discardRowProjections()
    }

    // MARK: Geometry

    private func screenForAnchor() -> NSScreen? {
        let anchor = anchorProvider?()
        return anchor.flatMap { rect in NSScreen.screens.first { $0.frame.intersects(rect) } }
            ?? NSScreen.main ?? NSScreen.screens.first
    }

    private func frameFor(height: CGFloat, screen: NSScreen?) -> NSRect {
        let anchor = anchorProvider?()
        let visible = screen?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        let width = PanelView.width
        let height = min(height, visible.height - 12)
        var x = (anchor?.midX ?? visible.midX) - width / 2
        x = min(visible.maxX - width - 6, max(visible.minX + 6, x))
        let top = (anchor?.minY ?? visible.maxY) - Self.gapBelowStatusItem
        let y = max(visible.minY + 6, top - height)
        return NSRect(x: x.rounded(), y: y.rounded(), width: width, height: height.rounded())
    }

    /// The content changed shape while open: resize to the new layout,
    /// animated only once the panel has finished arriving.
    private func fit(to layout: PanelLayout) {
        guard isOpen else { return }
        let frame = frameFor(height: CGFloat(layout.totalHeight), screen: screenForAnchor())
        if abs(panel.frame.height - frame.height) < 0.5, abs(panel.frame.origin.x - frame.origin.x) < 0.5 { return }
        guard store.animationsArmed, !store.reduceMotion else {
            panel.setFrame(frame, display: true)
            return
        }
        NSAnimationContext.runAnimationGroup { context in
            context.duration = JRBarTokens.Motion.panelEntrance.duration
            context.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 0.8, 0.2, 1)
            panel.animator().setFrame(frame, display: true)
        }
    }

    // MARK: Event monitors

    private func installMonitors() {
        removeMonitors()
        globalMonitor = NSEvent.addGlobalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown, .otherMouseDown]) { [weak self] _ in
            Task { @MainActor [weak self] in self?.close() }
        }
        localMonitor = NSEvent.addLocalMonitorForEvents(matching: [.leftMouseDown, .rightMouseDown, .otherMouseDown, .keyDown]) { [weak self] event in
            guard let self else { return event }
            return self.handleLocal(event)
        }
    }

    private func removeMonitors() {
        if let globalMonitor { NSEvent.removeMonitor(globalMonitor) }
        if let localMonitor { NSEvent.removeMonitor(localMonitor) }
        globalMonitor = nil
        localMonitor = nil
    }

    /// True when the text field being typed into keeps this key. Return
    /// (plain or keypad), the arrows and Tab belong to the field; so does
    /// ⌘⌫, which deletes a line there and must not dismiss a row. Esc is
    /// not here: it still closes the panel.
    nonisolated static func fieldKeepsKey(keyCode: UInt16, flags: NSEvent.ModifierFlags, typingInField: Bool) -> Bool {
        guard typingInField else { return false }
        switch keyCode {
        case 36, 76, 125, 126, 48: return true
        case 51: return flags.contains(.command)
        default: return false
        }
    }

    nonisolated static func controlsKeepKey(keyCode: UInt16, flags: NSEvent.ModifierFlags,
                                            navigatingControls: Bool) -> Bool {
        guard flags.isDisjoint(with: [.command, .control, .option]) else { return false }
        if keyCode == 48 { return true }
        guard navigatingControls else { return false }
        return [36, 76, 49, 123, 124, 125, 126].contains(keyCode)
    }

    static func handleUndoKey(characters: String?, flags: NSEvent.ModifierFlags,
                              typingInField: Bool, store: PanelStore) -> Bool {
        let modifiers = flags.intersection([.command, .shift, .control, .option])
        guard !typingInField, modifiers == .command, characters?.lowercased() == "z",
              store.canUndoClear else { return false }
        store.undoClear()
        return true
    }

    /// ⌘R asks for new usage readings while the panel shows its Usage
    /// header's refresh button. The panel's key monitor sees every key
    /// before SwiftUI does, so the key is handled here.
    static func handleRefreshKey(characters: String?, flags: NSEvent.ModifierFlags, store: PanelStore) -> Bool {
        let modifiers = flags.intersection([.command, .shift, .control, .option])
        guard modifiers == .command, characters?.lowercased() == "r",
              store.isLive, !store.editingProviders else { return false }
        store.refreshAllUsage()
        return true
    }

    private func handleLocal(_ event: NSEvent) -> NSEvent? {
        switch event.type {
        case .leftMouseDown, .rightMouseDown, .otherMouseDown:
            // A click in one of our other windows (the status item's button,
            // the click-through bar) closes the panel; the status item
            // itself toggles, so let its click through untouched.
            if event.window !== panel {
                if let anchor = anchorProvider?(), let window = event.window {
                    let point = window.convertToScreen(NSRect(origin: event.locationInWindow, size: .zero)).origin
                    if anchor.contains(point) { return event }
                }
                close()
            } else {
                store.navigatingControls = false
            }
            return event
        case .keyDown:
            guard event.window === panel || panel.isKeyWindow else { return event }
            let flags = event.modifierFlags.intersection(.deviceIndependentFlagsMask)
            // The keys the More menu shows: ⌘Q, ⌘Y, ⌘E, ⌘O, ⌘U, ⌘, and
            // ⌘K (with or without ⇧), which folds the panel into the palette.
            if flags.contains(.command), flags.isDisjoint(with: [.control, .option]),
               let verb = AppMenuVerb.verb(forKey: event.charactersIgnoringModifiers) {
                store.perform(verb)
                return nil
            }
            // A reply field being typed into keeps its own characters, and
            // its ⌘↩ and ⌘D: they never answer some other card.
            if Self.handleRefreshKey(characters: event.charactersIgnoringModifiers, flags: flags,
                                     store: store) { return nil }
            let typingInField = panel.firstResponder is NSTextView
            if Self.handleUndoKey(characters: event.charactersIgnoringModifiers, flags: flags,
                                  typingInField: typingInField, store: store) { return nil }
            let armed = PanelStore.chordsArmed(isRepeat: event.isARepeat, openedAt: openedAt, now: Date())
            if flags.contains(.command), !typingInField, event.charactersIgnoringModifiers?.lowercased() == "d",
               store.denySelectedAsk(typingInField: typingInField, armed: armed) {
                // ⌘D answers the selected ask card (the lone one, when none
                // is selected) — registered once here, not once per ask row.
                return nil
            }
            // ⌘1…⌘9 pick the selected question's option buttons, in order.
            if !typingInField, flags.intersection([.command, .shift, .control, .option]) == .command,
               let digit = event.charactersIgnoringModifiers.flatMap({ Int($0) }), (1...9).contains(digit),
               store.chooseSelectedAsk(option: digit - 1, typingInField: typingInField, armed: armed) {
                return nil
            }
            if Self.controlsKeepKey(keyCode: event.keyCode, flags: flags,
                                    navigatingControls: store.navigatingControls) {
                store.navigatingControls = true
                return event
            }
            // A reply field keeps the keys that edit or submit its text:
            // Return sends it, the arrows move its caret, Tab leaves it by
            // the field's own rules. None of them may move the card
            // selection or open the selected session behind the field.
            if Self.fieldKeepsKey(keyCode: event.keyCode, flags: flags, typingInField: typingInField) { return event }
            switch event.keyCode {
            case 53:                                                // Esc
                if !typingInField, store.clearFind() { return nil }
                close(); return nil
            case 51:                                                // ⌘⌫ on the selected row
                // Dismiss a stuck/quiet row (hides until it next speaks),
                // clear a finished/ended/stale one. Pinned by an open ask
                // or remote, there is nothing to take back.
                if flags.contains(.command), store.dismissSelected() { return nil }
                // Plain ⌫ edits the find query.
                if flags.isEmpty, !typingInField, store.deleteFindCharacter() { return nil }
                return event
            case 123, 124: return store.handleDisclosureKey(event.keyCode) ? nil : event
            case 125: store.moveSelection(by: 1); return nil       // Down
            case 126: store.moveSelection(by: -1); return nil      // Up
            case 36, 76:                                            // Return / keypad Enter
                if flags.contains(.command) {
                    if typingInField { return event }
                    if store.approveSelectedAsk(typingInField: typingInField, armed: armed) { return nil }
                    return event
                }
                // Return in a reply field sends that reply; it never opens a row.
                if flags.isEmpty {
                    if typingInField { return event }
                    store.activateSelection(); return nil
                }
                return event
            default:
                // Type to find: a printable key with no ⌘/⌃/⌥ narrows the
                // list, Raycast-style — the first match is selected, so
                // Return opens it.
                if !typingInField, flags.intersection([.command, .control, .option]).isEmpty,
                   PanelStore.isFindCharacter(event.characters, query: store.findQuery),
                   let characters = event.characters {
                    store.appendFind(characters)
                    return nil
                }
                return event
            }
        default:
            return event
        }
    }
}

/// A borderless, non-activating panel that can still become key.
@MainActor
final class FloatingPanel: NSPanel {
    var onResignKey: (@MainActor () -> Void)?

    init(contentRect: NSRect) {
        super.init(contentRect: contentRect, styleMask: [.borderless, .nonactivatingPanel, .fullSizeContentView], backing: .buffered, defer: false)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        isMovable = false
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        isExcludedFromWindowsMenu = true
        animationBehavior = .none
        collectionBehavior = [.canJoinAllSpaces, .transient, .fullScreenAuxiliary, .ignoresCycle]
        level = .popUpMenu
        becomesKeyOnlyIfNeeded = false
    }

    override var canBecomeKey: Bool { true }
    override var canBecomeMain: Bool { false }

    override func resignKey() {
        super.resignKey()
        onResignKey?()
    }

    override func cancelOperation(_ sender: Any?) {
        onResignKey?()
    }
}

/// The hover popover for "Why this light": glass, click-through, a child
/// of the panel so it never takes the keyboard away.
@MainActor
final class WhyDetailPanel: NSPanel {
    private let hosting: NSHostingView<WhyDetailView>
    private let backdrop: NSView
    private let model = WhyDetailModel()
    static let width: CGFloat = 300

    init() {
        hosting = NSHostingView(rootView: WhyDetailView(model: model))
        hosting.sizingOptions = [.intrinsicContentSize]
        let plain = ProcessInfo.processInfo.environment["JRBAR_PLAIN_MATERIAL"] != nil
        if !plain {
            let glass = NSGlassEffectView(frame: NSRect(x: 0, y: 0, width: Self.width, height: 120))
            glass.cornerRadius = 10
            glass.style = .regular
            glass.contentView = hosting
            backdrop = glass
        } else {
            let effect = NSVisualEffectView(frame: NSRect(x: 0, y: 0, width: Self.width, height: 120))
            effect.material = .popover
            effect.blendingMode = .behindWindow
            effect.state = .active
            effect.wantsLayer = true
            effect.layer?.cornerRadius = 10
            effect.layer?.masksToBounds = true
            hosting.translatesAutoresizingMaskIntoConstraints = false
            effect.addSubview(hosting)
            NSLayoutConstraint.activate([
                hosting.leadingAnchor.constraint(equalTo: effect.leadingAnchor),
                hosting.trailingAnchor.constraint(equalTo: effect.trailingAnchor),
                hosting.topAnchor.constraint(equalTo: effect.topAnchor),
                hosting.bottomAnchor.constraint(equalTo: effect.bottomAnchor),
            ])
            backdrop = effect
        }
        super.init(contentRect: NSRect(x: 0, y: 0, width: Self.width, height: 120), styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        contentView = GlassBackdrop.rounded(backdrop, cornerRadius: JRBarTokens.Radius.group)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        ignoresMouseEvents = true
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        isExcludedFromWindowsMenu = true
        animationBehavior = .none
        isMovable = false
        collectionBehavior = [.canJoinAllSpaces, .transient, .fullScreenAuxiliary, .ignoresCycle]
        level = .popUpMenu
        alphaValue = 0
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    func present(_ explanation: LightExplanation, log: [LightLogEntry] = [], anchoredTo row: NSRect, panelFrame: NSRect, reduced: Bool) {
        model.explanation = explanation
        model.log = log
        hosting.rootView = WhyDetailView(model: model)
        hosting.layoutSubtreeIfNeeded()
        let size = hosting.fittingSize
        let height = max(40, size.height)
        let width = Self.width
        let screen = NSScreen.screens.first { $0.frame.intersects(row) }?.visibleFrame ?? panelFrame
        var x = row.minX + 8
        x = min(screen.maxX - width - 6, max(screen.minX + 6, x))
        // Below the row when there is room, else above it.
        var y = row.minY - 6 - height
        if y < screen.minY + 6 { y = row.maxY + 6 }
        let origin = NSPoint(x: x.rounded(), y: y.rounded())
        let wasVisible = isVisible && alphaValue > 0.01
        setFrame(NSRect(origin: origin, size: NSSize(width: width, height: height)), display: true)
        WindowPresenter.automatic.order(self, as: .front)
        if !wasVisible, !reduced { setFrameOrigin(NSPoint(x: origin.x, y: origin.y + 4)) }
        NSAnimationContext.runAnimationGroup { context in
            context.duration = reduced ? JRBarTokens.Motion.reduced.duration : JRBarTokens.Motion.rowChange.duration
            context.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 0.8, 0.2, 1)
            animator().alphaValue = 1
            if !wasVisible, !reduced { animator().setFrameOrigin(origin) }
        }
    }

    func dismiss(completion: @escaping @MainActor () -> Void) {
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = JRBarTokens.Motion.quick.duration
            context.timingFunction = CAMediaTimingFunction(controlPoints: 0.4, 0, 1, 1)
            animator().alphaValue = 0
        }, completionHandler: {
            Task { @MainActor in completion() }
        })
    }
}

@MainActor
@Observable
final class WhyDetailModel {
    var explanation: LightExplanation?
    /// The events that moved a light lately, newest first.
    var log: [LightLogEntry] = []
}

struct WhyDetailView: View {
    @Bindable var model: WhyDetailModel

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if let explanation = model.explanation {
                HStack(spacing: 6) {
                    Image(systemName: "light.max").font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary)
                    Text(explanation.motion).font(JRBarTokens.TypeStyle.callout.font)
                    Text("· \(explanation.kind.displayName)")
                        .font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.tertiary)
                }
                Text(explanation.reason).font(JRBarTokens.TypeStyle.callout.font).foregroundStyle(JRBarTokens.Ink.secondary).fixedSize(horizontal: false, vertical: true) // jrbar-token-exception: LightExplainer supplies a sentence
                if !explanation.details.isEmpty {
                    Rectangle().fill(.primary.opacity(0.08)).frame(height: 1).padding(.vertical, 2)
                    Grid(alignment: .leading, horizontalSpacing: 10, verticalSpacing: 3) {
                        ForEach(explanation.details) { detail in
                            GridRow {
                                Text(detail.label).font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary).gridColumnAlignment(.trailing)
                                Text(detail.value).font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(.primary.opacity(0.85)).lineLimit(2)
                            }
                        }
                    }
                }
                if !model.log.isEmpty {
                    // The light log: how the light got here, newest first —
                    // the events that moved it, not the whole journal
                    // (History's Events tab has that).
                    Rectangle().fill(.primary.opacity(0.08)).frame(height: 1).padding(.vertical, 2)
                    Text("Lately").font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.tertiary)
                    ForEach(model.log) { entry in
                        HStack(alignment: .firstTextBaseline, spacing: 6) {
                            Text(Self.age(entry.at))
                                .font(JRBarTokens.TypeStyle.caption.font).monospacedDigit().foregroundStyle(JRBarTokens.Ink.tertiary)
                                .frame(width: 34, alignment: .trailing)
                            Circle().fill(EventLogStyle.color(entry.category).opacity(0.8)).frame(width: 5, height: 5)
                            Text(entry.text).font(JRBarTokens.TypeStyle.caption.font).foregroundStyle(JRBarTokens.Ink.secondary).lineLimit(1)
                        }
                    }
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 10)
        .frame(width: WhyDetailPanel.width, alignment: .leading)
    }

    /// "now", "4m", "2h" — how long ago, in the log's narrow column.
    static func age(_ at: Double, now: Date = Date()) -> String {
        let seconds = max(0, now.timeIntervalSince1970 - at)
        return seconds < 30 ? "now" : UsageTime.duration(seconds)
    }
}
