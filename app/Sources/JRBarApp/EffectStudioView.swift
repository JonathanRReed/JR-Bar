import AppKit
import JRBarCore
import JRBarUI
import SwiftUI

/// Studio's light controls and the existing effect editor share one window.
struct EffectStudioView: View {
    @Bindable var store: EffectStudioStore

    private var notice: String? {
        store.lastError ?? store.lightsStudio.settings.lastError ?? store.status ?? store.lightsStudio.settings.status
    }

    var body: some View {
        StudioWorkspace(store: store)
        .frame(minWidth: 960)
        .background(JRBarTokens.Ink.window)
        .environment(\.ledPreviewsHeld, store.covered)
        .toolbar { if store.mode == .effects { effectsToolbar } }
        .overlay(alignment: .bottom) {
            if let text = notice {
                WindowStatusCapsule(text: text, isError: store.lastError != nil || store.lightsStudio.settings.lastError != nil)
            }
        }
        .animation(JRBarTokens.Motion.panelEntrance.animation(reduceMotion: store.reduceMotion), value: notice == nil)
        .sheet(isPresented: WindowPresenter.presentation($store.assigning)) {
            AssignSheet(store: store)
        }
        .alert("Play it on your lights?", isPresented: WindowPresenter.presentation($store.askingConsent)) {
            Button("Play") { store.grantConsent(and: store.selected) }
            Button("Cancel", role: .cancel) {
                store.askingConsent = false
                store.pendingHardwarePlay = nil
            }
        } message: {
            Text("It plays on your SidePulse for a few seconds, then your own light comes back. Some effects blink, never faster than twice a second. You will not be asked again.")
        }
        .alert("Save as my own effect", isPresented: WindowPresenter.presentation(Binding(
            get: { store.savingEffect != nil },
            set: { if !$0 { store.savingEffect = nil } }
        ))) {
            TextField("Name", text: $store.saveName)
            Button("Save") {
                if let effect = store.savingEffect { store.saveAsEffect(effect, name: store.saveName) }
                store.savingEffect = nil
            }
            .disabled(store.saveName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            Button("Cancel", role: .cancel) { store.savingEffect = nil }
        } message: {
            Text("Keeps \(store.savingEffect?.label ?? "this effect") the way you set it, under a name of your own. The original stays as it was.")
        }
        .alert("Pack already installed", isPresented: WindowPresenter.presentation(Binding(
            get: { store.packConflict != nil },
            set: { if !$0 { store.packConflict = nil } }
        ))) {
            Button("Update pack") { store.updatePack() }
            Button("Keep installed copy", role: .cancel) { store.packConflict = nil }
        } message: {
            Text("A pack with this id is already installed. Update replaces the installed copy with \(store.packConflict?.name ?? "the file").")
        }
    }

    @ViewBuilder
    var effectsRoom: some View {
        Group {
            if !store.isLive {
                WindowEmptyState(symbol: "bolt.horizontal.circle", title: "No effects to show",
                                 text: MonitorWords.waitingFor("Effects, packs and assignments"),
                                 tint: Tone.neutral.color)
            } else if store.catalog == nil, let error = store.loadError, !store.loading {
                WindowEmptyState(symbol: "exclamationmark.triangle", title: "Could not load effects",
                                 text: error.replacingOccurrences(of: "Could not load effects: ", with: ""),
                                 tint: Tone.neutral.color, actionTitle: "Try again", action: { _ = store.reload() })
            } else if store.catalog == nil {
                VStack(spacing: 12) {
                    ProgressView().controlSize(.regular)
                    Text("Loading effects…").font(JRBarTokens.TypeStyle.headline.font).foregroundStyle(JRBarTokens.Ink.secondary)
                }
                .delayedReveal()
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                VStack(spacing: 0) {
                    StudioAgentHeader(store: store)
                    Divider()
                    HStack(spacing: 0) {
                        EffectLibraryPane(store: store).frame(minWidth: 380, maxWidth: .infinity, maxHeight: .infinity)
                        Divider()
                        EffectInspectorPane(store: store).frame(width: 388).frame(maxHeight: .infinity)
                    }
                }
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
    }

    /// Import, export and refresh belong to the effect library alone.
    @ToolbarContentBuilder
    private var effectsToolbar: some ToolbarContent {
        ToolbarItem(placement: .automatic) {
            Menu {
                Button("Import effects…") { store.importPack() }
                Divider()
                if let effect = store.selected {
                    Button("Export “\(effect.label)”…") { store.exportPack(ids: [effect.id], suggestedName: effect.label) }
                    if let pack = effect.pack, let entry = store.catalog?.pack(pack) {
                        Button("Export “\(entry.name)” (\(entry.effectIDs.count))…") { store.exportPack(ids: entry.effectIDs, suggestedName: entry.name) }
                        Button("Remove “\(entry.name)”…") { store.removePack(entry) }
                    }
                }
                Button("Export every agent light…") {
                    let ids = store.catalog?.effects.filter(\.isAgentLight).map(\.id) ?? []
                    store.exportPack(ids: ids, suggestedName: "Agent lights")
                }
            } label: {
                Label("Import and export", systemImage: "square.and.arrow.up.on.square")
            }
            .help("Share effects as a file, or add someone else's")
            .disabled(!store.isLive)
        }
        ToolbarItem(placement: .primaryAction) {
            Button { _ = store.reload() } label: {
                if store.loading {
                    DelayedWait { Label("Refresh", systemImage: "arrow.clockwise") }
                } else {
                    Label("Refresh", systemImage: "arrow.clockwise")
                }
            }
            .help("Read the effects again (⌘R)")
            .keyboardShortcut("r", modifiers: .command)
            .disabled(!store.isLive || store.loading)
        }
    }
}

// MARK: - Library

struct EffectLibraryPane: View {
    @Bindable var store: EffectStudioStore

    var body: some View {
        VStack(spacing: 0) {
            WindowSearchField(prompt: "Search effects", text: $store.search) {
                Menu {
                    Picker("Show", selection: $store.filter) {
                        ForEach(EffectStudioStore.LibraryFilter.allCases) { Text($0.label).tag($0) }
                    }
                } label: {
                    Image(systemName: "line.3.horizontal.decrease.circle")
                        .symbolVariant(store.filter == .all ? .none : .fill)
                        .foregroundStyle(store.filter == .all ? AnyShapeStyle(JRBarTokens.Ink.secondary) : AnyShapeStyle(.tint))
                }
                .menuStyle(.borderlessButton)
                .menuIndicator(.hidden)
                .fixedSize()
                .help("Filter the library")
                .accessibilityLabel("Filter: \(store.filter.label)")
            }
            .padding(10)
            Divider()
            if store.groups.isEmpty { emptyState } else { gallery }
        }
        .background(Color(nsColor: .controlBackgroundColor).opacity(0.5))
    }

    @ViewState private var width: CGFloat = 0
    @FocusState private var focused: Bool

    private var gallery: some View {
        ScrollViewReader { proxy in
            SnapshotScrollView {
                VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
                    ForEach(store.groups, id: \.title) { group in
                        VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
                            Text(group.title).jrbarType(.section).accessibilityAddTraits(.isHeader)
                            cards(group.effects)
                        }
                    }
                }
                .padding(JRBarTokens.Space.lg)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
            .focusable()
            .focused($focused)
            .focusEffectDisabled()
            .onMoveCommand { move in
                let rows = EffectGallery.rows(store.groups.map { $0.effects.map(\.id) }, columns: EffectGallery.columns(width: width))
                guard let id = EffectGallery.step(move, from: store.selected?.id, in: rows) else { return }
                pick(id)
                proxy.scrollTo(id)
            }
            .onKeyPress(.return) {
                guard let effect = store.selected, store.canUse(effect) else { return .ignored }
                store.use(effect)
                return .handled
            }
            // The light the agent has can sit below the fold. A new page
            // drops a scroll that comes before its cards.
            .task(id: store.agent) {
                try? await Task.sleep(for: .milliseconds(50))
                if let id = store.selected?.id { proxy.scrollTo(id, anchor: .center) }
            }
        }
    }

    private func cards(_ effects: [EffectDefinition]) -> some View {
        LazyVGrid(columns: [GridItem(.adaptive(minimum: EffectGallery.cardWidth), spacing: EffectGallery.spacing)],
                  spacing: EffectGallery.spacing) {
            ForEach(effects) { effect in
                EffectCard(effect: effect, store: store, uses: store.usage(of: effect),
                           selected: store.selected?.id == effect.id, focused: focused) { pick(effect.id) }
                    .id(effect.id)
            }
        }
    }

    private func pick(_ id: String) {
        store.selectedID = id
        store.drawSelected()
        focused = true
    }

    /// Which "nothing to show" applies: an empty catalog, a filter with
    /// no hits, or a search with no matches.
    @ViewBuilder
    private var emptyState: some View {
        if store.catalog?.effects.isEmpty ?? true {
            WindowEmptyState(symbol: "sparkles", title: "No effects installed",
                             text: "The registry is empty. Import a pack from the toolbar to add some.")
        } else {
            VStack(spacing: 6) {
                WindowEmptyState(symbol: "magnifyingglass", title: store.search.isEmpty ? "Nothing in this filter" : "Nothing matches",
                                 text: store.search.isEmpty ? "No effect is in this part of the library." : "No effect's name or meaning fits the search.")
                    .frame(maxHeight: 240)
                if !store.search.isEmpty {
                    Button("Clear search") { store.search = "" }.buttonStyle(.link).jrbarType(.caption)
                }
                if store.filter != .all {
                    Button("Show all effects") { store.filter = .all }.buttonStyle(.link).jrbarType(.caption)
                }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}

/// Where the arrow keys go in the gallery.
enum EffectGallery {
    static let cardWidth: CGFloat = 148
    static let spacing: CGFloat = JRBarTokens.Space.sm

    /// How many cards the grid fits across a page this wide.
    static func columns(width: CGFloat) -> Int {
        let room = width - 2 * JRBarTokens.Space.lg
        return max(1, Int((room + spacing) / (cardWidth + spacing)))
    }

    /// The cards as they sit: each group starts a new row.
    static func rows(_ groups: [[String]], columns: Int) -> [[String]] {
        groups.flatMap { ids in
            stride(from: 0, to: ids.count, by: columns).map { Array(ids[$0..<min($0 + columns, ids.count)]) }
        }
    }

    /// The card one step away; nil at an edge. Left and right run on into
    /// the row before and after, and a shorter row gives its last card.
    static func step(_ move: MoveCommandDirection, from id: String?, in rows: [[String]]) -> String? {
        guard let row = rows.firstIndex(where: { id.map($0.contains) ?? false }), let id,
              let column = rows[row].firstIndex(of: id) else { return rows.first?.first }
        let flat = rows.flatMap { $0 }
        let place = rows[..<row].reduce(0) { $0 + $1.count } + column
        switch move {
        case .left: return place > 0 ? flat[place - 1] : nil
        case .right: return place + 1 < flat.count ? flat[place + 1] : nil
        case .up: return row > 0 ? rows[row - 1][min(column, rows[row - 1].count - 1)] : nil
        case .down: return row + 1 < rows.count ? rows[row + 1][min(column, rows[row + 1].count - 1)] : nil
        @unknown default: return nil
        }
    }
}

/// One effect, playing in the agent's colour. A click shows it large
/// beside the gallery; a double click gives it to the agent.
struct EffectCard: View {
    let effect: EffectDefinition
    @Bindable var store: EffectStudioStore
    let uses: [EffectAssignment]
    let selected: Bool
    let focused: Bool
    let select: () -> Void

    /// The effect in the agent's colour, once the daemon has drawn it.
    @ViewState private var program: String?

    private var current: Bool { effect.isAgentLight && store.motion(of: store.lightAgent) == effect.id }

    var body: some View {
        let agent = store.name(ofAgent: store.lightAgent)
        let shape = RoundedRectangle(cornerRadius: JRBarTokens.Radius.group, style: .continuous)
        Button(action: select) {
            VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
                LEDStripPreview(program: program ?? "off", ledCount: 8, style: .band, dotSize: 9, showsBackground: false)
                    .frame(maxWidth: .infinity)
                    .padding(.horizontal, JRBarTokens.Space.sm)
                    .padding(.vertical, JRBarTokens.Space.md)
                    .background(LEDStage(cornerRadius: JRBarTokens.Radius.tile))
                HStack(spacing: JRBarTokens.Space.xs) {
                    Text(effect.label).fontWeight(selected ? .semibold : .regular).lineLimit(1)
                    Spacer(minLength: 0)
                    if current { Image(systemName: "checkmark.circle.fill").foregroundStyle(.tint) }
                }
                .padding(.horizontal, JRBarTokens.Space.xs)
            }
            .padding(JRBarTokens.Space.sm)
            .background(selected ? JRBarTokens.Ink.accentSoft : JRBarTokens.Ink.content, in: shape)
            .overlay(shape.strokeBorder(selected ? AnyShapeStyle(.tint) : AnyShapeStyle(JRBarTokens.Ink.separator),
                                        lineWidth: selected && focused ? 2 : 1))
            .contentShape(shape)
        }
        .buttonStyle(.plain)
        .simultaneousGesture(TapGesture(count: 2).onEnded { store.use(effect) })
        .help(current ? "\(agent) has this light. \(effect.description)" : effect.description)
        .task(id: store.rowKey(for: effect)) {
            if let drawn = await store.rowProgram(for: effect) { program = drawn }
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("\(effect.label)\(effect.pack.map { ", pack \($0)" } ?? ""), \(effect.summary)\(current ? " \(agent) has it." : "")")
        .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
        .accessibilityAction { select() }
        .accessibilityAction(named: "Use for \(agent)") { store.use(effect) }
        .contextMenu {
            if effect.isAgentLight {
                Button("Use for \(agent)") { store.use(effect) }.disabled(!store.canUse(effect))
            }
            Button("Use it somewhere else…") { store.beginAssigning(effect) }
            // The consent alert replays `store.selected`; select first so
            // it previews this row's effect, not whatever is selected.
            Button("Play on my lights") {
                store.selectedID = effect.id
                store.previewOnHardware(effect)
            }
            .disabled(!store.hasHardware)
            Divider()
            if EffectStudioYours.canSave(effect), !effect.parameters.isEmpty {
                Button("Save as my own effect…") {
                    store.selectedID = effect.id
                    store.beginSaving(effect)
                }
                .disabled(store.yoursBusy)
            }
            if EffectStudioYours.isYours(effect) {
                Button("Delete from Yours") { store.deleteFromYours(effect) }
                    .disabled(store.yoursBusy)
            }
            Button("Export “\(effect.label)”…") { store.exportPack(ids: [effect.id], suggestedName: effect.label) }
            if let pack = effect.pack, let entry = store.catalog?.pack(pack) {
                Button("Export pack “\(entry.name)”…") { store.exportPack(ids: entry.effectIDs, suggestedName: entry.name) }
                Button("Remove pack “\(entry.name)”…") { store.removePack(entry) }
            }
            if !uses.isEmpty {
                Divider()
                ForEach(uses) { assignment in
                    Button("Stop using it for \(assignment.scope == .global ? "everything" : store.targetTitle(for: assignment))") {
                        _ = store.remove(assignment)
                    }
                    .disabled(store.assignmentChanging(assignment))
                }
            }
        }
    }
}

struct Badge: View {
    let text: String
    let color: Color

    var body: some View {
        StatusBadge(text, tint: color)
    }
}

// MARK: - Inspector

struct EffectInspectorPane: View {
    @Bindable var store: EffectStudioStore

    var body: some View {
        if let effect = store.selected {
            SnapshotScrollView {
                VStack(alignment: .leading, spacing: 18) {
                    preview(effect)
                    header(effect)
                    actions(effect)
                    if effect.safety.warns || effect.id == "blink" || effect.parameter(named: "cadence") != nil {
                        safety(effect)
                    }
                    adjust(effect)
                    usedBy(effect)
                }
                .padding(WindowMetrics.margin)
            }
            .id(effect.id)
        } else {
            WindowEmptyState(symbol: "sparkles.rectangle.stack", title: "Pick an effect",
                             text: "Click a light to see it here, change it and give it to an agent.")
        }
    }

    private func header(_ effect: EffectDefinition) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Text(effect.label).jrbarType(.heading).fontWeight(.semibold)
                if let pack = effect.pack {
                    Badge(text: pack, color: .purple)
                }
                Spacer()
            }
            Text(effect.description).foregroundStyle(JRBarTokens.Ink.secondary).fixedSize(horizontal: false, vertical: true)
        }
    }

    private func preview(_ effect: EffectDefinition) -> some View {
        let program = store.previewProgram(for: effect)
        let leds = store.previewLedCount(for: effect)
        // Fit to the pane's narrowest content width so a wide device
        // never clips its end dots or their glow.
        let metrics = LEDStripPreview.dotMetrics(ledCount: leds, width: 336, dotSize: 20, spacing: 14, padded: true)
        let shape = store.previewSurface.map { "\($0.name)'s \(leds)-LED layout" } ?? "\(leds) LEDs, no strip or Dot connected"
        return VStack(alignment: .leading, spacing: 8) {
            LEDStripPreview(program: program, ledCount: leds, style: .dots, dotSize: metrics.dotSize, spacing: metrics.spacing)
                .frame(maxWidth: .infinity)
                .help("Previewing on \(shape)")
            if store.reduceMotion, let fallback = effect.reduceMotionFallback {
                Label("Reduce Motion is on. “\(store.catalog?.effect(fallback)?.label ?? fallback)” plays instead",
                      systemImage: "figure.walk.motion")
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.caption)
            }
        }
    }

    /// Give it to the agent in front, or try it on the real light. The
    /// rest is in the menu.
    private func actions(_ effect: EffectDefinition) -> some View {
        let agent = store.name(ofAgent: store.lightAgent)
        let now = store.motion(of: store.lightAgent)
        return VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
            HStack(spacing: JRBarTokens.Space.sm) {
                if !effect.isAgentLight {
                    Button("Choose when it plays…") { store.beginAssigning(effect, scope: .semantic) }
                        .buttonStyle(.borderedProminent).keyboardShortcut(.return, modifiers: .command)
                } else if store.canUse(effect) {
                    Button(now == effect.id ? "Save for \(agent)" : "Use for \(agent)") { store.use(effect) }
                        .buttonStyle(.borderedProminent).keyboardShortcut(.return, modifiers: .command)
                } else if now == effect.id {
                    Label("\(agent) has this light", systemImage: "checkmark.circle.fill")
                        .foregroundStyle(.tint).fontWeight(.medium)
                }
                playButton(effect)
                Spacer(minLength: 0)
                if store.rendering { DelayedWait(size: 12) }
                more(effect)
            }
            if !effect.isAgentLight {
                Text("This one plays once, when something happens, such as a finish.")
                    .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
    }

    private func playButton(_ effect: EffectDefinition) -> some View {
        let name = store.playSurface.name
        return Button {
            store.previewOnHardware(effect)
        } label: {
            if store.hardwarePreviewActive {
                Label("Playing · \(store.hardwarePreviewRemaining) s", systemImage: "light.beacon.max.fill")
            } else {
                Label("Try it", systemImage: "play.fill")
            }
        }
        .disabled(store.hardwarePreviewActive || store.hardwarePreviewInFlight || !store.isLive)
        .help("Play this on \(name) for 5 seconds. Your own light comes back after.")
        .accessibilityLabel("Try it on \(name)")
    }

    private func more(_ effect: EffectDefinition) -> some View {
        Menu {
            if effect.isAgentLight {
                Button("Use it somewhere else…") { store.beginAssigning(effect) }
            }
            if EffectStudioYours.canSave(effect), !effect.parameters.isEmpty {
                Button("Save as my own effect…") { store.beginSaving(effect) }.disabled(store.yoursBusy)
            }
            if EffectStudioYours.isYours(effect) {
                Button("Delete my effect") { store.deleteFromYours(effect) }.disabled(store.yoursBusy)
            }
            Button("Export…") { store.exportPack(ids: [effect.id], suggestedName: effect.label) }
        } label: {
            Label("More", systemImage: "ellipsis.circle").labelStyle(.iconOnly)
        }
        .menuStyle(.borderlessButton)
        .menuIndicator(.hidden)
        .fixedSize()
        .help("More for \(effect.label)")
    }

    static func surfaceName(_ surface: String) -> String {
        switch surface {
        case "status_bar": return "menu bar"
        case "screen_bar": return SurfaceWords.screenBar
        case "sidepulse_pro": return "Pro"
        case "sidepulse_dot": return "Dot"
        case "glance_light": return "glance"
        case "settings_preview": return "preview"
        default: return surface.replacingOccurrences(of: "_", with: " ")
        }
    }

    private func safety(_ effect: EffectDefinition) -> some View {
        let cadence = store.cadence(for: effect)
        return HStack(alignment: .top, spacing: 10) {
            Image(systemName: effect.safety == .critical ? "exclamationmark.octagon.fill" : "exclamationmark.triangle.fill")
                .foregroundStyle(effect.safety == .critical ? Tone.failure.textColor : Tone.neutral.textColor)
            VStack(alignment: .leading, spacing: 3) {
                Text(effect.safety.warns ? "It blinks to be noticed, never faster than twice a second." : "It blinks on and off, never faster than twice a second.")
                    .jrbarType(.callout).fontWeight(.medium)
                if let cadence {
                    Text("Cadence “\(cadence.label)”: \(cadence.summary).")
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.callout)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .windowWell(padding: 12, tint: effect.safety == .critical ? Tone.failure.color : Tone.neutral.color)
    }

    /// What a slider here can change. An agent's light always repeats and
    /// takes the agent's own colour, so those three are not offered.
    static func adjustable(_ effect: EffectDefinition) -> [EffectParameter] {
        guard effect.isAgentLight else { return effect.parameters }
        return effect.parameters.filter { !["pass_mode", "repeat", "color"].contains($0.name) }
    }

    @ViewBuilder
    private func adjust(_ effect: EffectDefinition) -> some View {
        let parameters = Self.adjustable(effect)
        if effect.isAgentLight || !parameters.isEmpty {
            VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
                HStack {
                    WindowSectionTitle("Adjust", symbol: "slider.horizontal.3")
                    if store.hasEdits(effect) {
                        Button("Reset") { store.resetParameters(effect) }.controlSize(.small)
                            .help("Put every slider back where \(effect.label) starts")
                    }
                }
                VStack(spacing: 0) {
                    if effect.isAgentLight {
                        agentColour
                        if !parameters.isEmpty { Divider().padding(.leading, 12) }
                    }
                    let values = store.values(for: effect)
                    ForEach(parameters) { parameter in
                        EffectParameterRow(parameter: parameter, value: values[parameter.name] ?? parameter.defaultValue, effectID: effect.id) { value in
                            store.setValue(value, for: parameter, of: effect)
                        }
                        if parameter.id != parameters.last?.id { Divider().padding(.leading, 12) }
                    }
                }
                .windowWell(padding: 0)
            }
        }
    }

    private var agentColour: some View {
        HStack {
            Text("\(store.name(ofAgent: store.lightAgent))'s colour")
            Spacer()
            StudioAgentColourWell(settings: store.lightsStudio.settings, provider: store.lightAgent)
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .help("Used by every light this agent has")
        .disabled(!store.isLive)
    }

    /// Where else it plays. The agent in front is said above already.
    @ViewBuilder
    private func usedBy(_ effect: EffectDefinition) -> some View {
        let uses = store.usage(of: effect).filter { !($0.scope == .provider && $0.targetID == store.lightAgent) }
        if !uses.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                WindowSectionTitle(effect.isAgentLight ? "Also used by" : "Used by", symbol: "arrow.triangle.branch")
                ForEach(uses) { assignment in
                    HStack(spacing: 6) {
                        Text(assignment.scope == .global ? "Everywhere" : "\(assignment.scope.label): \(store.targetTitle(for: assignment))")
                        Spacer()
                        Button("Remove") { _ = store.remove(assignment) }.buttonStyle(.link).jrbarType(.caption)
                            .disabled(store.assignmentChanging(assignment))
                    }
                    .jrbarType(.callout)
                }
            }
        }
    }
}

// MARK: - Parameter controls

struct EffectParameterRow: View {
    let parameter: EffectParameter
    let value: JSONValue
    var effectID: String? = nil
    let onChange: (JSONValue) -> Void

    var title: String {
        effectID == "pendulum" && parameter.name == "glow" ? "Swing width" : parameter.title
    }

    var body: some View {
        Group {
            if Self.picksOnItsOwnLine(parameter.control) {
                // A picker gets the row's full width under its words, so
                // neither squeezes the other in a narrow inspector.
                VStack(alignment: .leading, spacing: 8) {
                    label
                    control
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                HStack(alignment: .center, spacing: 14) {
                    label.frame(maxWidth: .infinity, alignment: .leading)
                    control
                        .frame(minWidth: 180, maxWidth: 260, alignment: .trailing)
                }
            }
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 9)
        .accessibilityElement(children: .contain)
        .accessibilityLabel(title)
    }

    private var label: some View {
        Text(title)
            .help(parameter.description)
    }

    /// Menus and colour pickers sit one per row; sliders, switches and
    /// number fields stay beside their words.
    static func picksOnItsOwnLine(_ control: EffectParameterControl) -> Bool {
        switch control {
        case .menu, .paletteEditor, .colorWell: return true
        case .toggle, .slider, .integerSlider, .stepper, .numberField: return false
        }
    }

    static func choiceTitle(_ choice: String) -> String {
        let words = choice.replacingOccurrences(of: "_", with: " ")
        return words.prefix(1).uppercased() + words.dropFirst()
    }

    private var unitSuffix: String {
        switch parameter.unit {
        case "seconds": return " s"
        case "minutes": return " min" // jrbar-token-exception: a setting value keeps the SI space
        case "degrees": return "°"
        case nil: return ""
        case let unit?: return " " + unit
        }
    }

    @ViewBuilder
    private var control: some View {
        switch parameter.control {
        case .toggle:
            Toggle("", isOn: Binding(get: { value.boolValue ?? false }, set: { onChange(.bool($0)) }))
                .labelsHidden()
                .toggleStyle(.switch)
                .controlSize(.small)
        case .slider(let range, let step):
            HStack(spacing: 8) {
                Slider(value: Binding(get: { value.doubleValue ?? range.lowerBound }, set: { onChange(.number($0)) }), in: range, step: step)
                Text(Self.format(value.doubleValue ?? 0, step: step) + unitSuffix)
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.callout).monospacedDigit()
                    .frame(width: 58, alignment: .trailing)
            }
        case .integerSlider(let range):
            let reading = value.doubleValue.flatMap { $0.isFinite ? $0 : nil }
            HStack(spacing: 8) {
                Slider(value: Binding(get: { reading ?? Double(range.lowerBound) }, set: { onChange(.number($0.rounded())) }),
                       in: Double(range.lowerBound)...Double(range.upperBound), step: 1)
                Text("\(reading.flatMap { Int(clampingFinite: $0) } ?? 0)" + unitSuffix)
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.callout).monospacedDigit()
                    .frame(width: 58, alignment: .trailing)
            }
        case .stepper(let range):
            let whole = Binding(
                get: { value.doubleValue.flatMap { Int(clampingFinite: $0) } ?? 0 },
                set: { onChange(.number(Double($0))) }
            )
            HStack(spacing: 6) {
                TextField("", value: whole, format: .number)
                    .textFieldStyle(.roundedBorder)
                    .jrbarType(.callout).monospacedDigit()
                    .frame(width: 110)
                Stepper("", value: whole, in: range)
                    .labelsHidden()
            }
        case .numberField:
            TextField("", value: Binding(get: { value.doubleValue ?? 0 }, set: { onChange(.number($0)) }), format: .number)
                .textFieldStyle(.roundedBorder)
                .frame(width: 110)
        case .menu(let choices):
            Picker("", selection: Binding(get: { value.stringValue ?? choices.first ?? "" }, set: { onChange(.string($0)) })) {
                ForEach(choices, id: \.self) { Text(Self.choiceTitle($0)).tag($0) }
            }
            .labelsHidden()
            .pickerStyle(.menu)
            .fixedSize()
            .help(value.stringValue ?? "")
        case .colorWell:
            HStack(spacing: 8) {
                Text(value.stringValue ?? "").foregroundStyle(JRBarTokens.Ink.tertiary).jrbarType(.caption).fontDesign(.monospaced)
                ColorPicker("", selection: Binding(
                    get: { Color(nsColor: NSColor(hex: value.stringValue ?? "#FFFFFF") ?? .white) },
                    set: { if let hex = NSColor($0).hexString { onChange(.string(hex)) } }
                ), supportsOpacity: false)
                .labelsHidden()
            }
        case .paletteEditor(_, let maximum, let allowEmpty):
            PaletteEditor(colors: value.arrayValue?.compactMap(\.stringValue) ?? [], maximum: maximum, allowEmpty: allowEmpty) { colors in
                onChange(.array(colors.map(JSONValue.string)))
            }
        }
    }

    static func format(_ value: Double, step: Double) -> String {
        if step >= 1 { return String(format: "%.0f", value) }
        if step >= 0.1 { return String(format: "%.1f", value) }
        return String(format: "%.2f", value)
    }
}

struct PaletteEditor: View {
    let colors: [String]
    let maximum: Int
    let allowEmpty: Bool
    let onChange: ([String]) -> Void

    var body: some View {
        HStack(spacing: 6) {
            if colors.isEmpty {
                Text(allowEmpty ? "None yet: tones come from the session's colour" : "None yet")
                    .foregroundStyle(JRBarTokens.Ink.tertiary)
                    .jrbarType(.caption)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            ForEach(Array(colors.enumerated()), id: \.offset) { index, hex in
                ColorPicker("", selection: Binding(
                    get: { Color(nsColor: NSColor(hex: hex) ?? .white) },
                    set: { color in
                        guard let hex = NSColor(color).hexString else { return }
                        var next = colors
                        next[index] = hex
                        onChange(next)
                    }
                ), supportsOpacity: false)
                .labelsHidden()
                .contextMenu {
                    Button("Remove colour") {
                        var next = colors
                        next.remove(at: index)
                        onChange(next)
                    }
                }
                .help("\(hex) · right-click to remove")
            }
            if colors.count < maximum {
                Button {
                    var next = colors
                    next.append(colors.last ?? "#4FC3F7")
                    if next.count == 1 { next.append("#B388FF") }   // palettes need two stops to mean anything
                    onChange(Array(next.prefix(maximum)))
                } label: {
                    Image(systemName: "plus.circle")
                }
                .buttonStyle(.plain)
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .help("Add a colour")
                .accessibilityLabel("Add a colour")
            }
            if !colors.isEmpty {
                Button {
                    onChange([])
                } label: {
                    Image(systemName: "xmark.circle")
                }
                .buttonStyle(.plain)
                .foregroundStyle(JRBarTokens.Ink.tertiary)
                .help("Clear the palette")
                .accessibilityLabel("Clear the palette")
            }
        }
    }
}

// MARK: - Assignments

struct EffectAssignmentsPane: View {
    @Bindable var store: EffectStudioStore

    var body: some View {
        SnapshotScrollView { content }
            .background(JRBarTokens.Ink.window)
    }

    private var content: some View {
        VStack(alignment: .leading, spacing: JRBarTokens.Space.lg) {
            if let document = store.assignments, !document.assignments.isEmpty {
                VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
                    ForEach(document.byScope, id: \.scope) { group in
                        Section {
                            ForEach(group.assignments) { assignment in
                                AssignmentRow(assignment: assignment, title: store.targetTitle(for: assignment),
                                              effect: store.catalog?.effect(assignment.effectID),
                                              note: store.assignmentNote(assignment),
                                              selected: store.selectedID == assignment.effectID,
                                              changing: store.assignmentChanging(assignment)) {
                                    _ = store.remove(assignment)
                                } select: {
                                    store.selectedID = assignment.effectID
                                    store.mode = .effects
                                }
                            }
                        } header: {
                            Text(group.scope == .global ? "Everywhere" : group.scope.label)
                        }
                    }
                }.padding(JRBarTokens.Space.md)
                .background(JRBarTokens.Ink.group, in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.group))
            } else {
                VStack(alignment: .leading, spacing: JRBarTokens.Space.sm) {
                    Text("No rules yet").jrbarType(.headline)
                    Text("Pick a light on the Effects page, then “Use it somewhere else…” to give it to an event, a scene, a project or one device.")
                        .foregroundStyle(JRBarTokens.Ink.secondary).fixedSize(horizontal: false, vertical: true)
                    Button("Go to Effects") { store.mode = .effects }.buttonStyle(.link)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(JRBarTokens.Space.md)
                .background(JRBarTokens.Ink.group, in: RoundedRectangle(cornerRadius: JRBarTokens.Radius.group))
            }
            if store.assignments != nil {
                EffectSituationPanel(store: store)
            }
        }
        .padding(JRBarTokens.Space.lg)
    }
}

/// An installed scene pack: name, its scenes, and an on-screen preview of
/// the pack's program (the daemon renders it at the connected LED count).
struct ScenePackRow: View {
    let pack: ScenePackSummary
    @Bindable var store: EffectStudioStore

    private var preview: EffectPreview? {
        store.scenePreview?.packID == pack.id ? store.scenePreview?.preview : nil
    }

    private var isActive: Bool { store.activeScenePackID == pack.id }

    var body: some View {
        HStack(spacing: 8) {
            if let preview {
                LEDStripPreview(program: preview.program, ledCount: preview.ledCount,
                                style: .band, dotSize: 6, showsBackground: false)
                    .frame(width: 40)
            }
            VStack(alignment: .leading, spacing: 1) {
                HStack(spacing: 5) {
                    Text(pack.displayName).lineLimit(1)
                    if isActive {
                        Text("Active")
                            .font(JRBarTokens.TypeStyle.caption.font.weight(.semibold))
                            .foregroundStyle(.white)
                            .padding(.horizontal, 5).padding(.vertical, 1)
                            .background(Capsule().fill(.tint))
                    }
                }
                Text(pack.scenes.isEmpty ? "No scenes listed" : pack.scenes.joined(separator: ", "))
                    .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption).lineLimit(1)
            }
            Spacer()
            if isActive {
                Button("Built-in scenes") { _ = store.setActiveScenePack(nil) }
                    .disabled(store.scenePackChanging)
                    .buttonStyle(.link)
                    .jrbarType(.caption)
                    .help("Stop applying this pack's scene policies")
            } else {
                Button("Use this pack") { _ = store.setActiveScenePack(pack.id) }
                    .disabled(store.scenePackChanging)
                    .buttonStyle(.link)
                    .jrbarType(.caption)
                    .help("Apply this pack's policies over the built-in scenes")
            }
            Button(preview == nil ? "Preview" : "Preview again") { store.previewScenePack(pack) }
                .buttonStyle(.link)
                .jrbarType(.caption)
        }
        .padding(.vertical, 1)
    }
}

struct EffectLiveOutput: View {
    let lights: CoreLights?
    let connected: Bool
    var service: String = MonitorWords.unavailable

    var body: some View {
        if let lights, !lights.surfaces.isEmpty {
            SettingGroup(connected ? "Playing now" : "Played last · \(service.lowercased())") {
                ForEach(lights.surfaces.keys.sorted(), id: \.self) { name in
                    if let surface = lights.surfaces[name] {
                        SettingsRow(Self.label(name)) {
                            LEDStripPreview(program: surface.program, ledCount: surface.ledCount ?? 8,
                                            style: .dots, dotSize: 9, spacing: 7, paused: !connected, showsBackground: true)
                                .frame(width: 176)
                        }
                    }
                }
            }
        }
    }

    private static func label(_ name: String) -> String {
        switch name {
        case "screen_bar": return SurfaceWords.screenBar
        case "pro": return "SidePulse Pro"
        case "hardware": return "SidePulse"
        case "dot": return "SidePulse Dot"
        default: return name.replacingOccurrences(of: "_", with: " ").capitalized
        }
    }
}

struct AssignmentRow: View {
    let assignment: EffectAssignment
    let title: String
    let effect: EffectDefinition?
    /// A caveat under the effect name (e.g. a Dot device row that never
    /// applies) — shown in place of nothing, not hidden.
    var note: String? = nil
    let selected: Bool
    var changing = false
    let remove: () -> Void
    let select: () -> Void
    @ViewState private var hovering = false
    @FocusState private var keyboardFocused: Bool

    /// A `none` record is an explicit suppress: the scope is hidden, not
    /// "assigned to an effect called none".
    private var suppressed: Bool { assignment.effectID == "none" }

    var body: some View {
        HStack(spacing: 8) {
            LEDStripPreview(program: suppressed ? "off" : effect?.preview?.program ?? "off", ledCount: effect?.preview?.ledCount ?? 8,
                            style: .band, dotSize: 7, paused: !selected, showsBackground: true, cornerRadius: JRBarTokens.Radius.tile)
                .frame(width: 84)
            VStack(alignment: .leading, spacing: 1) {
                Text(title).lineLimit(1)
                HStack(spacing: 4) {
                    Text(suppressed ? "Nothing plays here" : (effect?.label ?? "Effect unavailable: \(assignment.effectID)"))
                        .foregroundStyle(JRBarTokens.Ink.secondary).jrbarType(.caption).lineLimit(1)
                    if !assignment.parameters.isEmpty, let effect, assignment.parameters != effect.defaultParameters {
                        Text("· tuned").foregroundStyle(JRBarTokens.Ink.tertiary).jrbarType(.caption)
                    }
                }
                if let note {
                    // A note is a sentence: it wraps rather than stopping mid-word.
                    Text(note).foregroundStyle(Tone.neutral.textColor).jrbarType(.caption)
                        .lineLimit(2).fixedSize(horizontal: false, vertical: true).help(note)
                }
            }
            Spacer()
            Button(action: remove) {
                Image(systemName: changing ? "hourglass" : "minus.circle").foregroundStyle(JRBarTokens.Ink.secondary)
            }
            .buttonStyle(.plain)
            .disabled(changing)
            .opacity(changing || hovering ? 1 : 0.35)
            .help(suppressed ? "Let lights play here again" : "Remove this rule")
            .accessibilityLabel(changing ? "Updating assignment" : "Remove")
        }
        .contentShape(Rectangle())
        .onTapGesture { if effect != nil && !suppressed { select() } }
        .focusable(effect != nil && !suppressed)
        .focused($keyboardFocused)
        .onKeyPress(.space) {
            guard keyboardFocused, effect != nil, !suppressed else { return .ignored }
            select(); return .handled
        }
        .onKeyPress(.return) {
            guard keyboardFocused, effect != nil, !suppressed else { return .ignored }
            select(); return .handled
        }
        .accessibilityAction { if effect != nil && !suppressed { select() } }
        .onHover { hovering = $0 }
        .padding(.vertical, 1)
        .contextMenu {
            Button("Show “\(effect?.label ?? assignment.effectID)”", action: select)
                .disabled(effect == nil || suppressed)
            Divider()
            Button(suppressed ? "Let lights play here again" : "Remove rule", role: .destructive, action: remove)
                .disabled(changing)
        }
    }
}

// MARK: - Assign sheet

struct AssignSheet: View {
    @Bindable var store: EffectStudioStore

    var body: some View {
        let effect = store.assignmentEffect
        let draft = store.draft
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 10) {
                if let effect {
                    let leds = store.previewLedCount(for: effect)
                    let metrics = LEDStripPreview.dotMetrics(ledCount: leds, width: 130, dotSize: 9, spacing: 5, padded: true)
                    LEDStripPreview(program: store.draftPreviewProgram(for: effect), ledCount: leds,
                                    style: .dots, dotSize: metrics.dotSize, spacing: metrics.spacing, showsBackground: true)
                        .frame(width: 130)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text("When should \(effect?.label ?? "this light") play?").jrbarType(.title3).fontWeight(.semibold)
                }
            }
            Form {
                Picker("Play it for", selection: Binding(get: { store.draftIsMix ? "mix" : store.draftScope.rawValue }, set: { value in
                    store.draftIsMix = value == "mix"
                    if let scope = EffectScope(rawValue: value) {
                        store.draftScope = scope
                        store.draftTarget = store.defaultTarget(for: scope)
                    }
                })) {
                    ForEach(EffectScope.allCases) { Text($0.label).tag($0.rawValue) }
                    if store.mixSupported { Text("Several agents at work").tag("mix") }
                }
                if !store.draftIsMix { target }
                if let effect, !effect.parameters.isEmpty {
                    Toggle("Keep the changes I made to it", isOn: $store.draftUsesParameters)
                }
            }
            .formStyle(.grouped)
            .scrollContentBackground(.hidden)
            .disabled(store.assignmentSavingThisDraft)
            if let error = store.assignmentError {
                Label(error, systemImage: "exclamationmark.triangle.fill")
                    .foregroundStyle(Tone.failure.textColor)
                    .jrbarType(.caption)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if !store.assignmentEffectAvailable {
                Text("This effect is no longer in the library. Close this sheet and choose another effect.")
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.caption)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let effect, effect.safety.warns {
                Label("It blinks to be noticed, never faster than twice a second.", systemImage: "exclamationmark.triangle.fill")
                    .foregroundStyle(effect.safety == .critical ? Tone.failure.textColor : Tone.neutral.textColor)
                    .jrbarType(.caption)
            }
            if let problem = draft?.problem {
                Label(Self.describe(problem), systemImage: "xmark.circle")
                    .foregroundStyle(Tone.failure.textColor)
                    .jrbarType(.caption)
            } else if !store.draftIsMix, let existing = store.existingAssignmentForDraft,
                      let effect, existing.effectID != effect.id {
                // One assignment per (scope, target): say what this replaces.
                let name = store.catalog?.effect(existing.effectID)?.label ?? existing.effectID
                Label("Replaces \(name) for \(draft?.scope.label.lowercased() ?? "") \(store.targetTitle(for: existing))",
                      systemImage: "arrow.triangle.swap")
                    .foregroundStyle(JRBarTokens.Ink.secondary)
                    .jrbarType(.caption)
            }
            HStack {
                if let draft, store.isRemoving(draft) {
                    Text("Removing the light that was there…")
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.caption)
                }
                if store.assignmentSaving, !store.assignmentSavingThisDraft {
                    Text("Finishing the last change…")
                        .foregroundStyle(JRBarTokens.Ink.secondary)
                        .jrbarType(.caption)
                }
                Spacer()
                Button(store.assignmentSavingThisDraft ? "Close" : "Cancel") { store.assigning = false }
                    .keyboardShortcut(.cancelAction)
                Button(store.assignmentSavingThisDraft ? "Saving…" : "Use it") { _ = store.commitAssignment() }
                    .keyboardShortcut(.defaultAction)
                    .disabled(!store.canCommitAssignment)
            }
        }
        .padding(18)
        .frame(width: 460)
    }

    @ViewBuilder
    private var target: some View {
        switch store.draftScope {
        case .global:
            LabeledContent("Target") { Text("Everywhere").foregroundStyle(JRBarTokens.Ink.secondary) }
        case .semantic:
            Picker("Event", selection: $store.draftTarget) {
                ForEach(EffectSemantic.assignable) { Text($0.label).tag($0.rawValue) }
            }
            Text("An ask and an error always play their own lights. Change their colours on the Colours page.")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption)
                .fixedSize(horizontal: false, vertical: true)
            Text("The light an agent works in is chosen on the Effects page.")
                .foregroundStyle(JRBarTokens.Ink.secondary)
                .jrbarType(.caption)
                .fixedSize(horizontal: false, vertical: true)
        case .scene:
            Picker("Scene", selection: $store.draftTarget) {
                ForEach(EffectScene.allCases) { Text($0.label).tag($0.rawValue) }
            }
        case .provider:
            Picker("Agent", selection: $store.draftTarget) {
                // Providers seen on this Mac lead; the rest follow a divider.
                let targets = store.providerTargets
                ForEach(targets.filter(\.live), id: \.id) { Text($0.label).tag($0.id) }
                if targets.contains(where: { !$0.live }) {
                    Divider()
                    ForEach(targets.filter { !$0.live }, id: \.id) { Text($0.label).tag($0.id) }
                }
            }
        case .device:
            Picker("Device", selection: $store.draftTarget) {
                ForEach(store.deviceTargets, id: \.id) { Text($0.label).tag($0.id) }
            }
        case .providerInstance:
            if store.instanceTargets.isEmpty {
                TextField("Account id", text: $store.draftTarget, prompt: Text("provider:instance, e.g. claude:work"))
            } else {
                Picker("Account", selection: $store.draftTarget) {
                    ForEach(store.instanceTargets, id: \.id) { Text($0.label).tag($0.id) }
                }
            }
        case .project:
            if store.projectTargets.isEmpty {
                TextField("Project", text: $store.draftTarget,
                          prompt: Text("The session's origin label, e.g. Claude in VS Code"))
            } else {
                Picker("Project", selection: $store.draftTarget) {
                    ForEach(store.projectTargets, id: \.id) { Text($0.label).tag($0.id) }
                }
            }
        }
    }

    static func describe(_ problem: EffectAssignment.Problem) -> String {
        switch problem {
        case .globalWithTarget: return "Everywhere needs nothing more."
        case .missingTarget: return "Say what it is for."
        case .urgentSemantic: return "An ask and an error always play their own lights."
        }
    }
}

/// A row that wraps instead of truncating when its parts run out of width.
struct WrapRow: Layout {
    var spacing: CGFloat = 6
    var lineSpacing: CGFloat = 6

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        let width = proposal.width ?? .infinity
        let rows = lines(subviews: subviews, width: width)
        let height = rows.reduce(0) { $0 + $1.height } + lineSpacing * CGFloat(max(0, rows.count - 1))
        let widest = rows.map(\.width).max() ?? 0
        return CGSize(width: min(width, widest), height: height)
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        var y = bounds.minY
        for row in lines(subviews: subviews, width: bounds.width) {
            var x = bounds.minX
            for index in row.indices {
                let size = subviews[index].sizeThatFits(.unspecified)
                subviews[index].place(at: CGPoint(x: x, y: y + (row.height - size.height) / 2), proposal: ProposedViewSize(size))
                x += size.width + spacing
            }
            y += row.height + lineSpacing
        }
    }

    private struct Line {
        var indices: [Int] = []
        var width: CGFloat = 0
        var height: CGFloat = 0
    }

    private func lines(subviews: Subviews, width: CGFloat) -> [Line] {
        var rows: [Line] = []
        var current = Line()
        for index in subviews.indices {
            let size = subviews[index].sizeThatFits(.unspecified)
            let advance = current.indices.isEmpty ? size.width : current.width + spacing + size.width
            if !current.indices.isEmpty, advance > width {
                rows.append(current)
                current = Line()
            }
            current.width = current.indices.isEmpty ? size.width : current.width + spacing + size.width
            current.height = max(current.height, size.height)
            current.indices.append(index)
        }
        if !current.indices.isEmpty { rows.append(current) }
        return rows
    }
}
