import JRBarCore
import JRBarUI
import SwiftUI
import UniformTypeIdentifiers

/// The Creator Micro window: the Creator Micro 2 drawn as its real pad, one key
/// per session slot, the dial and joystick around it, the bank pager under
/// it and the session list beside it. Everything on it is the daemon's
/// `state.deck`; the app never talks to the pad itself.
struct ControlCenterView: View {
    @Bindable var store: DeckStore

    static let minSize = CGSize(width: 720, height: 560)

    var body: some View {
        Group {
            if !store.isLive {
                DeckOfflinePad(store: store)
            } else {
                content
            }
        }
        .frame(minWidth: Self.minSize.width, minHeight: Self.minSize.height)
        .background(Color(nsColor: .windowBackgroundColor))
        .overlay(alignment: .bottom) { statusPill }
        .sheet(item: WindowPresenter.presentation($store.sheet)) { sheet in
            switch sheet {
            case .apply: ApplyKeymapSheet(store: store)
            case .restore: RestoreKeymapSheet(store: store)
            case .clearAbsent: ClearAbsentSheet(store: store)
            }
        }
        .onChange(of: store.sheet) { _, sheet in
            if sheet == nil { store.closeSheet() }
        }
        .animation(store.reduceMotion ? nil : JRBarTokens.Motion.panelEntrance.animation, value: store.status == nil && store.lastError == nil)
    }

    private var content: some View {
        VStack(spacing: 0) {
            if store.hasConflict {
                ConflictBanner(store: store)
                    .transition(.move(edge: .top).combined(with: .opacity))
            }
            GeometryReader { geometry in
                if geometry.size.width < 900 {
                    ScrollView {
                        VStack(spacing: 0) {
                            padContents
                            Divider()
                            SessionSidebar(store: store).frame(height: 180)
                        }
                    }
                } else {
                    HStack(spacing: 0) {
                        ScrollView { padContents }
                        Divider()
                        SessionSidebar(store: store).frame(width: 250)
                    }
                }
            }
        }
        .animation(PanelMotion.contents(reduced: store.reduceMotion), value: store.hasConflict)
    }

    private var padContents: some View {
        VStack(spacing: 16) {
            controls
            DeckDeviceChip(store: store)
            if store.hasDevice {
                PadIllustration(store: store)
            } else {
                DeckAbsentPad(store: store)
            }
            BankPager(store: store)
            AuxBindingsEditor(store: store)
            footnote
        }
        .padding(.horizontal, 24)
        .padding(.vertical, 18)
        .frame(maxWidth: .infinity)
    }

    private var footnote: some View {
        VStack(spacing: 4) {
            HStack(spacing: 6) {
                Image(systemName: store.inputCheck ? "hand.raised.fill" : "hand.tap")
                    .foregroundStyle(store.inputCheck ? Tone.neutral.textColor : JRBarTokens.Ink.secondary)
                Text(store.observedInputText)
                    .contentTransition(.numericText())
                if store.inputCheck {
                    Text("·").foregroundStyle(JRBarTokens.Ink.decorative)
                    Text("Input check: device actions are paused").foregroundStyle(Tone.neutral.textColor)
                }
            }
            .foregroundStyle(JRBarTokens.Ink.secondary)
            .jrbarType(.callout)
            Text("Keys keep their assignments. Explicit mappings override session navigation. No approval or interrupt is emulated.")
                .foregroundStyle(JRBarTokens.Ink.tertiary)
                .jrbarType(.caption)
                .multilineTextAlignment(.center)
        }
    }

    /// The Python window's controls: input check, the keymap actions,
    /// Remove finished agents, and where the keys sit on the screen. Inside the content
    /// rather than the NSToolbar, which shows menus as bare icons.
    private var controls: some View {
        HStack(spacing: 10) {
            Toggle(isOn: Binding(get: { store.inputCheck }, set: { store.setInputCheck($0) })) {
                Label("Check input", systemImage: store.inputCheck ? "hand.tap.fill" : "hand.tap")
            }
            .toggleStyle(.button)
            .tint(store.inputCheck ? Tone.neutral.color : nil)
            .help("While on, physical key, dial and enabled analog sector events are displayed here but never execute actions. Turn it off explicitly to resume; closing this window does not resume them.")
            Button("Apply keymap…") { store.openApplySheet() }
            .disabled(!store.canWriteDevice || store.keymap.needsRecovery)
            .help("Write KV_OAI_AG00…AG12 to one layer of the pad; the first original keymap is backed up and never overwritten")
            Button(store.keymap.needsRecovery ? "Restore original (required)…" : "Restore original…") { store.openRestoreSheet() }
            .tint(store.keymap.needsRecovery ? Tone.failure.color : nil)
            .disabled(!store.canWriteDevice || store.keymap.state == .stock)
            .help("Put the first private backup of the keymap back on the pad and verify it")
            Button("Remove finished…") { store.openClearAbsentSheet() }
            .disabled(store.deck?.absentSlots.isEmpty ?? true)
            .help("Agents that are gone and not pinned leave their keys. Later keys may move up.")
            Spacer()
            Picker("Keys at screen edge", selection: Binding(get: { store.railEdge }, set: { store.setRail(edge: $0) })) {
                ForEach(DeckRailEdge.allCases, id: \.self) { edge in
                    Text(edge == .off ? "Screen edge: off" : edge.label).tag(edge)
                }
            }
            .labelsHidden()
            .fixedSize()
            .help("Show the thirteen keys in a thin strip along one edge of the screen, above other windows")
            .accessibilityLabel("Keys at screen edge")
        }
        .controlSize(.regular)
        .labelStyle(.titleAndIcon)
        .fixedSize(horizontal: false, vertical: true)
        .disabled(!store.isLive)
    }

    @ViewBuilder
    private var statusPill: some View {
        if let error = store.lastError {
            WindowStatusCapsule(text: error, isError: true)
        } else if let status = store.status {
            WindowStatusCapsule(text: status)
        }
    }
}

// MARK: - Empty states

/// No pad: the notice that helps, first and hard to miss, then the same
/// silhouette, unlit but still the board — the slots and the rail need
/// no hardware.
struct DeckAbsentPad: View {
    @Bindable var store: DeckStore

    var body: some View {
        VStack(spacing: 18) {
            DeckNotice(symbol: "power",
                       title: "Turn on your \(SurfaceWords.creatorMicro) 2 or plug it in",
                       text: "It connects over USB or Bluetooth (USB wins when both are up). The first pad seen with a stable serial is offered for approval here. The slots work without it.",
                       footnote: "JR-Bar's hardware pad is the Creator Micro 2. For Stream Deck, see \(SettingsPageNames.path(SettingsPageNames.lights)).")
            PadIllustration(store: store)
                .opacity(0.72)
        }
    }
}

/// The background service is away: the board stays drawn, unlit and out of reach
/// (nothing on it could reach the daemon), under the notice that says
/// why and when it comes back.
struct DeckOfflinePad: View {
    @Bindable var store: DeckStore

    var body: some View {
        VStack(spacing: 22) {
            DeckNotice(symbol: "bolt.horizontal.circle",
                       title: "The keys are not live",
                       text: MonitorWords.waitingFor("The Creator Micro 2's keys"),
                       tint: Tone.neutral.color)
            PadIllustration(store: store)
                .opacity(0.45)
                .saturation(0)
                .allowsHitTesting(false)
                .accessibilityHidden(true)
        }
        .padding(32)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// The one thing the window needs you to know, as a card: a mark in its
/// tint, a headline, what to do, and an optional aside.
struct DeckNotice: View {
    let symbol: String
    let title: String
    let text: String
    var footnote: String? = nil
    var tint: Color = .blue

    var body: some View {
        StatusBanner(title, kind: tint == Tone.failure.color ? .failure : .information,
                     detail: ([text] + [footnote].compactMap { $0 }).joined(separator: " "))
    }
}

// MARK: - Device chip

struct DeckDeviceChip: View {
    @Bindable var store: DeckStore

    private var device: DeckDevice? { store.device }

    private var statusColor: Color {
        guard let device, device.connected else { return .secondary }
        if device.hasConflict { return Tone.failure.color }
        if !device.approved { return Tone.neutral.color }
        return Tone.done.color
    }

    private var statusWord: String {
        guard let device, device.connected else {
            // The daemon remembers a serial it has not been told to drive:
            // say so, since Enable (approval) is the step that is missing.
            return device.map { $0.approved ? "Not connected" : "Off, not yet approved" } ?? "Not connected"
        }
        if device.hasConflict { return "Conflict" }
        if !device.approved { return "Needs approval" }
        return "Connected"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 12) {
                Image(systemName: "rectangle.grid.3x2.fill")
                    .font(.system(size: 18, weight: .medium))
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .frame(width: 30, height: 30)
                    .background(Color.primary.opacity(0.06), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                VStack(alignment: .leading, spacing: 2) {
                    HStack(spacing: 8) {
                        Text(device?.displayName ?? "\(SurfaceWords.creatorMicro) 2").jrbarType(.headline)
                        if let transport = device?.transport {
                            Label(transport.label, systemImage: transport == .usb ? "cable.connector" : "wave.3.right")
                                .foregroundStyle(JRBarTokens.Ink.secondary)
                                .jrbarType(.caption).fontWeight(.medium)
                                .labelStyle(.titleAndIcon)
                                .help("Connected over \(transport.label)")
                        }
                    }
                    HStack(spacing: 6) {
                        Circle().fill(statusColor).frame(width: 7, height: 7)
                        Text(statusWord)
                        if let serial = device?.serial {
                            Text("·").foregroundStyle(JRBarTokens.Ink.decorative)
                            Text(serial).jrbarType(.caption).fontDesign(.monospaced)
                        }
                        if let firmware = device?.firmware {
                            Text("·").foregroundStyle(JRBarTokens.Ink.decorative)
                            Text(firmware)
                        }
                        if let profile = device?.profile, let layer = device?.layer {
                            Text("·").foregroundStyle(JRBarTokens.Ink.decorative)
                            Text("Layer \(layer + 1) · \(store.scopeName(store.settings.scope(forLayer: layer)))")
                                .help("The hardware layer the pad reports, and the board scope it selects (profile \(profile + 1))")
                        }
                    }
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.caption)
                }
                Spacer()
                if store.needsApproval {
                    Button("Approve") { store.approveDevice() }
                        .buttonStyle(.borderedProminent)
                        .controlSize(.small)
                        .help("Bind JR-Bar to serial \(device?.serial ?? "?"). Only this pad will ever be driven.")
                } else if device != nil {
                    // A remembered pad that is off still has a keymap on record
                    // (the backup, or the stock state), so the badge stays.
                    KeymapBadge(keymap: store.keymap)
                }
            }
            if let receipt = store.receipt {
                HStack(spacing: 6) {
                    Image(systemName: receipt.isProblem ? "exclamationmark.circle.fill" : "checkmark.circle.fill")
                        .foregroundStyle(receipt.isProblem ? Tone.failure.textColor : Tone.done.textColor)
                    Text(receipt.text)
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .lineLimit(2)
                    Spacer()
                    if let at = receipt.at {
                        Text(Date(timeIntervalSince1970: at), style: .time)
                            .foregroundStyle(JRBarTokens.Ink.tertiary)
                            .monospacedDigit()
                    }
                }
                .jrbarType(.caption)
                .accessibilityLabel("Receipt: \(receipt.text)")
            }
        }
        .windowCard(padding: 12)
    }
}

struct KeymapBadge: View {
    let keymap: DeckKeymap

    var body: some View {
        StatusBadge(keymap.label, tone: keymap.needsRecovery ? .failure : .neutral,
                    symbol: keymap.needsRecovery ? "exclamationmark.triangle.fill" : (keymap.isApplied ? "checkmark.seal.fill" : "keyboard"))
            .help(keymap.isApplied ? "The agent keymap is applied; the original keymap is backed up."
                  : keymap.needsRecovery ? "A transfer was interrupted. Choose Restore to recover the backup." : "The pad still types its stock keys.")
    }
}

// MARK: - Conflict banner

struct ConflictBanner: View {
    @Bindable var store: DeckStore

    var body: some View {
        StatusBanner(DeckDevice.conflictText, kind: .failure,
                     detail: "Close other hardware controllers, then reconnect the pad and inspect again."
                        + (store.device?.conflict.map { " " + $0 } ?? ""))
    }
}

// MARK: - The pad

/// The pad as it is: four key rows of 2, 4, 4 and 3 keys, the dial beside
/// the short top row, the joystick beside the short bottom row.
struct PadIllustration: View {
    @Bindable var store: DeckStore

    static let keySize = CGSize(width: 118, height: 84)
    static let keyGap: CGFloat = 10

    private var rows: [[DeckSlot]] {
        let slots = store.slots
        return DeckControls.rowIndices.map { $0.compactMap { slots[safe: $0] } }
    }

    var body: some View {
        let rows = rows
        let aux = store.auxControls
        VStack(spacing: Self.keyGap) {
            ForEach(Array(rows.enumerated()), id: \.offset) { row, slots in
                HStack(spacing: Self.keyGap) {
                    ForEach(slots) { slot in
                        KeyCap(store: store, slot: slot)
                    }
                    if row == 0 {
                        DialControl(store: store, inputs: aux.filter(\.isEncoder))
                            .frame(width: Self.keySize.width * 2 + Self.keyGap, height: Self.keySize.height)
                    } else if row == DeckControls.rows.count - 1 {
                        JoystickControl(store: store, sectors: aux.filter(\.isJoystick))
                            .frame(width: Self.keySize.width, height: Self.keySize.height)
                    }
                }
            }
        }
        .padding(20)
        .background(
            RoundedRectangle(cornerRadius: 30, style: .continuous)
                .fill(LinearGradient(colors: [Color.primary.opacity(0.07), Color.primary.opacity(0.03)], startPoint: .top, endPoint: .bottom))
        )
        .overlay(RoundedRectangle(cornerRadius: 30, style: .continuous).strokeBorder(Color.primary.opacity(0.08), lineWidth: 1))
        .fixedSize()
        .opacity(store.needsApproval ? 0.6 : 1)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(SurfaceWords.creatorMicro) 2 keys")
    }
}

/// One key: the slot's provider tile, label and state word on a dark cap,
/// lit from behind in the daemon's solid colour; a flash when the pad
/// reports a press. A pin badge when pinned; hover shows pin/unpin.
struct KeyCap: View {
    @Bindable var store: DeckStore
    let slot: DeckSlot
    @ViewState private var pressed = false
    @FocusState private var keyboardFocused: Bool
    @FocusState private var pinFocused: Bool

    private var color: Color { Color(nsColor: store.color(for: slot)) }
    private var lit: Bool { store.isLit(slot.index) }
    private var glow: Bool { store.glows(slot) }
    private var hovered: Bool { store.hoveredSlot == slot.index }
    private var targeted: Bool { store.dropTarget == slot.index }
    private var dim: Bool { slot.isEmpty || slot.isReserved }

    private var glowOpacity: Double {
        if lit { return 1 }
        return glow ? 0.85 : 0
    }

    var body: some View {
        ZStack {
            // The light under the cap.
            RoundedRectangle(cornerRadius: 18, style: .continuous)
                .fill(lit ? Color.white : color)
                .blur(radius: 16)
                .opacity(glowOpacity * 0.75)
                .padding(-3)
            // The cap.
            RoundedRectangle(cornerRadius: JRBarTokens.Radius.panel, style: .continuous)
                .fill(LinearGradient(colors: [Color(white: 0.16), Color(white: 0.10)], startPoint: .top, endPoint: .bottom))
            RoundedRectangle(cornerRadius: JRBarTokens.Radius.panel, style: .continuous)
                .strokeBorder(lit ? Color.white.opacity(0.9) : (targeted ? Color.accentColor : color.opacity(glowOpacity * 0.9 + 0.12)),
                              lineWidth: lit || targeted ? 2 : 1)
            content.padding(10)
            if !slot.isEmpty { pinButton }
        }
        .frame(width: PadIllustration.keySize.width, height: PadIllustration.keySize.height)
        .scaleEffect(store.reduceMotion ? 1 : (pressed ? 0.97 : (targeted ? 1.03 : 1)))
        .contentShape(RoundedRectangle(cornerRadius: JRBarTokens.Radius.panel, style: .continuous))
        .onHover { store.hoveredSlot = $0 ? slot.index : (store.hoveredSlot == slot.index ? nil : store.hoveredSlot) }
        .onTapGesture(perform: activate)
        .focusable(slot.navigable)
        .focused($keyboardFocused)
        .onKeyPress(.space) {
            guard keyboardFocused else { return .ignored }
            activate(); return .handled
        }
        .onKeyPress(.return) {
            guard keyboardFocused else { return .ignored }
            activate(); return .handled
        }
        .accessibilityAction { activate() }
        .dropDestination(for: String.self) { items, _ in
            guard let session = items.first else { return false }
            store.drop(session: session, on: slot.index)
            return true
        } isTargeted: { over in
            store.dropTarget = over ? slot.index : (store.dropTarget == slot.index ? nil : store.dropTarget)
        }
        .animation(store.reduceMotion ? nil : JRBarTokens.Motion.panelEntrance.animation, value: pressed)
        .animation(store.reduceMotion ? nil : JRBarTokens.Motion.panelEntrance.animation, value: targeted)
        .animation(store.reduceMotion ? nil : JRBarTokens.Motion.rowChange.animation, value: lit)
        .help("\(slot.title) · \(subtitle)" + (slot.pinned ? " · pinned" : ""))
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(accessibilityText)
        .accessibilityAddTraits(slot.navigable ? .isButton : [])
        // The pin button is hidden from VoiceOver with the rest of the key's
        // parts, and only drawn on hover: its action rides the key.
        .accessibilityAction(named: slot.pinned ? "Unpin" : "Pin") {
            if !slot.isEmpty { store.togglePin(index: slot.index) }
        }
    }

    private func activate() {
        guard slot.navigable else { return }
        pressed = !store.reduceMotion
        store.press(index: slot.index)
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.12) { pressed = false }
    }

    /// The key's open ask, when this key is asking: the one its second
    /// line says was answered or not.
    private var ask: CoreAsk? { store.ask(for: slot) }

    /// The second line, in the tooltip and for VoiceOver.
    private var subtitle: String { DeckStore.keySubtitle(slot, ask: ask) }

    private var accessibilityText: String {
        var parts = ["Key \(slot.index + 1)", slot.title, subtitle]
        if askAge != nil, subtitle != DeckStore.answeredSubtitle { parts.append("needs you") }
        if slot.pinned { parts.append("pinned") }
        return parts.joined(separator: ", ")
    }

    /// The key's open ask, as the ears ring it.
    private var askAge: ScreenBarAskAge? {
        DeckAskAge.make(slot: slot, asks: store.core.asks, sessions: store.core.state?.sessions ?? [],
                        document: store.document ?? SettingsDocument())
    }

    @ViewBuilder
    private var content: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack(alignment: .top) {
                if let provider = slot.provider, !provider.isEmpty {
                    ProviderTile(style: ProviderStyle.style(for: provider, document: store.document), size: 22)
                        .opacity(dim ? 0.5 : 1)
                        .overlay {
                            if let age = askAge { DeckAskAgeRing(age: age) }
                        }
                } else {
                    RoundedRectangle(cornerRadius: JRBarTokens.Radius.tile, style: .continuous)
                        .strokeBorder(Color.white.opacity(0.12), style: StrokeStyle(lineWidth: 1, dash: [3, 3]))
                        .frame(width: 22, height: 22)
                }
                Spacer()
                Text("\(slot.index + 1)")
                    .font(JRBarTokens.TypeStyle.caption.font.weight(.semibold))
                    .foregroundStyle(Color.white.opacity(0.6))
                    .padding(.trailing, (hovered || slot.pinned) && !slot.isEmpty ? 22 : 0)
            }
            Spacer(minLength: 2)
            Text(slot.title)
                .font(JRBarTokens.TypeStyle.callout.font.weight(.semibold))
                .foregroundStyle(dim ? Color.white.opacity(0.45) : Color.white.opacity(0.92))
                .lineLimit(1)
                .truncationMode(.middle)
            HStack(spacing: 5) {
                if lit {
                    Text("Pressed")
                        .foregroundStyle(.white)
                        .transition(.opacity)
                } else {
                    Circle().fill(color).frame(width: 6, height: 6).opacity(glow ? 1 : 0.35)
                    Text(DeckStore.keySubtitle(slot, ask: ask, short: true))
                        .foregroundStyle(Color.white.opacity(dim ? 0.4 : 0.7))
                }
            }
            .font(JRBarTokens.TypeStyle.caption.font.weight(.medium))
            .lineLimit(1)
        }
    }

    private var pinButton: some View {
        VStack {
            HStack {
                Spacer()
                Button {
                    store.togglePin(index: slot.index)
                } label: {
                    Image(systemName: slot.pinned ? "pin.fill" : "pin")
                        .foregroundStyle(slot.pinned ? Color.white : Color.white.opacity(0.7))
                        .jrbarType(.caption).fontWeight(.semibold)
                        .frame(width: 18, height: 18)
                        .background(Color.white.opacity(slot.pinned ? 0.18 : 0.1), in: Circle())
                }
                .buttonStyle(.plain)
                .focused($pinFocused)
                .opacity(hovered || keyboardFocused || pinFocused || slot.pinned ? 1 : 0)
                .help(slot.pinned ? "Unpin: the key can be given to another agent once this one is gone" : "Pin: keep \(slot.title) on this key, even after it finishes")
                .accessibilityLabel(slot.pinned ? "Unpin" : "Pin")
            }
            Spacer()
        }
        .padding(7)
        .animation(store.reduceMotion ? nil : JRBarTokens.Motion.panelEntrance.animation, value: hovered)
    }
}

extension DeckStore {
    /// The second line of a key tile (its tooltip, its VoiceOver label and
    /// the short form drawn on the key). A key whose ask JR-Bar already
    /// answered says "Answered", as the rail's pill does, instead of "Needs
    /// you" above nothing asked. It is the label only: the key is the same
    /// state, lit the same and counted the same.
    nonisolated static func keySubtitle(_ slot: DeckSlot, ask: CoreAsk?, short: Bool = false) -> String {
        let line = railSubtitle(slot, ask: ask)
        return line == answeredSubtitle || !short ? line : slot.shortSubtitle
    }
}

/// A key's ask, aged the way the Screen Bar's left ear ages it: the same
/// ring, filling from the ask's `opened_at` toward the loudest stage the
/// escalation tier (and the provider's own ceiling) allows — one grammar
/// for "how long has it waited" on the notch and on the pad.
enum DeckAskAge {
    static func make(slot: DeckSlot, asks: [CoreAsk], sessions: [CoreSession], document: SettingsDocument) -> ScreenBarAskAge? {
        guard let session = slot.session, let provider = slot.provider, !provider.isEmpty else { return nil }
        let ask = asks.first { $0.session == session } ?? sessions.first { $0.id == session }?.ask
        return ScreenBarAskAge.make(ask: ask, provider: provider, document: document)
    }
}

/// The ring round an asking key's provider tile, redrawn on the ear's
/// own schedule and resting once full.
struct DeckAskAgeRing: View {
    let age: ScreenBarAskAge

    var body: some View {
        TimelineView(ScreenBarAskAgeSchedule(age: age)) { context in
            ZStack {
                Circle().stroke(Tone.neutral.color.opacity(0.22), lineWidth: 2)
                Circle()
                    .trim(from: 0, to: age.fraction(at: context.date))
                    .stroke(Tone.neutral.color, style: StrokeStyle(lineWidth: 2, lineCap: .round))
                    .rotationEffect(.degrees(-90))
            }
        }
        .frame(width: 32, height: 32)
        .allowsHitTesting(false)
        .accessibilityHidden(true)
    }
}

/// The dial: a knob with its three inputs (turn right, turn left, press)
/// named by what they do. Clicking one opens its menu. Flashes on
/// `deck_input`.
struct DialControl: View {
    @Bindable var store: DeckStore
    let inputs: [DeckAuxControl]

    private var lit: Bool { inputs.contains { store.isLit($0.index) } }

    /// The knob face and the card behind it, split out of `body` so the
    /// type checker reads each gradient and ternary on its own.
    private var knobFill: LinearGradient {
        LinearGradient(colors: [Color(white: 0.22), Color(white: 0.12)], startPoint: .top, endPoint: .bottom)
    }

    private var cardFill: LinearGradient {
        LinearGradient(colors: [Color(white: 0.14), Color(white: 0.09)], startPoint: .top, endPoint: .bottom)
    }

    private var ringColor: Color { lit ? Color.white.opacity(0.9) : Color.white.opacity(0.12) }
    private var ringWidth: CGFloat { lit ? 2 : 1 }
    private var pointerColor: Color { Color.white.opacity(lit ? 0.9 : 0.35) }
    private var glowColor: Color { lit ? Color.white.opacity(0.5) : Color.clear }

    private func inputInk(_ input: DeckAuxControl) -> Color {
        if store.isLit(input.index) { return Color.white }
        let resting: Double = input.mapping == nil ? 0.55 : 0.65
        return Color.white.opacity(resting)
    }

    var body: some View {
        HStack(spacing: 12) {
            ZStack {
                Circle().fill(knobFill)
                Circle().strokeBorder(ringColor, lineWidth: ringWidth)
                Capsule()
                    .fill(pointerColor)
                    .frame(width: 3, height: 14)
                    .offset(y: -20)
            }
            .frame(width: 62, height: 62)
            .shadow(color: glowColor, radius: 8)
            .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 3) {
                Text("Dial").font(JRBarTokens.TypeStyle.caption.font.weight(.semibold)).foregroundStyle(Color.white.opacity(0.85))
                ForEach(inputs) { input in
                    AuxActionMenu(store: store, control: input) {
                        HStack(spacing: 4) {
                            Image(systemName: dialSymbol(input))
                                .font(JRBarTokens.TypeStyle.caption.font.weight(.bold))
                                .frame(width: 10)
                            Text(input.mappingLabel ?? "Not set")
                                .lineLimit(1)
                        }
                        .font(JRBarTokens.TypeStyle.caption.font.weight(.medium))
                        .foregroundStyle(inputInk(input))
                    }
                }
            }
            Spacer(minLength: 0)
        }
        .padding(.horizontal, 12)
        .frame(maxHeight: .infinity)
        .background(RoundedRectangle(cornerRadius: JRBarTokens.Radius.panel, style: .continuous).fill(cardFill))
        .overlay(RoundedRectangle(cornerRadius: JRBarTokens.Radius.panel, style: .continuous).strokeBorder(Color.white.opacity(0.08), lineWidth: 1))
        .animation(store.reduceMotion ? nil : JRBarTokens.Motion.rowChange.animation, value: lit)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Dial")
    }

    private func dialSymbol(_ input: DeckAuxControl) -> String {
        switch input.index - DeckControls.encoderIndices.lowerBound {
        case 0: return "arrow.clockwise"
        case 1: return "arrow.counterclockwise"
        default: return "circle.fill"
        }
    }
}

/// The joystick: a stick under its four numbered parts, which light on
/// `deck_input`. The numbers do not say which way each part faces. Clicking
/// one opens its menu.
struct JoystickControl: View {
    @Bindable var store: DeckStore
    let sectors: [DeckAuxControl]

    private var lit: Bool { sectors.contains { store.isLit($0.index) } }

    private func partInk(_ control: DeckAuxControl) -> Color {
        if store.isLit(control.index) { return Color.white }
        let resting: Double = control.mapping == nil ? 0.55 : 0.75
        return Color.white.opacity(resting)
    }

    var body: some View {
        ZStack {
            RoundedRectangle(cornerRadius: JRBarTokens.Radius.panel, style: .continuous)
                .fill(LinearGradient(colors: [Color(white: 0.14), Color(white: 0.09)], startPoint: .top, endPoint: .bottom))
            RoundedRectangle(cornerRadius: JRBarTokens.Radius.panel, style: .continuous).strokeBorder(Color.white.opacity(0.08), lineWidth: 1)
            HStack(spacing: 2) {
                ForEach(Array(sectors.enumerated()), id: \.element.id) { offset, control in
                    AuxActionMenu(store: store, control: control) {
                        Text("\(offset + 1)")
                            .foregroundStyle(partInk(control))
                            .jrbarType(.caption).fontWeight(.bold)
                            .frame(width: 24, height: 20)
                            .contentShape(Rectangle())
                    }
                }
            }
            .frame(maxHeight: .infinity, alignment: .top)
            .padding(.top, 3)
            Circle()
                .fill(LinearGradient(colors: [Color(white: 0.26), Color(white: 0.14)], startPoint: .top, endPoint: .bottom))
                .overlay(Circle().strokeBorder(lit ? Color.white.opacity(0.9) : Color.white.opacity(0.14), lineWidth: lit ? 2 : 1))
                .frame(width: 34, height: 34)
                .shadow(color: lit ? .white.opacity(0.5) : .black.opacity(0.4), radius: lit ? 8 : 3, y: 2)
                .offset(y: 3)
                .accessibilityHidden(true)
            Text("Joystick")
                .foregroundStyle(Color.white.opacity(0.6))
                .jrbarType(.caption).fontWeight(.semibold)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .bottomLeading)
                .padding(8)
                .allowsHitTesting(false)
                .accessibilityHidden(true)
        }
        .animation(store.reduceMotion ? nil : JRBarTokens.Motion.rowChange.animation, value: lit)
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Joystick")
    }
}

// MARK: - Bank pager

struct BankPager: View {
    @Bindable var store: DeckStore

    var body: some View {
        let banks = store.banks
        HStack(spacing: 14) {
            Button { store.bank(delta: -1) } label: {
                Image(systemName: "chevron.left").font(JRBarTokens.TypeStyle.caption.font.weight(.semibold))
            }
            .buttonStyle(.plain)
            .foregroundStyle(banks.hasMultiple ? JRBarTokens.Ink.secondary : Color.secondary.opacity(0.3))
            .disabled(!banks.hasMultiple)
            .keyboardShortcut(.leftArrow, modifiers: [])
            .help("Previous bank (wraps)")
            .accessibilityLabel("Previous bank")
            HStack(spacing: 7) {
                ForEach(0..<min(DeckBanks.maximumCount, max(0, banks.count)), id: \.self) { index in
                    Circle()
                        .fill(index == banks.index ? Color.primary.opacity(0.8) : Color.primary.opacity(0.2))
                        .frame(width: index == banks.index ? 7 : 6, height: index == banks.index ? 7 : 6)
                }
            }
            .animation(store.reduceMotion ? nil : JRBarTokens.Motion.panelEntrance.animation, value: banks.index)
            Button { store.bank(delta: 1) } label: {
                Image(systemName: "chevron.right").font(JRBarTokens.TypeStyle.caption.font.weight(.semibold))
            }
            .buttonStyle(.plain)
            .foregroundStyle(banks.hasMultiple ? JRBarTokens.Ink.secondary : Color.secondary.opacity(0.3))
            .disabled(!banks.hasMultiple)
            .keyboardShortcut(.rightArrow, modifiers: [])
            .help("Next bank (wraps)")
            .accessibilityLabel("Next bank")
            Text(banks.title)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption)
                .contentTransition(.numericText())
            if !store.scopes.isEmpty {
                Button { store.cycleScope(delta: -1) } label: {
                    Image(systemName: "chevron.left").font(JRBarTokens.TypeStyle.caption.font.weight(.semibold))
                }
                .buttonStyle(.plain)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .help("Previous board scope (wraps)")
                .accessibilityLabel("Previous board scope")
            }
            Text("Board: \(store.scopeName(store.scope))")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption).fontWeight(.medium)
                .padding(.horizontal, 8)
                .padding(.vertical, 3)
                .background(Color.primary.opacity(0.06), in: Capsule())
                .help("The provider scope the board shows: a hardware layer or a scope key selects it")
            if !store.scopes.isEmpty {
                Button { store.cycleScope(delta: 1) } label: {
                    Image(systemName: "chevron.right").font(JRBarTokens.TypeStyle.caption.font.weight(.semibold))
                }
                .buttonStyle(.plain)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .help("Next board scope (wraps)")
                .accessibilityLabel("Next board scope")
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("\(banks.title), board scope \(store.scopeName(store.scope))")
    }
}

/// What one dial or joystick input does. The picture's menus and the list
/// below it offer the same choices. "Not set" leaves the input to light up
/// and nothing more.
struct AuxActionPicker: View {
    @Bindable var store: DeckStore
    let control: DeckAuxControl

    private static let actions: [String] = [
        "next_bank", "previous_bank", "next_scope", "previous_scope",
        "reveal_current_ask", "open_control_center", "open_usage", "open_agent_browser",
    ]

    var body: some View {
        Picker(control.label, selection: Binding(
            get: { control.mapping ?? "" },
            set: { store.setAuxBinding(index: control.index, action: $0.isEmpty ? nil : $0) })) {
            Text("Not set").tag("")
            ForEach(Self.actions, id: \.self) { action in
                Text(DeckControls.actionLabel(action)).tag(action)
            }
        }
        .labelsHidden()
    }
}

/// A part of the pad's picture that opens the menu for what it does.
struct AuxActionMenu<Part: View>: View {
    @Bindable var store: DeckStore
    let control: DeckAuxControl
    @ViewBuilder let part: Part

    var body: some View {
        let action = control.mappingLabel ?? "Not set"
        Menu {
            AuxActionPicker(store: store, control: control).pickerStyle(.inline)
        } label: {
            part
        }
        .menuStyle(.button)
        .buttonStyle(.plain)
        .menuIndicator(.hidden)
        .fixedSize()
        .disabled(!store.isLive)
        .help("\(control.label): \(action). Click to change it.")
        .accessibilityLabel(control.label)
        .accessibilityValue(action)
    }
}

/// What each dial and joystick input does, editable in place.
struct AuxBindingsEditor: View {
    @Bindable var store: DeckStore

    var body: some View {
        let dial = store.auxControls.filter(\.isEncoder)
        let joystick = store.auxControls.filter(\.isJoystick)
        Grid(alignment: .leading, horizontalSpacing: 16, verticalSpacing: 5) {
            ForEach(0..<4, id: \.self) { row in
                GridRow {
                    cell(dial[safe: row])
                    cell(joystick[safe: row])
                }
            }
            if store.settings.analogEnabled {
                ForEach(0..<2, id: \.self) { row in
                    GridRow {
                        cell(store.analogControls[safe: row])
                        cell(store.analogControls[safe: row + 2])
                    }
                }
            }
        }
        .padding(.top, 10)
        .disabled(!store.isLive)
    }

    @ViewBuilder
    private func cell(_ control: DeckAuxControl?) -> some View {
        if let control {
            HStack(spacing: 8) {
                Text(control.label)
                    .frame(width: 110, alignment: .leading)
                    .accessibilityHidden(true)
                AuxActionPicker(store: store, control: control).fixedSize()
            }
            .foregroundStyle(JRBarTokens.Ink.secondary)
            .jrbarType(.caption)
        } else {
            Color.clear.gridCellUnsizedAxes([.horizontal, .vertical])
        }
    }
}

// MARK: - Session sidebar

struct SessionSidebar: View {
    @Bindable var store: DeckStore

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            WindowSectionTitle(title: "Sessions", symbol: "person.2") {
                Text("\(store.sessionRows.count)")
            }
            .padding(.horizontal, 16)
            .padding(.top, 18)
            .padding(.bottom, 8)
            if store.sessionRows.isEmpty {
                WindowEmptyState(symbol: "moon.stars", title: "No agents right now",
                                 text: "Sessions appear here as they start; drag one onto a key to pin it.")
            } else {
                SnapshotScrollView {
                    VStack(spacing: 2) {
                        ForEach(store.sessionRows) { session in
                            SessionDragRow(store: store, session: session)
                        }
                    }
                    .padding(.horizontal, 8)
                }
                Spacer(minLength: 0)
            }
            Divider()
            Label("Drag a session onto its key to pin it there. Pins follow the session, not the key.", systemImage: "hand.draw")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption)
                .padding(.horizontal, 16)
                .padding(.vertical, 10)
        }
        .background(Color.primary.opacity(0.02))
    }
}

struct SessionDragRow: View {
    @Bindable var store: DeckStore
    let session: CoreSession
    @ViewState private var hovered = false

    private var style: ProviderStyle { ProviderStyle.style(for: session.provider, document: store.document) }
    private var activity: SessionActivity { SessionActivity.reduce(session) }
    private var boundKey: Int? { store.slotIndex(bound: session.id) }
    private var pinned: Bool { boundKey.flatMap { store.deck?.slot(at: $0)?.pinned } ?? false }

    var body: some View {
        HStack(spacing: 10) {
            ProviderTile(style: style, size: 22)
            VStack(alignment: .leading, spacing: 1) {
                Text(session.displayLabel)
                    .font(.system(size: 12.5, weight: .medium))
                    .lineLimit(1)
                    .truncationMode(.tail)
                Text(activity.word)
                    // Not .secondary: a broken session read exactly like an
                    // idle one here, and a waiting one like both.
                    .foregroundStyle(activity.wordTextColor)
                    .jrbarType(.caption)
            }
            Spacer()
            if pinned {
                Image(systemName: "pin.fill").foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption)
            }
            if let key = boundKey {
                Text("\(key + 1)")
                    .font(JRBarTokens.TypeStyle.caption.font.weight(.semibold))
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .frame(width: 18, height: 18)
                    .background(Color.primary.opacity(0.08), in: RoundedRectangle(cornerRadius: 5, style: .continuous))
                    .help("On key \(key + 1) of this bank")
            } else {
                Text("other bank")
                    .foregroundStyle(JRBarTokens.Ink.tertiary)
                    .jrbarType(.caption)
            }
            Image(systemName: "line.3.horizontal")
                .font(JRBarTokens.TypeStyle.caption.font.weight(.semibold))
                .foregroundStyle(JRBarTokens.Ink.decorative)
                .opacity(hovered ? 1 : 0.35)
        }
        .padding(.horizontal, 8)
        .padding(.vertical, 6)
        .background(hovered ? Color.primary.opacity(0.05) : .clear, in: RoundedRectangle(cornerRadius: 8, style: .continuous))
        .contentShape(Rectangle())
        .onHover { hovered = $0 }
        .onTapGesture { Task { await store.openSession(session.id) } }
        .draggable(session.id) {
            HStack(spacing: 8) {
                ProviderTile(style: style, size: 20)
                Text(session.displayLabel).font(JRBarTokens.TypeStyle.callout.font.weight(.medium))
            }
            .padding(.horizontal, 10)
            .padding(.vertical, 6)
            .background(.regularMaterial, in: Capsule())
        }
        .contextMenu {
            if let key = boundKey {
                Button(pinned ? "Unpin key \(key + 1)" : "Pin to key \(key + 1)") { store.togglePin(index: key) }
                Button("Reveal (key \(key + 1))") { store.press(index: key) }
            } else {
                Text("On another bank")
            }
            Button("Open session") { Task { await store.openSession(session.id) } }
        }
        .accessibilityLabel("\(session.displayLabel), \(activity.word)\(boundKey.map { ", key \($0 + 1)" } ?? "")")
    }
}

// MARK: - Sheets

/// Apply keymap…: the Python selection alert and its review alert on one
/// sheet. Every hardware layer on the profile is claimed; each is named
/// for the provider scope it selects.
struct ApplyKeymapSheet: View {
    @Bindable var store: DeckStore

    private var layers: [DeckKeymapLayer] {
        store.keymap.layers.isEmpty ? [store.applyLayer ?? DeckKeymapLayer(profile: 0, layer: 0)] : store.keymap.layers
    }

    private var targets: [DeckKeymapLayer] { store.applyTargets }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                Image(systemName: "keyboard.badge.ellipsis")
                    .font(.system(size: 30))
                    .foregroundStyle(Color.accentColor)
                VStack(alignment: .leading, spacing: 2) {
                    Text("Choose the JR-Bar device layers").jrbarType(.title3).fontWeight(.semibold)
                    Text("Close Input and other device controllers before continuing. Every layer below is claimed and named for the scope it selects; macro definitions and other profiles are preserved. Review the exact changes below.")
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            ForEach(targets) { row in
                LabeledContent("Layer \(row.layer + 1)") {
                    Picker("", selection: Binding(
                        get: { store.applyScope(for: row) },
                        set: { store.setApplyScope($0, for: row) })) {
                        Text("Automatic: all sessions").tag("automatic")
                        ForEach(store.providerScopes, id: \.self) { scope in
                            Text(store.scopeName(scope)).tag(scope)
                        }
                    }
                    .labelsHidden()
                    .accessibilityLabel("Layer \(row.layer + 1) applies to")
                    .fixedSize()
                    .disabled(store.sheetBusy)
                }
                .jrbarType(.callout)
            }
            if Set(layers.map(\.profile)).count > 1 {
                Picker("Profile to configure", selection: Binding(
                    get: { store.applyLayer?.profile ?? targets.first?.profile ?? 0 },
                    set: { profile in
                        if let first = layers.first(where: { $0.profile == profile }) {
                            store.applyLayer = first
                            store.loadPlan()
                        }
                    })) {
                    ForEach(Array(Set(layers.map(\.profile))).sorted(), id: \.self) { profile in
                        Text("Profile \(profile + 1)").tag(profile)
                    }
                }
                .accessibilityLabel("Profile to configure")
                .disabled(store.sheetBusy)
            }
            Toggle("Also configure supported dial and joystick mappings", isOn: Binding(
                get: { store.applyAuxiliary },
                set: { store.applyAuxiliary = $0; store.loadPlan() }))
            .disabled(store.sheetBusy)
            Divider()
            Text("Review \(SurfaceWords.creatorMicro) 2 key changes").jrbarType(.headline)
            Group {
                if let plan = store.plan {
                    ScrollView {
                        Text(plan.preview)
                            .jrbarType(.callout).fontDesign(.monospaced)
                            .textSelection(.enabled)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(10)
                    }
                    .background(Color.primary.opacity(0.04), in: RoundedRectangle(cornerRadius: 8, style: .continuous))
                } else if let error = store.planError {
                    HStack(spacing: 10) {
                        Label(error, systemImage: "exclamationmark.triangle.fill")
                            .foregroundStyle(Tone.neutral.textColor)
                        Button("Retry") { store.loadPlan() }
                            .controlSize(.small)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                } else {
                    HStack(spacing: 8) {
                        DelayedWait()
                        Text("Reading the pad's keymap…").foregroundStyle(JRBarTokens.Ink.secondary)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(10)
                }
            }
            .frame(height: 220)
            HStack {
                if let plan = store.plan {
                    Text(plan.isNoop ? "Nothing to write." : (plan.changes.count == 1 ? "1 change" : "\(plan.changes.count) changes"))
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.caption)
                }
                Spacer()
                Button("Cancel") { store.closeSheet() }
                    .keyboardShortcut(.cancelAction)
                    .disabled(store.sheetBusy)
                Button {
                    store.confirmSheet()
                } label: {
                    if store.sheetBusy {
                        DelayedWait { Text("Apply keymap") }.frame(minWidth: 100)
                    } else {
                        Text("Apply keymap").frame(minWidth: 100)
                    }
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(!store.canApplyKeymap)
            }
        }
        .padding(22)
        .frame(width: 560)
        .interactiveDismissDisabled(store.sheetBusy)
    }
}

/// Restore original…: the Python confirmation, word for word.
struct RestoreKeymapSheet: View {
    @Bindable var store: DeckStore

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                Image(systemName: "arrow.uturn.backward.circle.fill")
                    .font(.system(size: 30))
                    .foregroundStyle(store.keymap.needsRecovery ? Tone.failure.textColor : JRBarTokens.Ink.secondary)
                VStack(alignment: .leading, spacing: 4) {
                    Text("Restore the \(SurfaceWords.creatorMicro) 2 keymap?").jrbarType(.title3).fontWeight(.semibold)
                    Text("Close Input and other device controllers first. JR-Bar restores the first private backup only from a recognized applied keymap or a verifiable interrupted JR-Bar transfer. Later unrelated edits are not overwritten.")
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if store.keymap.needsRecovery {
                Label(DeckReceiptMessages.message(for: "recovery_required"), systemImage: "exclamationmark.triangle.fill")
                    .foregroundStyle(Tone.neutral.textColor)
                    .jrbarType(.callout)
            }
            if store.keymap.generation != nil {
                Text("The pad reconnected since this transfer. Start over; nothing resumes on its own.")
                    .foregroundStyle(JRBarTokens.Ink.tertiary)
                    .jrbarType(.caption)
            }
            HStack {
                Spacer()
                Button("Cancel") { store.closeSheet() }
                    .keyboardShortcut(.cancelAction)
                    .disabled(store.sheetBusy)
                Button {
                    store.confirmSheet()
                } label: {
                    if store.sheetBusy {
                        DelayedWait { Text("Restore keymap") }.frame(minWidth: 110)
                    } else {
                        Text("Restore keymap").frame(minWidth: 110)
                    }
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(store.sheetBusy || !store.isLive || !store.canWriteDevice)
            }
        }
        .padding(22)
        .frame(width: 500)
        .interactiveDismissDisabled(store.sheetBusy)
    }
}

/// Remove finished agents…: what goes, and what that does to the keys.
struct ClearAbsentSheet: View {
    @Bindable var store: DeckStore

    private var absent: [DeckSlot] { store.deck?.absentSlots ?? [] }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 12) {
                Image(systemName: "rectangle.grid.3x2.fill")
                    .font(.system(size: 30))
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                VStack(alignment: .leading, spacing: 4) {
                    Text("Remove finished agents from the keys?").jrbarType(.title3).fontWeight(.semibold)
                    Text("Agents that are gone and not pinned lose their keys. Later keys may move up, and a key press still waiting is refused.")
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.callout)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
            if !absent.isEmpty {
                Text(absent.map { "\($0.index + 1) \($0.title)" }.joined(separator: " · "))
                    .foregroundStyle(JRBarTokens.Ink.tertiary)
                    .jrbarType(.caption)
                    .lineLimit(3)
            }
            HStack {
                Spacer()
                Button("Cancel") { store.closeSheet() }
                    .keyboardShortcut(.cancelAction)
                    .disabled(store.sheetBusy)
                Button {
                    store.confirmSheet()
                } label: {
                    if store.sheetBusy {
                        DelayedWait { Text("Remove") }.frame(minWidth: 130)
                    } else {
                        Text("Remove").frame(minWidth: 130)
                    }
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(store.sheetBusy)
            }
        }
        .padding(22)
        .frame(width: 480)
        .interactiveDismissDisabled(store.sheetBusy)
    }
}
