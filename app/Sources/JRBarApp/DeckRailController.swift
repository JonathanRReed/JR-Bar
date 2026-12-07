import JRBarUI
import AppKit
import JRBarCore
import QuartzCore
import SwiftUI

/// The Rail: a thin glass strip of fourteen cells (the thirteen keys and a
/// "…" that opens the Creator Micro window) on a screen edge, always on top, on
/// every Space, never key, never auto-hidden. Click sends `deck_press` for
/// the cell's key; hover shows its label in a pill beside the strip. Shown
/// while the daemon's `rail.edge` is not `off` and the core is live; the
/// pad itself is not required.
@MainActor
final class DeckRailController {
    private let store: DeckStore
    private var panel: RailPanel?
    private var label: RailLabelPanel?
    private var geometry: DeckRailGeometry?
    private var observing = false
    /// The cell whose pill is up, and the pointer's grace to reach it
    /// once the cell is left (`DeckRailPillHold`).
    private var pillCell: Int?
    private var pillContent: DeckRailPillContent?
    private var pillGrace: DispatchWorkItem?
    private var graceSpent = false

    init(store: DeckStore) {
        self.store = store
        NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.refresh() }
        }
        observe()
    }

    /// The screen the rail lives on: the Creator Micro window's, else the
    /// one with the key window, else the main one. Resolved every time.
    private var screen: NSScreen? {
        NSApp.windows.first { $0.identifier?.rawValue == "jrbar.control-center" && $0.isVisible }?.screen
            ?? NSApp.keyWindow?.screen ?? NSScreen.main ?? NSScreen.screens.first
    }

    private func observe() {
        guard !observing else { return }
        observing = true
        track()
        refresh()
    }

    private func track() {
        withObservationTracking {
            _ = store.railShown
            _ = store.railEdge
            _ = store.railHoveredCell
            _ = store.railPillHovered
            _ = store.core.state
        } onChange: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self else { return }
                self.refresh()
                self.track()
            }
        }
    }

    func refresh() {
        let shown = store.railShown
        guard shown, let screen else {
            hide()
            return
        }
        let geometry = DeckRailGeometry(edge: store.railEdge, visibleFrame: screen.visibleFrame)
        let panel = self.panel ?? makePanel()
        self.panel = panel
        if self.geometry?.frame != geometry.frame || self.geometry?.edge != geometry.edge {
            self.geometry = geometry
            panel.setFrame(geometry.frame, display: true)
            panel.hosting.rootView = DeckRailView(store: store, edge: geometry.edge, cellRects: geometry.cellRects, size: geometry.frame.size)
        }
        if !panel.isVisible {
            // A 0.18 s alpha ease like the band tooltip's, not a hard
            // snap; Reduce Motion gets the instant version.
            panel.alphaValue = 0
            WindowPresenter.automatic.order(panel)
            store.railDidChange(shown: true)
        }
        if panel.alphaValue < 1 {
            let reduced = NSWorkspace.shared.accessibilityDisplayShouldReduceMotion
            if reduced {
                panel.alphaValue = 1
            } else {
                NSAnimationContext.runAnimationGroup { context in
                    context.duration = 0.18
                    context.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 0.9, 0.3, 1.0)
                    panel.animator().alphaValue = 1
                }
            }
        }
        updateLabel()
    }

    private func hide() {
        guard let panel, panel.isVisible else { return }
        store.railHoveredCell = nil
        store.railPillHovered = false
        store.railDidChange(shown: false)
        pillGrace?.cancel()
        pillGrace = nil
        pillCell = nil
        pillContent = nil
        label?.dismiss()
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            panel.alphaValue = 0
            panel.orderOut(nil)
            return
        }
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = 0.15
            context.timingFunction = CAMediaTimingFunction(name: .easeIn)
            panel.animator().alphaValue = 0
        }, completionHandler: { [weak self] in
            Task { @MainActor [weak self] in
                // A show during the fade put the alpha back up; it wins.
                guard let self, let panel = self.panel, panel.alphaValue < 0.01 else { return }
                panel.orderOut(nil)
            }
        })
    }

    private func makePanel() -> RailPanel {
        RailPanel(store: store)
    }

    /// The label pill follows the hovered cell; it sits toward the screen's
    /// centre so it never leaves the edge. An asking key's pill carries
    /// the ask's verbs and holds while the pointer crosses the gap to it
    /// and rests on it (`DeckRailPillHold`); a plain label goes the
    /// moment the cell is left.
    private func updateLabel() {
        let interactive = label?.isInteractive ?? false
        if store.railHoveredCell != nil || store.railPillHovered {
            pillGrace?.cancel()
            pillGrace = nil
            graceSpent = false
        } else if pillCell != nil, interactive, pillGrace == nil, !graceSpent {
            // Left the cell toward the pill: give the pointer the gap.
            let work = DispatchWorkItem { [weak self] in
                MainActor.assumeIsolated {
                    guard let self else { return }
                    self.pillGrace = nil
                    self.graceSpent = true
                    self.updateLabel()
                }
            }
            pillGrace = work
            DispatchQueue.main.asyncAfter(deadline: .now() + DeckRailPillHold.grace, execute: work)
        }
        let hold = DeckRailPillHold.cell(hovered: store.railHoveredCell, pillCell: pillCell,
                                         pillHovered: store.railPillHovered,
                                         interactive: interactive, inGrace: pillGrace != nil)
        guard let panel, let geometry, let cell = hold, let rect = geometry.cellRects[safe: cell] else {
            pillCell = nil
            pillContent = nil
            label?.dismiss()
            return
        }
        let current = DeckRailPillContent(store: store, cell: cell)
        // A pill held under the pointer must still follow a replaced or
        // answered ask. An unchanged pill keeps its buttons in place.
        if store.railHoveredCell == nil, pillCell == cell, pillContent == current,
           label?.isVisible == true { return }
        let canDisclosePreview = current.ask?.isDecided == false && current.ask?.previewLine != nil
        if store.railHoveredCell == nil, !canDisclosePreview, !DeckStore.pillAnswers(current.ask) {
            pillCell = nil
            pillContent = nil
            store.railPillHovered = false
            label?.dismiss()
            return
        }
        pillCell = cell
        pillContent = current
        let onScreen = NSRect(x: geometry.frame.minX + rect.minX, y: geometry.frame.minY + rect.minY, width: rect.width, height: rect.height)
        let label = self.label ?? RailLabelPanel()
        self.label = label
        let edge = geometry.edge
        let anchorScreen = panel.screen ?? screen
        let content = RailLabelView(title: current.title, subtitle: current.subtitle,
                                    provider: current.provider, number: current.number,
                                    detail: current.detail, ask: current.ask, desk: AskAnswerDesk.shared,
                                    onHover: { [weak store] inside in store?.railPillHovered = inside },
                                    onDetailChange: { [weak label] in
                                        label?.fit(beside: onScreen, edge: edge, screen: anchorScreen)
                                    })
        label.present(content, beside: onScreen, edge: edge, screen: anchorScreen)
    }
}

/// The displayed pill's facts, compared before changing a held pill.
struct DeckRailPillContent: Equatable {
    let title: String
    let subtitle: String
    let provider: String?
    let number: String
    let detail: String?
    let ask: CoreAsk?

    @MainActor
    init(store: DeckStore, cell: Int) {
        if DeckRailGeometry.isOverflowCell(cell) {
            title = "Open Creator Micro"
            subtitle = store.banks.title
            provider = nil
            number = "…"
            detail = nil
            ask = nil
        } else {
            let slot = store.slots[safe: cell] ?? DeckSlot(index: cell)
            title = slot.title
            subtitle = store.railSubtitle(for: slot)
            provider = slot.provider
            number = "\(cell + 1)"
            detail = store.askDetail(for: slot)
            ask = store.ask(for: slot)
        }
    }
}

/// Which cell's pill the rail shows. The hovered cell's, always; with
/// no cell hovered, an ask pill with verbs holds for the pointer on its
/// way over (`grace`) and for as long as the pointer rests on it — a
/// label with nothing to click goes at once.
enum DeckRailPillHold {
    /// Time to cross from the cell to the pill beside it.
    static let grace: TimeInterval = 0.35

    static func cell(hovered: Int?, pillCell: Int?, pillHovered: Bool,
                     interactive: Bool, inGrace: Bool) -> Int? {
        if let hovered { return hovered }
        guard let pillCell, interactive else { return nil }
        return pillHovered || inGrace ? pillCell : nil
    }
}

// MARK: - The panel

@MainActor
final class RailPanel: NSPanel {
    let hosting: NSHostingView<DeckRailView>

    init(store: DeckStore) {
        hosting = NSHostingView(rootView: DeckRailView(store: store, edge: .left, cellRects: [], size: .zero))
        let frame = NSRect(x: 0, y: 0, width: DeckRailGeometry.depth, height: DeckRailGeometry.maxCell * CGFloat(DeckRailGeometry.cellCount))
        let plain = ProcessInfo.processInfo.environment["JRBAR_PLAIN_MATERIAL"] != nil
        let backdrop: NSView
        if !plain {
            let glass = NSGlassEffectView(frame: frame)
            glass.cornerRadius = 12
            glass.style = .regular
            glass.contentView = hosting
            backdrop = glass
        } else {
            let effect = NSVisualEffectView(frame: frame)
            effect.material = .hudWindow
            effect.blendingMode = .behindWindow
            effect.state = .active
            effect.wantsLayer = true
            effect.layer?.cornerRadius = 12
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
        super.init(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        contentView = GlassBackdrop.rounded(backdrop, cornerRadius: 12)
        isOpaque = false
        backgroundColor = .clear
        hasShadow = true
        hidesOnDeactivate = false
        isReleasedWhenClosed = false
        isExcludedFromWindowsMenu = true
        animationBehavior = .none
        isMovable = false
        acceptsMouseMovedEvents = true
        collectionBehavior = [.canJoinAllSpaces, .stationary, .fullScreenAuxiliary, .ignoresCycle]
        level = .floating
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    /// The strip may sit inside the menu bar's band on the top edge.
    override func constrainFrameRect(_ frameRect: NSRect, to screen: NSScreen?) -> NSRect { frameRect }
}

/// The glass label beside the hovered cell.
@MainActor
final class RailLabelPanel: NSPanel {
    private let hosting: NSHostingView<RailLabelView>

    init() {
        hosting = NSHostingView(rootView: RailLabelView(title: "", subtitle: "", provider: nil, number: ""))
        hosting.sizingOptions = [.intrinsicContentSize]
        let frame = NSRect(x: 0, y: 0, width: 160, height: 30)
        let plain = ProcessInfo.processInfo.environment["JRBAR_PLAIN_MATERIAL"] != nil
        let backdrop: NSView
        if !plain {
            let glass = NSGlassEffectView(frame: frame)
            glass.cornerRadius = 9
            glass.style = .regular
            glass.contentView = hosting
            backdrop = glass
        } else {
            let effect = NSVisualEffectView(frame: frame)
            effect.material = .popover
            effect.blendingMode = .behindWindow
            effect.state = .active
            effect.wantsLayer = true
            effect.layer?.cornerRadius = 9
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
        super.init(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        contentView = GlassBackdrop.rounded(backdrop, cornerRadius: 9)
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
        level = .floating
    }

    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    /// Whether the pill on screen takes clicks — an ask pill with verbs.
    var isInteractive: Bool { !ignoresMouseEvents }

    func present(_ content: RailLabelView, beside rect: NSRect, edge: DeckRailEdge, screen: NSScreen?) {
        hosting.rootView = content
        // A label is see-through to the pointer; an ask pill with verbs
        // takes the click it offers.
        ignoresMouseEvents = !content.isInteractive
        acceptsMouseMovedEvents = content.isInteractive
        fit(beside: rect, edge: edge, screen: screen)
        let wasVisible = isVisible && alphaValue > 0.01
        if !wasVisible { alphaValue = 0 }
        WindowPresenter.automatic.order(self)
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            alphaValue = 1
        } else if !wasVisible {
            NSAnimationContext.runAnimationGroup { context in
                context.duration = 0.15
                context.timingFunction = CAMediaTimingFunction(controlPoints: 0.2, 0.9, 0.3, 1.0)
                animator().alphaValue = 1
            }
        }
    }

    func fit(beside rect: NSRect, edge: DeckRailEdge, screen: NSScreen?) {
        hosting.layoutSubtreeIfNeeded()
        let size = hosting.fittingSize
        let width = max(80, size.width), height = max(28, size.height)
        let gap: CGFloat = 8
        var origin: NSPoint
        switch edge {
        case .left, .off: origin = NSPoint(x: rect.maxX + gap, y: rect.midY - height / 2)
        case .right: origin = NSPoint(x: rect.minX - gap - width, y: rect.midY - height / 2)
        case .top: origin = NSPoint(x: rect.midX - width / 2, y: rect.minY - gap - height)
        case .bottom: origin = NSPoint(x: rect.midX - width / 2, y: rect.maxY + gap)
        }
        if let visible = screen?.visibleFrame {
            origin.x = min(visible.maxX - width - 4, max(visible.minX + 4, origin.x))
            origin.y = min(visible.maxY - height - 4, max(visible.minY + 4, origin.y))
        }
        setFrame(NSRect(x: origin.x.rounded(), y: origin.y.rounded(), width: width, height: height), display: true)
    }

    /// Fades out and orders out. A re-present during the fade puts the
    /// alpha back up and the completion then leaves the panel alone.
    func dismiss() {
        guard isVisible else { return }
        if NSWorkspace.shared.accessibilityDisplayShouldReduceMotion {
            alphaValue = 0
            orderOut(nil)
            return
        }
        NSAnimationContext.runAnimationGroup({ context in
            context.duration = 0.12
            context.timingFunction = CAMediaTimingFunction(name: .easeIn)
            animator().alphaValue = 0
        }, completionHandler: { [weak self] in
            Task { @MainActor [weak self] in
                guard let self, self.alphaValue < 0.01 else { return }
                self.orderOut(nil)
            }
        })
    }
}

// MARK: - Views

/// Fourteen cells along the strip, laid out by the same geometry the panel
/// frame comes from.
struct DeckRailView: View {
    @Bindable var store: DeckStore
    let edge: DeckRailEdge
    let cellRects: [CGRect]
    let size: CGSize

    var body: some View {
        ZStack(alignment: .topLeading) {
            Color.clear
            ForEach(0..<cellRects.count, id: \.self) { cell in
                let rect = cellRects[cell]
                Group {
                    if DeckRailGeometry.isOverflowCell(cell) {
                        RailOverflowCell(store: store, cell: cell)
                    } else {
                        RailSlotCell(store: store, cell: cell, slot: store.slots[safe: cell] ?? DeckSlot(index: cell))
                    }
                }
                .frame(width: rect.width, height: rect.height)
                // Panel coordinates have their origin at the bottom; SwiftUI's at the top.
                .offset(x: rect.minX, y: size.height - rect.maxY)
            }
        }
        .frame(width: size.width, height: size.height, alignment: .topLeading)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("JR-Bar rail")
    }
}

/// One key on the rail: its number and the Python marks ("!" attention,
/// "·" working) on a tint of the daemon's colour; a flash on input.
struct RailSlotCell: View {
    @Bindable var store: DeckStore
    let cell: Int
    let slot: DeckSlot

    private var color: Color { Color(nsColor: store.color(for: slot)) }
    private var lit: Bool { store.isLit(slot.index) }
    private var glow: Bool { store.glows(slot) }
    private var hovered: Bool { store.railHoveredCell == cell }
    private var dim: Bool { slot.isEmpty || slot.isReserved }
    private var mark: String { slot.state.railMark }
    /// The key's second line, which says "Answered" for an ask JR-Bar
    /// already answered rather than "Needs you".
    private var subtitle: String { store.railSubtitle(for: slot) }

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 5, style: .continuous)
                .fill(lit ? Color.white : (glow ? color : Color.primary.opacity(0.12)))
                .opacity(lit ? 0.95 : (glow ? 0.85 : (dim ? 0.5 : 1)))
                .shadow(color: glow && !lit ? color.opacity(0.6) : .clear, radius: 3)
            if hovered {
                RoundedRectangle(cornerRadius: 5, style: .continuous).strokeBorder(Color.primary.opacity(0.5), lineWidth: 1)
            }
            HStack(spacing: 0) {
                Text("\(slot.index + 1)")
                    .jrbarType(.caption).fontWeight(.semibold).fontDesign(.rounded)
                Text(mark)
                    .jrbarType(.caption).fontWeight(.bold).fontDesign(.rounded)
            }
            .foregroundStyle(lit || glow ? Color.black.opacity(0.8) : (dim ? Color.primary.opacity(0.35) : Color.primary.opacity(0.75)))
            .lineLimit(1)
            .minimumScaleFactor(0.6)
            if slot.pinned {
                Image(systemName: "pin.fill")
                    .foregroundStyle(lit || glow ? Color.black.opacity(0.6) : Color.primary.opacity(0.5))
                    .jrbarType(.caption).fontWeight(.bold)
                    .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topTrailing)
                    .padding(2)
            }
        }
        .padding(1.5)
        .contentShape(Rectangle())
        .onHover { store.railHoveredCell = $0 ? cell : (store.railHoveredCell == cell ? nil : store.railHoveredCell) }
        .onTapGesture { if slot.navigable { store.press(index: slot.index) } }
        .animation(store.reduceMotion ? nil : JRBarTokens.Motion.panelEntrance.animation, value: lit)
        .help("\(slot.title): \(subtitle)")
        .accessibilityLabel("Key \(slot.index + 1), \(slot.title), \(subtitle)")
        .accessibilityAddTraits(slot.navigable ? .isButton : [])
    }
}

/// The "…" cell: opens the Creator Micro window on this bank.
struct RailOverflowCell: View {
    @Bindable var store: DeckStore
    let cell: Int

    private var hovered: Bool { store.railHoveredCell == cell }

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: 5, style: .continuous)
                .fill(Color.primary.opacity(hovered ? 0.2 : 0.1))
            Text("…")
                .foregroundStyle(Color.primary.opacity(0.8))
                .jrbarType(.caption).fontWeight(.bold).fontDesign(.rounded)
        }
        .padding(1.5)
        .contentShape(Rectangle())
        .onHover { store.railHoveredCell = $0 ? cell : (store.railHoveredCell == cell ? nil : store.railHoveredCell) }
        .onTapGesture { store.onOpenControlCenter?() }
        .help("Open the \(SurfaceWords.creatorMicro) window, \(store.banks.title.lowercased())")
        .accessibilityLabel("Open the \(SurfaceWords.creatorMicro) window, \(store.banks.title.lowercased())")
        .accessibilityAddTraits(.isButton)
    }
}

extension DeckStore {
    /// The word an answered key's second line says.
    nonisolated static let answeredSubtitle = "Answered"

    /// The second line of a key's hover pill, tooltip and VoiceOver label.
    /// A key whose ask JR-Bar already answered says "Answered", so the pill
    /// does not read "Needs you" directly above "Answered, waiting for the
    /// agent". It is the label only: the key is the same state, lit the
    /// same, and counted the same in every header.
    func railSubtitle(for slot: DeckSlot) -> String {
        Self.railSubtitle(slot, ask: ask(for: slot))
    }

    nonisolated static func railSubtitle(_ slot: DeckSlot, ask: CoreAsk?) -> String {
        guard slot.state == .inputRequired, RailLabelView.decidedLineText(ask) != nil else {
            return slot.subtitle
        }
        return answeredSubtitle
    }
}

struct RailLabelView: View {
    let title: String
    let subtitle: String
    let provider: String?
    let number: String
    /// What an asking key's session is asking — the card's own words, so
    /// the rail answers "what does it want?" without opening anything.
    var detail: String? = nil
    /// The asking key's live ask, when the pill may answer it: what it
    /// would run, the destructive mark, and its verbs.
    var ask: CoreAsk? = nil
    /// The desk the verbs answer through — the panel's, shared.
    var desk: AskAnswerDesk? = nil
    /// The pointer entered or left the pill.
    var onHover: ((Bool) -> Void)? = nil
    var onDetailChange: (@MainActor () -> Void)?

    var isInteractive: Bool { showsVerbs || (ask?.isDecided == false && ask?.previewLine != nil) }

    private var showsVerbs: Bool { desk != nil && DeckStore.pillAnswers(ask) }

    /// Where the verbs would be: the words for an ask JR-Bar already
    /// answered, the same ones the panel and the notch say. nil for every
    /// other ask, and for a peer's, which is the peer's to describe.
    var decidedLine: String? { Self.decidedLineText(ask) }

    nonisolated static func decidedLineText(_ ask: CoreAsk?) -> String? {
        guard let ask, let session = ask.session, !session.isEmpty, !CoreSession.isRemoteID(session) else {
            return nil
        }
        return ask.decidedLine
    }

    var body: some View {
        HStack(alignment: isInteractive ? .top : .center, spacing: 8) {
            if let provider, !provider.isEmpty {
                ProviderTile(style: ProviderStyle.style(for: provider), size: 18)
            }
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 4) {
                    Text(title)
                        .font(.system(size: 12, weight: .semibold))
                        .lineLimit(1)
                    if ask?.isDestructive == true {
                        AskRiskMark(size: 11)
                    }
                }
                Text(subtitle).foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption)
                if let detail {
                    Text(detail)
                        .foregroundStyle(SessionActivity.waiting.textTint)
                        .jrbarType(.caption)
                        .lineLimit(2)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(width: 220, alignment: .leading)
                        .padding(.top, 2)
                }
                if let ask, let preview = ask.previewLine {
                    AskPreviewLine(text: preview, ask: ask, allowsDisclosure: !ask.isDecided,
                                   onDetailChange: onDetailChange)
                        .frame(width: 220, alignment: .leading)
                }
                if showsVerbs, let ask, let desk {
                    // At least the text's width, and wider when the hold
                    // ring joins the verbs, so no button is cut short.
                    RailAskVerbs(ask: ask, desk: desk)
                        .frame(minWidth: 220, alignment: .trailing)
                        .padding(.top, 5)
                } else if let line = decidedLine {
                    // Answered from JR-Bar and the agent has not moved on:
                    // no verb, just where the verbs were.
                    Text(line)
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.caption)
                        .lineLimit(1)
                        .padding(.top, 2)
                }
            }
            Text(number)
                .foregroundStyle(JRBarTokens.Ink.tertiary)
                .jrbarType(.caption).fontWeight(.semibold).fontDesign(.rounded)
        }
        .padding(.horizontal, 10)
        .padding(.vertical, 6)
        .fixedSize()
        .onHover { onHover?($0) }
    }
}

/// The ask pill's verbs: Deny, Always Allow where the agent's hook
/// offers it, Approve — or a held question's options — each only where
/// the daemon says the answer can land. Every one is a click through
/// the shared desk; the line it earns replaces the buttons. While the
/// agent's hook holds the ask, a ring beside them empties over the hold
/// (`RailHoldRing`); when the hold lapses the ring goes, and so do the
/// verbs only the hold could carry.
struct RailAskVerbs: View {
    let ask: CoreAsk
    let desk: AskAnswerDesk

    @Environment(\.accessibilityReduceMotion) private var reduceMotion

    private var choices: [CoreAskChoice] { ask.decision?.choices ?? [] }

    var body: some View {
        let now = Date()
        if RailHoldRing.fraction(of: ask, at: now) != nil, let until = ask.decision?.holdUntil {
            // Ticks only while the deadline runs, and once more as it
            // passes, to take the ring and the held verbs down — framed
            // (`ExplicitTimeline`), since a schedule's last date never
            // fires on its own.
            TimelineView(.explicit(ExplicitTimeline.moments(RailHoldRing.ticks(
                from: now, until: Date(timeIntervalSince1970: until),
                every: reduceMotion ? RailHoldRing.step : 1)))) { context in
                verbs(at: context.date)
            }
        } else {
            verbs(at: now)
        }
    }

    private func verbs(at now: Date) -> some View {
        let busy = desk.isPending(ask.session)
        let held = ask.isHeld(at: now)
        let hold = RailHoldRing.fraction(of: ask, at: now)
        return HStack(spacing: 6) {
            if let hold, desk.note(for: ask.session) == nil {
                RailHoldRing(fraction: reduceMotion ? RailHoldRing.stepped(hold) : hold,
                             secondsLeft: RailHoldRing.secondsLeft(of: ask, at: now),
                             animated: !reduceMotion)
            }
            Spacer(minLength: 0)
            if let note = desk.note(for: ask.session) {
                Text(note.text)
                    .foregroundStyle(note.refused ? AnyShapeStyle(Tone.neutral.textColor) : AnyShapeStyle(JRBarTokens.Ink.secondary))
                    .jrbarType(.caption)
                    .lineLimit(1)
                    .truncationMode(.tail)
            } else {
                if AskVerbs.denies(ask) {
                    Button("Deny") { Task { await desk.answer(ask, .deny) } }
                        .disabled(busy)
                }
                if held, AskVerbs.chooses(ask) {
                    Menu(AskChoiceLayout.menuTitle(choices, picks: desk.picks(for: ask))) {
                        AskChoiceMenuItems(choices: choices, picks: desk.picks(for: ask),
                                           pick: { desk.pick($0, in: $1, of: ask) },
                                           send: { Task { await desk.sendPicks(for: ask) } })
                    }
                    .fixedSize()
                    .disabled(busy)
                }
                if held, AskVerbs.alwaysAllows(ask) {
                    Button("Always Allow") { Task { await desk.answer(ask, .always) } }
                        .disabled(busy)
                        .help("Approve, and let the agent remember the rule it offered")
                }
                if AskVerbs.approves(ask) {
                    Button("Approve") { Task { await desk.answer(ask, .approve) } }
                        .buttonStyle(.borderedProminent)
                        .disabled(busy)
                }
            }
        }
        .controlSize(.small)
    }
}

/// The agent's hook holds a decide-lane ask for a short window (45 s)
/// before its own prompt carries on. The ring shows what is left of it,
/// full at the start and empty at `hold_until`: the same measure the
/// panel's card and the notch draw. Under Reduce Motion it moves in
/// steps, not a sweep.
struct RailHoldRing: View {
    /// 1 at the start of the hold, 0 when it lapses.
    let fraction: Double
    let secondsLeft: Int
    var animated = true

    /// The hold's usual length, for asks that do not say when it began.
    nonisolated static let nominalSeconds: Double = 45
    /// How far one Reduce Motion step moves.
    nonisolated static let step: TimeInterval = 5

    var body: some View {
        ZStack {
            Circle()
                .stroke(Color.primary.opacity(0.12), lineWidth: 2)
            Circle()
                .trim(from: 0, to: fraction)
                .stroke(SessionActivity.waiting.tint, style: StrokeStyle(lineWidth: 2, lineCap: .round))
                .rotationEffect(.degrees(-90))
                .animation(animated ? JRBarTokens.Motion.countdown : nil, value: fraction)
        }
        .frame(width: 13, height: 13)
        .padding(.leading, 2)
        .help("The agent is holding this for your answer: \(secondsLeft) s left")
        .accessibilityElement()
        .accessibilityLabel("Held for your answer, \(secondsLeft) seconds left")
    }

    /// What is left of the hold at `now`, 0...1; nil when the ask is not
    /// held or its hold has no deadline. The window runs from when the ask
    /// opened when that is known and plausible, else the usual 45 s.
    nonisolated static func fraction(of ask: CoreAsk, at now: Date) -> Double? {
        guard ask.isHeld(at: now), let until = ask.decision?.holdUntil else { return nil }
        let remaining = until - now.timeIntervalSince1970
        var window = nominalSeconds
        if let opened = ask.openedAt, (5...600).contains(until - opened) { window = until - opened }
        return min(1, max(0, remaining / window))
    }

    /// When the ring redraws: now, every `step` until the deadline, and
    /// the deadline itself — then nothing more.
    nonisolated static func ticks(from now: Date, until deadline: Date, every step: TimeInterval) -> [Date] {
        guard deadline > now, step > 0 else { return [now] }
        // A hold lasts seconds to minutes. A deadline the daemon sent as
        // milliseconds, or as a year, would otherwise build a schedule
        // of billions of dates inside the view's body.
        let horizon = now.addingTimeInterval(maximumHorizon)
        let end = min(deadline, horizon)
        var ticks = Array(stride(from: now, to: end, by: step))
        ticks.append(end)
        return ticks
    }

    /// The longest stretch the ring schedules ahead.
    nonisolated static let maximumHorizon: TimeInterval = 600

    /// Whole seconds left, never below zero.
    nonisolated static func secondsLeft(of ask: CoreAsk, at now: Date) -> Int {
        guard let until = ask.decision?.holdUntil else { return 0 }
        let remaining = until - now.timeIntervalSince1970
        guard remaining.isFinite else { return 0 }
        return Int(min(maximumHorizon, max(0, remaining)).rounded(.up))
    }

    /// The ring under Reduce Motion: rounded up to the next ninth, so it
    /// moves in 5-second steps over a 45-second hold and never reads
    /// empty while time is left.
    nonisolated static func stepped(_ fraction: Double) -> Double {
        let steps = nominalSeconds / step
        return (fraction * steps).rounded(.up) / steps
    }
}

extension Array {
    subscript(safe index: Int) -> Element? { indices.contains(index) ? self[index] : nil }
}
